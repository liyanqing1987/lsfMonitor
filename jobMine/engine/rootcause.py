# -*- coding: utf-8 -*-
################################
# File Name   : rootcause.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Failure root-cause classification from L0 facts and captured
#               logs.
################################

import collections
import datetime
import os
import re
import stat
from . import storage
from .util import LOG_SIGNALS, NOISE_PREFIXES, is_benign_warning, parse_time, to_float, window_bounds

FAILED_OUTCOMES = ('tool_error', 'infra_signal', 'infra_oom', 'infra_kill')
MAX_LOG_BYTES = 256 * 1024
MAX_SAMPLES = 5
MAX_EVIDENCE = 3

# Strong log signals live in util so the snapshot sniff uses the same
# definition — a log line the analyzer scores can never be dropped upstream.

# Lines that look like errors but are license banners, shell init noise or
# environment notices; they must not become root-cause evidence.
LOG_NOISE = (
    re.compile(r'(?i)^\s*/*\s*(licensed products|license agreement|copyright)'),
    re.compile(r'(?i)unalias:\s*\S+\s*not found'),
    re.compile(r'(?i)^\s*(?:module|modulecmd)\b'),
    re.compile(r'(?i)^\s*warning:\s*(?:the )?(?:license|feature)'),
)

COMMAND_SIGNALS = (
    ('unresolved_variable', re.compile(r'(?:^|[\s;|&])(?:None|null|undefined)(?:[\s;|&]|$)')),
)

EXIT_CATEGORIES = {
    '126': 'permission',
    '127': 'command_error',
    '134': 'tool_crash',
    '137': 'infra_kill',
    '139': 'tool_crash',
    '143': 'infra_kill',
}

# LSF term signals are far more informative than exit codes; TERM_RUNLIMIT and
# TERM_MEMLIMIT are real root causes, TERM_OWNER is a user cancel, not a bug.
DEFAULT_DISPATCH_PATTERNS = ()

LSF_TERM_CATEGORIES = {
    'TERM_RUNLIMIT': 'walltime',
    'TERM_MEMLIMIT': 'oom',
    'TERM_DISK_LIMIT': 'disk_space',
    'TERM_OWNER': 'user_cancelled',
    'TERM_FORCE_ADMIN': 'admin_cancelled',
    'TERM_EXTERNAL_SIGNAL': 'external_signal',
    'TERM_PREEMPT': 'preempted',
    'TERM_HOST_DOWN': 'host_lost',
    'TERM_LOAD': 'load_kill',
}

SIGNAL_STRENGTH = {
    'license': 'high', 'oom': 'high', 'walltime': 'high', 'disk_space': 'high',
    'storage_io': 'high', 'command_error': 'high', 'syntax_error': 'high',
    'permission': 'high', 'test_failure': 'high', 'tool_error': 'medium',
}


def parse_run_limit(value):
    """Return the run limit in seconds (LSF 'HH:MM' or 'N min' forms)."""

    text = (value or '').strip()

    if not text:
        return None

    matched = re.match(r'^(\d+):(\d{2})(?::(\d{2}))?$', text)

    if matched:
        hours, minutes, seconds = (int(item or 0) for item in matched.groups())

        return hours * 3600 + minutes * 60 + seconds

    matched = re.match(r'^([\d.]+)\s*(?:min|minute)', text, re.I)

    if matched:
        return float(matched.group(1)) * 60

    matched = re.match(r'^([\d.]+)\s*(?:hour|hr)', text, re.I)

    if matched:
        return float(matched.group(1)) * 3600

    return to_float(text)


def runtime_seconds(record):
    """Return wall-clock runtime of one job, or None."""

    year = int(str(record.get('date') or '')[:4] or datetime.date.today().year)
    start = parse_time(record.get('started_time'), year)
    end = parse_time(record.get('finished_time'), year)

    if not start or not end:
        return None

    if end < start:
        end += datetime.timedelta(days=1)

    return (end - start).total_seconds()


def tool_error_patterns(profile):
    """Compile vendor log error prefixes from the profile (literal prefixes)."""

    patterns_list = []
    source_dict = getattr(profile, 'tool_error_patterns', None) or {}

    for tool, items in source_dict.items():
        if tool.startswith('_') or not isinstance(items, (list, tuple)):
            continue

        for item in items:
            if not item or not isinstance(item, str):
                continue

            # 're:<expr>' is a regex (for vendor error code formats); plain
            # values are literal prefixes so a typo cannot become a regex.
            if item.startswith('re:'):
                try:
                    patterns_list.append(re.compile(item[3:]))
                except re.error:
                    continue
            else:
                patterns_list.append(re.compile(re.escape(item)))

    return tuple(patterns_list)


def _compiled_patterns(profile):
    """Cache tool_error_patterns on the profile object.

    Compiled vendor regexes are expensive to build and one profile classifies
    every failed job in a rebuild. Caching on the profile (not by id()) avoids
    id() reuse when profiles are short-lived.
    """

    if profile is None:
        return tool_error_patterns(profile)

    cached = getattr(profile, '_tool_error_patterns_cache', None)

    if cached is not None:
        return cached

    patterns = tool_error_patterns(profile)

    try:
        profile._tool_error_patterns_cache = patterns
    except (AttributeError, TypeError):
        pass

    return patterns


_LOG_EXCERPT_CACHE = collections.OrderedDict()  # type: dict[tuple, tuple]
_LOG_EXCERPT_CACHE_LIMIT = 200000


def log_excerpt(path, extra_patterns=()):
    """Read the highest-priority error signal from a captured log.

    Every line is examined (bounded by MAX_LOG_BYTES / 20000 lines) and the
    first evidence per category is kept, then LOG_SIGNALS order decides: an
    early generic ERROR must not hide a later license/OOM line.

    Vendor patterns (extra_patterns) describe the exact message format of a
    tool and therefore outrank the generic 'tool_error' regex regardless of
    line order. Without this a banner such as 'Using error checking mode'
    matches the generic pattern on an early line and permanently blocks the
    real 'Error-[TFAFTC]' diagnostic that follows.

    Results are cached by (path, mtime_ns, size, extra_patterns): one captured
    log is shared by thousands of failed jobs (198k references over 5k unique
    files on IC1), so re-reading and re-parsing it per job is pure waste.
    """

    if not path:
        return None

    try:
        file_stat = os.lstat(path)
    except OSError:
        return None

    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        return None

    patterns_tuple = extra_patterns if isinstance(extra_patterns, tuple) else tuple(extra_patterns)
    cache_key = (path, file_stat.st_mtime_ns, file_stat.st_size, patterns_tuple)

    if cache_key in _LOG_EXCERPT_CACHE:
        return _LOG_EXCERPT_CACHE[cache_key]

    found_dict = {}
    vendor_evidence = None

    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            text = handle.read(MAX_LOG_BYTES)
    except OSError:
        return None

    for number, line in enumerate(text.splitlines()):
        if number > 20000:
            break

        stripped = line.strip()

        if not stripped or any(pattern.search(stripped) for pattern in LOG_NOISE):
            continue

        vendor_hit = False

        if vendor_evidence is None:
            for pattern in patterns_tuple:
                if pattern.search(stripped):
                    vendor_evidence = stripped[:240]
                    vendor_hit = True
                    break

        # Warning-level lines are notices, not failure claims: "WARNING -
        # Issue while generating TAT report ... parse error", "Warning: License
        # will expire", "xmvlog: *W,NOTIND". They must not become evidence
        # unless they carry a non-zero error count or a hard-failure phrase;
        # an explicit vendor error pattern still outranks the generic filter.
        if not vendor_hit and is_benign_warning(stripped):
            continue

        for category, pattern in LOG_SIGNALS:
            if category not in found_dict and pattern.search(stripped):
                found_dict[category] = stripped[:240]

        if len(found_dict) == len(LOG_SIGNALS) and vendor_evidence is not None:
            break

    # A vendor-format match is stronger evidence than the generic catch-all.
    if vendor_evidence is not None:
        found_dict['tool_error'] = vendor_evidence

    result = None

    for category, _ in LOG_SIGNALS:
        if category in found_dict:
            result = (category, found_dict[category])
            break

    while _LOG_EXCERPT_CACHE and len(_LOG_EXCERPT_CACHE) >= _LOG_EXCERPT_CACHE_LIMIT:
        _LOG_EXCERPT_CACHE.popitem(last=False)

    _LOG_EXCERPT_CACHE[cache_key] = result

    return result


def classify_command(command):
    """Return (category, evidence) for a malformed command, or (None, '')."""

    text = command or ''

    for category, pattern in COMMAND_SIGNALS:
        matched = pattern.search(text)

        if matched:
            return category, matched.group(0).strip()[:160]

    return None, ''


def classify(record, log_paths=None, profile=None):
    """Classify one failed job.

    Returns {'category', 'evidence', 'source', 'confidence'}. Resource and
    command evidence are always available; log evidence is used when a
    captured artifact is readable. LSF term/exit maps and dispatch-wrapper
    patterns can be overridden from the profile for other scheduler dialects.
    """
    term_categories = (getattr(profile, 'term_categories', None)
                       or LSF_TERM_CATEGORIES)
    exit_categories = (getattr(profile, 'exit_categories', None)
                       or EXIT_CATEGORIES)

    command_category, command_evidence = classify_command(record.get('command'))

    for path in log_paths or ():
        found = log_excerpt(path, _compiled_patterns(profile))

        if found:
            category, evidence = found

            return {'category': category, 'evidence': evidence, 'source': 'log',
                    'confidence': SIGNAL_STRENGTH.get(category, 'medium')}

    term = (record.get('term_signal') or '').strip()
    exit_code = (record.get('exit_code') or '').strip()
    requested = to_float(record.get('rusage_mem'))
    actual = to_float(record.get('max_mem'))
    limit_seconds = parse_run_limit(record.get('run_limit'))
    runtime = runtime_seconds(record)

    term_upper = term.upper()

    # An explicit LSF term signal outranks the memory ratio: TERM_RUNLIMIT with
    # near-limit memory is a walltime kill, not an OOM.
    if term and term not in ('-', '0'):
        if term_upper in term_categories:
            return {'category': term_categories[term_upper],
                    'evidence': f'term_signal={term}',
                    'source': 'l0', 'confidence': 'high'}

        if term_upper in ('KILL', 'TERM', 'SIGKILL', 'SIGTERM') or term_upper.startswith('TERM_'):
            if limit_seconds and runtime and runtime >= limit_seconds * 0.95:
                return {'category': 'walltime',
                        'evidence': f'runtime {runtime:.0f}s >= run_limit {limit_seconds:.0f}s',
                        'source': 'resource', 'confidence': 'medium'}

            return {'category': 'infra_kill', 'evidence': f'term_signal={term}',
                    'source': 'l0', 'confidence': 'medium'}

        return {'category': 'tool_crash', 'evidence': f'term_signal={term}',
                'source': 'l0', 'confidence': 'medium'}

    # outcome=infra_oom 的判定条件（max_mem >= 0.98*rusage）与文件末尾的纯比例
    # 分支完全等价，故不在此处提前返回——否则会绕过下方的 exit/make/dispatch
    # 语义，把 make exit=2 等明确失败误判成 oom。唯一例外是 137(SIGKILL)：
    # 那是内核 OOM killer 的强信号，即便 exit 语义表把它映射为 infra_kill 也应
    # 判 oom。
    if record.get('outcome') == 'infra_oom' and exit_code == '137':
        return {'category': 'oom', 'evidence': 'outcome=infra_oom + exit=137',
                'source': 'l0', 'confidence': 'medium'}

    if command_category:
        return {'category': command_category, 'evidence': command_evidence,
                'source': 'command', 'confidence': 'medium'}

    if exit_code in exit_categories:
        category = exit_categories[exit_code]

        if category == 'infra_kill' and limit_seconds and runtime \
                and runtime >= limit_seconds * 0.95:
            category = 'walltime'

        return {'category': category, 'evidence': f'exit={exit_code}',
                'source': 'l0', 'confidence': 'medium'}

    flow_key = record.get('flow_key') or ''

    if flow_key.startswith('make ') and exit_code == '2':
        return {'category': 'make_recipe_failed', 'evidence': 'make exit=2 (a recipe failed)',
                'source': 'l0', 'confidence': 'low'}

    dispatch_patterns = (getattr(profile, 'dispatch_wrapper_flow_patterns', None)
                         or DEFAULT_DISPATCH_PATTERNS)

    if any(pattern.search(flow_key) for pattern in dispatch_patterns):
        return {'category': 'wrapper_exit',
                'evidence': f'dispatch wrapper exit={exit_code or "-"}',
                'source': 'l0', 'confidence': 'low'}

    # Memory ratio must not override a meaningful exit cause: `make exit=2` is
    # a recipe failure even when the job also filled its rusage. Ranked below
    # exit-code semantics; still medium when nothing else explains the failure.
    if requested and actual and actual >= requested * 0.98:
        return {'category': 'oom',
                'evidence': f'max_mem {actual:.0f}MB >= rusage {requested:.0f}MB',
                'source': 'resource', 'confidence': 'medium'}

    if requested and actual and actual >= requested * 0.9:
        return {'category': 'near_oom',
                'evidence': f'max_mem {actual:.0f}MB close to rusage {requested:.0f}MB',
                'source': 'resource', 'confidence': 'low'}

    return {'category': 'unknown', 'evidence': f'exit={exit_code or "-"} '
                                               f'term={term or "-"}',
            'source': 'l0', 'confidence': 'low'}


def snapshot_paths(root, cluster, start, end):
    """Return job -> [captured artifact paths] for the window's day databases."""

    paths_dict = collections.defaultdict(list)
    query = ("SELECT job, dst_path FROM snapshot"
             " WHERE status = 'ok' AND " + storage.SNAPSHOT_EVIDENCE_CLAUSE +
             " ORDER BY kind")

    for (job, path) in storage.iter_day_rows(root, cluster,
                                             storage.trace_dates(root, cluster, start, end),
                                             query, label='rootcause snapshot'):
        paths_dict[str(job)].append(path)

    return paths_dict


def rebuild(root, cluster, window_days=7, end_date='', flow_filter='', limit=0, profile=None):
    """Rebuild the root-cause table of one cluster from L0 and snapshot logs."""

    flow_conn, trace_conn, case_conn = storage.open_store(root, cluster)

    try:
        start, end = window_bounds(storage.trace_dates(root, cluster), window_days, end_date)

        if not end:
            return {'jobs': 0, 'flows': 0, 'categories': 0, 'start': '', 'end': ''}

        paths_dict = snapshot_paths(root, cluster, start, end)
        query = ('SELECT job, date, flow_key, user, queue, command, exit_code, term_signal,'
                 ' outcome, rusage_mem, max_mem, run_limit, started_time, finished_time'
                 ' FROM job WHERE date >= ? AND date <= ?')
        parameters = [start, end]

        if flow_filter:
            query += ' AND flow_key LIKE ?'
            parameters.append(f'{flow_filter}%')

        placeholders = ','.join('?' for _ in FAILED_OUTCOMES)
        query += f' AND outcome IN ({placeholders})'
        parameters.extend(FAILED_OUTCOMES)

        if limit:
            query += ' LIMIT ?'
            parameters.append(int(limit))

        aggregate = {}
        evidence_dict = collections.defaultdict(collections.Counter)
        sample_dict = collections.defaultdict(list)
        total = 0

        skipped_dates = set()

        def window_rows():
            """Stream the window's failed job rows, one whole day at a time.

            A day that raises mid-iteration (half-copied file) has already
            yielded part of its rows before iter_day_rows swallows the error
            and records the date in skipped_dates. Buffering per day and
            dropping a skipped day keeps a partially-read day out of every
            accumulator below — matching what stats does, so the root-cause
            rebuild and the stats rebuild agree on which days participated.
            """

            for date in storage.trace_dates(root, cluster, start, end):
                buffer_list = []

                for row in storage.iter_day_rows(root, cluster, [date],
                                                query, tuple(parameters), label='rootcause',
                                                skipped_dates=skipped_dates):
                    buffer_list.append(row)

                if date in skipped_dates:
                    continue

                yield from buffer_list

        for row in window_rows():
            (job, date, flow_key, user, queue, command, exit_code, term_signal, outcome,
             rusage_mem, max_mem, run_limit, started_time, finished_time) = row

            # Noise/gen/junk never become a flow and never reach failure_case;
            # root-cause must agree, or "unknown" fills up with wrapper commands
            # (one noise:lmstat entry alone was 60% of the unknown bucket).
            if (flow_key or '').startswith(NOISE_PREFIXES):
                continue

            record = {'job': job, 'date': date, 'flow_key': flow_key, 'user': user,
                      'queue': queue, 'command': command, 'exit_code': exit_code,
                      'term_signal': term_signal, 'outcome': outcome,
                      'rusage_mem': rusage_mem, 'max_mem': max_mem,
                      'run_limit': run_limit, 'started_time': started_time,
                      'finished_time': finished_time}
            result = classify(record, paths_dict.get(str(job)), profile)
            total += 1
            key = (flow_key or '', result['category'])
            aggregate[key] = aggregate.get(key, 0) + 1
            evidence_dict[key][result['evidence'][:160]] += 1

            if len(sample_dict[key]) < MAX_SAMPLES:
                sample_dict[key].append(f'{job}:{result["source"]}:{result["evidence"][:80]}')

        # A filtered rebuild must only replace the flows it analysed; deleting
        # the whole cluster made "rootcause --flow X" erase every other flow.
        if flow_filter:
            case_conn.execute('DELETE FROM root_cause WHERE cluster = ? AND flow_key LIKE ?',
                              (cluster, f'{flow_filter}%'))
        else:
            case_conn.execute('DELETE FROM root_cause WHERE cluster = ?', (cluster,))

        rows_list = []

        for (flow_key, category), jobs in aggregate.items():
            key = (flow_key, category)
            evidence_list = [item for item, _ in evidence_dict[key].most_common(MAX_EVIDENCE)]
            rows_list.append((cluster, flow_key, category, jobs,
                              '; '.join(evidence_list),
                              ','.join(sample_dict[key]),
                              start, end,
                              datetime.datetime.now().isoformat(timespec='seconds')))

        case_conn.executemany(
            'INSERT OR REPLACE INTO root_cause (cluster, flow_key, category, jobs, evidence,'
            ' sample_jobs, window_start, window_end, updated)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', rows_list)
        storage.commit_with_retry(case_conn)
        # Store the window so readers can state how fresh a verdict is without
        # recomputing it from the per-row window_start columns.
        storage.set_meta(case_conn, {'rootcause_window_days': str(window_days),
                                     'rootcause_start': start, 'rootcause_end': end})

        return {'jobs': total, 'flows': len({key[0] for key in aggregate}),
                'categories': len({key[1] for key in aggregate}),
                'start': start, 'end': end, 'window_days': window_days}
    finally:
        flow_conn.close()
        trace_conn.close()
        case_conn.close()


def explain(root, cluster, job_id, profile=None):
    """Explain one job: root cause, captured logs and the evidence used."""

    flow_conn, trace_conn, case_conn = storage.open_store(root, cluster)

    try:
        date = storage.find_job_date(root, cluster, job_id)

        if not date:
            return None

        day_conn = storage.connect_ro(storage.trace_day_path(root, cluster, date))

        try:
            row = day_conn.execute(
                'SELECT job, date, flow_key, user, queue, command, exit_code, term_signal,'
                ' outcome, rusage_mem, max_mem, run_limit, started_time, finished_time, status'
                ' FROM job WHERE job = ? LIMIT 1', (str(job_id),)).fetchone()

            if not row:
                return None

            paths_list = [path for (_kind, path) in day_conn.execute(
                "SELECT kind, dst_path FROM snapshot WHERE job = ? AND status = 'ok' AND "
                + storage.SNAPSHOT_EVIDENCE_CLAUSE + " ORDER BY kind", (str(job_id),))]
        finally:
            day_conn.close()

        record = {'job': row[0], 'date': row[1], 'flow_key': row[2], 'user': row[3],
                  'queue': row[4], 'command': row[5], 'exit_code': row[6],
                  'term_signal': row[7], 'outcome': row[8], 'rusage_mem': row[9],
                  'max_mem': row[10], 'run_limit': row[11], 'started_time': row[12],
                  'finished_time': row[13], 'status': row[14]}
        result = classify(record, paths_list, profile)
        result.update({'job': row[0], 'user': row[3], 'flow_key': row[2],
                       'command': row[5], 'snapshots': paths_list})

        return result
    finally:
        flow_conn.close()
        trace_conn.close()
        case_conn.close()
