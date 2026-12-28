# -*- coding: utf-8 -*-
################################
# File Name   : jobmine_mcp.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Read-only jobMine MCP server (stdio transport).
################################

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import types

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_PATH = os.environ.get('LSFMONITOR_INSTALL_PATH') or os.path.dirname(JOBMINE_ROOT)
# Same export as jobmine_build/jobmine_view: the default db-root fallback in
# common_db_path reads this variable, and without it an MCP client that
# launches the server without the variable resolves a cwd-relative path.
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_PATH
sys.path.insert(0, INSTALL_PATH)
sys.path.insert(0, JOBMINE_ROOT)

try:
    from mcp.server import Server  # noqa: E402
    from mcp.server.stdio import stdio_server  # noqa: E402
    from mcp.types import TextContent, Tool  # noqa: E402
except ImportError as error:
    print(f'*Error*: the "mcp" Python package is required ({error}). '
          'Use the ICMate Python environment or "pip install mcp".')
    raise SystemExit(2)

from engine import (briefing, jobmine_core, persona, profile,  # noqa: E402
                    source, storage, util)

app = Server('jobmine-server')
DEFAULT_LIMIT = 20
DEFAULT_TIMEOUT = float(os.environ.get('JOBMINE_MCP_TIMEOUT', '30') or 30)
REDACT_FIELDS = {name.strip().lower() for name in
                 os.environ.get('JOBMINE_MCP_REDACT_FIELDS', '').split(',') if name.strip()}
STATE = {'db_root': '', 'cluster': '', 'cluster_error': ''}


def cluster_problem():
    """Return a readable reason when the current cluster is unusable."""

    cluster = STATE['cluster']

    if not cluster:
        return STATE.get('cluster_error') or 'current cluster is not available'

    if not storage.valid_cluster_name(cluster):
        return f'invalid current cluster name "{cluster}"'

    return ''


def clusters():
    problem = cluster_problem()

    if problem:
        raise RuntimeError(problem)

    return [STATE['cluster']]


def page_args(arguments, default_limit=DEFAULT_LIMIT, max_limit=500):
    """Return (limit, offset) with bounded values."""

    limit = max(1, min(int(arguments.get('limit') or default_limit), max_limit))
    # Bound offset too: "limit + offset" goes straight into SQL LIMIT and an
    # unbounded offset forces a full sort on very large stores.
    offset = min(max(0, int(arguments.get('offset') or 0)), 100000)

    return limit, offset


def redact(value):
    """Recursively mask configured sensitive field names."""

    if not REDACT_FIELDS:
        return value

    if isinstance(value, dict):
        return {key: ('***' if str(key).lower() in REDACT_FIELDS else redact(item))
                for key, item in value.items()}

    if isinstance(value, list):
        return [redact(item) for item in value]

    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)

    return value


def store_paths(cluster):
    base = storage.store_dir(STATE['db_root'], cluster)

    return (os.path.join(base, 'flow.db'), os.path.join(base, 'trace.db'),
            os.path.join(base, 'case.db'), base)


def rows(db_path, query, parameters=()):
    return briefing.read_rows(db_path, query, parameters)


def flow_key_matches(item_flow_key, requested_flow_key):
    """Match resolve_flow's folding semantics: a folded base key also owns its
    "<base> @ <scope>" variants, so a key returned by resolve_flow always
    finds its data here (an exact-only match returns empty for flows whose
    jobs all live under one scope)."""

    if item_flow_key == requested_flow_key:
        return True

    # find_flows folds a bare command name into "cmd:<keyword>"; a key that
    # came back from that resolution must not be dropped here.
    if item_flow_key == 'cmd:' + requested_flow_key:
        return True

    return item_flow_key.startswith(requested_flow_key + ' @ ')


def json_text(payload):
    return [TextContent(type='text',
                        text=json.dumps(redact(payload), ensure_ascii=False, default=str))]


def resolve_flows(arguments):
    """Rank flows matching one task context.

    Delegates to jobmine_core.resolve_flows: the selection body (filters,
    keyword tiers, scope-variant folding, pending observation area) has to
    match ``jobmine_view list`` exactly, so it lives in one place.
    """

    limit, offset = page_args(arguments, DEFAULT_LIMIT, 200)
    results = jobmine_core.resolve_flows(
        STATE['db_root'], clusters(),
        keyword=str(arguments.get('keyword') or ''),
        stage=str(arguments.get('stage') or ''),
        project=str(arguments.get('project') or ''),
        user=str(arguments.get('user') or ''),
        cwd=str(arguments.get('cwd') or ''),
        no_dispatch=bool(arguments.get('no_dispatch')),
        include_pending=bool(arguments.get('include_pending')),
        limit=limit + offset)

    return results[offset:offset + limit]


def get_flow(arguments):
    flow_key = str(arguments.get('flow_key') or '')
    revision = arguments.get('revision')
    at_date = str(arguments.get('at_date') or '')
    results = []

    for cluster in clusters():
        # resolve_flow returns folded base keys, but collect_briefing matches
        # flow_key exactly and a scoped flow has only "base @ scope" rows in
        # the store. Resolve the requested key to its concrete stored keys
        # first (base key included when it exists), so a resolve→get round
        # trip never comes back empty just because the flow is scoped.
        # include_dormant: collect_briefing itself reads the flow row without
        # a status filter, and a dormant flow's briefing must stay reachable
        # (dormant is an answer, not "no data").
        for row in briefing.find_flows(STATE['db_root'], cluster, flow_key, limit=5,
                                        include_dormant=True):
            if not flow_key_matches(row[0], flow_key):
                continue

            data = briefing.collect_briefing(STATE['db_root'], cluster, row[0],
                                             int(revision) if revision is not None else None,
                                             at_date or None)

            if data:
                data['cluster'] = cluster
                results.append(data)

    if not results:
        return _fallback_empty(flow_key, 'briefing', 'use resolve_flow to confirm the flow_key')

    return results


def get_entry(arguments):
    flow_key = str(arguments.get('flow_key') or '')
    cwd = str(arguments.get('cwd') or '')
    limit, offset = page_args(arguments, 20, 200)
    results = []
    unfiltered_total = 0

    # An empty key would turn the variant range " " .. " ￿" into a match on
    # any leading-space flow_key and hand back another flow's entries.
    if not flow_key:
        return _fallback_empty(flow_key, 'entries', 'flow_key is empty; use resolve_flow')

    for cluster in clusters():
        flow_db, _, _, _ = store_paths(cluster)
        # resolve_flow hands out the folded base key while flow_entry stores
        # "<base> @ <scope>" for scoped flows, so an equality match would
        # report "no entries" for a flow that has them. Widen to the same
        # prefix range the other get_* tools use.
        query = ('SELECT flow_key, cwd, entry_type, entry_path, entry_target, interpreter, jobs'
                 ' FROM flow_entry'
                 ' WHERE (flow_key = ? OR (flow_key > ? AND flow_key < ?))')
        params = [flow_key, flow_key + ' ', flow_key + ' ￿']

        if cwd:
            # "_" is a LIKE single-char wildcard and EDA paths are full of
            # them (tb_chn, syn_fc); escape so the filter stays literal.
            query += " AND cwd LIKE ? ESCAPE '\\'"
            params.append(util.sql_like(cwd.rstrip('/')) + '%')

        query += ' ORDER BY jobs DESC LIMIT ?'

        for row in rows(flow_db, query, tuple(params) + (limit + offset,)):
            results.append({'cluster': cluster, 'flow_key': row[0], 'cwd': row[1],
                            'entry_type': row[2], 'entry_path': row[3],
                            'entry_target': row[4], 'interpreter': row[5], 'jobs': row[6]})

        if cwd:
            count = rows(flow_db,
                         'SELECT COUNT(*) FROM flow_entry'
                         ' WHERE (flow_key = ? OR (flow_key > ? AND flow_key < ?))',
                         (flow_key, flow_key + ' ', flow_key + ' ￿'))
            unfiltered_total += count[0][0] if count else 0

    page_list = results[offset:offset + limit]

    # Only explain an empty result when nothing matched at all: rows existed
    # but offset ran past them is a paging miss, not "the flow has no entries".
    if not results:
        # An empty result under a cwd filter is not "the flow has no entries":
        # say so only when entries exist outside the requested cwd, otherwise
        # the caller drops a flow that actually has an entry template.
        if cwd and unfiltered_total:
            return [{'cluster': (clusters() or [''])[0], 'flow_key': flow_key,
                     'found': True, 'dormant': False,
                     'hint': f'flow has {unfiltered_total} entries but none under cwd "{cwd}";'
                             ' retry without cwd'}]

        return _fallback_empty(flow_key, 'entries', 'use resolve_flow to confirm the flow_key')

    return page_list


def _flow_exists(flow_key):
    """Return (exists, dormant) for an exact or "<flow> @ <scope>" variant match.

    Not briefing.find_flows: that degrades through prefix and substring tiers
    and hides dormant rows, so a key merely appearing inside an unrelated flow
    would read as "exists". An exact query alone would miss scoped rows —
    resolve_flow hands callers the collapsed base key while the table stores
    "<base> @ <scope>" — so exact wins first, then the variant range.
    """

    for cluster in clusters():
        flow_db = store_paths(cluster)[0]
        found = rows(flow_db, 'SELECT status FROM flow WHERE flow_key = ? LIMIT 1', (flow_key,))

        if found:
            return True, (found[0][0] == 'dormant')

        # An empty key would make the range " " .. " ￿" match any leading-space
        # key, so only look for a variant when there is a base name to extend.
        if not flow_key:
            continue

        variant = rows(flow_db, 'SELECT status FROM flow WHERE flow_key > ? AND flow_key < ?'
                                ' LIMIT 1', (flow_key + ' ', flow_key + ' ￿'))

        if variant:
            return True, (variant[0][0] == 'dormant')

    return False, False


def _fallback_empty(flow_key, section, hint):
    """Explain an empty exact-match result instead of returning a bare [].

    ``found`` True means the flow exists but carries no ``section`` (an
    answer, e.g. a tool-direct flow has no step chain); False means no flow
    matched at all (most likely a typo), which the caller must fix.
    """

    (found, dormant) = _flow_exists(flow_key)

    if dormant:
        message = f'flow exists but is dormant and has no {section}'
    elif found:
        message = f'flow exists but has no {section}'
    else:
        message = f'no flow matches "{flow_key}"; {hint}'

    return [{'cluster': (clusters() or [''])[0], 'flow_key': flow_key,
             'found': found, 'dormant': dormant, 'hint': message}]


def get_flow_steps(arguments):
    """Stored L2 step chains of one flow (same data as jobmine_view show steps)."""

    flow_key = str(arguments.get('flow_key') or '')
    limit, offset = page_args(arguments, 50, 200)
    results = []

    for item in jobmine_core.knowledge_steps(STATE['db_root'], [clusters()[0]], flow_key):
        if not flow_key_matches(item['flow_key'], flow_key):
            continue

        item['steps'] = item['steps'][offset:offset + limit]
        results.append(item)

    if not results:
        return _fallback_empty(flow_key, 'steps', 'use resolve_flow to confirm the flow_key')

    return results


def get_flow_params(arguments):
    """Parameter domain of one flow (same data as jobmine_view show params)."""

    flow_key = str(arguments.get('flow_key') or '')
    limit, offset = page_args(arguments, 50, 500)
    results = []

    for item in jobmine_core.flow_params(STATE['db_root'], [clusters()[0]], flow_key):
        if not flow_key_matches(item['flow_key'], flow_key):
            continue

        item['params'] = item['params'][offset:offset + limit]
        results.append(item)

    if not results:
        return _fallback_empty(flow_key, 'params', 'use resolve_flow to confirm the flow_key')

    return results


def get_flow_history(arguments):
    """Revision timeline of one flow (same data as jobmine_view show history)."""

    flow_key = str(arguments.get('flow_key') or '')
    results = []

    for item in jobmine_core.flow_history(STATE['db_root'], [clusters()[0]], flow_key):
        if flow_key_matches(item['flow_key'], flow_key):
            results.append(item)

    if not results:
        return _fallback_empty(flow_key, 'revisions', 'use resolve_flow to confirm the flow_key')

    return results


def get_flow_template(arguments):
    """Runnable context of one flow: entry/env/tool versions/template
    (same data as jobmine_view show template)."""

    flow_key = str(arguments.get('flow_key') or '')
    results = []

    for item in jobmine_core.flow_template(STATE['db_root'], [clusters()[0]], flow_key):
        if flow_key_matches(item['flow_key'], flow_key):
            results.append(item)

    if not results:
        return _fallback_empty(flow_key, 'entries', 'use resolve_flow to confirm the flow_key')

    return results


def get_flow_trend(arguments):
    """Per-day job/fail series of one flow (same data as jobmine_view show trend)."""

    flow_key = str(arguments.get('flow_key') or '')
    results = []

    for item in jobmine_core.flow_trend(STATE['db_root'], [clusters()[0]], flow_key):
        if flow_key_matches(item['flow_key'], flow_key):
            results.append(item)

    if not results:
        return _fallback_empty(flow_key, 'daily series', 'use resolve_flow to confirm the flow_key')

    return results


def get_flow_recovery(arguments):
    """Raw failure→next-action edges of one flow
    (same data as jobmine_view show recovery)."""

    flow_key = str(arguments.get('flow_key') or '')
    limit, offset = page_args(arguments, 40, 200)
    results = []

    # Fetch limit+offset rows so the trailing slice can reach later pages; a
    # bare core-side 40-row cap would make offset>=40 return nothing.
    for item in jobmine_core.flow_recovery(STATE['db_root'], [clusters()[0]], flow_key,
                                           limit=limit + offset):
        if not flow_key_matches(item['flow_key'], flow_key):
            continue

        item['edges'] = item['edges'][offset:offset + limit]
        results.append(item)

    if not results:
        return _fallback_empty(flow_key, 'recovery edges',
                               'use resolve_flow to confirm the flow_key')

    return results


def list_wrapper_candidates(arguments):
    """Dispatch-wrapper candidates from the last tune report
    (same data as jobmine_view wrappers)."""

    limit, offset = page_args(arguments, 20, 200)
    payload = jobmine_core.wrapper_candidates(STATE['db_root'], clusters(),
                                              profile.Profile.load(root=STATE['db_root'],
                                                                   cluster=clusters()[0]),
                                              limit + offset)
    payload['candidates'] = payload['candidates'][offset:offset + limit]

    return payload


def recommend_resources(arguments):
    flow_key = str(arguments.get('flow_key') or '')
    queue = str(arguments.get('queue') or '')
    results = []
    # No row cap here: jobmine_view show resource returns every queue too, and
    # a hard limit silently dropped the queues ranked after the first ten.
    # An empty mem_prediction_gb must carry its cause, or the caller reads it
    # as "no prediction needed".
    unavailable = jobmine_core.mem_predict.unavailable_reason()

    for item in jobmine_core.flow_resources(STATE['db_root'], [clusters()[0]], flow_key,
                                            queue=queue, predict=True):
        if not flow_key_matches(item['flow_key'], flow_key):
            continue

        for record in item['resources']:
            mem_p95 = record['mem_p95']
            record.update({'cluster': item['cluster'], 'flow_key': item['flow_key'],
                           'rusage_suggestion_mb': int(mem_p95 * 1.2) if mem_p95 else None})

            if record.get('mem_prediction_gb') is None and unavailable:
                record['mem_prediction_unavailable'] = unavailable

            results.append(record)

    return results


def job_row(cluster, job):
    """Read one job's L0 row from its per-day trace database.

    L0 lives in trace/<date>.db since v9; the global trace.db only carries
    host_role and meta, so a job lookup must go through the day file.
    """

    date = storage.find_job_date(STATE['db_root'], cluster, job)

    if not date:
        return None

    trace_db = storage.trace_day_path(STATE['db_root'], cluster, date)
    job_rows = rows(trace_db, 'SELECT job, command, flow_key, outcome, exit_code,'
                              ' term_signal FROM job WHERE job = ? LIMIT 1', (job,))

    return job_rows[0] if job_rows else None


def diagnose_failure(arguments):
    explicit_flow = str(arguments.get('flow_key') or '')
    flow_key = explicit_flow
    job = str(arguments.get('job') or '')
    exit_code = str(arguments.get('exit_code') or '')
    limit, offset = page_args(arguments, 20, 200)
    results = []

    for cluster in clusters():
        flow_db, _, case_db, _ = store_paths(cluster)
        job_l0 = job_row(cluster, job) if job else None

        # A job the caller named but the store never mined must not silently
        # degrade into the cluster's top failures: those are unrelated to the
        # job and would be read as its diagnosis (jobmine_view warns on stderr
        # for the same case).
        if job and not job_l0 and not explicit_flow:
            results.append({'cluster': cluster, 'job': job, 'not_found': True})
            continue

        # A job's own flow scopes the failure cases; without it the caller
        # gets the cluster's top failures, which are unrelated to the job.
        if not flow_key and job_l0:
            flow_key = job_l0[2] or ''

        # The requested job goes first: the cases below can fill the page on
        # their own, pushing the job the caller actually asked for past the
        # limit.
        if job_l0:
            results.append({'cluster': cluster, 'job': job_l0[0], 'command': job_l0[1],
                            'flow_key': job_l0[2], 'outcome': job_l0[3],
                            'exit_code': job_l0[4], 'term_signal': job_l0[5]})

        clauses = ['1=1']
        params = []

        if flow_key:
            # Scope variants are stored as "<flow> @ <scope>"; an equality
            # match would hide them, so widen to the same prefix range the CLI
            # and job_context use ("<flow> " .. "<flow> ￿").
            clauses.append('(flow_key = ? OR (flow_key > ? AND flow_key < ?))')
            params.extend([flow_key, flow_key + ' ', flow_key + ' ￿'])

        if exit_code:
            # Signature form is "exit=<code> term=...": without a terminator
            # the LIKE pattern '%exit=2%' would also match exit=20/28/255.
            # '%exit=2 %' matches the mid-signature form; exit=<code> at the
            # exact end has no trailing space, so the plain pattern covers it.
            clauses.append("(signature LIKE ? OR signature LIKE ?)")
            params.append(f'%exit={exit_code} %')
            params.append(f'%exit={exit_code}')

        # failure_case holds one row per (flow, group, case, day). The page must
        # rank merged cases, so the aggregation happens in SQL rather than
        # after a LIMIT: a LIMIT applied to day rows would cut off the older
        # days of a case and undercount both jobs and fails.
        #
        # SUM() totals every matching day. MAX(last_seen) makes SQLite fill the
        # bare columns (signature/outcome/log_excerpt/artifact_path) from that
        # newest day — without a min/max aggregate the bare-column source is
        # unspecified and could be any day. jobs/fails are summed; fail_rate is
        # recomputed from those totals.
        #
        # Fetches up to limit+offset rows and lets the caller's trailing slice
        # take the page: recovery rows below use the same limit+offset window,
        # so a second SQL OFFSET here would page twice.
        case_columns = ('flow_key', 'group_name', 'case_name', 'signature', 'jobs',
                        'fails', '_newest', 'outcome', 'log_excerpt', 'artifact_path')
        query = ('SELECT flow_key, group_name, case_name, signature,'
                 ' SUM(jobs) AS jobs, SUM(fails) AS fails, MAX(last_seen) AS newest,'
                 ' outcome, log_excerpt, artifact_path'
                 ' FROM failure_case WHERE ' + ' AND '.join(clauses) +
                 ' GROUP BY flow_key, group_name, case_name'
                 # The GROUP BY columns are unique, so appending them makes the
                 # order total: without a tiebreaker, rows with equal fails come
                 # back in an unspecified order and a paged caller can miss a
                 # row on one page and see it again on the next.
                 ' ORDER BY SUM(fails) DESC, flow_key, group_name, case_name LIMIT ?')

        for case_row in rows(case_db, query, tuple(params) + (limit + offset,)):
            case_dict = dict(zip(case_columns, case_row))
            jobs = case_dict['jobs'] or 0
            fails = case_dict['fails'] or 0
            results.append({'cluster': cluster, 'flow_key': case_dict['flow_key'],
                            'group': case_dict['group_name'], 'case': case_dict['case_name'],
                            'signature': case_dict['signature'], 'jobs': jobs,
                            'fails': fails,
                            'fail_rate': round(100 * fails / jobs, 2) if jobs else 0.0,
                            'outcome': case_dict['outcome'],
                            'log_excerpt': case_dict['log_excerpt'],
                            'artifact_path': case_dict['artifact_path']})

        if flow_key:
            recovery_rows = rows(
                flow_db, 'SELECT failure_signature, action_type, action_detail, attempts,'
                         ' successes, confidence, sample_jobs FROM failure_recovery'
                         ' WHERE flow_key = ? OR (flow_key > ? AND flow_key < ?)'
                         ' ORDER BY confidence DESC, attempts DESC,'
                         ' failure_signature, action_type, action_detail LIMIT ?',
                (flow_key, flow_key + ' ', flow_key + ' ￿', limit + offset))

            for recovery_row in recovery_rows:
                results.append({'cluster': cluster, 'flow_key': flow_key, 'recovery': True,
                                'failure_signature': recovery_row[0],
                                'action_type': recovery_row[1],
                                'action_detail': recovery_row[2],
                                'attempts': recovery_row[3],
                                'successes': recovery_row[4],
                                'confidence': recovery_row[5],
                                'sample_jobs': recovery_row[6]})

    page_list = results[offset:offset + limit]

    # A verdict is only as good as its inputs: without the build time and the
    # two windows the caller cannot tell whether the failures are current.
    for item in page_list:
        item.setdefault('freshness', jobmine_core.freshness(STATE['db_root'], item['cluster']))

    return page_list


def list_episodes(arguments):
    """Work episodes, optionally narrowed by user/project/cwd/date.

    Delegates to jobmine_core.episodes: ``jobmine_view user --episodes``
    answers the same question with a subset of these filters.
    """

    limit, offset = page_args(arguments, 50, 500)
    results = jobmine_core.episodes(
        STATE['db_root'], clusters(),
        user=str(arguments.get('user') or ''),
        project=str(arguments.get('project') or ''),
        cwd=str(arguments.get('cwd') or ''),
        date=str(arguments.get('date') or ''),
        limit=limit + offset)

    return results[offset:offset + limit]


def job_context(arguments):
    """One job's L0 facts, params, root cause and evidence.

    Delegates to jobmine_core.job_context: ``jobmine_view diagnose <job>``
    answers the same question, so the three-layer parameter merge and the
    per-day lookup must not be re-implemented here.
    """

    job = str(arguments.get('job') or '')
    profile = None

    if clusters():
        profile = jobmine_core.profile_for(STATE['db_root'], clusters()[0],
                                           types.SimpleNamespace(profile=''))

    context_list = jobmine_core.job_context(STATE['db_root'], clusters(), job, profile)

    # An unknown job and a job with no extra data both come back as []; say
    # which one it is, the same way diagnose_failure does.
    if not context_list:
        return [{'job': job, 'found': False,
                 'hint': 'job not in the knowledge store; run jobmine_build for its days'
                         ' or check the job id'}]

    return context_list


def export_cards(arguments):
    limit, offset = page_args(arguments, 200, 1000)
    cards = []

    for cluster in clusters():
        flow_db, _, _, _ = store_paths(cluster)
        flow_rows = rows(flow_db, 'SELECT flow_key, entry_command, stage, scope, jobs, users,'
                                  ' fail_rate, resolution_status, current_revision FROM flow'
                                  ' ORDER BY jobs DESC LIMIT ?', (limit + offset,))

        if not flow_rows:
            continue

        keys_list = [row[0] for row in flow_rows]
        marks = ','.join('?' for _ in keys_list)

        def bulk(sql, cap=0):
            grouped = {}

            for item in rows(flow_db, sql.format(marks=marks), tuple(keys_list)):
                bucket = grouped.setdefault(item[0], [])

                if not cap or len(bucket) < cap:
                    bucket.append(item)

            return grouped

        entries = bulk('SELECT flow_key, cwd, entry_type, entry_path, entry_target, jobs'
                       ' FROM flow_entry WHERE flow_key IN ({marks}) ORDER BY flow_key, jobs DESC', 5)
        tools = bulk('SELECT flow_key, tool, version, source FROM v_flow_tool_version_current'
                     ' WHERE flow_key IN ({marks}) ORDER BY flow_key, tool')
        envs = bulk('SELECT flow_key, name, value FROM v_flow_env_current'
                    ' WHERE flow_key IN ({marks}) ORDER BY flow_key, name', 40)
        resources = bulk('SELECT flow_key, queue, samples, mem_p50, mem_p95, runtime_p50,'
                         ' runtime_p95 FROM flow_resource_stat WHERE flow_key IN ({marks})'
                         ' ORDER BY flow_key, samples DESC')
        outcomes = bulk('SELECT flow_key, outcome, jobs FROM flow_outcome'
                        ' WHERE flow_key IN ({marks}) ORDER BY flow_key, jobs DESC')
        stages = bulk('SELECT flow_key, stage, jobs, confidence, evidence FROM flow_stage'
                      ' WHERE flow_key IN ({marks}) ORDER BY flow_key, jobs DESC')
        templates = bulk('SELECT flow_key, entry_type, entry_path, entry_target, required_vars,'
                         ' optional_vars, resources FROM flow_template WHERE flow_key IN ({marks})'
                         ' ORDER BY flow_key, revision DESC', 1)

        for row in flow_rows:
            flow_key = row[0]
            cards.append({
                'cluster': cluster, 'flow_key': flow_key, 'entry_command': row[1],
                'stage': row[2], 'scope': row[3], 'jobs': row[4], 'users': row[5],
                'fail_rate': row[6], 'resolution_status': row[7], 'revision': row[8],
                'entries': [item[1:] for item in entries.get(flow_key, [])],
                'tool_versions': [item[1:] for item in tools.get(flow_key, [])],
                'environment': [{'name': item[1], 'value': item[2]}
                                for item in envs.get(flow_key, [])],
                'resource_stats': [item[1:] for item in resources.get(flow_key, [])],
                'outcomes': [{'outcome': item[1], 'jobs': item[2]}
                             for item in outcomes.get(flow_key, [])],
                'stages': [item[1:] for item in stages.get(flow_key, [])],
                'template': [item[1:] for item in templates.get(flow_key, [])],
            })

    return cards[offset:offset + limit]


TOOLS = [
    Tool(name='resolve_flow',
         description='Find flows by keyword/cwd/project/stage/user and rank them.',
         inputSchema={'type': 'object', 'properties': {
             'keyword': {'type': 'string'}, 'cwd': {'type': 'string'},
             'project': {'type': 'string'}, 'stage': {'type': 'string'},
             'user': {'type': 'string'}, 'no_dispatch': {'type': 'boolean', 'default': False},
             'include_pending': {'type': 'boolean', 'default': False},
             'limit': {'type': 'integer', 'default': 20},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='get_flow',
         description='Full briefing of one flow: entry, env, resources, stages, outcomes, template.',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}, 'revision': {'type': 'integer'},
             'at_date': {'type': 'string'}}}),
    Tool(name='get_entry',
         description='Entry templates (cwd, Makefile/script, target) of one flow.',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}, 'cwd': {'type': 'string'},
             'limit': {'type': 'integer', 'default': 20},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='recommend_resources',
         description='Historical p50/p95 memory/runtime, rusage suggestion and '
                     'the memPrediction model estimate for a job about to run.',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}, 'queue': {'type': 'string'}}}),
    Tool(name='diagnose_failure',
         description='Failure cases, log excerpts and learned recovery actions.',
         inputSchema={'type': 'object', 'properties': {
             'flow_key': {'type': 'string'}, 'job': {'type': 'string'},
             'exit_code': {'type': 'string'}, 'limit': {'type': 'integer', 'default': 20},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='list_episodes',
         description='Work episodes (user/project/cwd/date) and job counts.',
         inputSchema={'type': 'object', 'properties': {
             'user': {'type': 'string'}, 'project': {'type': 'string'},
             'cwd': {'type': 'string'}, 'date': {'type': 'string'},
             'limit': {'type': 'integer', 'default': 50},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='get_job_context',
         description='One job: command, resources, outcome, effective params, root cause, '
                     'top recovery actions of its flow and snapshot paths.',
         inputSchema={'type': 'object', 'required': ['job'],
                      'properties': {'job': {'type': 'string'}}}),
    Tool(name='export_cards',
         description='Bulk export flow cards for offline analysis.',
         inputSchema={'type': 'object', 'properties': {
             'limit': {'type': 'integer', 'default': 200},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='health',
         description='Server health: db root, clusters, db sizes, flow/job counts and last mine.',
         inputSchema={'type': 'object', 'properties': {}}),
    Tool(name='get_persona',
         description='Cached behavioral persona of one user (role/projects/flows/resources). '
                     'Self only; reads the cache file, never the knowledge store.',
         inputSchema={'type': 'object', 'properties': {'user': {'type': 'string'}}}),
    Tool(name='get_flow_steps',
         description='Mined L2 step chain (seq/step/target/tool) of one flow.',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}, 'limit': {'type': 'integer', 'default': 50},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='get_flow_params',
         description='Parameter domain (param/value/count) of one flow.',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}, 'limit': {'type': 'integer', 'default': 50},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='get_flow_history',
         description='Revision timeline of one flow: structure changes, first/last seen, '
                     'change_origin, and the jobs/fails/fail_rate observed in each revision.',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}}}),
    Tool(name='get_flow_template',
         description='Runnable context of one flow: entries, tool versions, env, template.',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}}}),
    Tool(name='list_wrapper_candidates',
         description='Dispatch-wrapper candidates from the last tune report '
                     '(payload tools behind each wrapper command).',
         inputSchema={'type': 'object', 'properties': {
             'limit': {'type': 'integer', 'default': 20},
             'offset': {'type': 'integer', 'default': 0}}}),
    Tool(name='get_flow_trend',
         description='Per-day jobs/users/fails series of one flow (is it degrading?).',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}}}),
    Tool(name='get_flow_recovery',
         description='Raw failure→next-action edges of one flow: which parameter a user '
                     'changed after a failure (retries excluded).',
         inputSchema={'type': 'object', 'required': ['flow_key'], 'properties': {
             'flow_key': {'type': 'string'}, 'limit': {'type': 'integer', 'default': 40},
             'offset': {'type': 'integer', 'default': 0}}}),
]


def get_persona(arguments):
    """Return one user's cached persona; refuses to read another user's file."""

    user = str(arguments.get('user') or os.environ.get('USER') or '')
    current_user = os.environ.get('USER') or os.environ.get('LOGNAME') or ''

    if not user:
        return {'available': False, 'reason': 'user not provided'}

    # Fail closed: without a process identity there is no self to compare
    # against, so refuse instead of trusting a client-supplied user.
    if not current_user or user != current_user:
        return {'available': False, 'reason': 'persona is self-only'}

    for cluster in clusters():
        payload = persona.read_persona(STATE['db_root'], cluster, user)

        if payload.get('available'):
            return payload

    payload = persona.read_persona(STATE['db_root'], STATE['cluster'] or '', user)

    # Distinguish "not built yet" from "cannot be built": noise-only owners
    # (sampling probes) never get a persona, so a rebuild is not the answer.
    if (not payload.get('available') and payload.get('reason') == 'persona_not_built'
            and persona.noise_only_user(STATE['db_root'], STATE['cluster'] or '', user)):
        payload['reason'] = 'noise_only_user'
        payload['detail'] = 'recent jobs are all sampling/framework noise; no flow to profile'

    return payload


def health(arguments):
    """Return a compact readiness/health summary for the MCP caller."""

    problem = cluster_problem()
    result_list = []

    if problem:
        return {'db_root': STATE['db_root'], 'local_cluster': STATE['cluster'],
                'error': problem, 'clusters': [], 'redaction': sorted(REDACT_FIELDS),
                'timeout_seconds': DEFAULT_TIMEOUT}

    for cluster in clusters():
        flow_db, trace_db, case_db, base = store_paths(cluster)
        item = {'cluster': cluster,
                'flow_db': flow_db, 'trace_db': trace_db, 'case_db': case_db}

        # Probe first: _collect_health goes through read_rows, which swallows
        # DatabaseError and returns [], so a locked or corrupt flow.db would
        # otherwise read as "healthy but empty". The probe's error text tells
        # a retryable lock ("database is locked") apart from real damage
        # ("unable to open database file" / "no such table").
        probe_error = ''

        try:
            probe = sqlite3.connect(f'file:{flow_db}?mode=ro', uri=True, timeout=5)

            try:
                probe.execute('SELECT COUNT(*) FROM flow').fetchone()
            finally:
                probe.close()

        except sqlite3.Error as error:
            probe_error = str(error)

        try:
            _collect_health(item, flow_db, trace_db)

        except sqlite3.Error as error:
            item['error'] = f'flow.db unreadable: {error}'

        # The probe decides the wording: _collect_health defaults every count
        # to 0 on an unreadable db, so the counts alone cannot tell "locked,
        # retry" from "damaged, rebuild".
        if probe_error:
            if 'locked' in probe_error or 'busy' in probe_error:
                # A hot journal from a concurrent mine: retryable, not damage.
                item['error'] = f'database busy or locked: {probe_error}'
            else:
                # Missing or truncated db: that wording sends the caller to
                # rebuild, which is the right advice for real damage.
                item['error'] = f'flow.db unreadable: {probe_error}'
        elif not item.get('schema_version'):
            item['error'] = 'knowledge schema is not initialized; run jobmine_build'

        result_list.append(item)

    return {'db_root': STATE['db_root'], 'local_cluster': STATE['cluster'],
            'clusters': result_list, 'redaction': sorted(REDACT_FIELDS),
            'timeout_seconds': DEFAULT_TIMEOUT}


def _collect_health(item, flow_db, trace_db):
    """Fill one cluster item with db sizes and row counts."""

    item['flow_db_mb'] = round(os.path.getsize(flow_db) / 1e6, 1) if os.path.isfile(flow_db) else 0
    item['trace_db_mb'] = round(os.path.getsize(trace_db) / 1e6, 1) if os.path.isfile(trace_db) else 0

    if os.path.isfile(flow_db):
        # read_rows swallows a corrupt/empty db (missing flow table) into [],
        # so [0][0] here would raise IndexError past the sqlite3.Error guard
        # in health() and kill the whole health call — default instead.
        item['flows'] = (rows(flow_db, 'SELECT COUNT(*) FROM flow') or [[0]])[0][0]
        item['active_flows'] = (rows(flow_db, "SELECT COUNT(*) FROM flow"
                                            " WHERE status = 'active'") or [[0]])[0][0]
        meta = dict(rows(flow_db, 'SELECT key, value FROM meta'))
        item['schema_version'] = meta.get('schema_version', '')
        item['stats_window_days'] = meta.get('stats_window_days', '')

    if os.path.isfile(trace_db):
        meta = dict(rows(trace_db, 'SELECT key, value FROM meta'))
        dates_list = sorted(key[5:] for key in meta if key.startswith('jobs_'))
        item['l0_dates'] = len(dates_list)
        item['last_mine'] = meta.get('generated_at', '')
        item['last_date'] = dates_list[-1] if dates_list else ''


HANDLERS = {
    'health': health, 'resolve_flow': resolve_flows, 'get_flow': get_flow, 'get_entry': get_entry,
    'recommend_resources': recommend_resources, 'diagnose_failure': diagnose_failure,
    'list_episodes': list_episodes, 'job_context': job_context,
    'get_job_context': job_context, 'export_cards': export_cards,
    'get_persona': get_persona,
    'get_flow_steps': get_flow_steps, 'get_flow_params': get_flow_params,
    'get_flow_history': get_flow_history, 'get_flow_template': get_flow_template,
    'list_wrapper_candidates': list_wrapper_candidates,
    'get_flow_trend': get_flow_trend, 'get_flow_recovery': get_flow_recovery,
}


@app.list_tools()
async def list_tools():
    return TOOLS


@app.call_tool()
async def call_tool(name, arguments):
    handler = HANDLERS.get(name)

    if handler is None:
        return json_text({'error': f'unknown tool: {name}'})

    if (name != 'health' and STATE['cluster']
            and storage.is_building(STATE['db_root'], STATE['cluster'])):
        print('*Warning*: knowledge store is being rebuilt by "jobmine_build";'
              ' derived statistics may come from the previous completed build.', file=sys.stderr)

    try:
        payload = await asyncio.wait_for(asyncio.to_thread(handler, arguments or {}),
                                         timeout=DEFAULT_TIMEOUT)
    except asyncio.TimeoutError:
        return json_text({'error': f'timeout after {DEFAULT_TIMEOUT}s', 'tool': name})
    except Exception as error:  # noqa: BLE001 - MCP should return a readable error
        return json_text({'error': str(error), 'tool': name})

    return json_text(payload)


async def main():
    parser = argparse.ArgumentParser(
        description="""
jobmine_mcp — jobMine MCP 服务（stdio）

向 ICMate / MCP 客户端提供 jobMine 只读查询工具（flow、诊断、用户画像、资源推荐）。
通常由 MCP 客户端自动拉起，无需手工执行；数据库路径可用 --db-root 覆盖。
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""

使用示例（MCP 客户端配置）：

  {{
    "mcpServers": {{
      "jobmine": {{
        "command": "{os.path.join(JOBMINE_ROOT, 'bin', 'jobmine_mcp')}",
        "args": []
      }}
    }}
  }}

环境变量：JOBMINE_DB_ROOT、JOBMINE_MCP_TIMEOUT。
""",
    )
    parser.add_argument('--db-root', default=os.environ.get('JOBMINE_DB_ROOT', ''),
                        help='采样根目录，默认取 config 的 db_path + /lsf')
    parser.add_argument('--timeout', default=None, type=float,
                        help='单次工具调用超时秒数（默认环境变量 JOBMINE_MCP_TIMEOUT 或 30）')
    args = parser.parse_args()

    if not args.db_root:
        # Same resolution as jobmine_build/jobmine_view: jobMine's own
        # config.py db_path first, then the lsfMonitor tree default. A custom
        # jobMine db_path must point the MCP server at the same store the
        # other entry points build and read.
        try:
            config = jobmine_core.load_jobmine_config()
            args.db_root = jobmine_core.resolve_root(types.SimpleNamespace(db_root=''), config)
        except Exception:
            args.db_root = os.path.join(INSTALL_PATH, 'db', 'lsf')

    STATE['db_root'] = args.db_root
    STATE['cluster'] = source.current_cluster(args.db_root)

    if not STATE['cluster']:
        STATE['cluster_error'] = ('cannot determine the current cluster; ensure "lsid" reports'
                                  ' a cluster present under the data root, or keep exactly one'
                                  ' cluster there')
    elif not storage.valid_cluster_name(STATE['cluster']):
        STATE['cluster_error'] = f'invalid current cluster name "{STATE["cluster"]}"'
    else:
        STATE['cluster_error'] = ''

    if STATE['cluster_error']:
        print(f'*Warning*: {STATE["cluster_error"]}.', file=sys.stderr)

    global DEFAULT_TIMEOUT

    if args.timeout:
        DEFAULT_TIMEOUT = args.timeout

    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == '__main__':
    asyncio.run(main())
