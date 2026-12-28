# -*- coding: utf-8 -*-
################################
# File Name   : persona.py
# Author      : liyanqing.1987
# Created On  : 2026-10-30
# Description : Per-user behavioral persona, built offline and read at ICMate
#               startup from one small JSON file instead of scanning the NFS
#               store
################################

import collections
import datetime
import json
import os
import re
import sqlite3

from . import storage
from .profile import Profile
from .util import NOISE_PREFIXES, window_bounds


PERSONA_SCHEMA = 'jobmine.persona.v1'
PERSONA_DIR = 'persona'
USER_PATTERN = re.compile(r'[A-Za-z0-9._-]+')
META_NAME = '_meta.json'
LOCK_NAME = '_build.lock'
LOCK_STALE_SECONDS = 3600

DEFAULT_WINDOW_DAYS = 30
DEFAULT_MAX_AGE_DAYS = 7
TOP_FLOWS = 10
TOP_PROJECTS = 5
TOP_WORKDIRS = 5

MIN_EVIDENCE_DAYS = 10
HIGH_SHARE = 0.6
MEDIUM_SHARE = 0.4

SERVICE_NAME_PATTERN = re.compile(
    r'(jenkins|regression|admin|robot|daemon|(^|_)bot($|_)|(^|_)ci($|_))', re.IGNORECASE)
SERVICE_STAGE_SHARE = 0.95
SERVICE_FLOW_SHARE = 0.90
SERVICE_SCRATCH_SHARE = 0.80

SKIP_PROJECTS = ('default',)


def persona_dir(root, cluster):
    """Return the persona cache directory of one cluster."""

    if cluster and not storage.valid_cluster_name(cluster):
        return ''

    return os.path.join(storage.store_dir(root, cluster), PERSONA_DIR)


def persona_path(root, cluster, user):
    """Return the cache file path of one user, or '' for an unsafe name."""

    if not USER_PATTERN.fullmatch(user or ''):
        return ''

    directory = persona_dir(root, cluster)

    if not directory:
        return ''

    return os.path.join(directory, f'{user}.json')


def window_dates(days, end_date=''):
    """Deprecated: use util.window_bounds, which anchors to mined dates.

    Kept only so an out-of-tree caller importing it does not break; build_all
    no longer uses it.
    """

    end = datetime.datetime.strptime(end_date, '%Y%m%d').date() if end_date \
        else datetime.date.today()

    start = end - datetime.timedelta(days=max(int(days) - 1, 0))

    return start.strftime('%Y%m%d'), end.strftime('%Y%m%d')


def user_workdir(cwd, user):
    """Return the part of a working directory that belongs to one user.

    Shared or borrowed directories (another user's tree, a regression area)
    return '' so the persona never reports a colleague's path as the user's
    workspace.
    """

    if not cwd or not user:
        return ''

    parts_list = cwd.split('/')

    for index, part in enumerate(parts_list):
        if part == user:
            return '/'.join(parts_list[:index + 1])

    return ''


def acquire_lock(base_dir):
    """Create the build lock, returning the path on success and '' on contention."""

    os.makedirs(base_dir, exist_ok=True)
    path = os.path.join(base_dir, LOCK_NAME)

    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(descriptor)
        return path
    except FileExistsError:
        pass

    try:
        age = datetime.datetime.now().timestamp() - os.path.getmtime(path)
    except OSError:
        return ''

    if age < LOCK_STALE_SECONDS:
        return ''

    try:
        os.unlink(path)
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(descriptor)
        return path
    except OSError:
        return ''


def release_lock(path):
    """Remove the build lock, ignoring a missing file."""

    try:
        os.unlink(path)
    except OSError:
        pass


def write_json_atomic(path, payload):
    """Write a JSON file through a temporary name so readers never see a partial file."""

    temporary_path = f'{path}.tmp.{os.getpid()}'

    with open(temporary_path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)

    os.replace(temporary_path, path)


def load_sources(flow_db, start_date, end_date, scratch_tokens=None):
    """Read the knowledge store once and bucket everything by user.

    Every query is a full scan done once; per-user point queries measured about
    one second each on the real 4.8 GB store, so bucketing is far cheaper.
    """

    connection = storage.connect_ro(flow_db)
    flow_dict = {}
    project_dict = {}
    resource_dict = {}
    user_flows_dict = collections.defaultdict(dict)
    user_episode_dict = collections.defaultdict(
        lambda: {'cwd_counter': collections.Counter(), 'jobs': 0,
                 'scratch_jobs': 0, 'last_date': ''})

    try:
        # entry_command drives tool inference; a store that predates the column
        # (or a minimal test fixture) still loads, just without tool history.
        flow_columns = {row[1] for row in connection.execute('PRAGMA table_info(flow)')}
        command_expr = 'entry_command' if 'entry_command' in flow_columns else "''"
        jobs_expr = 'jobs' if 'jobs' in flow_columns else '0'

        for flow_key, stage, fail_rate, entry_command, jobs in connection.execute(
                f'SELECT flow_key, stage, fail_rate, {command_expr}, {jobs_expr} FROM flow'):
            flow_dict[flow_key] = {'stage': stage or 'unknown', 'fail_rate': fail_rate,
                                   'entry_command': entry_command or '', 'jobs': jobs or 0}

        for flow_key, project, jobs in connection.execute(
                'SELECT flow_key, project, jobs FROM flow_project ORDER BY flow_key, jobs DESC'):
            project_dict.setdefault(flow_key, project)

        for flow_key, queue, mem_p50, mem_p95, runtime_p95 in connection.execute(
                'SELECT flow_key, queue, mem_p50, mem_p95, runtime_p95'
                ' FROM flow_resource_stat ORDER BY flow_key, samples DESC'):
            resource_dict.setdefault(flow_key, {'queue': queue, 'mem_p50': mem_p50,
                                                'mem_p95': mem_p95, 'runtime_p95': runtime_p95})

        for user, flow_key, date in connection.execute(
                'SELECT user, flow_key, date FROM flow_day_user'
                ' WHERE date >= ? AND date <= ?', (start_date, end_date)):
            user_flows_dict[user].setdefault(flow_key, set()).add(date)

        for user, cwd, date, jobs in connection.execute(
                'SELECT user, cwd, date, jobs FROM episode'
                ' WHERE date >= ? AND date <= ?', (start_date, end_date)):
            # Annotated: the defaultdict factory's dict shape is otherwise
            # inferred as a Counter|int|str union by pyright.
            entry: dict = user_episode_dict[user]
            jobs = int(jobs or 0)
            entry['jobs'] += jobs
            entry['last_date'] = max(entry['last_date'], date or '')

            root_dir = user_workdir(cwd or '', user)

            if root_dir:
                entry['cwd_counter'][root_dir] += jobs

            tokens = scratch_tokens if scratch_tokens is not None else ('/scratch',)

            if any(token and (cwd or '').startswith(token) for token in tokens):
                entry['scratch_jobs'] += jobs

    finally:
        connection.close()

    return flow_dict, project_dict, resource_dict, user_flows_dict, user_episode_dict


# Command tokens that are wrappers/shells, never an application. Kept short on
# purpose: the goal is what tool the user actually drives, not every program.
# Wrappers whose next token IS the real command: skip past them.
_SHELL_WRAPPERS = frozenset({
    'bash', 'sh', 'csh', 'tcsh', 'ksh', 'zsh', 'python', 'python3', 'perl', 'ruby',
    'nohup', 'time', 'env', 'exec', 'nice', 'stdbuf', 'timeout', 'taskset',
})
# Wrapper flags whose value is the NEXT token ("env -u NAME", "bash -o OPT").
# Bundled flags such as "-lc" carry the command inline and are not listed.
_WRAPPER_VALUE_FLAGS = frozenset({
    '-u', '--unset', '-o', '-n', '-C', '--chdir', '-s', '--split-string',
    '--rcfile', '--init-file', '--io', '--output', '--adjustment',
})
# Interpreters whose -c/-e payload is source code, not an application.
_CODE_INTERPRETERS = frozenset({'python', 'python3', 'perl', 'ruby'})
# Heads that end the search: what follows is a path/module/argument, not a tool.
_NON_TOOL_HEADS = frozenset({
    'make', 'gmake', 'cd', 'source', 'export', 'setenv', 'module', 'run',
    'bsub', 'qsub', 'sbatch', 'wait',
})
# Kept in sync with profile.json script_extensions: this module is
# vocabulary-free on purpose (no profile dependency), but the notion of "a
# script, not a tool" must not drift from the one skeleton() uses.
_SCRIPT_SUFFIXES = ('.sh', '.bash', '.csh', '.tcsh', '.ksh', '.zsh',
                    '.py', '.pl', '.rb', '.tcl')
# Data/config inputs are never the application; their presence means we ran
# past the real command into its arguments.
_NON_TOOL_SUFFIXES = ('.cfg', '.conf', '.mk', '.f', '.txt', '.log', '.json', '.yaml',
                      '.yml', '.db', '.csv', '.v', '.sv', '.vh', '.svh', '.lib', '.scs')


def infer_tools(flow_dates_dict, flow_dict, top=5):
    """Rank the applications a user drives, from flow entry commands/keys.

    Vocabulary-free on purpose: the flow key's command head (or the first real
    executable token of the entry command) is the tool. This covers tools that
    are not in profile.stage_tools (indago/verisium/imc/...) and works the same
    on any scheduler, because it only reads the mined flow data.
    """

    tool_days = collections.defaultdict(set)
    tool_jobs = collections.Counter()

    for flow_key, dates_set in flow_dates_dict.items():
        tool = _tool_of_flow(flow_key, flow_dict.get(flow_key) or {})

        if not tool:
            continue

        tool_days[tool] |= dates_set
        tool_jobs[tool] += flow_dict.get(flow_key, {}).get('jobs') or 0

    ranked = sorted(tool_days.items(), key=lambda pair: (-len(pair[1]), -tool_jobs[pair[0]],
                                                         pair[0]))

    return [{'tool': tool, 'days': len(dates_set), 'jobs': tool_jobs[tool]}
            for tool, dates_set in ranked[:top]]


def _tool_of_flow(flow_key, flow_entry):
    """Return the application name of one flow, or '' when none is evident."""

    key = flow_key or ''

    if key.startswith('cmd:'):
        head = key[len('cmd:'):].split(' ', 1)[0].strip()

        if head and head.lower() not in _NON_TOOL_HEADS \
                and not head.startswith(('.', '/')) and not head.endswith(_SCRIPT_SUFFIXES):
            return head

        # "cmd:make" is the build tool itself, not a wrapper to look past.
        return head if head.lower() in ('make', 'gmake') else ''

    if key.startswith('make '):
        return 'make'

    # script:xxx / other: fall back to the entry command. Split on shell
    # operators so "cd work && innovus" still yields innovus, then scan each
    # segment for its tool; a segment that is a script/config invocation has no
    # tool and is skipped instead of terminating the whole search.
    command = (flow_entry or {}).get('entry_command') or ''

    for segment in re.split(r'[;|&\n]+', command.strip()):
        tool = _tool_of_segment(segment)

        if tool:
            return tool

    return ''


def _tool_of_segment(segment):
    """Return the application of one shell segment, or ''."""

    # Drop a leading "cd ... "/"module ..."/"source ..." setup step: its payload
    # is a path/module, not the tool; the real command is the next segment.
    setup_heads = ('cd ', 'module ', 'source ', 'export ', 'setenv ', '. ')
    text = segment.strip()

    for head in setup_heads:
        if text.startswith(head):
            return ''

    after_wrapper = False
    wrapper_head = ''
    skip_value = False

    for token in text.split():
        if not token or token.startswith(('$', '+', '=')) or '=' in token:
            continue

        base = os.path.basename(token.replace('\\', '')).strip().strip('\'"')

        if skip_value and not base.startswith('-'):
            # The value of the previous wrapper flag ("env -u NAME", "bash -o OPT").
            skip_value = False
            continue

        if after_wrapper and base.startswith('-'):
            # Interpreters pinned to inline source ("python3 -c ...", "perl -e ...")
            # drive no application; stop instead of reading the code as a tool.
            if base in ('-c', '-e') and wrapper_head in _CODE_INTERPRETERS:
                return ''

            # Wrapper flags: "bash -lc ...", "python3 -u ...", "env -i ...".
            # Only flags in _WRAPPER_VALUE_FLAGS consume the next token; a
            # bundled "-lc" or a valueless "-i" must leave the next token alone.
            skip_value = base in _WRAPPER_VALUE_FLAGS
            continue

        if base.isdigit():
            # timeout/nice positional argument: "timeout 3600 verdi".
            continue

        if base.startswith('-') or base.endswith(_SCRIPT_SUFFIXES) \
                or base.endswith(_NON_TOOL_SUFFIXES):
            return ''

        if not re.match(r'^[A-Za-z_][A-Za-z0-9_.+-]*$', base):
            # A wrapper's own argument value (taskset -c 0-3) is not a tool.
            if after_wrapper:
                continue

            return ''

        if base.lower() in _SHELL_WRAPPERS:
            # bash/python/nohup/env: the next token is the real command.
            after_wrapper = True
            wrapper_head = base.lower()
            continue

        if base.lower() in _NON_TOOL_HEADS:
            return ''

        return base

    return ''


def infer_role(flow_dates_dict, flow_dict):
    """Infer the design stage a user spends most days on, with confidence."""

    stage_days_dict = collections.Counter()
    active_dates_set = set()

    for flow_key, dates_set in flow_dates_dict.items():
        stage = flow_dict.get(flow_key, {}).get('stage', 'unknown')
        active_dates_set |= dates_set

        if stage == 'unknown':
            continue

        stage_days_dict[stage] += len(dates_set)

    total_days = sum(stage_days_dict.values())
    active_days = len(active_dates_set)

    if not total_days:
        return None

    ranked_list = stage_days_dict.most_common(2)
    primary, primary_days = ranked_list[0]
    share = primary_days / total_days

    if active_days >= MIN_EVIDENCE_DAYS and share >= HIGH_SHARE:
        confidence = 'high'
    elif active_days >= MIN_EVIDENCE_DAYS and share >= MEDIUM_SHARE:
        confidence = 'medium'
    else:
        confidence = 'low'

    role_dict = {'primary': primary, 'share': round(share, 3),
                 'confidence': confidence,
                 'evidence': {'active_days': active_days, 'flows': len(flow_dates_dict)}}

    if len(ranked_list) > 1:
        role_dict['secondary'] = ranked_list[1][0]

    return role_dict


def detect_service(user, role_dict, flow_dates_dict, episode_dict):
    """Mark accounts that behave like shared regression identities, not people."""

    if SERVICE_NAME_PATTERN.search(user or ''):
        return True

    total_days = sum(len(dates_set) for dates_set in flow_dates_dict.values())

    if not total_days or not role_dict:
        return False

    top_days = max(len(dates_set) for dates_set in flow_dates_dict.values())
    flow_share = top_days / total_days
    stage_share = role_dict['share']
    scratch_share = episode_dict['scratch_jobs'] / episode_dict['jobs'] if episode_dict['jobs'] else 0

    return (stage_share >= SERVICE_STAGE_SHARE and flow_share >= SERVICE_FLOW_SHARE
            and scratch_share >= SERVICE_SCRATCH_SHARE)


def build_user_persona(user, flow_dates_dict, flow_dict, project_dict, resource_dict,
                       episode_dict):
    """Assemble one user persona dict from the bucketed sources."""

    active_flows_dict = {flow_key: dates_set for flow_key, dates_set in flow_dates_dict.items()
                         if not flow_key.startswith(NOISE_PREFIXES)}
    role_dict = infer_role(active_flows_dict, flow_dict)
    account_type = 'service' if detect_service(user, role_dict, active_flows_dict, episode_dict) \
        else 'human'

    flows_list = []
    project_dates_dict = collections.defaultdict(set)
    queue_days_dict = collections.Counter()

    for flow_key, dates_set in active_flows_dict.items():
        resource = resource_dict.get(flow_key) or {}
        days = len(dates_set)

        flows_list.append({
            'flow_key': flow_key,
            'stage': flow_dict.get(flow_key, {}).get('stage', 'unknown'),
            'days': days,
            'fail_rate': flow_dict.get(flow_key, {}).get('fail_rate'),
            'queue': resource.get('queue'),
            'mem_p50': resource.get('mem_p50'),
            'mem_p95': resource.get('mem_p95'),
        })

        project = project_dict.get(flow_key)

        if project and project not in SKIP_PROJECTS:
            project_dates_dict[project] |= dates_set

        if resource.get('queue'):
            queue_days_dict[resource['queue']] += days

    flows_list.sort(key=lambda item: (-item['days'], item['flow_key']))
    project_list = sorted(((project, len(dates_set))
                           for project, dates_set in project_dates_dict.items()),
                          key=lambda pair: (-pair[1], pair[0]))

    persona_dict = {
        'schema': PERSONA_SCHEMA,
        'user': user,
        'account_type': account_type,
        'role': None if account_type == 'service' else role_dict,
        'projects': [{'project': project, 'days': days}
                     for project, days in project_list[:TOP_PROJECTS]],
        'flows': flows_list[:TOP_FLOWS],
        'tools': infer_tools(active_flows_dict, flow_dict),
        'queues': [queue for queue, _ in queue_days_dict.most_common(TOP_PROJECTS)],
        'workdirs': [{'path': path, 'jobs': jobs}
                     for path, jobs in episode_dict['cwd_counter'].most_common(TOP_WORKDIRS)],
        'last_active': episode_dict['last_date'],
    }

    return persona_dict


def build_all(root, cluster, days=DEFAULT_WINDOW_DAYS, end_date='', user_filter=''):
    """Build the persona cache of one cluster; returns a summary dict."""

    base_dir = persona_dir(root, cluster)

    if not base_dir:
        return {'cluster': cluster, 'users': 0, 'reason': 'invalid cluster'}

    flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

    if not os.path.isfile(flow_db):
        return {'cluster': cluster, 'users': 0, 'reason': 'flow.db not found'}

    lock_path = acquire_lock(base_dir)

    if not lock_path:
        return {'cluster': cluster, 'users': 0, 'reason': 'another build is running'}

    # Anchor the window to the newest mined date (same contract as stats /
    # rootcause / recovery / tune), not to today: on a multi-day sampling gap a
    # today-anchored window slides past the real data and drops active users,
    # or empties every persona cache when the gap exceeds the window.
    start_date, end_date = window_bounds(storage.trace_dates(root, cluster), days, end_date)

    if not end_date:
        release_lock(lock_path)

        return {'cluster': cluster, 'users': 0, 'reason': 'no mined dates'}

    profile = Profile.load(root=root, cluster=cluster)
    scratch_tokens = getattr(profile, 'scratch_roots', None)

    try:
        try:
            flow_dict, project_dict, resource_dict, user_flows_dict, user_episode_dict = \
                load_sources(flow_db, start_date, end_date, scratch_tokens)
        except sqlite3.Error as error:
            return {'cluster': cluster, 'users': 0, 'reason': f'database error: {error}'}

        written = 0

        for user, flow_dates_dict in sorted(user_flows_dict.items()):
            if user_filter and user != user_filter:
                continue

            path = persona_path(root, cluster, user)

            if not path:
                continue

            persona_dict = build_user_persona(
                user, flow_dates_dict, flow_dict, project_dict, resource_dict,
                user_episode_dict.get(user) or {'cwd_counter': collections.Counter(),
                                                'jobs': 0, 'scratch_jobs': 0, 'last_date': ''})
            persona_dict['cluster'] = cluster
            persona_dict['generated_at'] = datetime.datetime.now().isoformat(timespec='seconds')
            persona_dict['window'] = {'start': start_date, 'end': end_date, 'days': int(days)}
            write_json_atomic(path, persona_dict)
            written += 1

        if not user_filter:
            write_json_atomic(os.path.join(base_dir, META_NAME), {
                'schema': PERSONA_SCHEMA, 'cluster': cluster, 'users': written,
                'window': {'start': start_date, 'end': end_date, 'days': int(days)},
                'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
            })

        return {'cluster': cluster, 'users': written,
                'window': {'start': start_date, 'end': end_date, 'days': int(days)}}
    finally:
        release_lock(lock_path)


def noise_only_user(root, cluster, user):
    """Return True when the user ran jobs but every one of them is noise.

    A persona needs at least one admitted flow. Sampling probes (lmstat, echo)
    are classified noise:*, so their owners never get a cache file no matter
    how often jobmine_build runs. Reporting that as "cache not built" sends the
    user off to rerun a build that can never help.
    """

    flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

    if not user or not os.path.isfile(flow_db):
        return False

    try:
        connection = storage.connect_ro(flow_db)
    except sqlite3.Error:
        return False

    try:
        for flow_key, in connection.execute(
                'SELECT DISTINCT ej.flow_key FROM episode_job ej'
                ' JOIN episode e ON e.episode_id = ej.episode_id WHERE e.user = ?', (user,)):
            if not (flow_key or '').startswith(NOISE_PREFIXES):
                return False

        total = connection.execute(
            'SELECT COUNT(*) FROM episode_job ej JOIN episode e ON e.episode_id = ej.episode_id'
            ' WHERE e.user = ?', (user,)).fetchone()
        return bool(total and total[0])
    except sqlite3.Error:
        return False
    finally:
        connection.close()


def read_persona(root, cluster, user, max_age_days=DEFAULT_MAX_AGE_DAYS):
    """Read one user's cached persona; never touches the knowledge store."""

    path = persona_path(root, cluster, user)
    result_dict = {'schema': PERSONA_SCHEMA, 'user': user, 'cluster': cluster,
                   'available': False, 'stale': False}

    if cluster and not storage.valid_cluster_name(cluster):
        result_dict['reason'] = 'invalid cluster'

        return result_dict

    if not path:
        result_dict['reason'] = 'invalid_user'
        return result_dict

    if not os.path.isfile(path):
        result_dict['reason'] = 'persona_not_built'
        return result_dict

    try:
        with open(path, encoding='utf-8') as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as error:
        result_dict['reason'] = f'persona_unreadable: {error}'
        return result_dict

    # Valid JSON that is not an object (e.g. "[]" / "null") must degrade the
    # same way as an unreadable file, not raise AttributeError on .get.
    if not isinstance(payload, dict):
        result_dict['reason'] = 'persona_unreadable: cache is not a JSON object'
        return result_dict

    generated = payload.get('generated_at', '')
    age_days = None

    try:
        age_days = (datetime.datetime.now()
                    - datetime.datetime.fromisoformat(generated)).total_seconds() / 86400
    except (TypeError, ValueError):
        pass

    result_dict.update(payload)
    result_dict['available'] = True
    result_dict['max_age_days'] = max_age_days
    result_dict['stale'] = age_days is not None and age_days > max_age_days

    return result_dict


def render_heading(persona_dict):
    """Return the persona header line (or the service-account notice), or ''.

    Separated from render_brief so a caller that renders sections in a custom
    order can print one header and then the sections under it.
    """

    if not persona_dict.get('available'):
        return ''

    window = persona_dict.get('window') or {}
    generated = (persona_dict.get('generated_at') or '')[:10]
    heading = (f'## 用户画像（jobMine 派生，窗口 {window.get("days", "?")} 天，'
               f'生成于 {generated}）')

    if persona_dict.get('account_type') == 'service':
        heading += '\n- 账号类型: service（回归/服务账号，无语义角色，不作为个人画像使用）'

    return heading


def render_brief(persona_dict, sections=None):
    """Render a compact markdown summary for startup injection.

    sections, when given, is a set of section names to emit, in the order given
    by the caller. Each section maps to its own line(s) so the caller can
    interleave live sections between them. Without sections, every line is
    emitted in the default order (backward compatible).
    """

    if not persona_dict.get('available'):
        return ''

    window = persona_dict.get('window') or {}
    generated = (persona_dict.get('generated_at') or '')[:10]
    # The header is only emitted for the full render; sectioned renders are
    # concatenated by the caller under a single header.
    lines_list = []
    show_header = sections is None

    if show_header:
        lines_list.append(
            f'## 用户画像（jobMine 派生，窗口 {window.get("days", "?")} 天，生成于 {generated}）')

    if persona_dict.get('account_type') == 'service':
        lines_list.append('- 账号类型: service（回归/服务账号，无语义角色，不作为个人画像使用）')

        return '\n'.join(lines_list)

    role = persona_dict.get('role')
    role_line = '- 推断角色: 证据不足'

    # Tolerate a cache written by an older persona schema (no 'primary').
    if role and role.get('primary'):
        evidence = role.get('evidence') or {}
        role_line = (f'- 推断角色: {role.get("primary")} {role.get("share", 0):.0%}'
                     f'（{role.get("confidence")}）— 活跃 {evidence.get("active_days", 0)} 天'
                     f' / {evidence.get("flows", 0)} 个 flow')

    projects_list = persona_dict.get('projects') or []
    flows_list = persona_dict.get('flows') or []
    tools_list = persona_dict.get('tools') or []
    queues_list = persona_dict.get('queues') or []
    workdirs_list = persona_dict.get('workdirs') or []

    section_lines = {
        'role': [role_line],
        'projects': (['- 活跃项目: ' + ', '.join(
            f'{item["project"]}({item["days"]}天)' for item in projects_list[:3])]
            if projects_list else []),
        'flows': (['- 主力流程: ' + ', '.join(
            f'{item["flow_key"][:60]}（{item["days"]}天）' for item in flows_list[:3])]
            if flows_list else []),
        'tools': (['- 常用工具: ' + ', '.join(
            f'{item["tool"]}({item["days"]}天)' for item in tools_list[:5])]
            if tools_list else []),
        'workdirs': (['- 常用目录: ' + ', '.join(item['path'] for item in workdirs_list[:2])]
                     if workdirs_list else []),
        'queues': ['- 常用队列: ' + ', '.join(queues_list[:3])] if queues_list else [],
    }

    order = sections if sections is not None else (
        'role', 'projects', 'flows', 'tools', 'queues', 'workdirs')

    for name in order:
        lines_list.extend(section_lines.get(name) or [])

    if show_header and persona_dict.get('stale'):
        lines_list.append(render_stale(persona_dict))

    return '\n'.join(lines_list)


def render_stale(persona_dict):
    """Return the stale-cache notice line, or '' when the cache is fresh."""

    if not persona_dict.get('stale'):
        return ''

    return (f'> 画像已超过 {persona_dict.get("max_age_days", DEFAULT_MAX_AGE_DAYS)} 天，'
            '可能过时；请结合实时状态判断。')
