# -*- coding: utf-8 -*-
################################
# File Name   : mine.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Mining pipeline: sampling data -> L0-L4 knowledge store.
################################

import collections
import concurrent.futures
import datetime
import functools
import hashlib
import json
import os
import re
import sqlite3
import statistics
import sys
import types

from common import common
from . import aggregate, deconstruct, recovery, scope, scope_eval, session_parse, source, stats as stats_lib, storage, symlink
from . import command
from .command import main_segment
from .util import is_benign_warning, to_float

MAX_SAMPLE_JOBS = 5
BATCH_ROWS = 5000
PROGRESS_EVERY = 100000


def normalize_host(host):
    """Normalize an LSF host name (strip '10*' style prefixes and domains)."""

    return (host or '').strip().lower().split('*')[-1].split('.')[0]


def resolve_origin(submit_host, roles_dict, profile):
    """Classify where the command came from: login (original) or compute (dispatch)."""

    host = normalize_host(submit_host)

    if not host:
        return 'unknown'

    for pattern in profile.origin_host_patterns:
        if pattern.search(host):
            return 'login'

    for role, patterns in profile.host_role_patterns.items():
        if any(pattern.search(host) for pattern in patterns):
            return role

    return roles_dict.get(host, 'unknown')


def update_host_roles(trace_conn, submit_counts, execute_counts, profile, date):
    """Merge one day's host counters into the learned host_role table."""

    for host in set(submit_counts) | set(execute_counts):
        row = trace_conn.execute('SELECT submits, execs, last_seen FROM host_role WHERE host = ?',
                                 (host,)).fetchone()

        # host_role is the only cumulative table read-modify-write merged per
        # day. Re-mining must never double-count: the same day twice would add
        # its counters again, and re-mining an earlier date would too (the row
        # holds a newer last_seen, so the date does not match). There is no
        # per-day detail to rebuild from, so skip instead: an earlier-date
        # re-mine loses that day's increment rather than counting it twice.
        if row and row[2] >= date:
            continue

        submits = (row[0] if row else 0) + submit_counts.get(host, 0)
        execs = (row[1] if row else 0) + execute_counts.get(host, 0)
        role = 'compute' if execs > 0 else 'login'

        for candidate, patterns in profile.host_role_patterns.items():
            if any(pattern.search(host) for pattern in patterns):
                role = candidate
                break

        trace_conn.execute('INSERT OR REPLACE INTO host_role (host, submits, execs, role, last_seen)'
                           ' VALUES (?, ?, ?, ?, ?)', (host, submits, execs, role, date))

    storage.commit_with_retry(trace_conn)


def load_host_roles(trace_conn):
    """Return the learned host -> role map."""

    return {row[0]: row[1] for row in trace_conn.execute('SELECT host, role FROM host_role')}


def pick_parsed(record, parsed_dict, key):
    """Prefer the stored L0 column, falling back to a freshly parsed job_info."""

    value = record.get(key)

    if value is not None and value != '':
        return value

    return parsed_dict.get(key)


def l0_row(record, cluster, date, submit_origin='unknown', parsed_dict=None):
    """Build one L0 row from upstream columns plus parsed job_info fields.

    L0 no longer stores the raw job_info text: every consumed field is a column,
    and the original text remains in the upstream sampling db.
    The caller may pass an already parsed job_info to avoid parsing it twice.
    """

    if parsed_dict is None:
        parsed_dict = source.parse_job_info(record.get('job_info'))

    return {
        'job': record.get('job'), 'cluster': cluster, 'date': date,
        'job_name': record.get('job_name'), 'job_description': record.get('job_description'),
        'user': record.get('user'), 'project': record.get('project'),
        'status': record.get('status'), 'queue': record.get('queue'),
        'command': record.get('command'), 'cwd': record.get('cwd'),
        'submitted_time': record.get('submitted_time'), 'started_time': record.get('started_time'),
        'finished_time': record.get('finished_time'), 'exit_code': record.get('exit_code'),
        'term_signal': record.get('term_signal'), 'rusage_mem': record.get('rusage_mem'),
        'max_mem': record.get('max_mem'), 'avg_mem': record.get('avg_mem'),
        'cpu_time': record.get('cpu_time'), 'run_limit': record.get('run_limit'),
        'exec_host': pick_parsed(record, parsed_dict, 'exec_host'),
        'submit_host': pick_parsed(record, parsed_dict, 'submit_host'),
        'output_file': pick_parsed(record, parsed_dict, 'output_file'),
        'error_file': pick_parsed(record, parsed_dict, 'error_file'),
        'cpu_seconds': pick_parsed(record, parsed_dict, 'cpu_seconds'),
        'pending_seconds': pick_parsed(record, parsed_dict, 'pending_seconds'),
        'memory_modify': pick_parsed(record, parsed_dict, 'memory_modify'),
        'submit_origin': submit_origin,
        'flow_key': '', 'flow_revision': 0, 'structure_hash': '',
        'stage': '', 'outcome': '',
    }


L0_FIELDS = ('job', 'cluster', 'date', 'job_name', 'job_description', 'user', 'project',
             'status', 'queue', 'command', 'cwd', 'submitted_time', 'started_time',
             'finished_time', 'exit_code', 'term_signal', 'rusage_mem', 'max_mem',
             'avg_mem', 'cpu_time', 'run_limit', 'exec_host',
             'submit_host', 'output_file', 'error_file', 'cpu_seconds',
             'pending_seconds', 'memory_modify', 'submit_origin',
             'flow_key', 'flow_revision', 'structure_hash', 'stage', 'outcome')


def write_l0(trace_conn, rows_list):
    """Write L0 rows and per-job parameters in batches.

    A day is always rewritten as a whole (mine skips unchanged dates by
    fingerprint), so job_param is cleared once up front instead of by job id.
    That keeps the table equal to exactly this rows_list, which lets the
    convergence tally below match what a full-table GROUP BY would report even
    when an upstream day lost jobs (LSF CLEAN_PERIOD) since the last mine.
    """

    # job_param is derived per job and its values change with the command text,
    # so it is always rebuilt. Only job rows an upstream day dropped need
    # deleting: every other row is overwritten by INSERT OR REPLACE below.
    # Clearing the whole table instead costs a full-table DELETE on NFS,
    # measured at 259s for 484k rows versus 0.2s on local disk, and the
    # rewrite below already touches each of those rows.
    trace_conn.execute('DELETE FROM job_param')

    # A blank id has no key to be replaced or deleted by later, so it would
    # accumulate as an unremovable row; SQLite also accepts NULL in a TEXT
    # PRIMARY KEY column.
    rows_list = [row for row in rows_list if row.get('job')]

    if not rows_list:
        trace_conn.execute('DELETE FROM job')

        return 0

    trace_conn.execute('DROP TABLE IF EXISTS incoming')
    trace_conn.execute('CREATE TEMP TABLE incoming (job TEXT PRIMARY KEY)')

    for start in range(0, len(rows_list), BATCH_ROWS):
        trace_conn.executemany(
            'INSERT OR IGNORE INTO incoming (job) VALUES (?)',
            [(row.get('job'),) for row in rows_list[start:start + BATCH_ROWS]])

    # NOT EXISTS rather than NOT IN: a NULL job id lands in incoming (IGNORE
    # does not reject it) and NOT IN then matches nothing, silently keeping
    # every ghost.
    dropped_list = [row[0] for row in trace_conn.execute(
        'SELECT j.job FROM job j WHERE NOT EXISTS'
        ' (SELECT 1 FROM incoming WHERE incoming.job = j.job)')]
    trace_conn.execute('DROP TABLE incoming')

    if dropped_list:
        trace_conn.executemany('DELETE FROM job WHERE job = ?', [(job,) for job in dropped_list])

    columns = ', '.join(L0_FIELDS)
    marks = ', '.join('?' for _ in L0_FIELDS)
    query = f'INSERT OR REPLACE INTO job ({columns}) VALUES ({marks})'

    # param -> [distinct value set (capped), row count]. Convergence only needs
    # "one distinct value", so the set is capped at 2 to bound memory on
    # high-cardinality params (SEED can have tens of thousands of values).
    value_tally = {}

    for start in range(0, len(rows_list), BATCH_ROWS):
        batch_list = rows_list[start:start + BATCH_ROWS]
        trace_conn.executemany(query, [tuple(row.get(field) for field in L0_FIELDS)
                                       for row in batch_list])
        param_rows = []

        for row in batch_list:
            params_dict = aggregate.extract_params(row.get('command'))

            for key, value in list(params_dict.items())[:MAX_JOB_PARAMS]:
                text = str(value)[:300]
                param_rows.append((row.get('job'), key, text, 'command'))
                entry = value_tally.get(key)

                if entry is None:
                    value_tally[key] = [{text}, 1]
                else:
                    entry[1] += 1

                    if len(entry[0]) < 2 and text not in entry[0]:
                        entry[0].add(text)

        if param_rows:
            trace_conn.executemany('INSERT OR REPLACE INTO job_param'
                                   ' (job, param, value, source) VALUES (?, ?, ?, ?)', param_rows)

    # Record which params a full-table GROUP BY would converge, so cleanup does
    # not rescan every day file. converge_job_params reads this and falls back to
    # the SQL when the marker is absent (older stores, interrupted build).
    converged_dict = {key: next(iter(values_set))
                      for key, (values_set, count) in value_tally.items()
                      if count >= storage.JOB_PARAM_CONVERGE_THRESHOLD
                      and len(values_set) == 1}
    storage.set_meta(trace_conn, {storage.JOB_PARAM_TALLY_KEY:
                                  json.dumps(converged_dict, ensure_ascii=False)})
    storage.commit_with_retry(trace_conn)

    return len(rows_list)


def job_parts(job_name, separator='___'):
    """Split a job name into (flow part, group, case).

    The separator is the flow-manager naming convention (vManager uses '___');
    jobs without it degrade to flow-level aggregation.
    """

    separator = separator or '___'
    parts_list = (job_name or '').split(separator)

    if len(parts_list) > 2:
        return parts_list[0], parts_list[1], parts_list[2]

    if len(parts_list) > 1:
        return parts_list[0], parts_list[1], ''

    return parts_list[0] if parts_list else '', '', ''


STAGE_SPLIT_PATTERN = re.compile(r'[\s_./@:+-]+')
STAGE_CWD_MIN_SHARE = 0.9
STAGE_CWD_MIN_JOBS = 20


def stage_of_head(head, profile):
    """Match a command head against the tool vocabulary, exact then by tokens.

    Token splitting catches names like "jg_proof" -> jg and "syn_fc" -> syn
    without adding every decorated variant to the vocabulary. Tokens that
    double as ordinary words are skipped: in a head they are far more often a
    directory or a project abbreviation (`run_ds_check`) than a tool.
    """

    stage = profile.stage_of_tool(head)

    if stage:
        return stage

    for piece in STAGE_SPLIT_PATTERN.split(head):
        if piece.lower() in deconstruct.AMBIGUOUS_TOOL_TOKENS:
            continue

        stage = profile.stage_of_tool(piece)

        if stage:
            return stage

    return 'unknown'


def stage_from_cwds(cwds, profile):
    """Fill an unknown stage from the dominant stage directory in the cwds.

    One vote per job, using the innermost path segment that names a stage.
    Only a dominant directory family is trusted; mixed workspaces stay unknown.
    """

    counts_dict = collections.Counter()

    for cwd, jobs in (cwds or {}).items():
        for piece in reversed(STAGE_SPLIT_PATTERN.split((cwd or '').lower())):
            if piece in profile.stage_names:
                counts_dict[profile.canonical_stage(piece)] += jobs
                break

    total = sum(counts_dict.values())

    if total < STAGE_CWD_MIN_JOBS or not counts_dict:
        return 'unknown'

    stage, jobs = counts_dict.most_common(1)[0]

    return stage if jobs / total >= STAGE_CWD_MIN_SHARE else 'unknown'


def stage_of_flow(flow_dict, profile, flow_key='', cwds=None):
    """Determine the design stage, falling back to the command head.

    Session-driven flows (vManager etc.) carry the tool identity in the command
    head rather than in a recipe, and their deconstruction sets no tools.
    Unknown stages are then filled from the dominant stage directory in cwd.
    """

    stage = aggregate.stage_of(flow_dict, profile)

    if stage == 'unknown' and flow_key:
        head = flow_key.split()[0]

        if ':' in head:
            head = head.split(':', 1)[1]

        stage = stage_of_head(head, profile)

    if stage == 'unknown':
        words_list = (flow_dict.get('main_process') or '').split()

        if words_list:
            stage = profile.stage_of_tool(os.path.basename(words_list[0])) or 'unknown'

    if stage == 'unknown':
        stage = stage_from_cwds(cwds, profile)

    return stage


def flow_scope(methodology_files):
    """Derive the flow scope from the scopes of its methodology files."""

    scopes_list = [item['scope'] for item in methodology_files]

    if 'company' in scopes_list:
        return 'company'

    if scopes_list and all(scope == 'personal' for scope in scopes_list):
        return 'personal'

    return 'project'


def step_chain_hash(flow_dict):
    """Hash the step chain so identical flows can be recognised."""

    names_list = [step['step'] for step in flow_dict.get('steps') or []]

    if not names_list:
        return ''

    return hashlib.sha256('|'.join(names_list).encode('utf-8')).hexdigest()[:16]


def content_hash(text):
    """Short content digest used for content-addressed storage."""

    return hashlib.sha256(text.encode('utf-8', errors='replace')).hexdigest()[:16]


MINING_PROFILE_KEYS = (
    'noise_commands', 'stage_tools', 'stage_aliases', 'shell_commands', 'make_commands',
    'unwrap_utilities', 'junk_head_patterns', 'wrapper_prefixes', 'scheduler_env_prefixes',
    'flow_scope_pattern', 'flow_scope_patterns', 'auto_scope', 'scope_max_patterns',
    'head_normalizers', 'generated_head_patterns', 'job_name_separator',
    'config_extensions', 'session_markers', 'script_extensions', 'max_include_depth',
    'max_file_bytes', 'max_config_bytes', 'max_session_bytes', 'max_symlink_depth',
    'structural_fast_path',
    'structural_min_days', 'archive_min_jobs', 'archive_min_users', 'archive_min_days',
    'archive_min_day_jobs', 'project_roots', 'scratch_roots',
    'host_role_patterns', 'origin_host_patterns', 'wrapper_flow_patterns',
    'wrapper_log_prefix', 'wrapper_log_classes', 'log_echo_prefixes',
    'dispatch_wrapper_names', 'startup_file_names', 'startup_rel_paths',
    'module_tool_alias',
)


def profile_hash_for_mining(profile):
    """Fingerprint only the hand-maintained profile keys that affect mining.

    Auto-learned rules (profile_auto.json) change as the system evolves; they
    apply to new dates only, so they must not invalidate history stamps. Only
    shipped/hand-maintained rules require a full history re-mine.
    """

    data_dict = getattr(profile, 'manual_data', None)

    if data_dict is None:
        data_dict = getattr(profile, 'data', {}) or {}

    selected_dict = {key: data_dict[key] for key in MINING_PROFILE_KEYS if key in data_dict}

    return content_hash(json.dumps(selected_dict, sort_keys=True, default=str))


def structure_hash(flow_dict):
    """Fingerprint the deconstructed structure.

    Covers the step chain, the variable definition chain and the content hash
    of every config/methodology file referenced, so a Makefile edit that keeps
    the step names unchanged still produces a new revision.
    """

    parts_list = []

    for step in flow_dict.get('steps') or []:
        parts_list.append('|'.join(str(step.get(key, '')) for key in
                                   ('seq', 'step', 'target', 'tool', 'args', 'source_file', 'source_line')))

    for variable in flow_dict.get('variables') or []:
        parts_list.append('|'.join(str(variable.get(key, '')) for key in
                                   ('name', 'value', 'source_file', 'source_line', 'overridden_by')))

    for path, parsed in sorted((flow_dict.get('configs') or {}).items()):
        parts_list.append(f'config:{path}:{content_hash(json.dumps(parsed, sort_keys=True))}')

    for item in flow_dict.get('methodology_files') or []:
        parts_list.append(f'file:{item.get("path")}:{item.get("hash")}')

    for item in flow_dict.get('conditions') or []:
        parts_list.append(f'cond:{item.get("condition")}:{item.get("target")}:{item.get("source_file")}')

    return content_hash('\n'.join(parts_list))


MAX_JOB_PARAMS = 20
MAX_ENV_ROWS = 200
MAX_ENTRY_CWDS = 5


def env_fingerprint(flow_dict):
    """Fingerprint tool versions and environment so upgrades create a revision."""

    env_dict = flow_dict.get('env_vars') or {}
    payload = {
        'tools': sorted(tuple(sorted(item.items())) for item in flow_dict.get('tool_versions') or []),
        'env': sorted((str(key), str(value)) for key, value in env_dict.items()),
    }

    return content_hash(json.dumps(payload, sort_keys=True, default=str))


def classify_outcome(record):
    """Coarse outcome class used before log/QoR parsing is available."""

    term = (record.get('term_signal') or '').strip()
    exit_code = (record.get('exit_code') or '').strip()
    status = (record.get('status') or '').strip().upper()

    if status in ('RUN', 'PEND', 'PSUSP', 'USUSP', 'SSUSP', 'WAIT', 'PROV'):
        return 'incomplete'

    if term and term not in ('-', '0'):
        return 'infra_kill' if term.upper() in ('KILL', 'TERM', 'SIGKILL', 'SIGTERM') else 'infra_signal'

    if status in ('EXIT', 'ZOMBI', 'UNKWN') or (exit_code and exit_code not in ('0', '-')):
        max_mem = to_float(record.get('max_mem'))
        requested = to_float(record.get('rusage_mem'))

        if max_mem and requested and max_mem >= requested * 0.98:
            return 'infra_oom'

        return 'tool_error'

    return 'success'


def stage_from_single_cwd(cwd, profile):
    """Return the innermost stage-looking directory segment, or unknown."""

    for piece in reversed(STAGE_SPLIT_PATTERN.split((cwd or '').lower())):
        if piece in profile.stage_names:
            return profile.canonical_stage(piece)

    return 'unknown'


def tool_version_keys(command, flow_key, profile):
    """Return the (tool, version, source) triples one command line carries.

    Called for every job so a flow's tool versions form a distribution rather
    than whatever the single deconstructed representative happened to use.
    Only the command text is read, so this costs no filesystem access.

    flow_key names the tool that actually ran (`cmd:xrun` -> `xrun`), so a
    version clue from an unrelated path in the same command (`-loadvpi
    .../vipcat/11.30.108-12/...`) is dropped instead of being recorded as a
    tool this flow uses. A scoped key (`cmd:xrun @ core`) names the same tool;
    the ` @ scope` suffix is dropped before the tool is read.

    A make/script flow has no tool in the key, so its clues are the command's
    real environment (`module load xcelium/...`). A path that is merely the
    value of an option (`-loadvpi /.../vipcat/11.30.108-12/...`) is an
    argument, not a tool the flow runs, and is dropped for them too.
    """

    if not command:
        return []

    base_key = flow_key.split(' @ ', 1)[0]
    tool = base_key.split(':', 1)[1] if base_key.startswith('cmd:') else ''

    try:
        versions_dict, _ = deconstruct.collect_environment(
            [command], profile, executed_tools={tool} if tool else None)
    except Exception:  # noqa: BLE001 - a malformed command must not stop mining
        return []

    # Only clues that carry a version: an empty entry says nothing about the
    # distribution, and the tool itself is already in the flow_key. A clue
    # whose name occurs only inside option values is an argument, not a tool.
    tokens = command.split()

    return [(tool_name, item.get('version', ''), item.get('source', ''))
            for tool_name, item in versions_dict.items()
            if item.get('version') and not _only_as_option_value(tool_name, tokens)]


def _only_as_option_value(tool_name, tokens):
    """True when the tool name occurs only as the value of a `-x` option."""

    return any(tool_name in token for token in tokens) and all(
        tool_name not in token
        or (index > 0 and tokens[index - 1].startswith('-'))
        for index, token in enumerate(tokens))


def quick_stage(command, cwd, profile, flow_key=None):
    """Cheap per-job stage used for L0 rows (no deconstruction)."""

    key = flow_key if flow_key is not None else aggregate.flow_key(command, cwd, profile)
    head = key.split()[0]

    if ':' in head:
        head = head.split(':', 1)[1]

    stage = stage_of_head(head, profile)

    if stage == 'unknown':
        stage = stage_from_single_cwd(cwd, profile)

    return stage if stage != 'unknown' else ''


def stage_distribution(flow_dict, cwds, profile):
    """Return (stage -> weight, stage -> evidence) from steps and cwds."""

    counts_dict = collections.Counter()
    evidence_dict = collections.defaultdict(list)

    for step in flow_dict.get('steps') or []:
        stage = profile.stage_of_tool(step.get('tool') or '')

        if stage:
            counts_dict[stage] += 1
            evidence_dict[stage].append('step:' + (step.get('tool') or ''))

    for cwd, jobs in (cwds or {}).items():
        stage = stage_from_single_cwd(cwd, profile)

        if stage != 'unknown':
            counts_dict[stage] += jobs
            evidence_dict[stage].append('cwd:' + (cwd or '')[-80:])

    return counts_dict, evidence_dict


def entry_details(flow_key, flow_dict):
    """Return (entry_type, entry_path, entry_target, interpreter)."""

    chain_list = flow_dict.get('chain') or []
    main_words = (flow_dict.get('main_process') or '').split()
    head = os.path.basename(main_words[0]) if main_words else ''

    if flow_key.startswith('make '):
        return 'make', (chain_list[0] if chain_list else 'Makefile'), \
            (flow_dict.get('entry_target') or ''), 'make'

    if flow_key.startswith('script:'):
        entry_path = chain_list[0] if chain_list else ''
        interpreter = head if head in ('bash', 'sh', 'csh', 'tcsh', 'ksh', 'zsh',
                                       'python', 'python3', 'perl', 'tclsh') else ''
        return 'script', entry_path, '', interpreter

    return 'cmd', '', '', head


def write_revision_changes(flow_conn, flow_key, revision, previous_revision):
    """Record semantic differences between two revisions (not just counts)."""

    if not previous_revision:
        return 0

    flow_conn.execute('DELETE FROM flow_revision_change WHERE flow_key = ? AND revision = ?',
                      (flow_key, revision))
    rows_list = []
    previous_vars = {row[0]: row[1] for row in flow_conn.execute(
        'SELECT name, value FROM flow_variable WHERE flow_key = ? AND revision = ?',
        (flow_key, previous_revision))}
    current_vars = {row[0]: row[1] for row in flow_conn.execute(
        'SELECT name, value FROM flow_variable WHERE flow_key = ? AND revision = ?',
        (flow_key, revision))}

    for name in sorted(set(previous_vars) | set(current_vars)):
        old, new = previous_vars.get(name), current_vars.get(name)

        if old != new:
            rows_list.append((flow_key, revision, 'variable', name, old or '', new or '', ''))

    previous_steps = {row[0]: (row[1], row[2], row[3]) for row in flow_conn.execute(
        'SELECT step, tool, args, seq FROM flow_step WHERE flow_key = ? AND revision = ?',
        (flow_key, previous_revision))}
    current_steps = {row[0]: (row[1], row[2], row[3]) for row in flow_conn.execute(
        'SELECT step, tool, args, seq FROM flow_step WHERE flow_key = ? AND revision = ?',
        (flow_key, revision))}

    for name in sorted(set(previous_steps) | set(current_steps)):
        old, new = previous_steps.get(name), current_steps.get(name)

        if old != new:
            rows_list.append((flow_key, revision, 'step', name,
                              '|'.join(str(item) for item in (old or ())),
                              '|'.join(str(item) for item in (new or ())), ''))

    previous_configs = {row[0]: row[1] for row in flow_conn.execute(
        'SELECT path, hash FROM flow_config_ref WHERE flow_key = ? AND revision = ?',
        (flow_key, previous_revision))}
    current_configs = {row[0]: row[1] for row in flow_conn.execute(
        'SELECT path, hash FROM flow_config_ref WHERE flow_key = ? AND revision = ?',
        (flow_key, revision))}

    for path in sorted(set(previous_configs) | set(current_configs)):
        old, new = previous_configs.get(path), current_configs.get(path)

        if old != new:
            rows_list.append((flow_key, revision, 'config', path, old or '', new or '', ''))

    previous_files = {row[0]: row[1] for row in flow_conn.execute(
        'SELECT path, hash FROM flow_methodology WHERE flow_key = ? AND revision = ?',
        (flow_key, previous_revision))}
    current_files = {row[0]: row[1] for row in flow_conn.execute(
        'SELECT path, hash FROM flow_methodology WHERE flow_key = ? AND revision = ?',
        (flow_key, revision))}

    for path in sorted(set(previous_files) | set(current_files)):
        old, new = previous_files.get(path), current_files.get(path)

        if old != new:
            rows_list.append((flow_key, revision, 'methodology', path, old or '', new or '', ''))

    flow_conn.executemany(
        'INSERT INTO flow_revision_change (flow_key, revision, kind, name, old_value, new_value,'
        ' source) VALUES (?, ?, ?, ?, ?, ?, ?)', rows_list)

    return len(rows_list)


VAR_REFERENCE_PATTERN = re.compile(r'\$\{(\w+)\}|\$\((\w+)\)')


def expand_value(value, lookup_dict):
    """Expand ${NAME}/$(NAME) references with the flow's own known variables.

    Unknown references stay verbatim, and the bounded passes keep a cyclic
    variable definition from looping forever.
    """

    for _ in range(5):
        expanded = VAR_REFERENCE_PATTERN.sub(
            lambda matched: lookup_dict.get(matched.group(1) or matched.group(2), matched.group(0)),
            value)

        if expanded == value:
            break

        value = expanded

    return value


def flow_variable_lookup(flow_dict):
    """Collect the flow's own env/makefile variables for reference expansion."""

    lookup_dict = {name: str(value) for name, value in (flow_dict.get('env_vars') or {}).items()}
    lookup_dict.update({item['name']: str(item['value'])
                        for item in (flow_dict.get('variables') or [])
                        if item.get('name') and item.get('value') is not None})

    return lookup_dict


def write_flow_context(flow_conn, flow_key, revision, date, flow_dict, entry, profile, stage=''):
    """Persist execution context and the learning graph for one revision."""

    lookup_dict = flow_variable_lookup(flow_dict)
    tool_rows = [(flow_key, revision, item.get('tool', ''),
                  expand_value(item.get('version', ''), lookup_dict),
                  item.get('source', '')) for item in (flow_dict.get('tool_versions') or [])]

    # The representative sample only knows the version it happened to run
    # with; the per-job counts above hold the whole flow's distribution.
    version_counts = entry.get('tool_versions') or {}

    for (tool, version, version_source) in version_counts:
        row = (flow_key, revision, tool, expand_value(version, lookup_dict), version_source)

        if row not in tool_rows:
            tool_rows.append(row)

    env_rows = [(flow_key, revision, name, expand_value(str(value), lookup_dict)[:300], 'flow')
                for name, value in list((flow_dict.get('env_vars') or {}).items())[:MAX_ENV_ROWS]]

    # tool_version is a distribution over the whole revision, not just the
    # last day mined. Same idempotency rule flow_entry uses: re-mining the
    # same day replaces, a newer day adds, an older day keeps the stored count.
    existing_rows = {}

    for row in flow_conn.execute(
            'SELECT tool, version, source, jobs, last_seen FROM flow_tool_version'
            ' WHERE flow_key = ? AND revision = ?', (flow_key, revision)):
        existing_rows[(row[0], row[1], row[2])] = (row[3] or 0, row[4] or '')

    company_rows = []
    seen_keys = set()

    for row in tool_rows:
        key = (row[2], row[3], row[4])
        seen_keys.add(key)
        count = version_counts.get((row[2], row[3], row[4]), 0)
        previous_jobs, previous_date = existing_rows.get(key, (0, ''))

        if not count:
            total_jobs = previous_jobs
            last_seen = previous_date or date
        elif date == previous_date:
            total_jobs = count
            last_seen = date
        elif date > previous_date:
            total_jobs = previous_jobs + count
            last_seen = date
        else:
            total_jobs = previous_jobs
            last_seen = previous_date

        company_rows.append(row + (total_jobs, last_seen))

    # A version seen earlier but not today is history: keep it.
    for (tool, version, version_source), (previous_jobs, previous_date) in existing_rows.items():
        if (tool, version, version_source) in seen_keys:
            continue

        company_rows.append((flow_key, revision, tool, version, version_source,
                             previous_jobs, previous_date))

    flow_conn.execute('DELETE FROM flow_env WHERE flow_key = ? AND revision = ?', (flow_key, revision))
    flow_conn.execute('DELETE FROM flow_tool_version WHERE flow_key = ? AND revision = ?',
                      (flow_key, revision))
    flow_conn.executemany('INSERT OR REPLACE INTO flow_tool_version'
                          ' (flow_key, revision, tool, version, source, jobs, last_seen)'
                          ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                          company_rows)
    flow_conn.executemany('INSERT OR REPLACE INTO flow_env'
                          ' (flow_key, revision, name, value, source) VALUES (?, ?, ?, ?, ?)',
                          env_rows)

    entry_type, entry_path, entry_target, interpreter = entry_details(flow_key, flow_dict)
    entry_rows = []
    representative_cwd = (flow_dict.get('layout') or {}).get('cwd', '')
    entry_relpath = ''

    if entry_path and representative_cwd:
        try:
            candidate_relpath = os.path.relpath(entry_path, representative_cwd)
        except ValueError:
            candidate_relpath = ''

        if candidate_relpath and not candidate_relpath.startswith('..'):
            entry_relpath = candidate_relpath

    if not entry_relpath:
        entry_relpath = os.path.basename(entry_path) if entry_path else ''

    cwd_items = list((entry.get('cwds') or {}).items())[:MAX_ENTRY_CWDS or None]
    existing_rows = {}

    for row in flow_conn.execute(
            'SELECT cwd, first_seen, last_seen, jobs FROM flow_entry WHERE flow_key = ?',
            (flow_key,)):
        existing_rows[row[0]] = row

    for cwd, jobs in cwd_items:
        resolved_path = ''

        if entry_relpath and cwd:
            candidate = os.path.join(cwd, entry_relpath)

            if os.path.isfile(candidate):
                resolved_path = candidate

        if not resolved_path and cwd and cwd == representative_cwd and entry_path \
                and os.path.isfile(entry_path):
            resolved_path = entry_path

        if not resolved_path and not cwd:
            resolved_path = entry_path

        previous = existing_rows.get(cwd)
        first_seen = date
        last_seen = date
        total_jobs = jobs

        if previous:
            first_seen = min(previous[1] or date, date)
            last_seen = max(previous[2] or date, date)

            # Same day: keep the count. Newer day: add. Older day: keep —
            # without a per-day table the day cannot be recomputed, and
            # adding it would double count.
            if date == previous[2]:
                total_jobs = previous[3]
            elif date > previous[2]:
                total_jobs = (previous[3] or 0) + jobs
            else:
                total_jobs = previous[3]

        entry_rows.append((flow_key, cwd, entry_type, resolved_path, entry_target,
                           interpreter, first_seen, last_seen, total_jobs))

    # Cwds not seen today are history: keep them instead of deleting the row
    flow_conn.executemany('INSERT OR REPLACE INTO flow_entry'
                          ' (flow_key, cwd, entry_type, entry_path, entry_target, interpreter,'
                          ' first_seen, last_seen, jobs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                          entry_rows)

    stage_counts, stage_evidence = stage_distribution(flow_dict, entry.get('cwds'), profile)
    stage_rows = []
    content_stage_known = any(item.get('tool') and profile.stage_of_tool(item.get('tool'))
                              for item in (flow_dict.get('steps') or []))

    if stage and stage != 'unknown':
        # Same unit as the other candidates (per-day jobs): a cumulative count
        # here flattens every other stage to zero in the weight table.
        stage_counts[stage] += max(entry.get('jobs', 1), 1)
        stage_evidence[stage].append('resolved:' + stage)
        content_stage_known = True

    for stage, jobs in stage_counts.items():
        confidence = 'high' if content_stage_known else 'medium'
        stage_rows.append((flow_key, stage, jobs, ';'.join(stage_evidence[stage][:5]), confidence))

    flow_conn.execute('DELETE FROM flow_stage WHERE flow_key = ?', (flow_key,))
    flow_conn.executemany('INSERT OR REPLACE INTO flow_stage'
                          ' (flow_key, stage, jobs, evidence, confidence) VALUES (?, ?, ?, ?, ?)',
                          stage_rows)

    edge_rows = []
    edge_set = set()
    steps_list = flow_dict.get('steps') or []
    seq_by_name = {step.get('step'): step.get('seq') for step in steps_list if step.get('step')}

    for step in steps_list:
        if step.get('seq', 0) > 0:
            edge_set.add((step['seq'] - 1, step['seq'], 'next'))

    for step in steps_list:
        to_seq = step.get('seq')

        for dependency in (flow_dict.get('targets') or {}).get(step.get('step'), []) or []:
            from_seq = seq_by_name.get(dependency)

            if from_seq is not None and from_seq != to_seq:
                edge_set.add((from_seq, to_seq, 'depends'))

    edge_rows = [(flow_key, revision, from_seq, to_seq, relation)
                 for from_seq, to_seq, relation in sorted(edge_set)]

    flow_conn.execute('DELETE FROM flow_step_edge WHERE flow_key = ? AND revision = ?',
                      (flow_key, revision))
    flow_conn.executemany('INSERT OR REPLACE INTO flow_step_edge'
                          ' (flow_key, revision, from_seq, to_seq, relation)'
                          ' VALUES (?, ?, ?, ?, ?)', edge_rows)

    required_list = []
    optional_list = []

    for variable in flow_dict.get('variables') or []:
        item = {'name': variable.get('name'), 'value': variable.get('value')}

        if variable.get('overridden_by') == 'command_line':
            required_list.append(item)
        else:
            optional_list.append(item)

    queues_obj = entry.get('queues') or {}

    if hasattr(queues_obj, 'most_common'):
        queue_items = queues_obj.most_common(10)
    else:
        queue_items = sorted(queues_obj.items(), key=lambda item: -item[1])[:10]

    resources_dict = {
        'queues': dict(queue_items),
        'jobs': entry.get('jobs', 0),
    }
    template_id = content_hash(f'{flow_key}|{revision}|{entry_type}|{entry_path}|{entry_target}')
    flow_conn.execute('DELETE FROM flow_template WHERE flow_key = ? AND revision = ?',
                      (flow_key, revision))
    flow_conn.execute(
        '''INSERT OR REPLACE INTO flow_template
           (flow_key, revision, template_id, entry_type, entry_path, entry_target,
            required_vars, optional_vars, resources, created)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (flow_key, revision, template_id, entry_type, entry_path, entry_target,
         json.dumps(required_list[:50], ensure_ascii=False),
         json.dumps(optional_list[:100], ensure_ascii=False),
         json.dumps(resources_dict, ensure_ascii=False), date))


VOLATILE_PARAMS = frozenset(('SEED', 'RANDOM_SEED', 'UUID', 'TIMESTAMP', 'TIME', 'DATE',
                             'PWD', 'GENDIR', 'SIM_ID'))


def _fmt_mem(value):
    """Render a memory number without a trailing .0 (32000.0 -> 32000)."""

    number = float(value)

    return int(number) if number.is_integer() else number


def episode_action(previous, current):
    """Classify what changed between two consecutive jobs in one episode."""

    if (previous.get('outcome') or 'success') == 'success':
        return 'sequence', ''

    old_queue = previous.get('queue') or ''
    new_queue = current.get('queue') or ''

    if old_queue != new_queue:
        return 'queue_change', f'{old_queue}->{new_queue}'

    old_flow = previous.get('flow_key') or ''
    new_flow = current.get('flow_key') or ''

    if old_flow != new_flow:
        return 'flow_change', f'{old_flow}->{new_flow}'

    old_params = aggregate.extract_params(previous.get('command'))
    new_params = aggregate.extract_params(current.get('command'))
    changed_list = []

    for key in sorted(set(old_params) | set(new_params)):
        if key in VOLATILE_PARAMS:
            continue

        old_value, new_value = old_params.get(key), new_params.get(key)

        # A literal rusage[mem=N] in the command text parses as a dirty
        # 'mem=N]' KV pair; it belongs to the rusage_change branch below,
        # not the param diff
        if key == 'mem' and (str(old_value).endswith(']') or str(new_value).endswith(']')):
            continue

        if old_value != new_value:
            changed_list.append(f'{key}:{old_value}->{new_value}')

    if changed_list:
        return 'param_change', ';'.join(changed_list[:8])

    # A reservation bump after a failure ("rusage 32G failed, 48G passed") is
    # the classic OOM recovery — worth its own edge detail
    old_mem = previous.get('rusage_mem') or 0
    new_mem = current.get('rusage_mem') or 0

    if old_mem != new_mem:
        return 'rusage_change', f'rusage_mem:{_fmt_mem(old_mem)}->{_fmt_mem(new_mem)}'

    return 'retry', ''


# Machine regression (e.g. jenkins chain) can submit tens of thousands of jobs
# under one cwd in a day; beyond this limit an episode stops being "one work
# session", so it is written as sequential parts (<id>-p1, <id>-p2, ...).
EPISODE_MAX_JOBS = 1000


def write_episodes(flow_conn, cluster, date, episodes_dict):
    """Write per-(user, project, cwd) episodes and their job sequence."""

    # One statement per table instead of two per episode: a machine regression
    # day holds tens of thousands of episodes, and on NFS each round-trip costs
    # ~9ms regardless of rows (measured 64k round-trips, 63s). episode_job
    # carries the date itself; episode_edge is reached through the episode ids
    # of that date, which a subquery supplies without a variable-number cap.
    flow_conn.execute('DELETE FROM episode_job WHERE date = ?', (date,))
    flow_conn.execute('DELETE FROM episode_edge WHERE episode_id IN'
                      ' (SELECT episode_id FROM episode WHERE date = ?)', (date,))

    flow_conn.execute('DELETE FROM episode WHERE date = ?', (date,))
    episode_rows, job_rows, edge_rows = [], [], []

    for key, items in episodes_dict.items():
        user, project, cwd = key
        base_id = hashlib.sha256(f'{cluster}|{user}|{project}|{cwd}|{date}'
                                 .encode('utf-8')).hexdigest()[:16]
        items.sort(key=lambda item: int(item['job']) if str(item.get('job', '')).isdigit() else 0)

        if len(items) <= EPISODE_MAX_JOBS:
            part_list = [items]
        else:
            part_list = [items[index:index + EPISODE_MAX_JOBS]
                         for index in range(0, len(items), EPISODE_MAX_JOBS)]

        for part, part_items in enumerate(part_list, 1):
            episode_id = base_id if len(part_list) == 1 else f'{base_id}-p{part}'
            episode_rows.append((episode_id, cluster, user, project, cwd, date,
                                 part_items[0].get('submitted_time') if part_items else '',
                                 part_items[-1].get('submitted_time') if part_items else '',
                                 len(part_items), date))
            previous = None

            for seq, item in enumerate(part_items):
                job_rows.append((episode_id, item.get('job'), seq, date, item.get('flow_key')))

                if previous is not None:
                    relation, detail = episode_action(previous, item)

                    # sequence 边是同一会话内的线性顺序，可由 episode_job.seq
                    # 推导，不落库
                    if relation != 'sequence':
                        edge_rows.append((episode_id, previous.get('job'), item.get('job'),
                                          relation, detail))

                previous = item

    flow_conn.executemany('INSERT OR REPLACE INTO episode'
                          ' (episode_id, cluster, user, project, cwd, date, start_time, end_time,'
                          ' jobs, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', episode_rows)
    flow_conn.executemany('INSERT OR REPLACE INTO episode_job'
                          ' (episode_id, job, seq, date, flow_key) VALUES (?, ?, ?, ?, ?)',
                          job_rows)
    flow_conn.executemany('INSERT OR REPLACE INTO episode_edge'
                          ' (episode_id, from_job, to_job, relation, detail)'
                          ' VALUES (?, ?, ?, ?, ?)', edge_rows)

    return len(episode_rows)


EPISODE_STAMP_PREFIX = 'episode_edge_stamp_'

# Bump when the episode classification semantics change, so every stored stamp
# invalidates even if the bytecode fingerprint below happens to collide.
EPISODE_LOGIC_VERSION = 1


def _code_fingerprint(func):
    """Fingerprint a function's bytecode and constants without memory addresses.

    ``str(co_consts)`` embeds the repr of nested code objects (e.g. generator
    expressions), whose repr contains the process memory address — so a stamp
    built from it differs on every new build process and the incremental
    episode rebuild can never skip an unchanged date.
    """

    def stable(value):
        if isinstance(value, types.CodeType):
            return 'code:' + content_hash(str(value.co_code) + '/' + '/'.join(value.co_names))

        return repr(value)

    constants = '|'.join(stable(value) for value in func.__code__.co_consts)

    return content_hash(str(func.__code__.co_code) + '|' + constants)


def is_dispatch_flow_key(flow_key, profile):
    """True when a flow is a configured dispatch wrapper, not real workload.

    vManager entries such as vm_remote_job2 / ncrun_l only forward work to
    inner jobs; counting them as ordinary flows makes a few shell commands
    dominate the knowledge directory (75.9% of jobs in the IC1 sample).
    """

    for pattern in getattr(profile, 'dispatch_wrapper_flow_patterns', []):
        if pattern.search(flow_key or ''):
            return True

    return False


def episode_edge_stamp(root, cluster, date):
    """Fingerprint the L0 inputs an episode-edge rebuild of one date depends on.

    Edge relations come from queue/flow_key/outcome/command plus the episode
    ordering, so a count and summed lengths fingerprint a day cheaply: an
    unchanged day costs one aggregate scan of its own small day database
    instead of a delete+insert of its whole edge set. The prefix fingerprints
    the classification logic itself (episode_action with its VOLATILE_PARAMS
    and extract_params): the automatic path is the incremental rebuild, so a
    logic upgrade must invalidate every stamp or it never propagates to
    unchanged dates.
    """

    logic = content_hash('|'.join((
        str(EPISODE_LOGIC_VERSION),
        _code_fingerprint(episode_action),
        _code_fingerprint(aggregate.extract_params),
        command.KV_PATTERN.pattern,
        '|'.join(sorted(VOLATILE_PARAMS)))))

    try:
        flow_conn = storage.connect_ro(os.path.join(storage.store_dir(root, cluster), 'flow.db'))
    except sqlite3.DatabaseError as error:
        print(f'*Warning*: episode stamp day {date} skipped: {error}', file=sys.stderr)
        return ''

    try:
        flow_row = flow_conn.execute(
            '''SELECT COUNT(*), COALESCE(TOTAL(ej.seq), 0)
                 FROM episode_job ej JOIN episode ep ON ep.episode_id = ej.episode_id
                WHERE ep.date = ?''', (date,)).fetchone()
    except sqlite3.DatabaseError as error:
        print(f'*Warning*: episode stamp day {date} skipped: {error}', file=sys.stderr)
        return ''
    finally:
        flow_conn.close()

    try:
        day_conn = storage.connect_ro(storage.trace_day_path(root, cluster, date))
    except sqlite3.DatabaseError as error:
        print(f'*Warning*: episode stamp day {date} skipped: {error}', file=sys.stderr)
        return ''

    try:
        day_row = day_conn.execute(
            '''SELECT COUNT(*), COALESCE(TOTAL(LENGTH(COALESCE(queue, ''))
                                            + LENGTH(COALESCE(flow_key, ''))
                                            + LENGTH(COALESCE(outcome, ''))
                                            + LENGTH(COALESCE(command, ''))), 0)
                 FROM job''').fetchone()
    except sqlite3.DatabaseError as error:
        print(f'*Warning*: episode stamp day {date} skipped: {error}', file=sys.stderr)
        return ''
    finally:
        day_conn.close()

    return f'{logic}:{flow_row[0]}:{flow_row[1]:.0f}:{day_row[0]}:{day_row[1]:.0f}'


def episode_worker_count():
    """Parallel episode-day workers: CPU-bound grouping, capped at 4."""

    cpus = os.cpu_count() or 4

    return max(1, min(4, cpus // 2))


def _episode_day_edges(root, cluster, date):
    """Read-only worker of one date's episode-edge rebuild; picklable, no writes.

    Loads the day's job facts with one sequential scan of the small day
    database instead of random page reads across a giant trace.db, then walks
    that date's episode_job sequence in memory. Returns
    (date, episode_count, edges_list), or (date, None, None) when the day
    database is unreadable — the None counts are a sentinel the caller must
    not confuse with "no edges" (deleting the day's edges on a read failure
    would lose them forever, F9601).
    """

    # flow.db can be unreachable on its own (NFS half-copy / lock): degrade to
    # "skip this day" via the same None sentinel as day_conn, instead of letting
    # the exception escape and abort the whole episode rebuild batch.
    try:
        flow_conn = storage.connect_ro(os.path.join(storage.store_dir(root, cluster), 'flow.db'))
    except sqlite3.DatabaseError as error:
        print(f'*Warning*: episode day {date} skipped: {error}', file=sys.stderr)
        return date, None, None

    try:
        day_conn = storage.connect_ro(storage.trace_day_path(root, cluster, date))
    except sqlite3.DatabaseError as error:
        flow_conn.close()
        print(f'*Warning*: episode day {date} skipped: {error}', file=sys.stderr)
        return date, None, None

    try:
        jobs_dict = {}

        for job, queue, job_command, outcome, exit_code, term_signal, rusage_mem in day_conn.execute(
                'SELECT job, queue, command, outcome, exit_code, term_signal, rusage_mem FROM job'):
            jobs_dict[job] = {'job': job, 'queue': queue or '', 'command': job_command or '',
                              'outcome': outcome or '', 'exit_code': exit_code or '',
                              'term_signal': term_signal or '', 'flow_key': '',
                              'rusage_mem': to_float(rusage_mem) or 0}

        episode_count = 0
        edges_list = []
        previous = None
        previous_episode = None

        for episode_id, job, flow_key in flow_conn.execute(
                '''SELECT ej.episode_id, ej.job, ej.flow_key
                     FROM episode_job ej
                     JOIN episode ep ON ep.episode_id = ej.episode_id
                    WHERE ep.date = ?
                    ORDER BY ej.episode_id, ej.seq''', (date,)):
            if episode_id != previous_episode:
                previous = None
                previous_episode = episode_id
                episode_count += 1

            current = jobs_dict.get(job)

            if current is None:
                continue

            current['flow_key'] = flow_key or ''

            if previous is not None:
                relation, detail = episode_action(previous, current)

                # sequence 边可由 episode_job.seq 推导，不落库（与
                # write_episodes 一致）
                if relation != 'sequence':
                    edges_list.append((episode_id, previous['job'], job, relation, detail))

            previous = current
    except sqlite3.DatabaseError as error:
        print(f'*Warning*: episode day {date} skipped: {error}', file=sys.stderr)
        return date, None, None
    finally:
        flow_conn.close()
        day_conn.close()

    return date, episode_count, edges_list


def rebuild_episode_edges(root, cluster, window_days=30, end_date='', incremental=False):
    """Recompute episode_edge relations from L0/episode_job without re-mining.

    incremental=True only rebuilds the window dates whose L0 inputs changed
    since the last rebuild (per-date fingerprint in flow.meta); the default
    keeps the full-window rebuild for one-off repairs.
    Each changed date is computed in a forked read-only worker; all writes
    stay in this connection, so parallel workers never contend on flow.db.
    failure_recovery is delegated to recovery.rebuild: it classifies actions
    (script_change / manual_fix / ...) with Laplace-smoothed confidence
    and deletes per flow_key, so a narrow window can never wipe the knowledge of
    flows outside it.
    """

    flow_conn, _global_conn, case_conn = storage.open_store(root, cluster)

    try:
        dates_mined = storage.trace_dates(root, cluster)
        end = end_date or (dates_mined[-1] if dates_mined else '')

        if not end:
            return {'episodes': 0, 'edges': 0, 'recovery': 0, 'rebuilt_dates': 0,
                    'start': '', 'end': ''}

        anchor = datetime.datetime.strptime(end, '%Y%m%d').date()
        start = (anchor - datetime.timedelta(days=max(int(window_days) - 1, 0))).strftime('%Y%m%d')
        dates_list = [row[0] for row in flow_conn.execute(
            'SELECT DISTINCT date FROM episode WHERE date >= ? AND date <= ? ORDER BY date',
            (start, end))]
        # Episode retention can outlive the per-day trace db; a missing day
        # cannot be rebuilt, so skip it instead of aborting the whole pass
        dates_list = [date for date in dates_list
                      if os.path.isfile(storage.trace_day_path(root, cluster, date))]
        stamps_dict = dict(flow_conn.execute('SELECT key, value FROM meta'))
        changed_dates = []

        for date in dates_list:
            stamp = episode_edge_stamp(root, cluster, date)

            if not stamp:
                # Corrupt day database: it was skipped (and warned about)
                # above; do not schedule a rebuild whose stamp cannot be read.
                continue

            if incremental and stamps_dict.get(f'{EPISODE_STAMP_PREFIX}{date}') == stamp:
                continue

            # The stamp is cached here: reading it again after the day's edge
            # writes would open a second connection while this one still holds
            # the uncommitted write lock.
            changed_dates.append((date, stamp))

        episode_count = 0
        edge_rows = []

        if changed_dates:
            worker = functools.partial(_episode_day_edges, root, cluster)
            failed_dates = set()

            with concurrent.futures.ProcessPoolExecutor(
                    max_workers=min(len(changed_dates), episode_worker_count())) as executor:
                for _date, count, date_edges in executor.map(worker,
                                                              [item[0] for item in changed_dates]):
                    # count None = unreadable day database. The day's edges
                    # must stay untouched and its stamp uncached, or
                    # incremental mode would never rebuild them (F9601).
                    if count is None:
                        failed_dates.add(_date)
                        continue

                    date_ids = [row[0] for row in flow_conn.execute(
                        'SELECT episode_id FROM episode WHERE date = ?', (_date,))]

                    for index in range(0, len(date_ids), 500):
                        flow_conn.executemany('DELETE FROM episode_edge WHERE episode_id = ?',
                                               [(item,) for item in date_ids[index:index + 500]])

                    flow_conn.executemany(
                        'INSERT OR REPLACE INTO episode_edge (episode_id, from_job, to_job, relation,'
                        ' detail) VALUES (?, ?, ?, ?, ?)', date_edges)
                    edge_rows.extend(date_edges)
                    episode_count += count

            for date, stamp in changed_dates:
                if date in failed_dates:
                    continue

                stamps_dict[f'{EPISODE_STAMP_PREFIX}{date}'] = stamp

            # Commit the edges first: recovery.rebuild opens its own connection
            # and must see the freshly written episode_edge rows.
            storage.commit_with_retry(flow_conn)
            storage.set_meta(flow_conn, {key: stamps_dict[key] for key in
                                        (f'{EPISODE_STAMP_PREFIX}{date}' for date in dates_list)
                                        if key in stamps_dict})

        recovery_result = recovery.rebuild(root, cluster, window_days, end)

        return {'episodes': episode_count, 'edges': len(edge_rows),
                'recovery': recovery_result.get('actions', 0), 'rebuilt_dates': len(changed_dates),
                'start': start, 'end': end}
    finally:
        flow_conn.close()
        _global_conn.close()
        case_conn.close()


def collect_date(records_iter, profile, cluster, date, stats_dict, roles_dict=None,
                 progress=None):
    """Aggregate one date's job records into L0 rows and per-flow structures.

    The submit origin (login / compute) is recorded per job in L0 for analysis
    and display, but it does NOT filter flows: a vManager dispatch server is a
    compute host yet its flow is essential knowledge.
    """

    rows_list = []
    flows_dict = {}
    cases_dict = {}
    representatives_dict = {}
    episodes_dict = {}
    roles_dict = roles_dict or {}
    stats_dict['origin_jobs'] = stats_dict.get('origin_jobs', collections.Counter())
    stats_dict['submit_hosts'] = stats_dict.get('submit_hosts', collections.Counter())
    stats_dict['exec_hosts'] = stats_dict.get('exec_hosts', collections.Counter())

    processed = 0
    flow_key_cache = {}
    tool_version_cache = {}
    cwd_ok_cache = {}

    for record in records_iter:
        processed += 1

        if progress and processed % PROGRESS_EVERY == 0:
            progress(processed)

        parsed_dict = source.parse_job_info(record.get('job_info'))
        submit_host = record.get('submit_host') or parsed_dict.get('submit_host')
        exec_host = record.get('exec_host') or parsed_dict.get('exec_host')
        parsed_host = normalize_host(submit_host)

        if parsed_host:
            stats_dict['submit_hosts'][parsed_host] += 1

        exec_host = normalize_host(exec_host)

        if exec_host:
            stats_dict['exec_hosts'][exec_host] += 1

        origin = resolve_origin(parsed_host, roles_dict, profile)
        row_dict = l0_row(record, cluster, date, origin, parsed_dict)
        command_text = record.get('command') or ''
        cwd_text = record.get('cwd') or ''
        cache_key = (command_text, cwd_text)
        flow_key = flow_key_cache.get(cache_key)

        if flow_key is None:
            flow_key = aggregate.flow_key(command_text, cwd_text, profile)
            flow_key_cache[cache_key] = flow_key

        outcome = classify_outcome(record)
        row_dict['flow_key'] = flow_key
        row_dict['stage'] = quick_stage(record.get('command'), record.get('cwd'), profile,
                                        flow_key=flow_key)
        row_dict['outcome'] = outcome
        rows_list.append(row_dict)
        entry = flows_dict.setdefault(flow_key, {
            'jobs': 0, 'users': collections.Counter(), 'exit': collections.Counter(),
            'params': collections.defaultdict(collections.Counter),
            'queues': collections.Counter(),
            'mem_list': [], 'first_seen': date, 'last_seen': date,
            'entry_command': (record.get('command') or '')[:400],
            'cwds': collections.Counter(), 'outcomes': collections.Counter(),
            # (tool, version, source) -> jobs. Counted over every job because
            # a flow's tool version is a distribution, not one sample's value:
            # picking a single representative records whichever version that
            # one job happened to use.
            'tool_versions': collections.Counter(),
        })
        entry['jobs'] += 1
        entry['users'][record.get('user')] += 1
        version_key = (command_text, flow_key)
        versions_list = tool_version_cache.get(version_key)

        if versions_list is None:
            versions_list = tool_version_keys(command_text, flow_key, profile)
            tool_version_cache[version_key] = versions_list

        entry['tool_versions'].update(versions_list)
        # A signal/limit kill can carry an empty or "0" exit code; key it by
        # the signal so the exit histogram (and cum_fails derived from it)
        # keeps counting it as a failure instead of folding it into a success
        # bucket.
        exit_key = record.get('exit_code') or '<empty>'

        if exit_key in source.SUCCESS_EXIT_CODES and source.is_failure(record):
            # A status-only failure (EXIT with no signal) has no signal name;
            # key it by outcome like stats.py does instead of an empty bucket.
            signal = (record.get('term_signal') or '').strip() or outcome
            exit_key = f'signal:{signal}'

        entry['exit'][exit_key] += 1
        entry['cwds'][record.get('cwd') or ''] += 1
        entry['outcomes'][outcome] += 1

        episode_key = (record.get('user'), record.get('project'), record.get('cwd') or '')
        episodes_dict.setdefault(episode_key, []).append({
            'job': record.get('job'), 'submitted_time': record.get('submitted_time') or '',
            'exit_code': record.get('exit_code') or '', 'flow_key': flow_key,
            # write_episodes runs episode_action on these items; without
            # outcome/queue/command every previous job defaults to success
            # and no non-sequence edge is ever written. queue stays raw (no
            # strip) so this path classifies exactly like the L0 rebuild path
            'outcome': outcome, 'queue': record.get('queue') or '',
            'command': record.get('command') or '',
            'rusage_mem': to_float(record.get('rusage_mem')) or 0,
        })

        mem_value = to_float(record.get('rusage_mem'))

        if mem_value:
            entry['mem_list'].append(mem_value)

        queue = (record.get('queue') or '').strip()

        if queue:
            entry['queues'][queue] += 1

        for param_key, param_value in aggregate.extract_params(record.get('command'),
                                                                drop_rusage=True).items():
            entry['params'][param_key][param_value] += 1

        _, group_name, case_name = job_parts(record.get('job_name'), profile.job_name_separator)
        case_key = (flow_key, group_name, case_name)
        case_entry = cases_dict.setdefault(case_key, {
            'jobs': 0, 'fails': 0, 'sample_jobs': [], 'mem_list': [],
            'signatures': collections.Counter(), 'outcomes': collections.Counter(),
            'fail_outcomes': collections.Counter(),
        })
        case_entry['jobs'] += 1
        case_entry['outcomes'][outcome] += 1

        if source.is_failure(record):
            case_entry['fails'] += 1
            case_entry['signatures'][failure_signature(record)] += 1
            case_entry['fail_outcomes'][outcome] += 1

            if len(case_entry['sample_jobs']) < MAX_SAMPLE_JOBS:
                case_entry['sample_jobs'].append(str(record.get('job')))

        if mem_value:
            case_entry['mem_list'].append(mem_value)

        picked = representatives_dict.get(flow_key)

        # isdir on an NFS path costs ~1.7ms, and a flow whose representative
        # has a dead cwd would re-stat every one of its jobs. Cache the
        # verdict per cwd: distinct cwds are far fewer than jobs.
        if picked is None or not picked['cwd_ok']:
            cwd_ok = cwd_ok_cache.get(cwd_text)

            if cwd_ok is None:
                cwd_ok = bool(cwd_text) and os.path.isdir(cwd_text)
                cwd_ok_cache[cwd_text] = cwd_ok

            if picked is None or cwd_ok:
                representatives_dict[flow_key] = {'cwd_ok': cwd_ok, 'record': record}

    # Host roles are learned from this very day, so the first mined day of a
    # store starts with an empty host_role table and resolve_origin classifies
    # everything as unknown. The day's own exec-host set is a complete
    # fallback: a submit host that also executed jobs is a dispatching compute
    # host, otherwise the command came from a submit-only login host.
    day_exec_set = set(stats_dict['exec_hosts'])

    for row_dict in rows_list:
        if row_dict['submit_origin'] != 'unknown':
            continue

        host = normalize_host(row_dict.get('submit_host'))

        if not host:
            continue

        row_dict['submit_origin'] = 'compute' if host in day_exec_set else 'login'

    stats_dict['origin_jobs'].update(row_dict['submit_origin']
                                     for row_dict in rows_list
                                     if row_dict['submit_origin'])

    stats_dict['jobs'] += len(rows_list)
    stats_dict['flows'] = len(flows_dict)
    stats_dict['cases'] = len(cases_dict)

    return rows_list, flows_dict, cases_dict, representatives_dict, episodes_dict


def has_structural_evidence(flow_key, record, profile):
    """Cheap check: does the flow have a readable Makefile or script on disk?"""

    if not profile.structural_fast_path:
        return False

    cwd = (record.get('cwd') or '').strip()

    if not cwd or not os.path.isdir(cwd):
        return False

    if flow_key.startswith('make '):
        _, resolved = deconstruct.find_makefile(cwd, record.get('command') or '', profile)

        return bool(resolved)

    if flow_key.startswith('script:'):
        segment = main_segment(record.get('command'), profile)
        payload = command.unwrap_utility(segment, profile) or segment
        words_list = payload.split()
        head = words_list[0] if words_list else ''
        path = head if head.startswith('/') else os.path.join(cwd, head)

        resolved, _, error = symlink.resolve_path(path, profile.max_symlink_depth)

        return bool(head) and not error and os.path.isfile(resolved)

    return False


DEMOTED_KEYS_META = 'demoted_flow_keys'


def read_demoted_keys(flow_conn):
    """Return the flow keys an earlier build demoted, kept in meta.

    purge_flow_keys removes the `flow` row, so "was this flow archived?" cannot
    answer "was it archived and then demoted?". Without that memory the
    structural fast path re-archived the same flow on the next build and
    flipped flow/flow_pending every day.
    """

    try:
        row = flow_conn.execute(
            'SELECT value FROM meta WHERE key = ?', (DEMOTED_KEYS_META,)).fetchone()
    except sqlite3.Error:
        return set()

    if not row or not row[0]:
        return set()

    try:
        parsed = json.loads(row[0])
    except (TypeError, ValueError):
        return set()

    # Only a list is this tool's own format; anything else (a hand-written
    # object, a bare string) would degrade to a meaningless set of characters.
    return set(parsed) if isinstance(parsed, list) else set()


def pending_row(entry):
    """Build one flow_pending tuple from an aggregated flow entry.

    fail_rate uses cum_fails (injected for every valid item before this is
    called, same basis as archived flows) so the observation area does not
    show a flat 0%.
    """

    total = entry.get('cum_jobs', entry['jobs'])
    fail_rate = round(100 * entry['cum_fails'] / total, 2) if total else 0.0

    return (entry['first_seen'], entry['last_seen'], entry['cum_days'], entry['cum_jobs'],
            entry['cum_users'], fail_rate, entry['entry_command'])


SESSION_RUN_SUFFIX = re.compile(r'__run_\d+$')


def build_session_job_index(day_conn, separator='___'):
    """Map inner-job name suffixes to (outcome, exit_code).

    LSF names a dispatched inner job "<session>___<group>___<case>__run_N",
    while the session file names it "<session>___<group>___<case>". Matching
    the suffix after the session segment links the two without replaying the
    whole job table per session. separator comes from profile.job_name_separator
    so a site that renames the convention still matches.
    """

    # separator is typically '__'/'___', which are LIKE wildcards; escape them
    # so the filter only keeps real occurrences instead of matching everything.
    separator = separator or '___'
    like_value = '%' + separator.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    index = {}
    rows = day_conn.execute("SELECT job_name, outcome, exit_code FROM job"
                            " WHERE outcome != '' AND job_name LIKE ? ESCAPE '\\'",
                            (like_value,))

    for job_name, outcome, exit_code in rows:
        name = SESSION_RUN_SUFFIX.sub('', job_name or '')
        parts_list = name.split(separator)

        for start in range(1, len(parts_list)):
            key = separator.join(parts_list[start:])

            if key and key not in index:
                index[key] = (outcome or '', exit_code or '')

    return index


def match_session_job(index, fqn, separator='___'):
    """Return (outcome, exit_code) of the inner job behind one definition.

    The session file spells a run as '<test>___<run_id>', while LSF names the
    same job '<test>__run_<run_id>'; both forms are tried. separator follows
    profile.job_name_separator, same as build_session_job_index.
    """

    separator = separator or '___'
    parts_list = str(fqn or '').split(separator)
    candidates_list = []

    if len(parts_list) >= 2 and parts_list[-1].isdigit():
        base_suffix = separator.join(parts_list[1:-1])
        candidates_list.append(base_suffix + f'__run_{parts_list[-1]}')
        candidates_list.append(base_suffix)

    for start in range(1, len(parts_list)):
        candidates_list.append(separator.join(parts_list[start:]))

    for key in candidates_list:
        hit = index.get(key)

        if hit:
            return hit

    return '', ''


# Fallback for callers that pass nothing (tests, ad-hoc scripts). The real
# value always comes from profile.session_markers; snapshot.py writes one
# 'session:<marker>' row per entry of that same list.
SESSION_MARKERS = ('flow.json.gz', 'jobs_manager_launch.json')


def write_session_profiles(flow_conn, day_conn, cluster, date, session_markers=None,
                           separator='___', max_session_bytes=None):
    """Attach captured vManager session summaries to dispatch-wrapper flows.

    The session file lists the inner tests and parallel policy of a wrapper
    job; without it the dispatch layer (75.9% of jobs in the IC1 sample) is an
    opaque command name in the knowledge store.

    The snapshot side writes one row per profile.session_markers entry as
    'session:<marker>', so the read side must derive its filter from the same
    list. Hardcoding marker names here would silently return nothing as soon
    as a site renames them in the profile.
    """

    column_rows = flow_conn.execute('PRAGMA table_info(flow)').fetchall()

    if 'is_dispatch' not in {row[1] for row in column_rows}:
        return 0

    dispatch_set = {row[0] for row in flow_conn.execute(
        'SELECT flow_key FROM flow WHERE is_dispatch = 1')}

    if not dispatch_set:
        return 0

    markers_list = list(session_markers or SESSION_MARKERS)
    kinds_list = [f'session:{marker}' for marker in markers_list]
    placeholders = ','.join('?' * len(kinds_list))
    snapshot_rows = day_conn.execute(
        f'SELECT job, kind, dst_path FROM snapshot WHERE kind IN ({placeholders})',
        kinds_list).fetchall()
    # The session file carries job-definitions; the launch sidecar only holds
    # dispatch params and a log path. Split on that structure instead of on the
    # marker name, so any profile naming keeps working. Parse once and reuse:
    # an array job shares one session file across thousands of rows (52x on
    # IC1), so the cache is keyed by path, not (job, path).
    flow_paths_dict, launch_paths_dict, summary_cache = {}, {}, {}

    for job, kind, path in snapshot_rows:
        if not path:
            continue

        if path in summary_cache:
            summary_dict = summary_cache[path]
        else:
            try:
                summary_dict = session_parse.parse_session_summary(
                    path, max_bytes=max_session_bytes)
            except Exception as error:  # noqa: BLE001 - one bad session must not abort the day
                common.bprint(f'failed to parse session "{path}": {error}',
                              date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                summary_dict = None

            summary_cache[path] = summary_dict

        if summary_dict is None:
            continue

        if summary_dict['is_session_document']:
            flow_paths_dict.setdefault(job, path)
        else:
            launch_paths_dict.setdefault(job, path)

    written = 0
    seen_set = set()
    job_index = None

    for job, path in flow_paths_dict.items():
        if path in seen_set or not os.path.isfile(path):
            continue

        job_row = day_conn.execute('SELECT flow_key FROM job WHERE job = ?', (job,)).fetchone()

        if not job_row or job_row[0] not in dispatch_set:
            continue

        seen_set.add(path)
        summary_dict = summary_cache.get(path)

        if not summary_dict:
            continue

        launch_path = launch_paths_dict.get(job, '')

        if not launch_path:
            # Fall back to a sidecar next to the session file, using the
            # configured marker that is not the session file itself.
            for marker in markers_list:
                candidate = os.path.join(os.path.dirname(path), marker)

                if os.path.isfile(candidate) and candidate != path:
                    launch_path = candidate

                    break

        launch_dict = (session_parse.parse_launch_summary(launch_path)
                       if launch_path and os.path.isfile(launch_path) else {}) or {}
        revision_row = flow_conn.execute(
            'SELECT current_revision FROM flow WHERE flow_key = ?', (job_row[0],)).fetchone()
        revision = (revision_row[0] if revision_row else 0) or 0
        session_name = summary_dict['session_name'][:300]
        flow_conn.execute(
            'INSERT OR REPLACE INTO flow_session (flow_key, revision, session_name, jobs,'
            ' parallel, groups, tests, updated, dispatch_params, log_path, queuing_policy,'
            ' tools, logical_jobs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (job_row[0], revision, session_name, summary_dict['jobs'],
             summary_dict['parallel'],
             json.dumps(summary_dict['groups'], ensure_ascii=False),
             json.dumps(summary_dict['tests'], ensure_ascii=False),
             f'{cluster}:{date}', launch_dict.get('dispatch_params', ''),
             launch_dict.get('log', ''), launch_dict.get('queuing_policy', ''),
             json.dumps(summary_dict['tools'], ensure_ascii=False),
             summary_dict['logical_jobs']))
        jobs_list = session_parse.parse_session_jobs(path, max_bytes=max_session_bytes)

        if jobs_list:
            if job_index is None:
                job_index = build_session_job_index(day_conn, separator)

            flow_conn.execute('DELETE FROM flow_session_job WHERE flow_key = ? AND session_name = ?',
                              (job_row[0], session_name))
            flow_conn.executemany(
                'INSERT OR REPLACE INTO flow_session_job (flow_key, session_name, job_name,'
                ' logical, cmd_type, tool, dispatch_params, estimated_seconds, log_hint,'
                ' outcome, exit_code, updated)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                [(job_row[0], session_name, item['name'], item['logical'], item['cmd_type'],
                  item['tool'], item['dispatch_params'], item['estimated_seconds'],
                  item['log_hint']) + match_session_job(job_index, item['name'], separator)
                 + (f'{cluster}:{date}',) for item in jobs_list])

        written += 1

    if written:
        storage.commit_with_retry(flow_conn)

    return written


def write_flows(flow_conn, cluster, date, flows_dict, profile, representatives_dict, stats_dict,
                skip_dates=None):
    """Write L1/L2 rows under the admission rules.

    Classification exclusions (noise/gen/junk) never build a flow. Among the
    rest, a NEW flow is archived only when its cumulative jobs/users inside the
    retention window clear the threshold; until then it stays in flow_pending
    (observation area) and is promoted automatically on the day it qualifies.
    L0 keeps every job, so nothing is lost.
    """

    valid_items = {key: entry for key, entry in flows_dict.items()
                   if not key.startswith(('noise:', 'gen:', 'junk:'))}
    stats_dict['excluded_flows'] += len(flows_dict) - len(valid_items)

    # 逐日累计（幂等：先删当天，再写），用于跨窗口的 flow 规模判定
    flow_conn.execute('DELETE FROM flow_day WHERE date = ?', (date,))
    flow_conn.execute('DELETE FROM flow_day_user WHERE date = ?', (date,))
    flow_conn.executemany(
        'INSERT OR REPLACE INTO flow_day (flow_key, date, jobs, users, fails) VALUES (?, ?, ?, ?, ?)',
        [(flow_key, date, entry['jobs'], len(entry['users']),
          sum(count for code, count in entry['exit'].items()
              if source.is_failure_exit(code)))
         for flow_key, entry in valid_items.items()])
    flow_conn.executemany(
        'INSERT OR REPLACE INTO flow_day_user (flow_key, date, user) VALUES (?, ?, ?)',
        [(flow_key, date, user) for flow_key, entry in valid_items.items()
         for user in entry['users']])

    # 准入看全历史累计：复发证据不应随时间窗口滑出
    cumulative_dict = {}

    for flow_key, jobs, days_seen in flow_conn.execute(
            'SELECT flow_key, SUM(jobs), COUNT(DISTINCT date) FROM flow_day GROUP BY flow_key'):
        cumulative_dict[flow_key] = {'jobs': jobs or 0, 'days': days_seen or 0,
                                     'users': 0, 'fails': 0}

    for flow_key, fails in flow_conn.execute(
            'SELECT flow_key, SUM(fails) FROM flow_day GROUP BY flow_key'):
        if flow_key in cumulative_dict:
            cumulative_dict[flow_key]['fails'] = fails or 0

    for flow_key, users in flow_conn.execute(
            'SELECT flow_key, COUNT(DISTINCT user) FROM flow_day_user GROUP BY flow_key'):
        if flow_key in cumulative_dict:
            cumulative_dict[flow_key]['users'] = users or 0

    candidates_dict, new_pending_dict, structural_dict = {}, {}, {}
    demoted_list = []
    demoted_keys = read_demoted_keys(flow_conn)

    for flow_key, entry in valid_items.items():
        cumulative = cumulative_dict.get(flow_key) or {'jobs': entry['jobs'], 'days': 1,
                                                       'users': len(entry['users']), 'fails': 0}
        entry['cum_jobs'] = cumulative['jobs']
        entry['cum_days'] = cumulative['days']
        entry['cum_users'] = cumulative['users']
        entry['cum_fails'] = cumulative['fails']
        archived = flow_conn.execute('SELECT 1 FROM flow WHERE flow_key = ?', (flow_key,)).fetchone()

        if not profile.admits_flow(cumulative['jobs'], cumulative['days'],
                                   cumulative['users']):
            if archived:
                # The threshold was tightened after this flow was archived:
                # send it back to flow_pending instead of keeping a flow that
                # no longer meets the admission rule.
                demoted_list.append(flow_key)

            picked = representatives_dict.get(flow_key)

            # The structural fast path is for young, never-archived flows. A
            # flow that was demoted must go back to pending, not be purged and
            # then immediately re-promoted by structure. `archived` cannot
            # remember a demotion (the purge removed the `flow` row), so the
            # demoted keys are also carried in meta across builds.
            if (not archived and flow_key not in demoted_keys and picked
                    and cumulative['users'] >= profile.archive_min_users
                    and cumulative['days'] >= profile.structural_min_days
                    and has_structural_evidence(flow_key, picked['record'], profile)):
                structural_dict[flow_key] = entry
            else:
                new_pending_dict[flow_key] = pending_row(entry)
                stats_dict['pending_flows'] += 1

            continue

        candidates_dict[flow_key] = entry

    if demoted_list:
        storage.purge_flow_keys(flow_conn, demoted_list, drop_resource=True)
        storage.set_meta(flow_conn, {
            DEMOTED_KEYS_META: json.dumps(sorted(demoted_keys | set(demoted_list)))})
        stats_dict['demoted_flows'] += len(demoted_list)

    flow_dicts = {}

    for flow_key in list(candidates_dict) + list(structural_dict):
        picked = representatives_dict.get(flow_key)

        if picked:
            flow_dicts[flow_key] = deconstruct.deconstruct(picked['record'], profile)

    # 快速通道：结构解构成功即视为准入证据，不必等满 3 个活跃日
    for flow_key, entry in structural_dict.items():
        flow_dict = flow_dicts.get(flow_key)

        if flow_dict and flow_dict.get('resolution_status') == 'resolved':
            candidates_dict[flow_key] = entry
            stats_dict['structural_promotions'] += 1
        else:
            new_pending_dict[flow_key] = pending_row(entry)
            stats_dict['pending_flows'] += 1

    # flow_key already carries the scope (skeleton + scope), so identical step
    # chains under different scopes are different workloads. The old make-chain
    # dedup silently dropped every second make flow with the same steps and
    # never wrote it to flow or flow_pending; display-level folding of
    # "<cmd> @ <scope>" variants lives in jobmine_core.collapse_scope_variants.
    kept_items, kept_dicts = {}, {}

    for flow_key, entry in candidates_dict.items():
        kept_items[flow_key] = entry
        kept_dicts[flow_key] = flow_dicts.get(flow_key)

    flow_rows, param_rows, stats_rows, outcome_rows = [], [], [], []

    for flow_key, entry in kept_items.items():
        total = entry.get('cum_jobs', entry['jobs'])
        fails = entry.get('cum_fails', total - entry['exit'].get('<empty>', 0))
        users = entry.get('cum_users', len(entry['users']))
        fail_rate = 100 * fails / total if total else 0.0
        mem_median = statistics.median(entry['mem_list']) if entry['mem_list'] else None
        flow_rows.append((flow_key, entry['entry_command'], '', 'project', cluster,
                          total, users, round(fail_rate, 2),
                          entry['first_seen'], entry['last_seen'], '', '',
                          entry.get('cum_jobs', total), entry.get('cum_days', 1),
                          entry.get('cum_users', users), entry['last_seen'], 'active',
                          1 if is_dispatch_flow_key(flow_key, profile) else 0))
        stats_rows.append((flow_key, cluster, total, users,
                           round(fail_rate, 2), mem_median, entry['last_seen']))

        for param_key, counter in entry['params'].items():
            for value, count in counter.most_common(aggregate.MAX_VALUES):
                param_rows.append((flow_key, param_key, value[:300], count))

        for outcome, count in (entry.get('outcomes') or {}).items():
            outcome_rows.append((flow_key, outcome, count))

    flow_conn.executemany(
        '''INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,
                             fail_rate, first_seen, last_seen, step_chain_hash, resolution_status,
                             cum_jobs, cum_days, cum_users, last_active, status, is_dispatch)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(flow_key) DO UPDATE SET
               entry_command = excluded.entry_command,
               jobs = excluded.jobs, users = excluded.users, fail_rate = excluded.fail_rate,
               last_seen = MAX(flow.last_seen, excluded.last_seen),
               cum_jobs = excluded.cum_jobs, cum_days = excluded.cum_days,
               cum_users = excluded.cum_users, last_active = excluded.last_active,
               status = 'active', is_dispatch = excluded.is_dispatch,
               first_seen = CASE WHEN flow.first_seen = '' THEN excluded.first_seen ELSE flow.first_seen END''',
        flow_rows)
    # Statistics are a current view: drop this mine's flows before re-inserting,
    # otherwise parameter values that stopped appearing linger forever
    flow_keys_list = [(flow_key,) for flow_key in kept_items]

    # flow_resource is owned by stats.rebuild (actual usage); mine must not
    # delete or rewrite it, or readers see requested-memory values during a build
    for table in ('flow_param', 'flow_user', 'flow_exit', 'flow_outcome'):
        flow_conn.executemany(f'DELETE FROM {table} WHERE flow_key = ?', flow_keys_list)

    flow_conn.executemany(
        'INSERT OR REPLACE INTO flow_param (flow_key, param, value, count) VALUES (?, ?, ?, ?)',
        param_rows)
    flow_conn.executemany(
        'INSERT OR REPLACE INTO flow_stats (flow_key, cluster, jobs, users, fail_rate, median_mem_mb, last_seen)'
        ' VALUES (?, ?, ?, ?, ?, ?, ?)', stats_rows)

    for flow_key in kept_items:
        flow_conn.execute('DELETE FROM flow_pending WHERE flow_key = ?', (flow_key,))

    flow_conn.executemany('INSERT OR REPLACE INTO flow_pending (flow_key, first_seen, last_seen, days,'
                          ' jobs, users, fail_rate, entry_command) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                          [(key,) + values for key, values in new_pending_dict.items()])

    # A re-classification (new skeleton rules) drops a key from flow_day; a
    # pending row left behind without any day evidence would otherwise linger
    # in the observation area until retention. Skipped (corrupt) days keep
    # their pending rows: their evidence is missing only because we could not
    # read that day.
    skip_set = set(skip_dates or ()) | storage.read_skipped_dates(flow_conn)
    stale_list = [row[0] for row in flow_conn.execute(
        'SELECT p.flow_key, p.last_seen FROM flow_pending p'
        ' WHERE NOT EXISTS (SELECT 1 FROM flow_day d WHERE d.flow_key = p.flow_key)')
        if row[1] not in skip_set]

    if stale_list:
        flow_conn.executemany('DELETE FROM flow_pending WHERE flow_key = ?',
                              [(key,) for key in stale_list])
        stats_dict['stale_pending'] += len(stale_list)

    user_rows, exit_rows = [], []

    for flow_key, entry in kept_items.items():
        for user, count in entry['users'].most_common(20):
            user_rows.append((flow_key, user, count))

        for code, count in entry['exit'].most_common(10):
            exit_rows.append((flow_key, code, count))

    flow_conn.executemany('INSERT OR REPLACE INTO flow_user (flow_key, user, jobs)'
                          ' VALUES (?, ?, ?)', user_rows)
    flow_conn.executemany('INSERT OR REPLACE INTO flow_exit (flow_key, code, jobs)'
                          ' VALUES (?, ?, ?)', exit_rows)
    flow_conn.executemany('INSERT OR REPLACE INTO flow_outcome (flow_key, outcome, jobs)'
                          ' VALUES (?, ?, ?)', outcome_rows)
    storage.commit_with_retry(flow_conn)

    # A demoted flow that later clears the bar on its own is archived again:
    # drop it from the demoted memory so the mark does not outlive its reason.
    if demoted_keys & set(kept_items):
        storage.set_meta(flow_conn, {
            DEMOTED_KEYS_META: json.dumps(sorted(demoted_keys - set(kept_items)))})

    # Only hand-maintained rules drive history re-mining; the auto layer
    # changes every tune run and would label every revision "profile_change".
    profile_version = profile_hash_for_mining(profile)
    attribution_dict = {}

    for flow_key, flow_dict in kept_dicts.items():
        if flow_dict is None:
            continue

        chain_hash = step_chain_hash(flow_dict)
        struct_hash = structure_hash(flow_dict)
        env_fp = env_fingerprint(flow_dict)
        scope = flow_scope(flow_dict['methodology_files'])
        content_stage = stage_of_flow(flow_dict, profile, flow_key)
        stage = stage_of_flow(flow_dict, profile, flow_key, kept_items[flow_key].get('cwds'))
        stats_dict['deconstructed'] += 1

        if flow_dict['resolution_status'] != 'resolved':
            stats_dict['unresolved_flows'] += 1

        current_row = flow_conn.execute(
            'SELECT current_revision FROM flow WHERE flow_key = ?', (flow_key,)).fetchone()
        current_revision = current_row[0] if current_row else 0
        revision_row = None

        if current_revision:
            revision_row = flow_conn.execute(
                'SELECT structure_hash, env_fingerprint, profile_version FROM flow_revision'
                ' WHERE flow_key = ? AND revision = ?',
                (flow_key, current_revision)).fetchone()

        same_env = bool(revision_row) and ((not revision_row[1]) or revision_row[1] == env_fp)

        if revision_row and revision_row[0] == struct_hash and same_env:
            # Structure unchanged: extend the observation window only; an empty
            # fingerprint on an old revision is backfilled without a new revision.
            flow_conn.execute(
                'UPDATE flow_revision SET last_seen = ?, env_fingerprint = CASE'
                ' WHEN env_fingerprint = \'\' THEN ? ELSE env_fingerprint END'
                ' WHERE flow_key = ? AND revision = ?',
                (date, env_fp, flow_key, current_revision))
            # Content evidence may revise the stage; cwd evidence only fills an
            # unknown stage, so a weak day cannot downgrade or flip it.
            flow_conn.execute(
                '''UPDATE flow SET
                       stage = CASE WHEN ? != 'unknown' THEN ?
                                    WHEN stage IN ('', 'unknown') THEN ?
                                    ELSE stage END,
                       scope = ?, resolution_status = ?
                   WHERE flow_key = ?''',
                (content_stage, stage, stage, scope, flow_dict['resolution_status'], flow_key))
            write_flow_context(flow_conn, flow_key, current_revision, date, flow_dict,
                               kept_items[flow_key], profile, stage)
            attribution_dict[flow_key] = (current_revision, struct_hash, stage)
            stats_dict['unchanged_revisions'] += 1

            continue

        # A new revision whose step chain is empty while the previous revision
        # had steps means today's representative could not be deconstructed
        # (unreadable session, unreachable cwd). Creating the revision would
        # overwrite the only steps we have with nothing; keep the previous
        # revision and extend its observation window instead.
        if (current_revision and not flow_dict['steps']
                and flow_conn.execute(
                    'SELECT 1 FROM flow_step WHERE flow_key = ? AND revision = ? LIMIT 1',
                    (flow_key, current_revision)).fetchone()):
            flow_conn.execute(
                'UPDATE flow_revision SET last_seen = ? WHERE flow_key = ? AND revision = ?',
                (date, flow_key, current_revision))
            flow_conn.execute(
                '''UPDATE flow SET
                       stage = CASE WHEN ? != 'unknown' THEN ?
                                    WHEN stage IN ('', 'unknown') THEN ?
                                    ELSE stage END,
                       scope = ?, resolution_status = ?
                   WHERE flow_key = ?''',
                (content_stage, stage, stage, scope, flow_dict['resolution_status'], flow_key))
            # Today's empty-step hash does not describe the stored revision;
            # attribute jobs to the hash the revision was recorded with.
            attribution_dict[flow_key] = (
                current_revision, (revision_row[0] if revision_row else '') or struct_hash, stage)
            stats_dict['degraded_revisions'] += 1

            continue

        revision = current_revision + 1
        step_rows, variable_rows, config_rows, method_map_rows = [], [], [], []
        condition_rows = []

        for step in flow_dict['steps']:
            step_rows.append((flow_key, revision, step['seq'], step['step'][:200], step['target'][:200],
                              step['tool'], step['args'], step['source_file'], step['source_line']))

        for variable in flow_dict['variables']:
            variable_rows.append((flow_key, revision, variable['name'], variable['value'],
                                  variable['source_file'], variable['source_line'],
                                  variable['overridden_by']))

        for config_path, parsed in flow_dict['configs'].items():
            parsed_dict = dict(parsed)
            real_path = parsed_dict.pop('real_path', '')
            config_rows.append((revision, config_path, parsed_dict.get('kind', ''),
                                json.dumps(parsed_dict, ensure_ascii=False), real_path))

        for item in flow_dict['methodology_files']:
            method_map_rows.append((flow_key, revision, item['hash'], item['path']))

        for item in flow_dict.get('conditions') or []:
            condition_rows.append((flow_key, revision, item['condition'][:300], item['target'][:200],
                                   item['source_file'], item['source_line']))

        if revision > 1:
            previous_counts = flow_conn.execute(
                '''SELECT (SELECT COUNT(*) FROM flow_step WHERE flow_key = ? AND revision = ?),
                          (SELECT COUNT(*) FROM flow_variable WHERE flow_key = ? AND revision = ?),
                          (SELECT COUNT(*) FROM flow_config_ref WHERE flow_key = ? AND revision = ?)''',
                (flow_key, revision - 1) * 3).fetchone()
            changed_steps = abs(len(step_rows) - previous_counts[0])
            changed_vars = abs(len(variable_rows) - previous_counts[1])
            changed_configs = abs(len(config_rows) - previous_counts[2])
        else:
            changed_steps, changed_vars, changed_configs = 0, 0, 0

        if not current_revision:
            change_origin = 'initial'
        elif revision_row and (revision_row[2] or '') != profile_version:
            change_origin = 'profile_change'
        elif revision_row and revision_row[0] == struct_hash and not same_env:
            # Same structure, only the tool version/environment changed
            # (module load upgrade). Calling that a file change misleads.
            change_origin = 'env_change'
        else:
            change_origin = 'file_change'

        flow_conn.execute(
            '''INSERT OR REPLACE INTO flow_revision
               (flow_key, revision, structure_hash, entry_command, step_chain_hash, profile_version,
                first_seen, last_seen, changed_steps, changed_vars, changed_configs,
                env_fingerprint, change_origin, is_current)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)''',
            (flow_key, revision, struct_hash, kept_items[flow_key]['entry_command'],
             chain_hash, profile_version, date, date,
             changed_steps, changed_vars, changed_configs, env_fp, change_origin))
        flow_conn.execute('UPDATE flow_revision SET is_current = 0 WHERE flow_key = ? AND revision != ?',
                          (flow_key, revision))

        flow_conn.executemany('INSERT OR REPLACE INTO flow_step (flow_key, revision, seq, step, target,'
                              ' tool, args, source_file, source_line)'
                              ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', step_rows)
        flow_conn.executemany('INSERT OR REPLACE INTO flow_variable (flow_key, revision, name, value,'
                              ' source_file, source_line, overridden_by)'
                              ' VALUES (?, ?, ?, ?, ?, ?, ?)', variable_rows)
        flow_conn.execute('DELETE FROM flow_condition WHERE flow_key = ? AND revision = ?',
                          (flow_key, revision))
        flow_conn.executemany('INSERT OR REPLACE INTO flow_condition (flow_key, revision, condition,'
                              ' target, source_file, source_line) VALUES (?, ?, ?, ?, ?, ?)',
                              condition_rows)

        for revision_value, config_path, kind, parsed_text, real_path in config_rows:
            digest = content_hash(parsed_text)
            flow_conn.execute('UPDATE config_file SET is_current = 0 WHERE path = ?', (config_path,))
            flow_conn.execute(
                '''INSERT INTO config_file (hash, path, kind, parsed, first_seen, last_seen,
                                            is_current, real_path)
                   VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(hash, path) DO UPDATE SET last_seen = excluded.last_seen,
                       is_current = 1, real_path = excluded.real_path''',
                (digest, config_path, kind, parsed_text, date, date, real_path))
            flow_conn.execute('INSERT OR REPLACE INTO flow_config_ref (flow_key, revision, path, hash)'
                              ' VALUES (?, ?, ?, ?)', (flow_key, revision_value, config_path, digest))

        for item in flow_dict['methodology_files']:
            flow_conn.execute('UPDATE methodology_file SET is_current = 0 WHERE path = ?', (item['path'],))
            flow_conn.execute(
                '''INSERT INTO methodology_file (hash, path, kind, lines, excerpt, shared_by_flows,
                                                 scope, clusters, first_seen, last_seen, is_current,
                                                 real_path)
                   VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(hash, path) DO UPDATE SET last_seen = excluded.last_seen,
                       is_current = 1, real_path = excluded.real_path''',
                (item['hash'], item['path'], item['kind'], item['lines'], item['excerpt'],
                 item['scope'], cluster, date, date, item.get('real_path', '')))

        flow_conn.executemany('INSERT OR REPLACE INTO flow_methodology (flow_key, revision, hash, path)'
                              ' VALUES (?, ?, ?, ?)', method_map_rows)
        flow_conn.executemany('INSERT OR REPLACE INTO flow_layout (flow_key, cwd, subdirs) VALUES (?, ?, ?)',
                              [(flow_key, flow_dict['layout']['cwd'],
                                ','.join(flow_dict['layout']['subdirs']))])
        write_revision_changes(flow_conn, flow_key, revision, current_revision)
        write_flow_context(flow_conn, flow_key, revision, date, flow_dict,
                           kept_items[flow_key], profile, stage)
        attribution_dict[flow_key] = (revision, struct_hash, stage)
        flow_conn.execute(
            '''UPDATE flow SET
                   stage = CASE WHEN ? != 'unknown' THEN ?
                                WHEN stage IN ('', 'unknown') THEN ?
                                ELSE stage END,
                   scope = ?, step_chain_hash = ?, resolution_status = ?,
                   current_revision = ?
               WHERE flow_key = ?''',
            (content_stage, stage, stage, scope, chain_hash,
             flow_dict['resolution_status'], revision, flow_key))
        stats_dict['new_revisions'] += 1

    # Orphans first: the counters below read flow/flow_methodology, so they
    # must run after the leftovers of an old classification are gone. A flow
    # whose only evidence day is corrupt (skipped) is not an orphan.
    stats_dict['orphan_flows'] += storage.drop_orphan_flows(flow_conn, drop_resource=True,
                                                             skip_dates=skip_dates)

    flow_conn.execute('''UPDATE methodology_file SET
        shared_by_flows = (SELECT COUNT(DISTINCT m.flow_key) FROM flow_methodology m
                             JOIN flow f ON f.flow_key = m.flow_key
                                       AND f.current_revision = m.revision
                            WHERE m.hash = methodology_file.hash
                              AND methodology_file.path = m.path),
        is_current = CASE WHEN EXISTS (
            SELECT 1 FROM flow_methodology m
              JOIN flow f ON f.flow_key = m.flow_key
                        AND f.current_revision = m.revision
             WHERE m.hash = methodology_file.hash
               AND methodology_file.path = m.path) THEN 1 ELSE 0 END''')

    storage.commit_with_retry(flow_conn)

    return stats_dict, attribution_dict


def failure_signature(record):
    """Build the failure signature of one job.

    An exit code of 128..159 follows the shell convention 128+signal — the job
    was killed by a signal rather than the command failing itself — so the
    decoded signal number is shown alongside. Higher codes (the ubiquitous 255
    = -1, tool-specific 247) are the command's own exit codes, not signals.
    """

    exit_code = record.get('exit_code') or '-'

    if str(exit_code).strip().isdigit() and 128 <= int(exit_code) <= 159:
        return (f"exit={exit_code} term={record.get('term_signal') or '-'}"
                f' sig={int(exit_code) - 128}')

    return f"exit={exit_code} term={record.get('term_signal') or '-'}"


WRAPPER_LOG_CLASSES = (
    ('timeout', ('TimeoutException', 'Timeout exp', 'timed out')),
    ('exec_fail', ('VMRFEXEC', 'failed to execute')),
    # The third entry only documents the inner-exit log format: matching it
    # returns the same class as the fallback below.
    ('test_fail', ('NonzeroExitException', 'exited with exit code')),
)


def wrapper_log_class(log_excerpt, profile=None):
    """Classify a wrapper flow's failure from its captured log excerpt.

    The default classes follow one vManager remote-job runner's log formats: a
    timeout kill, a script that failed to execute, and anything else with a
    captured error line is the inner script/tool failing (the wrapper exit code
    below 128 already says the same). Signal kills never reach here: the exit
    signature decodes them as sig=N.

    Other sites run different dispatch wrappers with their own log wording, so
    both the token table and the signature prefix come from the profile.
    """

    classes = getattr(profile, 'wrapper_log_classes', None)
    classes = WRAPPER_LOG_CLASSES if classes is None else classes
    prefix = getattr(profile, 'wrapper_log_prefix', 'vm') or 'vm'

    for name, tokens in classes:
        if any(token in log_excerpt for token in tokens):
            return f'{prefix}:{name}'

    return f'{prefix}:test_fail'


def write_cases(case_conn, trace_conn, cluster, date, cases_dict, archived_set=None,
                profile=None):
    """Write L4 failure-type aggregates.

    One row per (flow, group, case): the denominator is every job of that case,
    so the failure rate is meaningful; the signature is the dominant failure
    signature among them. Wrapper flows (vManager remote jobs) refine the exit
    signature with the log-derived failure class: the wrapper exit code alone
    mixes timeouts, dispatch failures and inner test failures.
    """

    # Pre-load this day's ok snapshots once (job -> [(kind, dst_path)]).
    # read_log_excerpt / find_artifact_path used to run one indexed SELECT per
    # sample job; on IC1 that is ~30k queries against an ~800MB day db and was
    # the single largest cost of a mine (measured ~32 min of a 55-min mine).
    # One full scan (measured 0.6s) plus dict lookups removes the whole N+1.
    snapshot_map = {}

    for job, kind, dst_path in trace_conn.execute(
            "SELECT job, kind, dst_path FROM snapshot WHERE status = 'ok' AND dst_path != ''"):
        snapshot_map.setdefault(job, []).append((kind, dst_path))

    # Sort each job's rows the same way the old per-job SELECT did: rank first
    # (error/output/other), then kind ascending. Without the kind tiebreak the
    # stable sort keeps insertion order, which the SQL's auto-index walk does
    # not guarantee — same-rank files would be picked in a different order and
    # log_excerpt could drift between runs.
    rank_of = {'error': 0, 'output': 1}

    for rows_list in snapshot_map.values():
        rows_list.sort(key=lambda item: (rank_of.get(item[0], 2), item[0]))

    # Snippets are content-addressed (sha256 name), so one log is shared by many
    # cases; caching the parsed excerpt per dst_path turns the remaining file
    # reads into one per unique log (measured: 32min -> 1.6min for 28k cases).
    excerpt_cache = {}

    case_rows = []

    for (flow_key, group_name, case_name), entry in cases_dict.items():
        if not entry['fails'] or flow_key.startswith(('noise:', 'gen:', 'junk:')):
            continue

        if archived_set is not None and flow_key not in archived_set:
            continue

        signature = entry['signatures'].most_common(1)[0][0]
        case_id = hashlib.sha256(f'{cluster}|{flow_key}|{group_name}|{case_name}|{date}'
                                 .encode('utf-8')).hexdigest()[:16]
        mem_median = statistics.median(entry['mem_list']) if entry['mem_list'] else None
        log_excerpt = read_log_excerpt(
            trace_conn, entry['sample_jobs'],
            getattr(profile, 'log_echo_prefixes', None),
            snapshot_map=snapshot_map, excerpt_cache=excerpt_cache)

        if log_excerpt and any(pattern.search(flow_key)
                                for pattern in getattr(profile, 'wrapper_flow_patterns', ())):
            signature = f'{signature} {wrapper_log_class(log_excerpt, profile)}'

        fail_outcomes = entry.get('fail_outcomes') or {}
        outcome = (fail_outcomes.most_common(1)[0][0] if fail_outcomes
                   else ((entry.get('outcomes') or {}).most_common(1)[0][0]
                         if entry.get('outcomes') else ''))
        artifact_path = find_artifact_path(trace_conn, entry['sample_jobs'],
                                           snapshot_map=snapshot_map)
        case_rows.append((case_id, flow_key, cluster, group_name[:200], case_name[:200], signature,
                          entry['jobs'], entry['fails'],
                          round(100 * entry['fails'] / entry['jobs'], 2) if entry['jobs'] else 0.0,
                          date, date, ','.join(entry['sample_jobs']),
                          json.dumps({'median_mem_mb': mem_median}, ensure_ascii=False),
                          log_excerpt, outcome, artifact_path))

    case_conn.execute('DELETE FROM failure_case WHERE cluster = ? AND last_seen = ?', (cluster, date))
    case_conn.executemany(
        '''INSERT INTO failure_case (case_id, flow_key, cluster, group_name, case_name, signature,
                                     jobs, fails, fail_rate, first_seen, last_seen, sample_jobs,
                                     resource_profile, log_excerpt, outcome, artifact_path)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(case_id) DO UPDATE SET
               jobs = excluded.jobs, fails = excluded.fails, fail_rate = excluded.fail_rate,
               last_seen = excluded.last_seen, sample_jobs = excluded.sample_jobs,
               resource_profile = excluded.resource_profile, outcome = excluded.outcome,
               artifact_path = CASE WHEN excluded.artifact_path != '' THEN excluded.artifact_path
                                    ELSE failure_case.artifact_path END,
               log_excerpt = CASE WHEN excluded.log_excerpt != '' THEN excluded.log_excerpt
                                  ELSE failure_case.log_excerpt END''',
        case_rows)
    storage.commit_with_retry(case_conn)

    return len(case_rows)


def read_log_excerpt(trace_conn, sample_jobs_list, echo_prefixes=None, snapshot_map=None,
                     excerpt_cache=None):
    """Read the first error-looking line from a snapshot log, when one exists.

    Most captured logs are cwd_log finds: the LSF output/error files are usually
    gone by snapshot time, so the kind order is error/output first and then any
    remaining ok capture.

    snapshot_map: optional {job: [(kind, dst_path)]} preloaded by write_cases.
    When given, one dict lookup replaces a per-job SELECT (the N+1 that made a
    mine spend ~32 min here); without it the original query path is kept.
    excerpt_cache: optional {dst_path: excerpt} shared across cases; snippets
    are content-addressed so the same file recurs, and caching the parse keeps
    the reads to one per unique log.
    """

    for job in sample_jobs_list:
        if snapshot_map is not None:
            # snapshot_map is pre-sorted (rank, kind) to match the old SQL order
            rows_list = snapshot_map.get(str(job), ())
        else:
            rows_list = trace_conn.execute(
                'SELECT dst_path FROM snapshot WHERE job = ? AND status = \'ok\''
                " ORDER BY CASE kind WHEN 'error' THEN 0 WHEN 'output' THEN 1 ELSE 2 END",
                (job,)).fetchall()

        for row in rows_list:
            path = row[1] if snapshot_map is not None else row[0]

            if excerpt_cache is not None and path in excerpt_cache:
                excerpt = excerpt_cache[path]
            else:
                excerpt = first_error_line(path, echo_prefixes)

                if excerpt_cache is not None:
                    excerpt_cache[path] = excerpt

            if excerpt:
                return excerpt

    return ''


def find_artifact_path(trace_conn, sample_jobs_list, snapshot_map=None):
    """Return a captured log/report path for the first sample job, if any."""

    for job in sample_jobs_list:
        if snapshot_map is not None:
            # snapshot_map is pre-sorted (rank, kind) like the SQL below: the
            # LSF error/output file outranks a cwd log of the same job.
            rows_list = snapshot_map.get(str(job), ())

            if rows_list:
                return rows_list[0][1]

            continue

        row = trace_conn.execute('SELECT dst_path FROM snapshot WHERE job = ?'
                                 " AND status = 'ok' ORDER BY CASE kind WHEN 'error' THEN 0"
                                 " WHEN 'output' THEN 1 ELSE 2 END, kind LIMIT 1", (job,)).fetchone()

        if row:
            return row[0]

    return ''


ERROR_LINE_TOKENS = ('UVM_FATAL', 'UVM_ERROR', 'Error', 'ERROR', 'FATAL')
STRONG_ERROR_PATTERN = re.compile(r'(\*E,|\bUVM_(?:ERROR|FATAL)\b|\bERROR\s*[:[]'
                                  r'|\bFATAL\s*[:[]|Error-|\bError\s*[:[])')
# The tool echoes its own invocation at the top of most logs: a flag line such
# as "-DELAYED_DPI_ERROR" matches the bare ERROR token but says nothing about
# the failure, so it must never become the evidence excerpt.
#
# This is *not* the same list as profile.stage_tools: stage_tools maps a tool to
# a design stage, while this one answers "does this tool print its own command
# line at the top of its log". Reusing stage_tools here would swallow the real
# error lines of the 50-odd tools it also lists (tessent/conformal/spyglass/...),
# so keep the two separate and let a site extend this one via profile.
COMMAND_ECHO_PREFIXES = ('cd ', 'xrun ', 'vcs ', 'vlogan ', 'simv ', 'innovus ', 'genus ',
                         'tempus ', 'voltus ', 'calibre ', 'pt_shell ', 'dc_shell ')
# A weak leading hit (xrun style 'file: <path>' carries no diagnosis, python
# 'File "..."' tracebacks likewise) is followed by the next line, where the
# actual error message lives. Tool-name prefixes intentionally do not appear
# here: is_command_echo() already drops those lines, so listing them would be
# dead code.
WEAK_ERROR_LINE_PREFIXES = ('file: ', 'File "')
# UVM prints a report summary at the end of every run ("Number of demoted
# UVM_FATAL reports : 0"); it names the tokens but is not an error.
REPORT_SUMMARY_PATTERN = re.compile(
    r'(?i)(?:number|count|total)[^:\n]{0,40}(?:uvm_)?(?:error|fatal)'
    r'|uvm\s+report\s+summary'
    r'|(?:uvm_)?(?:error|fatal)\s*:\s*\d+\s*$')


def is_command_echo(line, echo_prefixes=None):
    """True for a line that only echoes flags or the tool invocation."""

    stripped = line.strip()

    if not stripped:
        return True

    if stripped[0] in '-+':
        return True

    if echo_prefixes is None:
        echo_prefixes = COMMAND_ECHO_PREFIXES

    if stripped.startswith(echo_prefixes):
        return True

    # A single bare token is a flag/macro name, unless it is a real tool error
    # code (xmvlog: *E,xxx) that carries its own message.
    if ' ' not in stripped and not STRONG_ERROR_PATTERN.search(stripped):
        return True

    return False


def first_error_line(path, echo_prefixes=None):
    """Return the first real error line of a log file, or an empty string.

    Strong tool error codes are preferred over a bare 'Error' token, so a
    command-line echo containing e.g. -DELAYED_DPI_ERROR never wins. A weak
    leading hit is followed by the next line, where the diagnosis lives.
    """

    if os.path.islink(path) or not os.path.isfile(path):
        return ''

    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            lines_list = []

            for number, line in enumerate(handle):
                if number > 20000:
                    break

                lines_list.append(line.rstrip('\n'))

        fallback = ''

        for index, line in enumerate(lines_list):
            if is_command_echo(line, echo_prefixes) or REPORT_SUMMARY_PATTERN.search(line):
                continue

            # A warning notice that merely contains the word error ("WARNING -
            # Issue while generating TAT report ... parse error") is not the
            # failure line; keep scanning for a real diagnostic.
            if is_benign_warning(line):
                continue

            matched = line.strip()

            if (matched.startswith(WEAK_ERROR_LINE_PREFIXES)
                    and any(token in line for token in ERROR_LINE_TOKENS)):
                next_line = ''

                for candidate in lines_list[index + 1:]:
                    if candidate.strip():
                        next_line = candidate.strip()

                        break

                if next_line:
                    # Cap the echo first so a long command line cannot push
                    # the diagnostic line out of the excerpt; 200 + 1 + 99
                    # keeps the result within the 300-char contract.
                    return f'{matched[:200]} {next_line[:99]}'

                if not fallback:
                    fallback = matched

                continue

            if STRONG_ERROR_PATTERN.search(line):
                return matched[:300]

            if any(token in line for token in ERROR_LINE_TOKENS) and not fallback:
                fallback = matched

        return fallback[:300]
    except OSError:
        return ''


def scope_records(root, cluster, dates_list, read_l0, sample_limit=50000):
    """Yield lightweight (user, cwd, project) records for scope learning."""

    for date in dates_list:
        if read_l0 is None:
            db_path = source.cluster_db(root, cluster, date)

            if not os.path.isfile(db_path):
                continue

            records_iter = source.iter_jobs(db_path, ('user', 'cwd', 'project'))
        else:
            day_path = storage.trace_day_path(root, cluster, date)

            if not os.path.isfile(day_path):
                continue

            records_iter = None

            try:
                day_conn = storage.connect_ro(day_path)

                try:
                    records_iter = day_conn.execute(
                        'SELECT user, cwd, project FROM job WHERE date = ?',
                        (date,)).fetchall()
                finally:
                    day_conn.close()
            except sqlite3.DatabaseError as error:
                # A corrupt day must skip this date, not abort the whole build
                # (same contract as mine_dates); iter_jobs below is lazy, so
                # its first read is guarded by the same except.
                print(f'*Warning*: scope day {date} skipped: {error}', file=sys.stderr)
                continue

        try:
            for index, record in enumerate(records_iter):
                if sample_limit and index >= sample_limit:
                    break

                if read_l0 is None:
                    yield record.get('user'), record.get('cwd'), record.get('project')
                else:
                    yield record
        except sqlite3.DatabaseError as error:
            print(f'*Warning*: scope day {date} skipped: {error}', file=sys.stderr)
            continue


def persist_scope_candidates(root, cluster, candidates_list):
    """Store learned scope candidates in the cluster's profile_auto.json.

    Candidates live in scope_shadow/scope_evidence and never in
    flow_scope_patterns: a shadow rule only becomes effective after
    scope_eval promotes it, so neither history nor stamps can be invalidated
    by a single learning pass.
    """

    if not candidates_list:
        return

    path = os.path.join(storage.store_dir(root, cluster), 'profile_auto.json')
    data_dict = {}

    if os.path.isfile(path):
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                data_dict = json.load(handle)
        except (OSError, json.JSONDecodeError) as error:
            # A file that exists but cannot be read/parsed must NOT be
            # overwritten with a candidate-only state: that would silently
            # wipe every previously learned scope rule. Skip this round.
            common.bprint(f'cannot read "{path}": {error}, skip persisting scope candidates',
                          date_format='%Y-%m-%d %H:%M:%S', level='Warning')

            return

    evidence_dict = data_dict.setdefault('scope_evidence', {})
    shadow_list = data_dict.setdefault('scope_shadow', [])

    for item in candidates_list:
        if item['pattern'] not in shadow_list:
            shadow_list.append(item['pattern'])

        evidence_dict[item['pattern']] = {
            'values': item['values'], 'users': item['users'], 'jobs': item['jobs'],
            'samples': item['samples'],
        }

    data_dict['scope_shadow'] = sorted(shadow_list)[:32]
    tmp_path = path + '.tmp'

    with open(tmp_path, 'w', encoding='utf-8') as handle:
        json.dump(data_dict, handle, ensure_ascii=False, indent=2)
        handle.write('\n')

    os.replace(tmp_path, path)


def learn_scopes(root, cluster, dates_list, profile, read_l0,
                 known_patterns=None):
    """Learn scope candidates before aggregation; nothing takes effect here."""

    if not profile.auto_scope:
        return []

    candidates_list = scope.learn_scope_patterns(
        scope_records(root, cluster, dates_list, read_l0,
                      getattr(profile, 'scope_learn_sample_limit', 50000)),
        known_patterns=known_patterns if known_patterns is not None else profile.flow_scope_patterns,
        max_patterns=profile.scope_max_patterns)

    persist_scope_candidates(root, cluster, candidates_list)

    return candidates_list


def evaluate_scopes(root, cluster, dates_list, profile, read_l0, flow_conn,
                    learn=True):
    """Learn and evaluate scope rules against an already-open store."""

    scope_eval.seed_existing_rules(flow_conn, profile)
    active_before = scope_eval.active_patterns(flow_conn)
    learned_list = []

    if learn:
        known_patterns = list(profile.flow_scope_patterns) + active_before
        learned_list = learn_scopes(root, cluster, dates_list, profile, read_l0,
                                    known_patterns=known_patterns)

    active_list = scope_eval.refresh(root, cluster, dates_list, profile, learned_list,
                                     flow_conn)

    for pattern in active_list:
        if pattern not in profile.flow_scope_patterns:
            profile.flow_scope_patterns.append(pattern)

    # Scope-rule state changes must survive the connection close, including on
    # builds where mining itself is skipped.
    storage.commit_with_retry(flow_conn)

    return learned_list, active_list


def refresh_scope_rules(root, cluster, dates_list, profile, read_l0=None, learn=True):
    """Evaluate scope rules even when mining itself is skipped.

    Shadow rules need a consistent evaluation cadence; tying that to "mine
    actually ran" would stall them forever on an unchanged cluster.
    """

    flow_conn, _global_conn, case_conn = storage.open_store(root, cluster)

    try:
        return evaluate_scopes(root, cluster, dates_list, profile, read_l0,
                               flow_conn, learn=learn)
    finally:
        flow_conn.close()
        _global_conn.close()
        case_conn.close()


def mine_dates(root, cluster, dates_list, profile, stats_dict=None, read_l0=None,
               prepare_scopes=True):
    """Mine the given dates of one cluster into its knowledge store.

    read_l0, when given, is called with (day_conn, date) and returns the job
    records to use; otherwise the upstream sampling database is read. Per-day
    facts (job, job_param, origin_stat, snapshot) go into that date's
    trace/<date>.db; host_role and the global meta keys stay in trace.db.
    """

    flow_conn, global_conn, case_conn = storage.open_store(root, cluster)
    stats_dict = stats_dict if stats_dict is not None else collections.Counter()
    # Dates that could not be mined (corrupt day file): the caller must not
    # stamp them as mined, or the day would never be retried (F9606).
    skipped_dates = set()

    if prepare_scopes:
        learned_list, active_list = evaluate_scopes(root, cluster, dates_list, profile,
                                                    read_l0, flow_conn)
    else:
        learned_list = []
        active_list = scope_eval.active_patterns(flow_conn)

        for pattern in active_list:
            if pattern not in profile.flow_scope_patterns:
                profile.flow_scope_patterns.append(pattern)

    stats_dict['scope_patterns'] = len(active_list)
    stats_dict['scope_shadow'] = len([item for item in learned_list
                                      if item['pattern'] not in active_list])

    try:
        for date in dates_list:
            # A corrupt day file must skip this day, not abort the whole build:
            # an aborting build never reaches retention cleanup, so the bad day
            # could never be cleaned up (same contract as briefing.read_rows).
            try:
                day_conn = storage.open_trace_day(root, cluster, date)
            except sqlite3.DatabaseError as error:
                common.bprint(f'mine {cluster} {date} skipped: {error}',
                              date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                skipped_dates.add(date)
                continue

            try:
                if read_l0 is None:
                    db_path = source.cluster_db(root, cluster, date)

                    if not os.path.isfile(db_path):
                        common.bprint(f'sampling database not found, skipped: {db_path}',
                                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                        continue

                    records_iter = source.iter_jobs(db_path, source.JOB_COLUMNS)
                else:
                    records_iter = read_l0(day_conn, date)

                common.bprint(f'* {cluster} {date}: mining ...',
                              date_format='%Y-%m-%d %H:%M:%S', indent=4)
                roles_dict = load_host_roles(global_conn)
                origin_before = dict(stats_dict.get('origin_jobs', {}))
                stats_dict['submit_hosts'] = collections.Counter()
                stats_dict['exec_hosts'] = collections.Counter()

                def _progress(count, _date=date):
                    storage.touch_progress(root, cluster, f'mine {cluster} {_date} {count}')
                    common.bprint(f'{cluster} {_date}: {count} jobs processed ...',
                                  date_format='%Y-%m-%d %H:%M:%S', indent=6)

                rows_list, flows_dict, cases_dict, representatives_dict, episodes_dict = collect_date(
                    records_iter, profile, cluster, date, stats_dict, roles_dict,
                    progress=_progress)
                update_host_roles(global_conn, stats_dict['submit_hosts'],
                                  stats_dict['exec_hosts'], profile, date)
                origin_rows = [(date, origin, count - origin_before.get(origin, 0))
                               for origin, count in stats_dict.get('origin_jobs', {}).items()
                               if count - origin_before.get(origin, 0)]
                day_conn.execute('DELETE FROM origin_stat WHERE date = ?', (date,))
                day_conn.executemany('INSERT OR REPLACE INTO origin_stat (date, origin, jobs)'
                                     ' VALUES (?, ?, ?)', origin_rows)
                write_l0(day_conn, rows_list)
                failed_count = sum(count for entry in flows_dict.values()
                                   for outcome, count in entry['outcomes'].items()

                                   if outcome in ('tool_error', 'infra_signal',
                                                  'infra_oom', 'infra_kill'))
                # Mirror this day's origin tally into the global meta so report
                # can sum origins without opening every day db. Missing/corrupt
                # values fall back to the day-db scan in report.render.
                origin_meta = {origin: jobs for (_date, origin, jobs) in origin_rows}
                storage.set_meta(global_conn, {f'jobs_{date}': len(rows_list),
                                               f'failed_{date}': failed_count,
                                               f'origin_{date}': json.dumps(
                                                   origin_meta, ensure_ascii=False)})
                stats_dict['episodes'] = write_episodes(flow_conn, cluster, date, episodes_dict)
                stats_dict, attribution_dict = write_flows(
                    flow_conn, cluster, date, flows_dict, profile, representatives_dict, stats_dict,
                    skip_dates=skipped_dates)
                stats_dict['sessions'] = write_session_profiles(
                    flow_conn, day_conn, cluster, date,
                    getattr(profile, 'session_markers', None),
                    getattr(profile, 'job_name_separator', '___'),
                    getattr(profile, 'max_session_bytes', None))

                for flow_key, (revision, struct_hash, stage) in attribution_dict.items():
                    day_conn.execute('UPDATE job SET flow_revision = ?, structure_hash = ?, stage = ?'
                                     ' WHERE date = ? AND flow_key = ?',
                                     (revision, struct_hash, stage, date, flow_key))

                storage.commit_with_retry(day_conn)
                stats_lib.refresh_runtime(flow_conn, day_conn, cluster, date)
                archived_set = {row[0] for row in flow_conn.execute('SELECT flow_key FROM flow')}
                stats_dict['cases'] = write_cases(case_conn, day_conn, cluster, date,
                                                  cases_dict, archived_set, profile)
                stats_dict['dates'] += 1
                common.bprint(f'* {cluster} {date}: {len(rows_list)} jobs, {len(flows_dict)} flows,'
                              f' {stats_dict["cases"]} failure types',
                              date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except sqlite3.DatabaseError as error:
                # A corrupt upstream sampling db surfaces here (iter_jobs is a
                # lazy generator): skip this day, not the whole build.
                common.bprint(f'mine {cluster} {date} skipped: {error}',
                              date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                skipped_dates.add(date)
            finally:
                day_conn.close()

        storage.stamp(flow_conn, 'jobmine_build')
        storage.stamp(global_conn, 'jobmine_build')
        storage.stamp(case_conn, 'jobmine_build')
        # Persisted so the next build's orphan sweep — whose window may not
        # reach the corrupt day — protects the same flows (F10226).
        storage.remember_skipped_dates(flow_conn, skipped_dates, window=dates_list)
    finally:
        flow_conn.close()
        global_conn.close()
        case_conn.close()

    # Unconditional: stats_dict is shared across clusters in one build, so a
    # conditional write would leak the previous cluster's skipped dates into
    # this cluster's stamp decisions (F9606).
    stats_dict['skipped_dates'] = sorted(skipped_dates)

    return stats_dict


def recent_dates(days):
    """Return the last N calendar days, including today."""

    days = int(days)

    if days < 1:
        return []

    today = datetime.date.today()

    return [(today - datetime.timedelta(days=offset)).strftime('%Y%m%d')
            for offset in range(days - 1, -1, -1)]


def cleanup_cluster(root, cluster, expire_days_dict, revision_keep=12, content_keep=8,
                    dormant_days=90, dormant_keep_jobs=50):
    """Apply retention and lifecycle policy to one cluster's knowledge store."""

    removed_dict = storage.cleanup(storage.cleanup_targets(root, cluster), expire_days_dict,
                                   revision_keep, content_keep)
    flow_path = os.path.join(storage.store_dir(root, cluster), 'flow.db')
    dormant_count = storage.mark_dormant(flow_path, dormant_days, dormant_keep_jobs)

    if dormant_count:
        removed_dict['dormant'] = dormant_count

    return removed_dict
