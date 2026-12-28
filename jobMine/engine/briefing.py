# -*- coding: utf-8 -*-
################################
# File Name   : briefing.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Task briefing: assemble everything the knowledge base knows
#               about one flow.
################################

import datetime
import json
import os
import sqlite3
import sys

from . import storage
from .util import merge_case_dicts, sql_like


CONNECTIONS = {}
# Paths already reported unreadable: a corrupt database would otherwise emit
# one warning per query (a single "list" issues several).
BROKEN_DATABASES = set()


def close_connections():
    """Close cached read-only connections."""

    for connection in CONNECTIONS.values():
        try:
            connection.close()
        except sqlite3.Error:
            pass

    CONNECTIONS.clear()
    BROKEN_DATABASES.clear()


def head_path(path, limit=70):
    """Shorten a path from the tail, keeping the leading directories.

    The head (`/ic/proj/<project>/users/<user>/...`) is what identifies a
    directory; the tail is often only a block or case name.
    """

    text = path or ''

    return text if len(text) <= limit else text[:limit - 3] + '...'


def read_rows(db_path, query, parameters=()):
    """Read rows from a knowledge database, reusing one read-only connection.

    Opening a connection over NFS is expensive; a briefing issues dozens of
    queries per flow, so connections are cached per database path.
    """

    if not os.path.isfile(db_path) or db_path in BROKEN_DATABASES:
        return []

    connection = CONNECTIONS.get(db_path)

    try:
        if connection is None:
            connection = storage.connect_ro(db_path)
            CONNECTIONS[db_path] = connection

        try:
            return list(connection.execute(query, parameters))
        except sqlite3.ProgrammingError:
            # Thread-bound connection reused from another thread: close it
            # before replacing, otherwise every cross-thread call leaks a
            # file handle.
            try:
                connection.close()
            except sqlite3.Error:
                pass

            connection = storage.connect_ro(db_path)
            CONNECTIONS[db_path] = connection

            return list(connection.execute(query, parameters))
    except sqlite3.DatabaseError as warning:
        # A corrupt or half-copied knowledge database must degrade to an empty
        # result: every caller already treats a missing database as "no rows",
        # and a traceback would take the whole viewer down.
        try:
            if connection is not None:
                connection.close()
        except sqlite3.Error:
            pass

        CONNECTIONS.pop(db_path, None)

        # Only remember corruption: a transient "database is locked", a
        # missing legacy table, or a SQL/binding bug must not poison every
        # later query of the run.
        if not isinstance(warning, (sqlite3.OperationalError, sqlite3.ProgrammingError)):
            BROKEN_DATABASES.add(db_path)

        print(f'*Warning*: cannot read knowledge database "{db_path}": {warning}',
              file=sys.stderr)

        return []


def read_rows_grouped(db_path, query, keys_list, key_index=0, chunk_size=900):
    """Run one IN-query for every key and group the rows by the key column.

    Replaces an N+1 loop: each round-trip costs ~9ms on NFS regardless of row
    count, so 188 flows cost 376 queries. The query must select the key column
    first and mark the key list position with "{keys}".
    """

    grouped = {}

    for start in range(0, len(keys_list), chunk_size):
        chunk = keys_list[start:start + chunk_size]
        placeholders = ','.join('?' * len(chunk))
        rows_list = read_rows(db_path, query.replace('{keys}', placeholders), tuple(chunk))

        for row in rows_list:
            grouped.setdefault(row[key_index], []).append(row)

    return grouped


def keyword_match_clause(base_clauses_list, base_params_list, keyword):
    """Return the keyword clause covering every tier: exact, prefix and substring.

    The tiers used to be probed in order and the first one with a hit won,
    which silently dropped the rest: "sim" matched the prefix tier on
    cmd:simv and never returned make sim_run or script:run_sim.py, so a
    broader keyword showed fewer flows than a narrower one. All tiers are now
    OR-ed together — the substring tier already contains the other two, and
    ranking (exact hits score higher in resolve_flows) keeps precision.
    """

    like_text = sql_like(keyword)
    # A user types the command name ("simv"), never the stored key ("cmd:simv").
    # Both spellings are kept: the prefixed form is what the stored key looks
    # like, and folding it in avoids a standalone "cmd:" probe that returns as
    # soon as any sibling key like cmd:simvisdbutil exists.
    prefixed_like = sql_like('cmd:' + keyword)

    return ("(flow_key = ? OR entry_command = ?"
            " OR flow_key LIKE ? ESCAPE '\\' OR flow_key LIKE ? ESCAPE '\\'"
            " OR entry_command LIKE ? ESCAPE '\\'"
            " OR flow_key LIKE ? ESCAPE '\\' OR entry_command LIKE ? ESCAPE '\\')"), \
        [keyword, keyword,
         f'{like_text}%', f'{prefixed_like}%', f'{like_text}%',
         f'%{like_text}%', f'%{like_text}%']


def find_flows(root, cluster, keyword, limit=20, include_dormant=False):
    """Locate flows by keyword match on flow_key and entry command."""

    storage.ensure_schema(root, cluster, migrate=False)
    base = storage.store_dir(root, cluster)
    flow_db = base and os.path.join(base, 'flow.db')
    state_clause = '' if include_dormant else " AND status != 'dormant'"
    base_clauses_list = ['1=1'] if include_dormant else ["status != 'dormant'"]
    clause, params = keyword_match_clause(base_clauses_list, [], keyword)
    query = ('SELECT flow_key, jobs, users, fail_rate, stage, scope FROM flow'
             f' WHERE ({clause}){state_clause} ORDER BY jobs DESC LIMIT ?')

    return read_rows(flow_db, query, tuple(params) + (limit,))


def pick_revision(flow_db, flow_key, revision=None, at_date=None):
    """Resolve the target revision: explicit, date-covered, or current."""

    if revision is not None:
        rows_list = read_rows(flow_db, 'SELECT revision FROM flow_revision'
                                       ' WHERE flow_key = ? AND revision = ?', (flow_key, revision))
    elif at_date:
        rows_list = read_rows(flow_db, '''SELECT revision FROM flow_revision WHERE flow_key = ?
                                           AND first_seen <= ? AND last_seen >= ?
                                          ORDER BY revision DESC LIMIT 1''',
                              (flow_key, at_date, at_date))

        if not rows_list:
            rows_list = read_rows(flow_db, '''SELECT revision FROM flow_revision WHERE flow_key = ?
                                               AND last_seen <= ?
                                              ORDER BY last_seen DESC, revision DESC LIMIT 1''',
                                  (flow_key, at_date))

        if not rows_list:
            rows_list = read_rows(flow_db, 'SELECT revision FROM flow_revision WHERE flow_key = ?'
                                           ' ORDER BY revision LIMIT 1', (flow_key,))
    else:
        rows_list = read_rows(flow_db, 'SELECT current_revision FROM flow WHERE flow_key = ?', (flow_key,))

    return rows_list[0][0] if rows_list else None


def revision_history(root, cluster, flow_key):
    """Return every revision of one flow, oldest first."""

    base = storage.store_dir(root, cluster)
    flow_db = os.path.join(base, 'flow.db')
    columns_set = {row[1] for row in read_rows(flow_db, 'PRAGMA table_info(flow_revision)')}
    origin_select = ', change_origin' if 'change_origin' in columns_set else ", ''"

    return read_rows(flow_db,
                     'SELECT revision, structure_hash, first_seen, last_seen,'
                     ' changed_steps, changed_vars, changed_configs, is_current'
                     + origin_select +
                     ' FROM flow_revision WHERE flow_key = ? ORDER BY revision', (flow_key,))


def revision_impact(root, cluster, flow_key, rows_list=None):
    """Return per-revision job/fail metrics so a change's effect is visible.

    Each flow_day date is assigned to exactly one revision — the newest one
    whose [first_seen, last_seen] covers it — because revision windows
    overlap when a re-mine backdates a first_seen. The numbers answer "did
    the failure rate move after this change?". Returns
    {revision: {'jobs', 'fails', 'fail_rate'}}; a revision with no flow_day
    rows is omitted so callers can tell "no data" from "zero failures".
    """

    base = storage.store_dir(root, cluster)

    if rows_list is None:
        rows_list = revision_history(root, cluster, flow_key)

    if not rows_list:
        return {}

    day_rows = read_rows(
        os.path.join(base, 'flow.db'),
        'SELECT date, jobs, fails FROM flow_day WHERE flow_key = ?', (flow_key,))
    impact_dict = {}

    for date, day_jobs, day_fails in day_rows:
        if not date:
            continue

        chosen = None

        for row in rows_list:
            revision, first_seen, last_seen = row[0], row[2] or '', row[3] or ''

            if first_seen and last_seen and first_seen > last_seen:
                first_seen, last_seen = last_seen, first_seen

            if (not first_seen or date >= first_seen) \
                    and (not last_seen or date <= last_seen):
                chosen = revision

        if chosen is None:
            continue

        item = impact_dict.setdefault(chosen, {'jobs': 0, 'fails': 0, 'fail_rate': 0.0})
        item['jobs'] += day_jobs or 0
        item['fails'] += day_fails or 0

    for item in impact_dict.values():
        jobs = item['jobs']
        item['fail_rate'] = round(100 * item['fails'] / jobs, 2) if jobs else 0.0

    return impact_dict


def stale_days(last_seen):
    """Days since the flow was last observed (None when unknown)."""

    try:
        seen = datetime.datetime.strptime(last_seen, '%Y%m%d').date()
    except (TypeError, ValueError):
        return None

    return (datetime.date.today() - seen).days


def collect_briefing(root, cluster, flow_key, revision=None, at_date=None):
    """Assemble the briefing dict of one flow from the knowledge stores.

    Defaults to the current revision; --revision / --at select a past one.
    """

    base = storage.store_dir(root, cluster)
    flow_db = os.path.join(base, 'flow.db')
    case_db = os.path.join(base, 'case.db')
    flow_list = read_rows(flow_db, 'SELECT flow_key, entry_command, stage, scope, jobs, users,'
                                   ' fail_rate, first_seen, last_seen, resolution_status,'
                                   ' current_revision, cum_jobs, cum_users'
                                   ' FROM flow WHERE flow_key = ?', (flow_key,))

    if not flow_list:
        return None

    (flow_key, entry_command, stage, scope, jobs, users, fail_rate,
     first_seen, last_seen, resolution_status, current_revision,
     cum_jobs, cum_users) = flow_list[0]
    target_revision = pick_revision(flow_db, flow_key, revision, at_date)

    if target_revision is None:
        return None

    revision_list = read_rows(flow_db, 'SELECT first_seen, last_seen FROM flow_revision'
                                       ' WHERE flow_key = ? AND revision = ?', (flow_key, target_revision))
    revision_first, revision_last = revision_list[0] if revision_list else (first_seen, last_seen)
    revision_rows = read_rows(flow_db, 'SELECT COUNT(*) FROM flow_revision WHERE flow_key = ?',
                              (flow_key,))
    revision_count = revision_rows[0][0] if revision_rows else 1

    params_list = read_rows(flow_db, 'SELECT param, COUNT(DISTINCT value),'
                                     ' (SELECT value FROM flow_param p2 WHERE p2.flow_key = p.flow_key'
                                     '   AND p2.param = p.param ORDER BY count DESC LIMIT 1)'
                                     ' FROM flow_param p WHERE flow_key = ? GROUP BY param'
                                     ' ORDER BY SUM(count) DESC, param LIMIT 12', (flow_key,))
    steps_list = read_rows(flow_db, 'SELECT seq, step, tool, args, source_file FROM flow_step'
                                    ' WHERE flow_key = ? AND revision = ? ORDER BY seq LIMIT 20',
                           (flow_key, target_revision))
    methods_list = read_rows(flow_db, 'SELECT f.path, f.real_path, f.lines, f.scope, f.shared_by_flows,'
                                      ' f.excerpt'
                                      ' FROM flow_methodology m JOIN methodology_file f'
                                      ' ON m.hash = f.hash AND m.path = f.path'
                                      ' WHERE m.flow_key = ? AND m.revision = ?'
                                      ' ORDER BY f.shared_by_flows DESC, f.lines DESC'
                                      ' LIMIT 6', (flow_key, target_revision))
    configs_list = read_rows(flow_db, 'SELECT r.path, c.kind, c.real_path FROM flow_config_ref r'
                                      ' JOIN config_file c ON c.hash = r.hash AND c.path = r.path'
                                      ' WHERE r.flow_key = ? AND r.revision = ? LIMIT 8',
                             (flow_key, target_revision))
    resources_list = read_rows(flow_db, 'SELECT queue, jobs, avg_mem_mb, peak_mem_mb FROM flow_resource'
                                        ' WHERE flow_key = ? ORDER BY jobs DESC LIMIT 4', (flow_key,))
    # A store written by an older release has no flow_session table yet; read
    # it as empty instead of failing the whole briefing.
    session_rows = []
    session_job_rows = []

    if read_rows(flow_db, "SELECT name FROM sqlite_master WHERE type='table'"
                          " AND name='flow_session'"):
        session_columns = {row[1] for row in read_rows(flow_db, 'PRAGMA table_info(flow_session)')}
        extra_select = (', dispatch_params, log_path, queuing_policy, tools, logical_jobs'
                        if 'dispatch_params' in session_columns else ", '', '', '', '', 0")
        session_rows = read_rows(flow_db, 'SELECT session_name, jobs, parallel, groups, tests'
                                           + extra_select +
                                           ' FROM flow_session WHERE flow_key = ? AND revision = ?'
                                           ' ORDER BY jobs DESC LIMIT 3',
                                  (flow_key, target_revision))

        if read_rows(flow_db, "SELECT name FROM sqlite_master WHERE type='table'"
                              " AND name='flow_session_job'"):
            # Query per displayed session: one global LIMIT is filled by the
            # alphabetically first session and hides the others entirely.
            for session_row in session_rows:
                session_job_rows.extend(read_rows(
                    flow_db, 'SELECT session_name, job_name, logical, cmd_type, tool,'
                             ' dispatch_params, estimated_seconds, log_hint, outcome, exit_code'
                             ' FROM flow_session_job WHERE flow_key = ? AND session_name = ?'
                             ' ORDER BY logical LIMIT 8', (flow_key, session_row[0])))

    # failure_case holds one row per (flow, group, case, day). Merge the days
    # first, then rank by fails — ranking a single day's fail_rate surfaces
    # "1/1 = 100%" noise ahead of real hotspots.
    failure_columns = ('flow_key', 'group_name', 'case_name', 'jobs', 'fails', 'fail_rate',
                       'signature', 'log_excerpt')
    failures_list = merge_case_dicts(
        [dict(zip(failure_columns, row)) for row in read_rows(
            case_db, 'SELECT flow_key, group_name, case_name, jobs, fails, fail_rate,'
                     ' signature, log_excerpt FROM failure_case WHERE flow_key = ?'
                     ' ORDER BY last_seen DESC, fails DESC', (flow_key,))],
        failure_columns)[:6]
    user_list = read_rows(flow_db, 'SELECT user, jobs FROM flow_user WHERE flow_key = ?'
                                   ' ORDER BY jobs DESC LIMIT 8', (flow_key,))
    projects_list = read_rows(flow_db, 'SELECT project, jobs, users, last_seen FROM flow_project'
                                        ' WHERE flow_key = ? ORDER BY jobs DESC LIMIT 8', (flow_key,))
    meta_dict = dict(read_rows(flow_db, "SELECT key, value FROM meta"
                                         " WHERE key IN ('stats_start', 'stats_end', 'stats_window_days')"))
    entries_list = read_rows(flow_db, 'SELECT cwd, entry_type, entry_path, entry_target,'
                                      ' interpreter, jobs FROM flow_entry WHERE flow_key = ?'
                                      ' ORDER BY jobs DESC LIMIT 5', (flow_key,))
    # A database written before the jobs column existed still has the three
    # older columns; read that shape and report 0 instead of losing the whole
    # version block to "no such column: jobs".
    tool_columns = {row[1] for row in
                    read_rows(flow_db, 'PRAGMA table_info(flow_tool_version)')}
    jobs_select = ', jobs' if 'jobs' in tool_columns else ', 0'
    jobs_order = ', jobs DESC' if 'jobs' in tool_columns else ''
    tools_list = read_rows(flow_db,
                           'SELECT tool, version, source' + jobs_select +
                           ' FROM v_flow_tool_version_current'
                           ' WHERE flow_key = ? ORDER BY tool' + jobs_order + ' LIMIT 30',
                           (flow_key,))
    env_list = read_rows(flow_db, 'SELECT name, value FROM v_flow_env_current WHERE flow_key = ?'
                                  ' ORDER BY name LIMIT 40', (flow_key,))
    resource_stats_list = read_rows(flow_db, 'SELECT queue, samples, mem_p50, mem_p95, runtime_p50,'
                                            ' runtime_p95, cpu_p95 FROM flow_resource_stat'
                                            ' WHERE flow_key = ? ORDER BY samples DESC LIMIT 4',
                                    (flow_key,))
    stage_list = read_rows(flow_db, 'SELECT stage, jobs, evidence, confidence FROM flow_stage'
                                    ' WHERE flow_key = ? ORDER BY jobs DESC LIMIT 8', (flow_key,))
    outcome_list = read_rows(flow_db, 'SELECT outcome, jobs FROM flow_outcome WHERE flow_key = ?'
                                      ' ORDER BY jobs DESC', (flow_key,))
    template_list = read_rows(flow_db, 'SELECT entry_type, entry_path, entry_target, required_vars,'
                                       ' optional_vars, resources FROM flow_template'
                                       ' WHERE flow_key = ? AND revision = ?',
                              (flow_key, target_revision))
    changes_list = read_rows(flow_db, 'SELECT kind, name, old_value, new_value FROM flow_revision_change'
                                      ' WHERE flow_key = ? AND revision = ? ORDER BY kind, name LIMIT 30',
                             (flow_key, target_revision))

    return {
        'flow_key': flow_key, 'entry_command': entry_command, 'stage': stage, 'scope': scope,
        'jobs': jobs, 'users': users, 'fail_rate': fail_rate,
        'cum_jobs': cum_jobs, 'cum_users': cum_users,
        'stats_window': f'{meta_dict.get("stats_start", "")}..{meta_dict.get("stats_end", "")}'
                        f' ({meta_dict.get("stats_window_days", "?")} 天)',
        'first_seen': first_seen, 'last_seen': last_seen, 'resolution_status': resolution_status,
        'revision': target_revision, 'current_revision': current_revision,
        'revision_count': revision_count,
        'revision_first_seen': revision_first, 'revision_last_seen': revision_last,
        'stale_days': stale_days(last_seen),
        'param_domains': [{'param': row[0], 'values': row[1], 'most_common': row[2]} for row in params_list],
        'steps': [{'seq': row[0], 'step': row[1], 'tool': row[2], 'args': row[3], 'source': row[4]}
                  for row in steps_list],
        'methodology_files': [{'path': row[0], 'real_path': row[1], 'lines': row[2],
                               'scope': row[3], 'shared_by_flows': row[4],
                               'excerpt': row[5] or ''} for row in methods_list],
        'configs': [{'path': row[0], 'kind': row[1], 'real_path': row[2]} for row in configs_list],
        'resources': [{'queue': row[0], 'jobs': row[1], 'avg_rusage_mem_mb': row[2],
                       'peak_used_mem_mb': row[3]} for row in resources_list],
        'failure_modes': [{'group': row['group_name'], 'case': row['case_name'],
                           'jobs': row['jobs'], 'fails': row['fails'],
                           'fail_rate': row['fail_rate'], 'signature': row['signature'],
                           'log_excerpt': row['log_excerpt']}
                          for row in failures_list],
        'active_users': [{'user': row[0], 'jobs': row[1]} for row in user_list],
        'projects': [{'project': row[0], 'jobs': row[1], 'users': row[2], 'last_seen': row[3]}
                     for row in projects_list],
        'entries': [{'cwd': row[0], 'entry_type': row[1], 'entry_path': row[2],
                     'entry_target': row[3], 'interpreter': row[4], 'jobs': row[5]}
                    for row in entries_list],
        'tool_versions': [{'tool': row[0], 'version': row[1], 'source': row[2],
                           'jobs': row[3]}
                          for row in tools_list],
        'environment': [{'name': row[0], 'value': row[1]} for row in env_list],
        'resource_stats': [{'queue': row[0], 'samples': row[1], 'mem_p50': row[2], 'mem_p95': row[3],
                            'runtime_p50': row[4], 'runtime_p95': row[5], 'cpu_p95': row[6]}
                           for row in resource_stats_list],
        'stage_distribution': [{'stage': row[0], 'jobs': row[1], 'evidence': row[2],
                                'confidence': row[3]} for row in stage_list],
        'outcomes': [{'outcome': row[0], 'jobs': row[1]} for row in outcome_list],
        'template': ({'entry_type': template_list[0][0], 'entry_path': template_list[0][1],
                      'entry_target': template_list[0][2],
                      'required_vars': json.loads(template_list[0][3] or '[]'),
                      'optional_vars': json.loads(template_list[0][4] or '[]'),
                      'resources': json.loads(template_list[0][5] or '{}')}
                     if template_list else None),
        'revision_changes': [{'kind': row[0], 'name': row[1], 'old': row[2], 'new': row[3]}
                             for row in changes_list],
        'sessions': [{'session': row[0], 'jobs': row[1], 'parallel': row[2],
                      'groups': safe_json(row[3], {}), 'tests': safe_json(row[4], []),
                      'dispatch_params': row[5] or '', 'log': row[6] or '',
                      'queuing_policy': row[7] or '', 'tools': safe_json(row[8], {}),
                      'logical_jobs': row[9] or 0,
                      'session_jobs': [{'name': item[1], 'logical': item[2],
                                        'cmd_type': item[3], 'tool': item[4],
                                        'dispatch_params': item[5] or '',
                                        'estimated_seconds': item[6] or 0,
                                        'log_hint': item[7] or '',
                                        'outcome': item[8] or '',
                                        'exit_code': item[9] or ''}
                                       for item in session_job_rows
                                       if item[0] == row[0]][:8]}
                     for row in session_rows],
    }


def safe_json(text, default):
    """Parse a JSON column, falling back to the default on bad/empty data."""

    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def render_text(briefing_dict, cluster):
    """Render a briefing dict as human/agent readable text."""

    lines_list = [f'# 任务简报: {briefing_dict["flow_key"]}  ({cluster})', '']
    revision_mark = '当前版本' if briefing_dict['revision'] == briefing_dict['current_revision'] else '历史版本'

    lines_list.append(f'## 结构版本 revision {briefing_dict["revision"]}/{briefing_dict["revision_count"]}'
                      f'（{revision_mark}，该版本观测于'
                      f' {briefing_dict["revision_first_seen"]} .. {briefing_dict["revision_last_seen"]}）')

    if briefing_dict['stale_days'] is not None and briefing_dict['stale_days'] > 30:
        lines_list.append(f'*Warning*: 该 flow 已 {briefing_dict["stale_days"]} 天未被观测到，'
                          '结构可能已经变更（用 history 查看版本演进）。')

    lines_list.append('')
    lines_list.append(f'## 统计窗口 {briefing_dict["stats_window"]}：'
                      f'跑了 {briefing_dict["jobs"]:,} 次，{briefing_dict["users"]} 个用户，'
                      f'失败率 {briefing_dict["fail_rate"]}%；'
                      f'历史累计 {briefing_dict["cum_jobs"]:,} 次 / {briefing_dict["cum_users"]} 个用户')
    lines_list.append(f'   环节 {briefing_dict["stage"]}，资产级别 {briefing_dict["scope"]}，'
                      f'首次 {briefing_dict["first_seen"]}，最近 {briefing_dict["last_seen"]}')

    if briefing_dict['cum_jobs'] < briefing_dict['jobs']:
        lines_list.append('*Warning*: 历史累计低于统计窗口，通常是 scope 规则变更后未对完整窗口'
                          '执行 recompute；建议运行 `jobmine_build --days <历史天数>`。')

    lines_list.append('')

    if briefing_dict['projects']:
        lines_list.append('## 项目分布（统计窗口）')

        for item in briefing_dict['projects']:
            lines_list.append(f'    {item["project"]:16s} {item["jobs"]:7d} 次,'
                              f' {item["users"]} 个用户, 最近 {item["last_seen"]}')

        lines_list.append('')

    if briefing_dict.get('entries'):
        lines_list.append('## 运行上下文（在哪个目录、跑什么入口）')

        for item in briefing_dict['entries']:
            target = f' target={item["entry_target"]}' if item['entry_target'] else ''
            path = item['entry_path'] or '(入口未解析)'
            lines_list.append(f'    [{item["entry_type"]:6s}] {head_path(item["cwd"])}'
                              f'  -> {path}{target}  (样本日 {item["jobs"]} 次)')

        lines_list.append('')

    if briefing_dict.get('tool_versions') or briefing_dict.get('environment'):
        lines_list.append('## 环境与工具版本')

        if briefing_dict.get('tool_versions'):
            # Most-used first, with the job count: a flow often spans several
            # versions and the share is the point.
            ordered_list = sorted(briefing_dict['tool_versions'],
                                  key=lambda item: -(item.get('jobs') or 0))
            lines_list.append('    ' + ', '.join(
                f'{item["tool"]}={item["version"] or "?"}({item.get("jobs") or 0})'
                for item in ordered_list[:10]))

        for item in briefing_dict.get('environment', [])[:12]:
            lines_list.append(f'    {item["name"]}={item["value"]}')

        lines_list.append('')

    if briefing_dict.get('resource_stats'):
        lines_list.append('## 资源建议（基于历史实际用量）')

        for item in briefing_dict['resource_stats']:
            mem = f'{item["mem_p50"]:.0f}/{item["mem_p95"]:.0f}MB' \
                if item['mem_p50'] is not None else 'n/a'
            runtime = f'{item["runtime_p50"]:.0f}/{item["runtime_p95"]:.0f}s' \
                if item['runtime_p50'] is not None else 'n/a'
            lines_list.append(f'    queue={item["queue"]:12s} n={item["samples"]:6d}'
                              f'  mem p50/p95={mem}  runtime p50/p95={runtime}')

        lines_list.append('')

    if briefing_dict.get('stage_distribution') or briefing_dict.get('outcomes'):
        lines_list.append('## stage / outcome 分布')

        if briefing_dict.get('stage_distribution'):
            lines_list.append('    stage: ' + ', '.join(
                f'{item["stage"]}({item["jobs"]},{item["confidence"]})'
                for item in briefing_dict['stage_distribution']))

        if briefing_dict.get('outcomes'):
            lines_list.append('    outcome: ' + ', '.join(
                f'{item["outcome"]}({item["jobs"]})' for item in briefing_dict['outcomes']))

        lines_list.append('')

    if briefing_dict.get('revision_changes'):
        lines_list.append('## 本版本相对上一版本的变更')

        for item in briefing_dict['revision_changes'][:12]:
            lines_list.append(f'    {item["kind"]:8s} {item["name"]}:'
                              f' {str(item["old"])[:40]} -> {str(item["new"])[:40]}')

        lines_list.append('')

    lines_list.append('## 怎么提交（历史验证过的入口命令与参数取值域）')
    lines_list.append(f'    {briefing_dict["entry_command"][:160]}')

    for item in briefing_dict['param_domains']:
        most_common = str(item['most_common'])[:50]
        lines_list.append(f'    {item["param"]:12s} {item["values"]:5d} 种取值, 最常用: {most_common}')

    lines_list.append('')

    lines_list.append('## 资源画像（提交命令怎么写）')

    for item in briefing_dict['resources']:
        # avg_mem_mb is the median of actual max_mem samples (stats.py), not
        # the requested rusage: label it as usage, never as "申请".
        avg_used = 'n/a' if item['avg_rusage_mem_mb'] is None else f'{item["avg_rusage_mem_mb"]}'

        lines_list.append(f'    queue={item["queue"]:12s} {item["jobs"]:6d} 次,'
                          f' 实际用量中位数 {avg_used}MB, 历史实用峰值 {item["peak_used_mem_mb"]}MB')

    lines_list.append('')

    lines_list.append('## 流程步骤（历史解构，每步带出处）')

    for item in briefing_dict['steps']:
        tool = f' [{item["tool"]}]' if item['tool'] else ''
        lines_list.append(f'    {item["seq"]}. {item["step"]}{tool}')

    lines_list.append('')

    lines_list.append('## 方法学资产（改前先看 scope）')

    for item in briefing_dict.get('sessions') or []:
        groups_text = ', '.join(f'{key}={value}' for key, value in
                                list(item['groups'].items())[:5])
        lines_list.append(f"  session: {item['session']}  jobs={item['jobs']}"
                          f"  parallel={item['parallel']}  [{groups_text}]")

        if item.get('dispatch_params'):
            lines_list.append(f"    dispatch: {item['dispatch_params'][:140]}")

        if item.get('tools'):
            tools_text = ', '.join(f'{tool}x{count}' for tool, count
                                   in list(item['tools'].items())[:6])
            lines_list.append(f'    tools: {tools_text}')

        for job in (item.get('session_jobs') or [])[:5]:
            log_hint = f"  log={job['log_hint'][-60:]}" if job.get('log_hint') else ''
            outcome = (f"  outcome={job['outcome']}"
                       f"(exit={job['exit_code'] or '-'})" if job.get('outcome') else '')
            lines_list.append(f"    - {job['cmd_type']}/{job['tool'] or '-'}"
                              f"  {job['name'][-70:]}{outcome}{log_hint}")

    for item in briefing_dict['methodology_files']:
        link_suffix = f' -> {item["real_path"]}' if item.get('real_path') else ''
        lines_list.append(f'    [{item["scope"]:8s}] {head_path(item["path"], 72)}{link_suffix}'
                          f' ({item["lines"]} 行, {item["shared_by_flows"]} 个 flow 共享)')

        # The opening lines are what makes a file identifiable: a 6858-line
        # tests.mk is otherwise just a name. Capped so one asset cannot
        # dominate the briefing.
        for line in (item.get('excerpt') or '').splitlines()[:6]:
            if line.strip():
                lines_list.append(f'        | {line[:100]}')

    if briefing_dict['configs']:
        lines_list.append('')
        lines_list.append('## 配置文件')

        for item in briefing_dict['configs']:
            link_suffix = f' -> {item["real_path"]}' if item.get('real_path') else ''
            lines_list.append(f'    [{item["kind"]}] {head_path(item["path"], 72)}{link_suffix}')
    else:
        # An empty section reads as "this flow has no configuration"; say that
        # it means "no config carrier was found", which is a different fact.
        lines_list.append('')
        lines_list.append('## 配置文件')
        lines_list.append('    （未识别到配置载体：cwd 及其一级子目录下无 .tcl/.cfg/.mk 引用）')

    lines_list.append('')
    lines_list.append('## 已知失败模式（跑之前的风险预期）')

    if briefing_dict['failure_modes']:
        for item in briefing_dict['failure_modes']:
            lines_list.append(f'    {item["group"] or "(flow级)"}/{item["case"] or "-"}:'
                              f' {item["fails"]}/{item["jobs"]} 失败 ({item["fail_rate"]}%),'
                              f' 签名 {item["signature"]}')

            if item['log_excerpt']:
                lines_list.append(f'      典型错误: {item["log_excerpt"][:120]}')
    else:
        lines_list.append('    （知识库中暂无该 flow 的失败记录）')

    if briefing_dict['active_users']:
        lines_list.append('')
        lines_list.append('## 最近谁在跑（卡住了找谁）')
        lines_list.append('    ' + ', '.join(f'{item["user"]}({item["jobs"]})'
                                             for item in briefing_dict['active_users'][:6]))

    if briefing_dict['resolution_status'] != 'resolved':
        lines_list.append('')
        lines_list.append(f'*Warning*: 解构状态 {briefing_dict["resolution_status"]}，'
                          '部分结构信息不可用（cwd 不可达或文件无权限）。')

    return '\n'.join(lines_list)


def render_history(rows_list, flow_key, impact_dict=None):
    """Render the revision timeline, collapsing consecutive identical structures.

    impact_dict (revision -> {jobs, fails, fail_rate}) appends the failure
    rate observed while each revision was in effect, so a change's result is
    visible next to the change itself.
    """

    lines_list = [f'# 版本演进: {flow_key}', '']
    entries = []
    seen_hashes = {}

    for row in rows_list:
        revision, struct_hash, first_seen, last_seen, changed_steps, changed_vars, \
            changed_configs, is_current = row[:8]
        change_origin = row[8] if len(row) > 8 else ''
        # Consecutive same-hash revisions are env/profile changes (a pure
        # structure change always yields a new hash), so keep them visible
        # instead of folding their origin and impact into the first one.
        if (entries and struct_hash == entries[-1]['hash']
                and change_origin == entries[-1].get('change_origin', '')
                and change_origin not in ('env_change', 'profile_change')):
            entries[-1]['last_seen'] = last_seen
            entries[-1]['is_current'] = entries[-1]['is_current'] or is_current
            entries[-1].setdefault('folded', []).append(revision)
            continue

        note = f'  [same structure as revision {seen_hashes[struct_hash]}]' \
            if struct_hash in seen_hashes else ''
        entries.append({'revision': revision, 'hash': struct_hash,
                        'first_seen': first_seen, 'last_seen': last_seen,
                        'changed_steps': changed_steps, 'changed_vars': changed_vars,
                        'changed_configs': changed_configs, 'is_current': is_current,
                        'change_origin': change_origin, 'note': note})
        seen_hashes.setdefault(struct_hash, revision)

    for entry in entries:
        mark = '  <- current' if entry['is_current'] else ''
        revision_list = [entry['revision']] + entry.get('folded', [])
        jobs = sum((impact_dict or {}).get(item, {}).get('jobs', 0) or 0
                   for item in revision_list)
        fails = sum((impact_dict or {}).get(item, {}).get('fails', 0) or 0
                    for item in revision_list)
        impact_text = ''

        if jobs:
            impact_text = f'  失败率 {round(100 * fails / jobs, 2)}% ({fails}/{jobs})'

        origin_text = f'  [{entry["change_origin"]}]' if entry.get('change_origin') else ''
        lines_list.append(f'  revision {entry["revision"]:<3d} {entry["hash"]}'
                          f'  {entry["first_seen"]} .. {entry["last_seen"]}'
                          f'  Δsteps={entry["changed_steps"]} Δvars={entry["changed_vars"]}'
                          f' Δconfigs={entry["changed_configs"]}{impact_text}'
                          f'{origin_text}{mark}{entry["note"]}')

    return '\n'.join(lines_list)


def briefing(root, cluster, keyword, text_output=True, revision=None, at_date=None,
             include_dormant=False):
    """Find flows by keyword and render their briefings."""

    found_list = find_flows(root, cluster, keyword, include_dormant=include_dormant)
    results_list = []

    for row in found_list:
        briefing_dict = collect_briefing(root, cluster, row[0], revision, at_date)

        if briefing_dict:
            results_list.append(briefing_dict)

    # JSON consumers collect across clusters and emit one document; printing
    # here would concatenate several JSON arrays into invalid output.
    if text_output:
        for briefing_dict in results_list:
            print(render_text(briefing_dict, cluster))
            print()

    return results_list
