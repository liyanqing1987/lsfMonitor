# -*- coding: utf-8 -*-
################################
# File Name   : jobmine_core.py
# Author      : liyanqing.1987
# Created On  : 2026-10-17
# Description : Shared CLI implementation for jobMine: turn job history into
#               reusable flow knowledge; read-only toward the sampling
#               databases
################################

import datetime
import errno
import fcntl
import json
import os
import sqlite3
import sys
import types

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LSFMONITOR_INSTALL_PATH = os.environ.get('LSFMONITOR_INSTALL_PATH') or os.path.dirname(JOBMINE_ROOT)

os.environ['LSFMONITOR_INSTALL_PATH'] = LSFMONITOR_INSTALL_PATH

# jobMine/config must win over the parent tree's config/ (upstream code never
# imports "config" as a package, verified), so JOBMINE_ROOT comes first.
sys.path.insert(0, LSFMONITOR_INSTALL_PATH)
sys.path.insert(0, JOBMINE_ROOT)

from common import common, common_db_path  # noqa: E402
from .util import sql_like  # noqa: E402
from . import (briefing, mem_predict, mine, persona, persona_live,  # noqa: E402
               rootcause, scope_eval, source, storage)
from .defaults import (CLEANUP_EXPIRE_DAYS, CONTENT_KEEP, DORMANT_DAYS,  # noqa: E402
                       DORMANT_KEEP_JOBS, REVISION_KEEP)
from .profile import Profile  # noqa: E402

SUMMARY_ROWS = 30

DEFAULT_CLEANUP_DAYS = CLEANUP_EXPIRE_DAYS
DEFAULT_REVISION_KEEP = REVISION_KEEP
DEFAULT_CONTENT_KEEP = CONTENT_KEEP
DEFAULT_DORMANT_DAYS = DORMANT_DAYS
DEFAULT_DORMANT_KEEP_JOBS = DORMANT_KEEP_JOBS


def cleanup_days(config):
    """Merge config retention with defaults so new tables always have a policy."""

    merged_dict = dict(DEFAULT_CLEANUP_DAYS)
    merged_dict.update(getattr(config, 'cleanup_expire_days', {}) or {})

    return merged_dict


RETIRED_CONFIG_KEYS = ('stats_window_days', 'revision_keep', 'content_keep',
                       'dormant_days', 'dormant_keep_jobs', 'ai_review_dry_run')


def warn_retired_keys(config):
    """Warn when a deployed config still carries retired keys.

    Retired keys are silently ignored, so a site that tuned one of them
    (a longer revision_keep, an ai_review_dry_run observation window) keeps
    running on the built-in default without noticing. The warning names the
    key and its ignored value so the operator can act.
    """

    for key in RETIRED_CONFIG_KEYS:
        value = getattr(config, key, None)

        if value is not None:
            print(f'*Warning*: config.{key} = {value!r} is retired and ignored;'
                  f' the built-in default now applies (see jobMine manual 5.1).',
                  file=sys.stderr)


def load_jobmine_config():
    """Load jobMine/config/config.py, tolerating a missing file for source-tree runs."""

    try:
        from config import config
        warn_retired_keys(config)
        return config
    except ImportError:
        print('*Warning*: jobMine/config/config.py not found, use default settings.',
              file=sys.stderr)
        return types.SimpleNamespace(db_path='', profile='', cleanup_expire_days=DEFAULT_CLEANUP_DAYS)


def resolve_root(args, config):
    """Resolve the sampling root: <db_path>/lsf by default."""

    if args.db_root:
        return args.db_root

    return common_db_path.resolve_db_path(types.SimpleNamespace(db_path=getattr(config, 'db_path', '')), 'lsf')


def resolve_clusters(args, root):
    """Return the current cluster; cross-cluster queries are not supported."""

    cluster = source.current_cluster(root)

    if not cluster:
        print('*Warning*: cannot determine the current cluster; ensure "lsid" reports a'
              ' cluster present under the data root, or keep exactly one cluster there.',
              file=sys.stderr)

        return []

    if not storage.valid_cluster_name(cluster):
        print(f'*Warning*: invalid cluster name "{cluster}".', file=sys.stderr)

        return []

    return [cluster]


def profile_for(root, cluster, args):
    """Load the profile of one cluster: global, then its cluster layer."""

    profile = Profile.load(args.profile or None, root, cluster)

    # Promoted scope rules live in flow.db, not in the JSON profile. A refresh
    # that recomputes flow_key without them drops the " @ scope" suffix and
    # re-keys every scoped flow under its unscoped name.
    if root and cluster:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

        if os.path.isfile(flow_db):
            try:
                flow_conn = storage.connect_ro(flow_db)

                try:
                    patterns_list = scope_eval.active_patterns(flow_conn)
                finally:
                    flow_conn.close()
            except (sqlite3.Error, OSError) as error:
                # Treating "cannot read the rules" as "there are no rules"
                # re-keys every scoped flow under its unscoped name and lets the
                # orphan sweep delete the scoped rows. Warn loudly, and let the
                # caller see the failure so it can skip scope-sensitive work.
                common.bprint(f'*Warning*: cannot read scope rules from "{flow_db}": {error}'
                              ' (scope rules not applied this round)',
                              date_format='%Y-%m-%d %H:%M:%S', level='Warning')
                profile.scope_read_failed = True
                patterns_list = []

            for pattern in patterns_list:
                if pattern not in profile.flow_scope_patterns:
                    profile.flow_scope_patterns.append(pattern)

    return profile


def flow_params(root, clusters_list, flow, limit=0):
    """Return the parameter domain of each matching flow.

    Shared by ``jobmine_view show params`` and the MCP ``get_flow_params``
    tool: both answer the same question, so the query lives here once.
    ``limit`` caps the rows per flow (0 = all).
    """

    output_list = []

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

        for row in briefing.find_flows(root, cluster, flow):
            params_list = briefing.read_rows(
                flow_db, 'SELECT param, value, count FROM flow_param WHERE flow_key = ?'
                         ' ORDER BY count DESC', (row[0],))

            if limit:
                params_list = params_list[:limit]

            # A matched flow stays in the output with an empty list: "this
            # flow has no parameter domain" is an answer, and dropping the
            # row would read as "no such flow".
            output_list.append({'cluster': cluster, 'flow_key': row[0],
                                'params': [{'param': item[0], 'value': item[1],
                                            'count': item[2]} for item in params_list]})

    return output_list


def flow_resources(root, clusters_list, flow, queue='', limit=0, predict=False):
    """Return p50/p95 resource rows of each matching flow, per queue.

    Shared by ``jobmine_view show resource`` and MCP ``recommend_resources``.
    ``predict`` fills mem_prediction_gb for a job about to run.
    """

    output_list = []
    started_text = datetime.datetime.now().strftime('%a %b %d %H:%M:%S')

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

        for row in briefing.find_flows(root, cluster, flow):
            flow_key = row[0]
            query = ('SELECT queue, samples, mem_p50, mem_p95, runtime_p50, runtime_p95,'
                     ' cpu_p95 FROM flow_resource_stat WHERE flow_key = ?')
            params = [flow_key]

            if queue:
                query += ' AND queue = ?'
                params.append(queue)

            query += ' ORDER BY samples DESC'

            stats_list = briefing.read_rows(flow_db, query, tuple(params))
            features = resource_features(flow_db, flow_key)
            record_list = []

            for item in stats_list:
                record = {'queue': item[0], 'samples': item[1], 'mem_p50': item[2],
                          'mem_p95': item[3], 'runtime_p50': item[4],
                          'runtime_p95': item[5], 'cpu_p95': item[6]}

                if predict:
                    # Recommendation is for a job about to run, so the time
                    # features describe now, not a historical run
                    job_dict = dict(features, queue=item[0], started_time=started_text)
                    record['mem_prediction_gb'] = mem_predict.predict(job_dict)

                record_list.append(record)

            if limit:
                record_list = record_list[:limit]

            # Keep a matched flow even with no stats: the caller prints
            # "run stats first" instead of silently returning nothing.
            output_list.append({'cluster': cluster, 'flow_key': flow_key,
                                'resources': record_list})

    return output_list


def resource_features(flow_db, flow_key):
    """Build the memPrediction feature row of one flow."""

    entry = briefing.read_rows(
        flow_db, 'SELECT cwd, entry_path FROM flow_entry WHERE flow_key = ?'
                 ' ORDER BY jobs DESC LIMIT 1', (flow_key,))
    projects = briefing.read_rows(
        flow_db, 'SELECT project FROM flow_project WHERE flow_key = ?'
                 ' ORDER BY jobs DESC LIMIT 1', (flow_key,))
    users = briefing.read_rows(
        flow_db, 'SELECT user FROM flow_user WHERE flow_key = ?'
                 ' ORDER BY jobs DESC LIMIT 1', (flow_key,))
    commands = briefing.read_rows(
        flow_db, 'SELECT entry_command FROM flow WHERE flow_key = ?', (flow_key,))

    return {'job_name': flow_key.split(' @ ')[0], 'cwd': entry[0][0] if entry else '',
            'command': commands[0][0] if commands else (entry[0][1] if entry else ''),
            'project': projects[0][0] if projects else '',
            'user': users[0][0] if users else ''}


def flow_template(root, clusters_list, flow):
    """Return the runnable context of each matching flow.

    Shared by ``jobmine_view show template`` and MCP ``get_flow_template``.
    """

    output_list = []

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

        for row in briefing.find_flows(root, cluster, flow):
            flow_key = row[0]
            entries = briefing.read_rows(
                flow_db, 'SELECT cwd, entry_type, entry_path, entry_target, interpreter, jobs'
                         ' FROM flow_entry WHERE flow_key = ? ORDER BY jobs DESC LIMIT 5',
                (flow_key,))
            tools = briefing.read_rows(
                flow_db, 'SELECT tool, version, source FROM v_flow_tool_version_current'
                         ' WHERE flow_key = ?', (flow_key,))
            envs = briefing.read_rows(
                flow_db, 'SELECT name, value FROM v_flow_env_current'
                         ' WHERE flow_key = ? LIMIT 40', (flow_key,))
            templates = briefing.read_rows(
                flow_db, 'SELECT entry_type, entry_path, entry_target, required_vars,'
                         ' optional_vars FROM flow_template WHERE flow_key = ?'
                         ' ORDER BY revision DESC LIMIT 1', (flow_key,))

            output_list.append({
                'cluster': cluster, 'flow_key': flow_key,
                'entries': [{'cwd': item[0], 'entry_type': item[1], 'entry_path': item[2],
                             'entry_target': item[3], 'interpreter': item[4], 'jobs': item[5]}
                            for item in entries],
                'tool_versions': [{'tool': item[0], 'version': item[1], 'source': item[2]}
                                  for item in tools],
                'environment': [{'name': item[0], 'value': item[1]} for item in envs],
                'template': ({'entry_type': templates[0][0], 'entry_path': templates[0][1],
                              'entry_target': templates[0][2],
                              'required_vars': briefing.safe_json(templates[0][3], []),
                              'optional_vars': briefing.safe_json(templates[0][4], [])}
                             if templates else None),
            })

    return output_list


def flow_history(root, clusters_list, flow):
    """Return the revision timeline of each matching flow."""

    output_list = []

    for cluster in clusters_list:
        for row in briefing.find_flows(root, cluster, flow):
            rows_list = briefing.revision_history(root, cluster, row[0])

            if not rows_list:
                continue

            impact_dict = briefing.revision_impact(root, cluster, row[0], rows_list)
            output_list.append({'cluster': cluster, 'flow_key': row[0],
                                'revisions': [{'revision': item[0],
                                               'structure_hash': item[1],
                                               'first_seen': item[2], 'last_seen': item[3],
                                               'changed_steps': item[4],
                                               'changed_vars': item[5],
                                               'changed_configs': item[6],
                                               'is_current': item[7],
                                               'change_origin': item[8] if len(item) > 8 else '',
                                               'jobs': impact_dict.get(item[0], {}).get('jobs'),
                                               'fails': impact_dict.get(item[0], {}).get('fails'),
                                               'fail_rate': impact_dict.get(item[0], {}).get(
                                                   'fail_rate')}
                                              for item in rows_list]})

    return output_list


def wrapper_candidates(root, clusters_list, profile, limit=20):
    """Return dispatch-wrapper candidates from the last tune report.

    Shared by ``jobmine_view wrappers`` and MCP ``list_wrapper_candidates``.
    """

    configured_list = list(getattr(profile, 'dispatch_wrapper_names', []) or [])
    candidates_list = []

    for cluster in clusters_list:
        report_path = os.path.join(storage.store_dir(root, cluster), 'tune_report.json')

        try:
            with open(report_path, encoding='utf-8') as handle:
                report_dict = json.load(handle)
        except (OSError, ValueError):
            continue

        for item in (report_dict.get('wrapper_candidates') or [])[:limit]:
            candidates_list.append({
                'cluster': cluster,
                'command': item.get('command', ''),
                'jobs': item.get('jobs', 0),
                'users': item.get('users', 0),
                'payload_tools': item.get('payload_tools') or {},
                'suggestion': item.get('suggestion', ''),
                'configured': item.get('command', '') in configured_list,
            })

    return {'configured': configured_list, 'candidates': candidates_list}


JOB_COLUMNS = ('job', 'user', 'project', 'queue', 'command', 'cwd', 'status', 'exit_code',
               'term_signal', 'outcome', 'flow_key', 'flow_revision', 'submitted_time',
               'started_time', 'finished_time', 'rusage_mem', 'max_mem', 'avg_mem',
               'cpu_seconds', 'pending_seconds')


def job_day_db(root, cluster, job):
    """Locate the trace day database of one job, or '' when it is not mined."""

    date = storage.find_job_date(root, cluster, job)

    return storage.trace_day_path(root, cluster, date) if date else ''


def episodes(root, clusters_list, user='', project='', cwd='', date='', limit=50):
    """Return work episodes, optionally narrowed by user/project/cwd/date.

    Shared by ``jobmine_view user --episodes`` (user only) and MCP
    ``list_episodes`` (all four filters).
    """

    rows_list = []

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
        clauses = ['1=1']
        params = []

        for column, value in (('date', date), ('user', user), ('project', project)):
            if value:
                clauses.append(f'{column} = ?')
                params.append(value)

        if cwd:
            clauses.append("cwd LIKE ? ESCAPE '\\'")
            params.append(sql_like(cwd.rstrip('/')) + '%')

        query = ('SELECT episode_id, user, project, cwd, date, start_time, end_time, jobs'
                 ' FROM episode WHERE ' + ' AND '.join(clauses) +
                 ' ORDER BY date DESC, jobs DESC LIMIT ?')
        rows_list.extend((cluster,) + tuple(row) for row in briefing.read_rows(
            flow_db, query, tuple(params) + (max(limit, 1),)))

    return [{'cluster': item[0], 'episode_id': item[1], 'user': item[2],
             'project': item[3], 'cwd': item[4], 'date': item[5],
             'start_time': item[6], 'end_time': item[7], 'jobs': item[8]}
            for item in rows_list]


def effective_params(root, cluster, job):
    """Merge flow defaults, TCL config values and command-line parameters.

    The three layers are what the flow actually ran with: a variable defined in
    flow_variable can be overridden by a TCL config, and the command line wins
    over both. Returning only two layers silently reports the wrong value.
    """

    day_db = job_day_db(root, cluster, job)
    flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
    job_rows = briefing.read_rows(day_db, 'SELECT flow_key FROM job WHERE job = ? LIMIT 1',
                                  (job,)) if day_db else []

    if not job_rows:
        return None

    flow_key = job_rows[0][0] or ''
    defaults = {}
    config_params = {}

    if flow_key:
        defaults = {row[0]: row[1] for row in briefing.read_rows(
            flow_db, 'SELECT name, value FROM flow_variable WHERE flow_key = ?'
                     ' AND revision = (SELECT current_revision FROM flow WHERE flow_key = ?)',
            (flow_key, flow_key))}

        for (parsed_text,) in briefing.read_rows(
                flow_db, 'SELECT c.parsed FROM flow_config_ref r'
                         ' JOIN config_file c ON c.hash = r.hash AND c.path = r.path'
                         ' WHERE r.flow_key = ? AND r.revision ='
                         ' (SELECT current_revision FROM flow WHERE flow_key = ?)'
                         ' ORDER BY r.path',
                (flow_key, flow_key)):
            parsed = briefing.safe_json(parsed_text, {})

            if not isinstance(parsed, dict):
                continue

            for key, value in (parsed.get('variables') or {}).items():
                config_params.setdefault(key, value)

    command_params = {row[0]: row[1] for row in briefing.read_rows(
        day_db, 'SELECT param, value FROM job_param WHERE job = ?', (job,))}
    effective = dict(defaults)
    effective.update(config_params)
    effective.update(command_params)
    sources = {key: 'flow_default' for key in defaults}
    sources.update({key: 'flow_config' for key in config_params})
    sources.update({key: 'command' for key in command_params})

    return {'flow_key': flow_key,
            'params': [{'param': key, 'value': effective[key], 'source': sources[key]}
                       for key in effective]}


def job_context(root, clusters_list, job, profile=None):
    """Return one job's L0 facts, effective parameters, root cause and evidence.

    Shared by ``jobmine_view diagnose <job>`` and MCP ``get_job_context``: both
    answer "why did this job fail", so the lookups live here once.
    """

    output_list = []

    for cluster in clusters_list:
        day_db = job_day_db(root, cluster, job)

        if not day_db:
            continue

        job_rows = briefing.read_rows(
            day_db, 'SELECT ' + ','.join(JOB_COLUMNS) + ' FROM job WHERE job = ? LIMIT 1', (job,))

        if not job_rows:
            continue

        job_dict = dict(zip(JOB_COLUMNS, job_rows[0]))
        params_dict = effective_params(root, cluster, job)
        cause_dict = rootcause.explain(root, cluster, job, profile) or {}
        snapshot_list = briefing.read_rows(
            day_db, 'SELECT kind, dst_path, status FROM snapshot WHERE job = ?', (job,))
        job_dict.update(job_data_flags(job_dict, snapshot_list))
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
        recovery_list = []

        if job_dict['flow_key']:
            recovery_columns = ('failure_signature', 'action_type', 'action_detail',
                                'attempts', 'successes', 'confidence', 'sample_jobs')
            recovery_list = [dict(zip(recovery_columns, row)) for row in briefing.read_rows(
                flow_db, 'SELECT ' + ','.join(recovery_columns) + ' FROM failure_recovery'
                         ' WHERE flow_key = ? OR (flow_key > ? AND flow_key < ?)'
                         ' ORDER BY confidence DESC, attempts DESC LIMIT 5',
                (job_dict['flow_key'], job_dict['flow_key'] + ' ',
                 job_dict['flow_key'] + ' ￿'))]

        output_list.append({
            'cluster': cluster, 'job': job_dict,
            'params': (params_dict or {}).get('params', []),
            'root_cause': cause_dict,
            'recovery': recovery_list,
            'snapshots': [{'kind': item[0], 'path': item[1], 'status': item[2]}
                          for item in snapshot_list],
            'freshness': freshness(root, cluster),
        })

    return output_list


def freshness(root, cluster):
    """Describe how old the derived views are and which windows built them.

    A verdict is only as good as its inputs: a 7-day root-cause window next to
    a 30-day stats window answers different questions, and a store built a
    week ago may predate the failure being diagnosed. Shared by
    ``jobmine_view diagnose`` and the MCP tools so a consumer always gets it.
    """

    flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
    case_db = os.path.join(storage.store_dir(root, cluster), 'case.db')
    flow_meta = dict(briefing.read_rows(flow_db, 'SELECT key, value FROM meta'))
    case_meta = dict(briefing.read_rows(case_db, 'SELECT key, value FROM meta'))
    generated_at = flow_meta.get('generated_at', '')
    lag_days = None

    if generated_at[:10]:
        try:
            built_date = datetime.date.fromisoformat(generated_at[:10])
            lag_days = (datetime.date.today() - built_date).days
        except ValueError:
            lag_days = None

    return {
        'generated_at': generated_at,
        'data_lag_days': lag_days,
        'stats_window_days': flow_meta.get('stats_window_days', ''),
        'stats_start': flow_meta.get('stats_start', ''),
        'stats_end': flow_meta.get('stats_end', ''),
        'rootcause_window_days': case_meta.get('rootcause_window_days', ''),
        'rootcause_start': case_meta.get('rootcause_start', ''),
        'rootcause_end': case_meta.get('rootcause_end', ''),
    }


def knowledge_steps(root, clusters_list, flow):
    """Return stored L2 step chains for a flow without rescanning upstream.

    ``show steps`` used to re-walk every sampling database on each call (>45s
    on a one-day store); the mined flow_step/flow_variable/tool_version rows
    answer the same question in milliseconds and survive upstream retention.
    """

    output_list = []

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

        for row in briefing.find_flows(root, cluster, flow, limit=5):
            flow_key = row[0]
            steps_list = briefing.read_rows(
                flow_db, 'SELECT seq, step, target, tool, args, source_file, source_line'
                         ' FROM v_flow_step_current WHERE flow_key = ? ORDER BY seq', (flow_key,))

            if not steps_list:
                continue

            variable_list = briefing.read_rows(
                flow_db, 'SELECT name, value, source_file, source_line, overridden_by'
                         ' FROM v_flow_variable_current WHERE flow_key = ? ORDER BY name', (flow_key,))
            version_list = briefing.read_rows(
                flow_db, 'SELECT tool, version FROM v_flow_tool_version_current'
                         ' WHERE flow_key = ? ORDER BY tool', (flow_key,))
            status_rows = briefing.read_rows(
                flow_db, 'SELECT resolution_status FROM flow WHERE flow_key = ?', (flow_key,))
            output_list.append({
                'cluster': cluster, 'flow_key': flow_key, 'source': 'knowledge',
                'resolution_status': status_rows[0][0] if status_rows else '',
                'chain': [], 'layout': {'subdirs': []}, 'configs': [], 'unresolved': [],
                'steps': [{'seq': item[0], 'step': item[1], 'target': item[2], 'tool': item[3],
                           'args': item[4], 'source_file': item[5], 'source_line': item[6]}
                          for item in steps_list],
                'variables': [{'name': item[0], 'value': item[1], 'source_file': item[2],
                               'source_line': item[3], 'overridden_by': item[4]}
                              for item in variable_list],
                'tool_versions': [{'tool': item[0], 'version': item[1]} for item in version_list],
            })

    return output_list


def flow_trend(root, clusters_list, flow):
    """Return one flow's per-day job/fail series from flow_day.

    The briefing only reports the whole window as one number, so a flow that
    is degrading this week looks identical to one that has been broken for a
    month. flow_day already carries the daily series; nothing re-reads L0.
    """

    output_list = []

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

        for row in briefing.find_flows(root, cluster, flow, limit=5):
            flow_key = row[0]
            day_list = briefing.read_rows(
                flow_db, 'SELECT date, jobs, users, fails FROM flow_day WHERE flow_key = ?'
                         ' ORDER BY date', (flow_key,))

            if not day_list:
                continue

            output_list.append({'cluster': cluster, 'flow_key': flow_key,
                                'days': [{'date': item[0], 'jobs': item[1], 'users': item[2],
                                          'fails': item[3]} for item in day_list]})

    return output_list


def flow_recovery(root, clusters_list, flow, limit=40):
    """Return the raw failure→next-action edges of one flow.

    failure_recovery aggregates these into "signature -> action, confidence";
    the edges keep which parameter actually changed, which is what a reader
    needs to reproduce the fix rather than trust the statistic.

    ``limit`` caps the rows per flow (0 = all). The CLI shows the first 40;
    the MCP tool pages through the full set and passes limit+offset.
    """

    output_list = []

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

        for row in briefing.find_flows(root, cluster, flow, limit=5):
            flow_key = row[0]
            # flow_key lives on episode_job; a job can appear in several
            # episodes, so count each edge once via DISTINCT on its columns.
            # Ordering by relation puts the directly reproducible change
            # (param/rusage/queue) above a switch to another flow: a plain
            # date sort buries them behind whichever name sorts first.
            relation_case = (" CASE e.relation WHEN 'param_change' THEN 1"
                             " WHEN 'rusage_change' THEN 2 WHEN 'queue_change' THEN 3"
                             " ELSE 4 END")
            # The ORDER BY needs a total order now that the MCP tool pages
            # through these rows: equal relation/date edges otherwise come back
            # in an unspecified order, so a paged caller can miss or repeat one.
            # from_job/to_job complete the DISTINCT key, making the order unique.
            edge_list = briefing.read_rows(
                flow_db, 'SELECT DISTINCT e.from_job, e.to_job, e.relation, e.detail,'
                         ' p.user, p.date'
                         ' FROM episode_edge e'
                         ' JOIN episode p ON p.episode_id = e.episode_id'
                         ' JOIN episode_job ej ON ej.episode_id = e.episode_id'
                         ' AND ej.job = e.from_job'
                         ' WHERE ej.flow_key = ? AND e.relation != \'retry\''
                         ' ORDER BY' + relation_case + ', p.date DESC,'
                         ' e.from_job, e.to_job LIMIT ?',
                (flow_key, limit if limit else -1))
            counts_list = briefing.read_rows(
                flow_db, 'SELECT e.relation, COUNT(DISTINCT e.from_job || \'|\' || e.to_job)'
                         ' FROM episode_edge e'
                         ' JOIN episode_job ej ON ej.episode_id = e.episode_id'
                         ' AND ej.job = e.from_job'
                         ' WHERE ej.flow_key = ? AND e.relation != \'retry\''
                         ' GROUP BY e.relation ORDER BY 2 DESC', (flow_key,))

            if not edge_list:
                continue

            output_list.append({'cluster': cluster, 'flow_key': flow_key,
                                'counts': {item[0]: item[1] for item in counts_list},
                                'edges': [{'from_job': item[0], 'to_job': item[1],
                                           'relation': item[2], 'detail': item[3],
                                           'user': item[4], 'date': item[5]}
                                          for item in edge_list]})

    return output_list


def acquire_mine_lock(root, cluster):
    """Take a non-blocking lock so overlapping cron runs skip instead of queueing.

    Cluster-scoped under <root>/<cluster>/jobmine/ so builds on different
    clusters sharing one root do not block each other.

    Returns the open lock handle, False when locking is unsupported (continue
    without protection), or None when another mine process holds the lock.
    """

    lock_dir = storage.store_dir(root, cluster)
    os.makedirs(lock_dir, exist_ok=True)
    lock_path = os.path.join(lock_dir, '.jobmine-mine.lock')
    handle = open(lock_path, 'a+')

    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in (errno.EAGAIN, errno.EACCES):
            handle.seek(0)
            holder = handle.read().strip()
            handle.close()
            common.bprint(f'another jobmine_build is already running (pid {holder or "unknown"}), skipped.',
                          date_format='%Y-%m-%d %H:%M:%S', level='Warning')

            return None

        common.bprint(f'cannot lock "{lock_path}" ({error}), continuing without overlap protection.',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning')
        handle.close()

        return False

    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()

    return handle


def building_blocked(root, cluster):
    """Guard for write commands that run without the mine lock: refuse while
    a `jobmine_build` is rebuilding, otherwise their writes interleave."""

    if storage.is_building(root, cluster):
        common.bprint('knowledge store is being rebuilt by "jobmine_build"; retry later.',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning')

        return True

    return False


def building_notice(root, cluster):
    """Warn that derived stats may be one build old; never blocks reads.

    Read-only commands keep serving the previous completed snapshot while a
    build runs — refusing every overview for 30+ minutes was worse than
    serving slightly stale statistics with an explicit stale marker.
    """

    if storage.is_building(root, cluster):
        # stderr, never stdout: JSON consumers parse stdout verbatim
        print('*Warning*: knowledge store is being rebuilt by "jobmine_build";'
              ' derived statistics may come from the previous completed build.', file=sys.stderr)

        return True

    return False


def apply_retention(root, clusters_list, config):
    """Apply the retention policy to the listed clusters.

    The caller owns the mine lock (or has verified no build is running):
    cleanup during a build is exactly the interleaving the lock prevents.
    """

    expire_days_dict = cleanup_days(config)
    removed_dict = {}

    for cluster in clusters_list:
        removed_dict[cluster] = mine.cleanup_cluster(root, cluster, expire_days_dict,
                                                    DEFAULT_REVISION_KEEP,
                                                    DEFAULT_CONTENT_KEEP,
                                                    dormant_days=DEFAULT_DORMANT_DAYS,
                                                    dormant_keep_jobs=DEFAULT_DORMANT_KEEP_JOBS)
        common.bprint(f'* cleanup {cluster}: {removed_dict[cluster]}',
                      date_format='%Y-%m-%d %H:%M:%S', indent=4)

    return removed_dict


def cmd_cleanup(args, profile, config):
    """Apply the retention policy to the current cluster knowledge store."""

    root = resolve_root(args, config)
    clusters_list = resolve_clusters(args, root)

    for cluster in clusters_list:
        if building_blocked(root, cluster):
            return 1

    apply_retention(root, clusters_list, config)

    return 0


def cmd_briefing(args, profile, config):
    """Print the task briefing of one flow (the agent consumption view)."""

    root = resolve_root(args, config)
    clusters_list = resolve_clusters(args, root)
    stale = any(building_notice(root, cluster) for cluster in clusters_list)

    if not args.flow:
        print('*Error*: briefing needs --flow <关键词或 flow_key> (e.g. "tb_chn").')
        return 1

    count = len(clusters_list)
    found = 0
    output_list = []

    for cluster in clusters_list:
        results_list = briefing.briefing(root, cluster, args.flow,
                                         text_output=not args.json,
                                         revision=args.revision,
                                         at_date=args.at,
                                         include_dormant=args.include_dormant)
        found += len(results_list)

        if args.json:
            flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
            output_list.extend(dict(item, cluster=cluster, stale=stale, db_path=flow_db)
                               for item in results_list)

    if args.json:
        print(json.dumps(output_list, ensure_ascii=False, indent=2, default=str))

    if not found:
        print(f'*Warning*: no flow matches "{args.flow}" (searched {count} cluster(s)).'
              ' 用 jobmine_view list 查看已入库的 flow，或换个关键词。', file=sys.stderr)

    return 0


def cmd_history(args, profile, config):
    """Print the revision timeline of one flow."""

    root = resolve_root(args, config)

    if not args.flow:
        print('*Error*: history needs --flow <关键词或 flow_key>.')
        return 1

    output_list = flow_history(root, resolve_clusters(args, root), args.flow)

    if args.json:
        print(json.dumps(output_list, ensure_ascii=False, indent=2, default=str))

        return 0

    for item in output_list:
        rows_list = [(rev['revision'], rev['structure_hash'], rev['first_seen'],
                      rev['last_seen'], rev['changed_steps'], rev['changed_vars'],
                      rev['changed_configs'], rev['is_current'], rev.get('change_origin', ''))
                     for rev in item['revisions']]
        impact_dict = {rev['revision']: {'jobs': rev.get('jobs') or 0,
                                         'fails': rev.get('fails') or 0,
                                         'fail_rate': rev.get('fail_rate') or 0.0}
                       for rev in item['revisions']}
        print(briefing.render_history(rows_list, item['flow_key'], impact_dict))
        print()

    return 0


def cmd_recommend(args, profile, config):
    """Print resource recommendations (p50/p95) for a flow."""

    root = resolve_root(args, config)
    output_list = flow_resources(root, resolve_clusters(args, root), args.flow,
                                 predict=args.mem_prediction)
    output_dict = {item['flow_key']: item['resources'] for item in output_list}

    if args.json:
        print(json.dumps(output_dict, ensure_ascii=False, indent=2))

        return 0

    for item in output_list:
        print(f"# {item['flow_key']}  ({item['cluster']})")

        # An empty column reads as "no prediction needed"; say why instead
        # of leaving the caller to guess whether the model is missing.
        if args.mem_prediction:
            reason = mem_predict.unavailable_reason()

            if reason:
                print(f'    memPrediction 未生效: {reason}')

        if not item['resources']:
            print('    （暂无资源统计，先运行 stats）')
            continue

        for record in item['resources']:
            mem_p95 = record['mem_p95']
            suggestion = f' -R "rusage[mem={int(mem_p95 * 1.2)}]"' if mem_p95 else ''
            runtime = f'{record["runtime_p95"]:.0f}s' if record['runtime_p95'] is not None else 'n/a'
            cpu_p95 = record['cpu_p95']
            cpu_text = f'{cpu_p95:.0f}s' if cpu_p95 is not None else 'n/a'
            predicted = record.get('mem_prediction_gb')
            predicted_text = f'  memPrediction={predicted}GB' if predicted else ''
            print(f'    queue={record["queue"]:14s} n={record["samples"]:6d}'
                  f'  mem p50/p95={record["mem_p50"]}/{record["mem_p95"]}MB'
                  f'  runtime p95={runtime}  cpu p95={cpu_text}{suggestion}{predicted_text}')

    return 0


def cmd_template(args, profile, config):
    """Print the runnable context (entry/env/versions/template) of a flow."""

    root = resolve_root(args, config)
    output_list = flow_template(root, resolve_clusters(args, root), args.flow)
    output_dict = {item['flow_key']: {'entries': item['entries'],
                                      'tool_versions': item['tool_versions'],
                                      'environment': item['environment'],
                                      'template': item['template']}
                   for item in output_list}

    if args.json:
        print(json.dumps(output_dict, ensure_ascii=False, indent=2, default=str))

        return 0

    for item in output_list:
        print(f"# {item['flow_key']}  ({item['cluster']})")

        for entry in item['entries']:
            print(f"    [{entry['entry_type']}] {entry['cwd']} -> {entry['entry_path']}"
                  f" target={entry['entry_target']} (样本日 {entry['jobs']} 次)")

        if item['tool_versions']:
            print('    tools: ' + ', '.join(f"{tool['tool']}={tool['version']}"
                                            for tool in item['tool_versions'][:10]))

        if item['template']:
            print(f"    required_vars: {json.dumps(item['template']['required_vars'] or [])[:400]}")
            print(f"    optional_vars: {json.dumps(item['template']['optional_vars'] or [])[:400]}")

    return 0


def job_data_flags(job_dict, snapshot_list):
    """Describe known data gaps so consumers never read empty as success.

    LSF does not report an exit code for DONE jobs, and a failed job may
    predate the snapshot capture window; both are data-source limits, not
    zero values, and must be labelled instead of guessed.
    """

    flags = {}
    status = str(job_dict.get('status') or '').upper()
    exit_code = str(job_dict.get('exit_code') or '').strip()

    if status == 'DONE' and not exit_code:
        flags['exit_code_unavailable'] = True

    outcome = str(job_dict.get('outcome') or '')

    readable_logs = [row for row in snapshot_list
                     if len(row) > 2 and not str(row[0] or '').startswith('session:')
                     and str(row[2] or '') in ('ok', 'no_error')]

    if not readable_logs and outcome not in ('', 'success'):
        flags['no_log'] = True

    return flags


def cmd_episodes(args, profile, config):
    """List episodes (user/project/cwd work sessions)."""

    root = resolve_root(args, config)
    rows_list = []

    for cluster in resolve_clusters(args, root):
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
        clauses_list, params_list = [], []

        for column, value in (('date', args.date), ('user', args.user), ('project', args.project)):
            if value:
                clauses_list.append(f'{column} = ?')
                params_list.append(value)

        where = (' WHERE ' + ' AND '.join(clauses_list)) if clauses_list else ''
        rows_list.extend(briefing.read_rows(
            flow_db, 'SELECT episode_id, cluster, user, project, cwd, date, start_time, end_time,'
                     ' jobs FROM episode' + where + ' ORDER BY date DESC, jobs DESC LIMIT ?',
            tuple(params_list) + (args.limit,)))

    if args.json:
        print(json.dumps(rows_list, ensure_ascii=False, indent=2))
    else:
        for row in rows_list:
            print(f'  {row[5]}  {row[2]:16s} {row[3] or "-":14s} {row[8]:6d} jobs'
                  f'  {row[4][-60:]}  [episode_id={row[0]}]')

        if rows_list:
            print('  hint: flow-level queries take a flow_key from "jobmine_view list"'
                  ' (jobmine_view show/diagnose), not an episode_id.')

    return 0


def collapse_scope_variants(items_list):
    """Fold "<flow> @ <scope>" rows into one parent row with a variants list.

    Scope splits multiply the directory without adding a different workload;
    the parent keeps the aggregate jobs and exposes per-scope counts.
    """

    grouped = {}
    order = []

    for item in items_list:
        flow_key = str(item.get('flow_key') or '')
        base_key = flow_key.split(' @ ', 1)[0]
        base = grouped.get(base_key)

        if base is None:
            base = dict(item)
            base['flow_key'] = base_key
            base['jobs'] = 0
            base['entries'] = list(item.get('entries') or [])
            base['resources'] = list(item.get('resources') or [])
            base['variants'] = []
            base['fail_rate_weighted'] = 0.0
            grouped[base_key] = base
            order.append(base_key)

        jobs = int(item.get('jobs') or 0)
        base['jobs'] += jobs
        base['fail_rate_weighted'] += float(item.get('fail_rate') or 0) * jobs
        base['users'] = max(int(base.get('users') or 0), int(item.get('users') or 0))
        base['score'] = max(int(base.get('score') or 0), int(item.get('score') or 0))

        if flow_key != base_key:
            base['variants'].append({'scope': item.get('scope') or '', 'flow_key': flow_key,
                                     'jobs': jobs, 'users': item.get('users') or 0,
                                     'fail_rate': item.get('fail_rate') or 0})
        else:
            base['stage'] = item.get('stage') or base.get('stage')
            base['is_dispatch'] = item.get('is_dispatch', base.get('is_dispatch'))

        for key in ('entries', 'resources'):
            for entry in item.get(key) or []:
                if entry not in base[key] and len(base[key]) < 6:
                    base[key].append(entry)

    results_list = []

    for base_key in order:
        base = grouped[base_key]
        jobs = base['jobs']
        base['fail_rate'] = round(base['fail_rate_weighted'] / jobs, 2) if jobs else 0.0
        base.pop('fail_rate_weighted', None)

        if not base['variants']:
            base.pop('variants', None)

        results_list.append(base)

    return results_list


def format_flow_line(item, show_cluster=False, show_score=False):
    """Render one flow as a labelled key=value line (flow_key first)."""
    entry = item['entries'][0] if item['entries'] else {}
    parts_list = [f"flow_key={item['flow_key']}"]

    if show_cluster:
        parts_list.append(f"cluster={item['cluster']}")

    if show_score:
        parts_list.append(f"score={item['score']}")

    parts_list.extend([
        f"stage={item['stage'] or '-'}",
        f"job_num={item['jobs'] or 0}",
        f"entry_type={entry.get('entry_type') or '-'}",
        f"entry_path={entry.get('entry_path') or '-'}",
    ])

    if item.get('is_dispatch'):
        parts_list.append('dispatch=Y')

    if item.get('source') == 'pending':
        parts_list.append('pending=Y')

    if item.get('variants'):
        parts_list.append(f"variants={len(item['variants'])}")

    return '  ' + '  '.join(parts_list)


def resolve_flows(root, clusters_list, keyword='', stage='', project='', user='', cwd='',
                  no_dispatch=False, include_pending=False, limit=0):
    """Rank flows matching one task context.

    The whole selection body of ``jobmine_view list``; the MCP
    ``resolve_flow`` tool calls this instead of re-implementing the query, so
    the two cannot drift apart on filters, tiering or variant folding.
    ``limit`` = 0 returns everything (the CLI applies its own display cap).
    """

    results_list = []

    for cluster in clusters_list:
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
        base_clauses_list = ["status != 'dormant'"]
        base_params_list = []

        if stage:
            base_clauses_list.append('stage = ?')
            base_params_list.append(stage)

        if project:
            base_clauses_list.append('EXISTS (SELECT 1 FROM flow_project p WHERE p.flow_key = flow.flow_key'
                                     ' AND p.project = ?)')
            base_params_list.append(project)

        if user:
            base_clauses_list.append('EXISTS (SELECT 1 FROM flow_user u WHERE u.flow_key = flow.flow_key'
                                     ' AND u.user = ?)')
            base_params_list.append(user)

        if cwd:
            # "_" is a LIKE single-char wildcard and EDA paths are full of them
            # (adamd_sw, tb_chn); escape or sibling dirs match too.
            base_clauses_list.append('EXISTS (SELECT 1 FROM flow_entry e WHERE e.flow_key = flow.flow_key'
                                     " AND e.cwd LIKE ? ESCAPE '\\')")
            base_params_list.append(sql_like(cwd.rstrip('/')) + '%')

        # A store that has not gone through a write open yet still lacks the
        # dispatch column; read it as 0 instead of failing the whole query.
        column_rows = briefing.read_rows(flow_db, 'PRAGMA table_info(flow)')
        has_dispatch = any(row[1] == 'is_dispatch' for row in column_rows)
        dispatch_expr = 'is_dispatch' if has_dispatch else '0'

        if no_dispatch and has_dispatch:
            base_clauses_list.append('COALESCE(is_dispatch, 0) = 0')

        clauses_list = list(base_clauses_list)
        params_list = list(base_params_list)

        if keyword:
            clause, match_params = briefing.keyword_match_clause(
                base_clauses_list, base_params_list, keyword)
            clauses_list.append(clause)
            params_list.extend(match_params)

        where = ' WHERE ' + ' AND '.join(clauses_list)
        # No SQL LIMIT here: rows are folded into "<flow> @ <scope>" parents
        # below, and a LIMIT on the raw variants would let one variant-heavy
        # family consume the whole budget and hide every other flow. The
        # display cap is applied after folding.
        order_sql = ' ORDER BY jobs DESC'
        order_params = ()

        rows_list = briefing.read_rows(
            flow_db, 'SELECT flow_key, stage, scope, jobs, users, fail_rate, resolution_status,'
                     ' ' + dispatch_expr + ' AS is_dispatch FROM flow' + where + order_sql,
            tuple(params_list) + order_params)

        # Entries and resources are fetched in two batched queries instead of
        # two per flow: on NFS each round-trip costs ~9ms regardless of rows.
        keys_list = [row[0] for row in rows_list]
        entries_map = briefing.read_rows_grouped(
            flow_db, 'SELECT flow_key, cwd, entry_type, entry_path, entry_target, jobs'
                     ' FROM flow_entry WHERE flow_key IN ({keys}) ORDER BY jobs DESC',
            keys_list)
        resources_map = briefing.read_rows_grouped(
            flow_db, 'SELECT flow_key, queue, samples, mem_p50, mem_p95, runtime_p95'
                     ' FROM flow_resource_stat WHERE flow_key IN ({keys})'
                     ' ORDER BY samples DESC', keys_list)

        for row in rows_list:
            flow_key = row[0]
            score = int(row[3] or 0)

            if keyword and keyword in flow_key:
                score += 1000

            entries = [item[1:] for item in entries_map.get(flow_key, [])[:3]]
            resources = [item[1:] for item in resources_map.get(flow_key, [])[:2]]
            results_list.append({
                'cluster': cluster, 'flow_key': flow_key, 'stage': row[1], 'scope': row[2],
                'jobs': row[3], 'users': row[4], 'fail_rate': row[5],
                'resolution_status': row[6], 'is_dispatch': bool(row[7]), 'score': score,
                'db_path': flow_db,
                'entries': [{'cwd': item[0], 'entry_type': item[1], 'entry_path': item[2],
                             'entry_target': item[3], 'jobs': item[4]} for item in entries],
                'resources': [{'queue': item[0], 'samples': item[1], 'mem_p50': item[2],
                               'mem_p95': item[3], 'runtime_p95': item[4]} for item in resources],
            })

        pending_supported = not (stage or project or user or cwd
                                 or no_dispatch)

        if include_pending and pending_supported:
            pending_exist = briefing.read_rows(
                flow_db, "SELECT name FROM sqlite_master WHERE type='table' AND name='flow_pending'")

            if pending_exist:
                # One-off scripts dominate the observation area (94.8% have a
                # single job and user in the IC1 sample) and would drown the
                # real long-tail flows, so only repeat flows are surfaced.
                pending_where = ' WHERE jobs >= 2'
                pending_params = []

                if keyword:
                    pending_where += (" AND (flow_key LIKE ? ESCAPE '\\'"
                                      " OR entry_command LIKE ? ESCAPE '\\')")
                    keyword_like = '%' + sql_like(keyword) + '%'
                    pending_params.extend([keyword_like, keyword_like])

                pending_rows = briefing.read_rows(
                    flow_db, 'SELECT flow_key, jobs, users, fail_rate, entry_command'
                             ' FROM flow_pending' + pending_where + ' ORDER BY jobs DESC LIMIT ?',
                    tuple(pending_params) + ((limit or 10**9),))

                for row in pending_rows:
                    results_list.append({
                        'cluster': cluster, 'flow_key': row[0], 'stage': '', 'scope': '',
                        'jobs': row[1], 'users': row[2], 'fail_rate': row[3],
                        'resolution_status': 'pending', 'is_dispatch': 0, 'score': 0,
                        'source': 'pending', 'db_path': flow_db,
                        'entries': [{'cwd': '', 'entry_type': 'cmd', 'entry_path': row[4] or '',
                                     'entry_target': '', 'jobs': row[1]}],
                        'resources': [],
                    })

    results_list = collapse_scope_variants(results_list)
    results_list.sort(key=lambda item: (-item['score'], -int(item['jobs'] or 0)))

    # --limit is a global cap, not "N per cluster" (multi-cluster otherwise
    # returned several times the requested number).
    return results_list[:limit] if limit else results_list


def cmd_resolve(args, profile, config):
    """Print the flows matching an ICMate task context."""

    root = resolve_root(args, config)
    results_list = resolve_flows(root, resolve_clusters(args, root),
                                 keyword=args.keyword or '', stage=args.stage or '',
                                 project=getattr(args, 'project', '') or '',
                                 user=getattr(args, 'user', '') or '',
                                 cwd=getattr(args, 'cwd', '') or '',
                                 no_dispatch=bool(getattr(args, 'no_dispatch', False)),
                                 include_pending=bool(getattr(args, 'include_pending', False)),
                                 limit=max(args.limit, 1))

    if args.json:
        print(json.dumps(results_list, ensure_ascii=False, indent=2, default=str))

        return 0

    cluster_names = {item['cluster'] for item in results_list if item['cluster']}
    show_cluster = len(cluster_names) > 1

    if not results_list:
        print('No matching flows.')

    for item in results_list:
        print(format_flow_line(item, show_cluster=show_cluster,
                               show_score=bool(args.keyword)))

    return 0


def cmd_persona(args, profile, config):
    """Print one user's cached persona (built by jobmine_build)."""

    root = resolve_root(args, config)

    if not args.user:
        args.user = os.environ.get('USER') or os.environ.get('LOGNAME') or ''

    if not args.user:
        print('*Error*: cannot determine the user; pass a user name.')
        return 1

    payload = None

    for cluster in resolve_clusters(args, root):
        candidate = persona.read_persona(root, cluster, args.user, args.max_age_days)

        if candidate.get('available'):
            payload = candidate
            break

    if payload is None:
        cluster = source.current_cluster(root)
        payload = persona.read_persona(root, cluster, args.user, args.max_age_days)

    # Accessible queues: a stable user-dimension fact the model may not think
    # to check. (Live job counts / concurrency limits were removed — they are an
    # instant snapshot the model gets better from `bjobs -u <user>`, and this
    # cluster sets no per-user limit.)
    queues_list = persona_live.accessible_queues(args.user)

    # Order: role/projects/flows/tools/workdirs -> common queues -> accessible
    # queues. Queue LIMITS are a queue-dimension attribute (the same for
    # everyone) and belong to `bmonitor_cli queue <name>`.
    heading = persona.render_heading(payload)

    if not heading:
        # "Cache not built" and "nothing to build a persona from" need different
        # advice: rerunning jobmine_build only helps the first one.
        cluster = source.current_cluster(root)

        if persona.noise_only_user(root, cluster, args.user):
            print(f'用户 {args.user} 近期作业均为噪声类（采样探测/框架内部作业），'
                  '不构成流程画像，无需重新构建。')
        else:
            print('用户画像暂不可用（缓存未生成），可运行 "jobmine_build"。')

        return 1

    print(heading)

    # A service account has no per-person sections; the heading says so.
    if (payload or {}).get('account_type') == 'service':
        queues_text = persona_live.render_queues(queues_list)

        if queues_text:
            print(queues_text)

        return 0

    chunks = [
        persona.render_brief(
            payload, sections=('role', 'projects', 'flows', 'tools', 'workdirs', 'queues')),
        persona_live.render_queues(queues_list),
        persona.render_stale(payload),
    ]

    for chunk in chunks:
        if chunk:
            print(chunk)

    return 0
