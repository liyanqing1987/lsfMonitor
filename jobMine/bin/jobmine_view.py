# -*- coding: utf-8 -*-
################################
# File Name   : jobmine_view.py
# Author      : liyanqing.1987
# Created On  : 2026-11-01
# Description : jobMine read entry - query flows, jobs, and user sessions.
#               Never writes the knowledge store.
################################

import argparse
import json
import os
import re
import sys

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LSFMONITOR_INSTALL_PATH = os.environ.get('LSFMONITOR_INSTALL_PATH') or os.path.dirname(JOBMINE_ROOT)
BIN_ROOT = os.path.dirname(os.path.abspath(__file__))

os.environ['LSFMONITOR_INSTALL_PATH'] = LSFMONITOR_INSTALL_PATH
sys.path.insert(0, LSFMONITOR_INSTALL_PATH)
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, BIN_ROOT)

from engine import (briefing, jobmine_core as core, persona as persona_engine,  # noqa: E402
                    source, storage, util)

SHOW_SECTIONS = ('overview', 'template', 'resource', 'history', 'steps', 'params',
                 'trend', 'recovery')

FAILURE_COLUMNS = ('flow_key', 'group_name', 'case_name', 'signature', 'jobs', 'fails',
                   'fail_rate', 'outcome', 'log_excerpt', 'artifact_path', 'sample_jobs')
RECOVERY_COLUMNS = ('failure_signature', 'action_type', 'action_detail', 'attempts',
                    'successes', 'confidence', 'sample_jobs')


def rows_as_dicts(columns, rows_list):
    """Name SQLite tuples so JSON consumers never guess column positions."""

    return [dict(zip(columns, row)) for row in rows_list]


def add_common_options(parser):
    """Allow the shared options after the subcommand as well."""

    parser.add_argument('--json', action='store_true', default=argparse.SUPPRESS,
                        help='以 JSON 输出')
    parser.add_argument('--db-root', default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    parser.add_argument('--profile', default=argparse.SUPPRESS, help=argparse.SUPPRESS)


def parse_args(argv=None):
    """Parse the read-only query interface."""

    parser = argparse.ArgumentParser(
        prog='jobmine_view',
        description="""
jobmine_view — 查询 jobMine 知识库（只读）

列出或搜索 flow、查看 flow 详情、诊断作业或 flow、查看用户画像与工作片段。
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例：

  jobmine_view list                         # 列出 flow
  jobmine_view list sim                     # 按关键字搜索 flow
  jobmine_view show "make sim_run"          # 查看 flow 概览
  jobmine_view show "make sim_run" steps    # 查看步骤链
  jobmine_view diagnose 12345678            # 诊断指定作业
  jobmine_view user liyanqing.1987 --episodes   # 用户画像 + 工作片段
  jobmine_view wrappers                     # 查看疑似分发壳候选

  jobmine_view --json list                  # JSON 输出
""",
    )
    parser.add_argument('--db-root', default='', help=argparse.SUPPRESS)
    parser.add_argument('--profile', default='', help=argparse.SUPPRESS)
    parser.add_argument('--json', action='store_true', default=False, help='以 JSON 输出')
    sub_parsers = parser.add_subparsers(dest='command', required=True)

    parser_list = sub_parsers.add_parser('list', help='列出或搜索 flow')
    add_common_options(parser_list)
    parser_list.add_argument('keyword', nargs='?', default='', help='flow 关键字')
    parser_list.add_argument('--project', default='', help=argparse.SUPPRESS)
    parser_list.add_argument('--stage', default='', help=argparse.SUPPRESS)
    parser_list.add_argument('--user', default='', help=argparse.SUPPRESS)
    parser_list.add_argument('--limit', type=int, default=50, help=argparse.SUPPRESS)
    parser_list.add_argument('--no-dispatch', action='store_true', help='只显示真实负载，隐藏分发壳 flow')
    parser_list.add_argument('--include-pending', action='store_true', help='同时检索观察区中重复出现的 flow（排除一次性脚本）')

    parser_show = sub_parsers.add_parser('show', help='查看单个 flow')
    add_common_options(parser_show)
    parser_show.add_argument('flow', help='flow 关键字或 flow_key')
    parser_show.add_argument('section', nargs='?', default='overview', choices=SHOW_SECTIONS,
                             help='overview（默认）、template、resource、history、steps、params、'
                                  'trend（按天趋势）、recovery（失败后的实际改动）')

    parser_diagnose = sub_parsers.add_parser('diagnose', help='诊断作业或 flow')
    add_common_options(parser_diagnose)
    parser_diagnose.add_argument('target', help='作业 ID 或 flow 关键字')

    parser_user = sub_parsers.add_parser('user', help='查看用户画像或工作片段')
    add_common_options(parser_user)
    parser_user.add_argument('name', nargs='?', default='', help='用户名（默认：当前用户）')
    parser_user.add_argument('--episodes', action='store_true', default=False,
                             help='同时列出工作片段')

    parser_wrappers = sub_parsers.add_parser('wrappers', help='列出疑似分发壳候选')
    add_common_options(parser_wrappers)
    parser_wrappers.add_argument('--limit', type=int, default=20, help='最多显示多少条')

    return parser.parse_args(argv)


def base_namespace(args, config):
    """Fill the attributes shared by the core handlers."""

    namespace = argparse.Namespace(**vars(args))
    namespace.db_root = args.db_root or os.environ.get('JOBMINE_DB_ROOT', '')
    namespace.cluster = ''
    namespace.profile = (args.profile or os.environ.get('JOBMINE_PROFILE')
                         or getattr(config, 'profile', '') or '')
    namespace.date = ''
    namespace.days = 1
    namespace.window = None
    namespace.force = False
    namespace.out = ''
    namespace.cwd = ''

    return namespace


def cluster_list(args, config, root):
    """Resolve the clusters visible to this instance."""

    return core.resolve_clusters(args, root)


def show_params(root, clusters_list, flow, as_json):
    """Print the parameter domain of one flow from the knowledge store."""

    output_list = core.flow_params(root, clusters_list, flow)
    output_dict = {item['flow_key']: item['params'] for item in output_list}

    if as_json:
        print(json.dumps(output_dict, ensure_ascii=False, indent=2, default=str))

        return 0

    for item in output_list:
        print(f"# {item['flow_key']}  ({item['cluster']})")

        for param in item['params'][:20]:
            print(f"    {param['param']:24s} {str(param['value'])[:60]:60s} {param['count']}")

    return 0


def show_trend(root, clusters_list, flow, as_json):
    """Print one flow's per-day job/fail series."""

    output_list = core.flow_trend(root, clusters_list, flow)
    output_dict = {item['flow_key']: item['days'] for item in output_list}

    if as_json:
        print(json.dumps(output_dict, ensure_ascii=False, indent=2, default=str))

        return 0

    if not output_list:
        print(f'*Warning*: no daily series for "{flow}"; run jobmine_build to fill'
              ' flow_day, or the flow may be outside the stats window.', file=sys.stderr)

        return 0

    for item in output_list:
        print(f"# {item['flow_key']}  ({item['cluster']})  按天统计")

        for day in item['days']:
            rate = f"{day['fails'] / day['jobs'] * 100:.2f}%" if day['jobs'] else '-'
            print(f"    {day['date']}  jobs={day['jobs']:8d}  users={day['users']:5d}"
                  f"  fails={day['fails']:7d}  rate={rate:>7s}")

    return 0


def show_recovery(root, clusters_list, flow, as_json):
    """Print the raw failure→next-action edges of one flow."""

    output_list = core.flow_recovery(root, clusters_list, flow)
    output_dict = {item['flow_key']: item['edges'] for item in output_list}

    if as_json:
        print(json.dumps(output_dict, ensure_ascii=False, indent=2, default=str))

        return 0

    if not output_list:
        print(f'*Warning*: no recovery edges for "{flow}"; only flows with mined'
              ' episodes have them.', file=sys.stderr)

        return 0

    for item in output_list:
        summary = ', '.join(f'{relation} {count}' for relation, count in item['counts'].items())
        print(f"# {item['flow_key']}  ({item['cluster']})  失败后的实际改动"
              f"（显示 {len(item['edges'])} 条；全量: {summary}）")

        for edge in item['edges']:
            print(f"    {edge['date']}  {edge['user']:18s} {edge['relation']:14s}"
                  f" {edge['from_job']} -> {edge['to_job']}")

            if edge['detail']:
                print(f"        {edge['detail'][:160]}")

    return 0


def freshness(root, cluster):
    """Describe how old the derived views are and which windows built them."""

    return core.freshness(root, cluster)


def print_freshness(summary_dict):
    """Print one freshness block, or nothing when the store has no metadata."""

    if not summary_dict.get('generated_at'):
        print('  data: (knowledge store has no build timestamp)')

        return

    lag_text = ('unknown' if summary_dict['data_lag_days'] is None
                else f"{summary_dict['data_lag_days']} 天前")
    print(f"  data: built {summary_dict['generated_at']} ({lag_text})")
    print(f"    stats window    : {summary_dict['stats_window_days'] or '?'} 天"
          f" ({summary_dict['stats_start'] or '?'}..{summary_dict['stats_end'] or '?'})")
    print(f"    rootcause window: {summary_dict['rootcause_window_days'] or '?'} 天"
          f" ({summary_dict['rootcause_start'] or '?'}..{summary_dict['rootcause_end'] or '?'})")


def diagnose_flow(root, clusters_list, flow, as_json):
    """Show failure hotspots and recovery actions of one flow."""

    output_list = []

    for cluster in clusters_list:
        case_db = os.path.join(storage.store_dir(root, cluster), 'case.db')
        flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
        # Resolve the keyword the same way `show` does, so a bare "simv" and a
        # real flow_key both work. Scope variants ("cmd:simv @ soc_verif") are
        # dropped here: the prefix range query below already folds them in, so
        # keeping them would query the same rows once per variant.
        resolved_list = [row[0] for row in briefing.find_flows(root, cluster, flow)]
        # Keep the requested key in the query set even when find_flows drops
        # it (dormant flows are filtered out), so a dormant flow still reports
        # its own history instead of silently resolving to a sibling flow.
        if briefing.read_rows(flow_db, 'SELECT 1 FROM flow WHERE flow_key = ? LIMIT 1', (flow,)):
            resolved_list = list(dict.fromkeys(resolved_list + [flow]))

        flow_keys_list = [key for key in resolved_list if ' @ ' not in key] or resolved_list

        cases_list = []
        recovery_list = []

        for flow_key in flow_keys_list:
            # failure_case keeps one row per (flow, group, case, day); collapse the
            # days first, then take the top 20 by failure count. Limiting before
            # merging would drop the older days of a case split across the boundary.
            case_raw = rows_as_dicts(FAILURE_COLUMNS, briefing.read_rows(
                case_db, 'SELECT ' + ','.join(FAILURE_COLUMNS) + ' FROM failure_case'
                         ' WHERE flow_key = ? OR (flow_key > ? AND flow_key < ?)'
                         ' ORDER BY last_seen DESC, fails DESC',
                (flow_key, flow_key + ' ', flow_key + ' ￿')))
            cases_list.extend(util.merge_case_dicts(case_raw, FAILURE_COLUMNS))
            recovery_list.extend(rows_as_dicts(RECOVERY_COLUMNS, briefing.read_rows(
                flow_db, 'SELECT ' + ','.join(RECOVERY_COLUMNS) + ' FROM failure_recovery'
                         ' WHERE flow_key = ? OR (flow_key > ? AND flow_key < ?)'
                         ' ORDER BY confidence DESC, attempts DESC LIMIT 20',
                (flow_key, flow_key + ' ', flow_key + ' ￿'))))

        # Each key's rows come out already ranked; re-rank the merged list so the
        # cut below keeps the global top 20 instead of the first key's top 20.
        cases_list.sort(key=lambda row: row['fails'], reverse=True)
        recovery_list.sort(key=lambda row: row['confidence'] or 0.0, reverse=True)
        cases_list = cases_list[:20]
        recovery_list = recovery_list[:20]
        summary_dict = freshness(root, cluster)
        output_list.append({'cluster': cluster, 'flow': flow,
                            'flow_keys': flow_keys_list,
                            'failures': cases_list, 'recovery': recovery_list,
                            'freshness': summary_dict})

        if as_json:
            continue

        print(f'# {flow}  ({cluster})')

        if flow_keys_list != [flow]:
            print(f'  flows: {", ".join(flow_keys_list)}')

        print_freshness(summary_dict)
        print('  failures:')

        for item in cases_list:
            print(f"    {item['group_name']}/{item['case_name']}  jobs={item['jobs']}"
                  f" fails={item['fails']} rate={item['fail_rate']}% outcome={item['outcome']}"
                  f"  {str(item['log_excerpt'])[:80]}")

        print('  recovery:')

        for item in recovery_list:
            print(f"    {item['failure_signature']} -> {item['action_type']}"
                  f" {item['action_detail']}  {item['successes']}/{item['attempts']}"
                  f" confidence={item['confidence']}")

    if as_json:
        print(json.dumps(output_list, ensure_ascii=False, indent=2, default=str))

    return 0


def job_day_db(root, cluster, job):
    """Locate the trace day database of one job, or '' when it is not mined."""

    return core.job_day_db(root, cluster, job)


def effective_params(root, cluster, job):
    """Merge flow defaults, TCL config values, and command-line parameters."""

    return core.effective_params(root, cluster, job)


def diagnose_job(root, clusters_list, job, as_json, args):
    """Show the L0 facts, effective parameters, root cause, and snapshots."""

    profile = core.profile_for(root, clusters_list[0], args) if clusters_list else None
    output_list = core.job_context(root, clusters_list, job, profile)

    if as_json:
        print(json.dumps(output_list, ensure_ascii=False, indent=2, default=str))

    if not output_list:
        # stderr, so it never corrupts the JSON body on stdout
        print(f'*Warning*: job {job} not found in the knowledge store.', file=sys.stderr)

        return 0

    if as_json:
        return 0

    for item in output_list:
        job_dict = item['job']
        print(f"# job {job}  ({item['cluster']})")
        print_freshness(item['freshness'])
        print(f"  {job_dict['user']} / {job_dict['project']} / {job_dict['queue']}"
              f"  outcome={job_dict['outcome']} exit={job_dict['exit_code']}"
              f" term={job_dict['term_signal']}")
        flags_list = [name for name in ('exit_code_unavailable', 'no_log')
                      if job_dict.get(name)]

        if flags_list:
            print(f"  data flags: {', '.join(flags_list)} (data-source limit, not a value)")

        print(f"  cwd: {job_dict['cwd']}")
        print(f"  cmd: {str(job_dict['command'])[:160]}")
        print(f"  flow: {job_dict['flow_key']} revision={job_dict['flow_revision']}")

        if item['params']:
            print('  params:')

            for param in item['params']:
                print(f"    {param['param']:24s} {str(param['value'])[:60]:60s}"
                      f" [{param['source']}]")

        cause_dict = item['root_cause']

        if cause_dict:
            print(f"  root cause: {cause_dict.get('category', '?')}"
                  f" confidence={cause_dict.get('confidence', '?')}"
                  f" evidence={str(cause_dict.get('evidence') or '')[:120]}")

        if item['recovery']:
            print('  recovery (该 flow 历史上失败后的有效恢复动作):')

            for row in item['recovery']:
                print(f"    {row['failure_signature']} -> {row['action_type']}"
                      f" {str(row['action_detail'])[:80]}"
                      f"  {row['successes']}/{row['attempts']}"
                      f" confidence={row['confidence']}")

        if item['snapshots']:
            print('  snapshots:')

            for snap in item['snapshots']:
                print(f"    {snap['kind']}  {snap['path']}  {snap['status']}")

    return 0


def cmd_list(args, profile, config, root):
    """List or search flows."""

    return core.cmd_resolve(args, profile, config)


def cmd_show(args, profile, config, root):
    """Show one flow, optionally focusing on one section."""

    flow = args.flow
    section = args.section

    if section == 'overview':
        args.revision = None
        args.at = ''
        args.include_dormant = False
        return core.cmd_briefing(args, profile, config)

    if section == 'template':
        return core.cmd_template(args, profile, config)

    if section == 'resource':
        args.mem_prediction = True
        return core.cmd_recommend(args, profile, config)

    if section == 'history':
        return core.cmd_history(args, profile, config)

    if section == 'trend':
        return show_trend(root, cluster_list(args, config, root), flow, args.json)

    if section == 'recovery':
        return show_recovery(root, cluster_list(args, config, root), flow, args.json)

    if section == 'steps':
        args.out = ''

        # A blank keyword would be treated as a wildcard by the flow query
        # (find_flows('   ') matches real flows), so reject it before any lookup.
        if not flow.strip():
            print('*Warning*: a flow keyword is required; use jobmine_view list to search.',
                  file=sys.stderr)

            return 0

        stored_list = core.knowledge_steps(root, cluster_list(args, config, root), flow)

        if stored_list:
            if args.json:
                print(json.dumps(stored_list, ensure_ascii=False, indent=2, default=str))
            else:
                for item in stored_list:
                    print(f"# {item['flow_key']}  ({item['cluster']})  [knowledge]")

                    for step in item['steps'][:20]:
                        print(f"    {step['seq']:3d}  {step['step']}"
                              f"  target={step['target'] or '-'}  tool={step['tool'] or '-'}")

            return 0

        # Nothing was mined: distinguish "no such flow" from "flow exists but
        # has no step chain". Both answers come from one flow.db query — there
        # is deliberately no upstream rescan, because re-deconstructing costs
        # a full sweep of the sampling databases (80GB across 30 days here)
        # and cannot produce a chain the mine phase did not already store.
        known = any(briefing.find_flows(root, cluster, flow)
                    for cluster in cluster_list(args, config, root))

        if not known:
            print(f'*Warning*: no flow matches "{flow}" in the knowledge store;'
                  ' use jobmine_view list to search.', file=sys.stderr)
        else:
            print(f'*Warning*: flow "{flow}" has no step chain in the knowledge store'
                  ' (tool-direct flows have none by design; re-mine the days it ran with'
                  ' "jobmine_build --days N --force" if the chain is expected).', file=sys.stderr)

        return 0

    return show_params(root, cluster_list(args, config, root), flow, args.json)


def cmd_diagnose(args, profile, config, root):
    """Diagnose a job (numeric target) or a flow (keyword target)."""

    target = args.target
    clusters_list = cluster_list(args, config, root)

    if re.fullmatch(r'\d+(\[\d+\])?', target):
        return diagnose_job(root, clusters_list, target, args.json, args)

    return diagnose_flow(root, clusters_list, target, args.json)


def user_payload(root, clusters_list, user):
    """Read the cached persona of one user."""

    for cluster in clusters_list:
        candidate = persona_engine.read_persona(root, cluster, user, 7)

        if candidate.get('available'):
            return candidate

    return {}


def episodes_payload(root, clusters_list, user, limit=50):
    """Read one user's work sessions without printing them."""

    return core.episodes(root, clusters_list, user=user, limit=limit)


def cmd_wrappers(args, profile, config, root):
    """List suspicious dispatch-wrapper commands from the last tune report."""

    clusters_list = cluster_list(args, config, root)
    limit = max(int(getattr(args, 'limit', 20) or 20), 1)
    output_dict = core.wrapper_candidates(root, clusters_list, profile, limit)

    if args.json:
        print(json.dumps(output_dict, ensure_ascii=False, indent=2, default=str))
        return 0

    if not output_dict['candidates']:
        print('No wrapper candidates. Run "jobmine_build" first, or no wrapper-like commands were found.')
        return 0

    print('Wrapper candidates (from tune_report.json):')

    for item in output_dict['candidates']:
        tools_list = list((item['payload_tools'] or {}).keys())[:5]
        state = 'configured' if item['configured'] else 'candidate'
        print(f"  [{state}] command={item['command']}  jobs={item['jobs']}"
              f"  users={item['users']}  payload={','.join(tools_list) or '-'}")

    print('\nIf a command is a real dispatch wrapper, add its name to config/profile.site.json:')
    print('  "dispatch_wrapper_names": ["<command>"]')

    return 0


def cmd_user(args, profile, config, root):
    """Show a user profile and optionally the user's work sessions."""

    user = args.name or os.environ.get('USER') or os.environ.get('LOGNAME') or ''
    clusters_list = cluster_list(args, config, root)

    if args.json:
        persona_dict = user_payload(root, clusters_list, user)
        # Accessible queues are live, not cached; attach them so --json matches
        # the text output.
        queues_list = core.persona_live.accessible_queues(user)

        # Only enrich a real persona; an empty payload must stay {} so consumers
        # can still tell "no cache" from "has data".
        if queues_list and persona_dict.get('available'):
            persona_dict = dict(persona_dict, accessible_queues=queues_list)

        output_dict = {'persona': persona_dict}

        if args.episodes:
            output_dict['episodes'] = episodes_payload(root, clusters_list, user)

        print(json.dumps(output_dict, ensure_ascii=False, indent=2, default=str))

        return 0

    args.user = user
    args.build = False
    args.window = 30
    args.max_age_days = 7
    args.brief = True
    result = core.cmd_persona(args, profile, config)

    if args.episodes:
        args.rebuild = False
        args.project = ''
        args.limit = 50
        core.cmd_episodes(args, profile, config)

        return 0

    return result


def main(argv=None):
    """Entry point."""

    args = parse_args(argv)
    config = core.load_jobmine_config()
    args = base_namespace(args, config)
    root = core.resolve_root(args, config)

    clusters_list = core.resolve_clusters(args, root)

    # Building markers live per cluster; when the current cluster cannot be
    # resolved, scan every cluster directory so the warning is not silently
    # dropped (the pre-cluster-scope check always warned).
    building_clusters = clusters_list or source.list_clusters(root)

    for cluster in building_clusters:
        if storage.is_building(root, cluster):
            print(f'*Warning*: knowledge store of cluster {cluster} is being rebuilt by'
                  ' "jobmine_build"; derived statistics may come from the previous'
                  ' completed build.', file=sys.stderr)

    # F21084: an unresolvable cluster is a failure, not an empty store —
    # without this guard every subcommand exits 0 with empty output and
    # scripts/AI answer "no such flow" instead of "cluster unresolvable".
    # jobmine_build (return 1) and jobmine_mcp (raise) already treat it as
    # an error. Checked AFTER the building scan above so that warning keeps
    # firing even on this path.
    if not clusters_list:
        print('*Error*: cannot determine the current cluster; ensure "lsid" reports'
              ' a cluster present under the data root, or keep exactly one cluster'
              ' directory there.', file=sys.stderr)
        return 1

    args.cluster = clusters_list[0] if clusters_list else ''
    profile = core.profile_for(root, args.cluster, args)

    # Check once here rather than inside each handler: commands that read
    # derived rows (diagnose, list) never touch the paths that used to run
    # this check, yet they are exactly the ones whose verdicts a口径 change
    # would silently distort.
    for cluster in clusters_list:
        storage.ensure_schema(root, cluster, migrate=False)

    handlers = {'list': cmd_list, 'show': cmd_show, 'diagnose': cmd_diagnose,
                'user': cmd_user, 'wrappers': cmd_wrappers}

    try:
        return handlers[args.command](args, profile, config, root)
    finally:
        core.briefing.close_connections()


if __name__ == '__main__':
    sys.exit(main())
