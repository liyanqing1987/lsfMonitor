# -*- coding: utf-8 -*-
################################
# File Name   : util.py
# Author      : liyanqing.1987
# Created On  : 2026-11-02
# Description : Small shared helpers used across jobMine engine modules.
################################

import datetime
import re


def to_float(value):
    """Parse a numeric value, returning None when it is not a number."""

    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def merge_case_dicts(rows_list, columns):
    """Collapse per-day failure_case dict rows, keeping the non-numeric columns.

    Same intent as merge_case_rows but for callers that need the full row
    (outcome / log_excerpt / artifact_path ...). jobs and fails are summed;
    signature, outcome and the evidence columns are taken from the newest row
    seen first (callers pass rows already ordered newest-first).
    """
    merged = {}
    order = []

    for row in rows_list:
        key = (row.get('flow_key'), row.get('group_name'), row.get('case_name'))

        if key not in merged:
            entry = dict(row)
            entry['jobs'] = row.get('jobs') or 0
            entry['fails'] = row.get('fails') or 0
            merged[key] = entry
            order.append(key)
        else:
            merged[key]['jobs'] += row.get('jobs') or 0
            merged[key]['fails'] += row.get('fails') or 0

    result = []

    for key in order:
        entry = merged[key]
        entry['fail_rate'] = round(100 * entry['fails'] / entry['jobs'], 2) if entry['jobs'] else 0.0
        result.append(entry)

    result.sort(key=lambda row: row['fails'], reverse=True)

    return result


def merge_case_rows(case_rows):
    """Collapse per-day failure_case rows into one per (flow, group, case).

    write_cases deliberately stores one row per (flow, group, case, day) so the
    daily detail survives; every reader that ranks "failure hotspots" must sum
    those days instead of treating each day as a separate case. Row layout is
    (flow_key, group_name, case_name, signature, jobs, fails[, ...]); only the
    first six columns are read, any extra columns are dropped.
    """
    merged = {}
    order = []

    for row in case_rows:
        key = (row[0], row[1], row[2])

        if key not in merged:
            merged[key] = [row[0], row[1], row[2], row[3], row[4] or 0, row[5] or 0]
            order.append(key)
        else:
            merged[key][4] += row[4] or 0
            merged[key][5] += row[5] or 0

    result = []

    for key in order:
        flow_key, group_name, case_name, signature, jobs, fails = merged[key]
        rate = round(100 * fails / jobs, 2) if jobs else 0.0
        result.append([flow_key, group_name, case_name, signature, jobs, fails, rate])

    return result


def window_bounds(dates_list, window_days, end_date=''):
    """Return (start_date, end_date) of an analysis window over L0.

    dates_list is the mined trace dates (ascending), from storage.trace_dates;
    the window end defaults to the newest mined date instead of a MAX(date)
    query over the job table.
    """

    end = end_date or (dates_list[-1] if dates_list else '')

    if not end:
        return '', ''

    anchor = datetime.datetime.strptime(end, '%Y%m%d').date()
    start = (anchor - datetime.timedelta(days=max(int(window_days) - 1, 0))).strftime('%Y%m%d')

    return start, end


ENGLISH_MONTHS = {name: index for index, name in enumerate(
    ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
     'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'), 1)}


_PARSE_TIME_CACHE = {}


def parse_time(value, year):
    """Parse the LSF time forms stored in L0; return a datetime or None.

    strptime("%a %b") follows LC_TIME; an English LSF timestamp under a
    non-English locale would silently fail, so parse it explicitly too.
    Timestamps repeat heavily across jobs of one day, so results are cached
    by (value, year); the cache is bounded to avoid unbounded growth.
    """

    text = (value or '').strip()
    cache_key = (text, year)

    if cache_key in _PARSE_TIME_CACHE:
        return _PARSE_TIME_CACHE[cache_key]

    if len(_PARSE_TIME_CACHE) > 200000:
        _PARSE_TIME_CACHE.clear()

    for format_string in ('%a %b %d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y%m%d%H%M%S',
                          '%b %d %H:%M:%S'):
        try:
            parsed = datetime.datetime.strptime(text, format_string)

            if parsed.year == 1900:
                parsed = parsed.replace(year=year)

            _PARSE_TIME_CACHE[cache_key] = parsed
            return parsed
        except ValueError:
            continue

    matched = re.match(r'^(?:[A-Za-z]{3}\s+)?([A-Za-z]{3})\s+(\d{1,2})\s+'
                       r'(\d{1,2}):(\d{2}):(\d{2})$', text)

    if matched:
        month = ENGLISH_MONTHS.get(matched.group(1).title())

        if month:
            try:
                parsed = datetime.datetime(year, month, int(matched.group(2)),
                                           int(matched.group(3)),
                                           int(matched.group(4)),
                                           int(matched.group(5)))
                _PARSE_TIME_CACHE[cache_key] = parsed
                return parsed
            except ValueError:
                return None

    return None


def sql_like(text):
    """Escape LIKE wildcards so a literal keyword does not over-match."""

    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


# flow_key prefixes that never identify a real task: wrappers, shell noise and
# machine-generated launcher names. Mining never builds a flow for them, so
# every consumer that aggregates per flow (failure cases, root cause, persona,
# recovery) must skip them too, or the aggregate fills up with wrapper jobs.
NOISE_PREFIXES = ('noise:', 'junk:', 'gen:')

# Failure signals shared by the snapshot sniff and root-cause classification.
# One definition, so the snapshot can never drift from what the analyzer can
# classify: a log line the analyzer would score must also be captured.
LOG_SIGNALS = (
    ('license', re.compile(r'(?i)(licen[cs]e[^\n]{0,120}(?:error|denied|unavailable|'
                           r'expire|fail|cannot|timeout|checkout|not available|'
                           r'not granted|queued)|(?:error|denied|unavailable|fail|'
                           r'cannot|timeout|checkout)[^\n]{0,80}licen[cs]e|'
                           r'flexlm[^\n]{0,80}(?:error|denied|fail))')),
    ('oom', re.compile(r'(?i)(out of memory|outofmemory|memoryerror|std::bad_alloc|'
                       r'cannot allocate memory|memory limit exceeded|'
                       r'oom[- ]?kill|cgroup[^\n]{0,40}memory)')),
    ('walltime', re.compile(r'(?i)(time limit exceeded|run limit exceeded|'
                            r'wall ?time[^\n]{0,40}(?:exceed|limit|kill)|'
                            r'exceeded (?:the )?(?:time|run) limit|'
                            r'cpu limit exceeded)')),
    ('disk_space', re.compile(r'(?i)(no space left on device|disk quota exceeded|'
                              r'filesystem full|not enough space)')),
    ('storage_io', re.compile(r'(?i)(stale file handle|input/output error|'
                              r'transport endpoint is not connected|'
                              r'connection timed out|nfs[^\n]{0,40}(?:error|timeout))')),
    ('command_error', re.compile(r'(?i)(command not found|no such file or directory|'
                                 r'unbound variable|not found in \$?path)')),
    ('syntax_error', re.compile(r'(?i)(syntax error|invalid command name|'
                                r'unexpected (?:token|end of file)|parse error|'
                                r'can\'t read "(?:[^"]+)"|missing operand)')),
    ('test_failure', re.compile(r'(?i)(uvm_fatal|uvm_error|assertion (?:failed|failure)|'
                                r'test(?:case)? failed|simulation failed|'
                                r'fatal error[^\n]{0,40}(?:mismatch|compare))')),
    ('permission', re.compile(r'(?i)(permission denied|access denied|'
                              r'operation not permitted)')),
    ('tool_error', re.compile(r'(?i)(\bERROR\b|\bFATAL\b|error-\[|'
                              r'exception|segmentation fault|core dumped)')),
)

# A warning-level line ("POST_SESSION - WARNING - ...", "xmvlog: *W,...",
# "Warning : License will expire") often contains the word error and would be
# scored as tool_error/license evidence. It is a notice, not a failure claim.
WARNING_LEVEL_PATTERN = re.compile(
    r'(?i)^\s*[\[\(]?\s*WARN(?:ING|INGS|S|NN?ING)?(?=[\s\]:,\[\(/<>]|$)'
    r'|\*W,|\*\*WARN\b'
    r'|\s-\s(?:WARNING|WARN)\s-'
    r'|\bwarn(?:ing|ings|s|nning)\s*[:\[]'
    r'|\b(?:licen[cs]e|feature)[^\n]{0,80}\bwill expire\b'
    r'|\bwill expire\b[^\n]{0,40}\b(?:licen[cs]e|feature)\b')

# A warning line that also reports a non-zero error/fatal count is still
# failure evidence ("WARNING: 3 errors", "1 fatal errors").
NONZERO_ERROR_COUNT = re.compile(
    r'(?i)(?:\b(?:total\s+)?(?:errors?|failures?|fatals?|violations?)'
    r'(?:\s+(?:found|detected|encountered|count|occurred|seen))?\s*[:=]?\s*([1-9]\d*)\b'
    r'|\b([1-9]\d*)\s+(?:\w+\s+){0,2}(?:errors?|failures?|violations?|fatals?)\b)')


def is_warning_level(line):
    """True when a log line is a warning notice rather than a failure."""

    return bool(WARNING_LEVEL_PATTERN.search(line or ''))


def has_nonzero_error_count(line):
    """True when a line reports a non-zero error/fatal count."""

    return bool(NONZERO_ERROR_COUNT.search(line or ''))


# A few real failure statements use the word warning in their channel name:
# "xmsim: *W,NOLICI: License initialization failed" is a hard failure. Keep
# such lines as evidence even though they are warning-level.
HARD_FAILURE_PATTERN = re.compile(
    r'(?i)(?:initiali[sz]ation failed|checkout\s+(?:failed|fail\b)|'
    r'check[ -]?in\s+failed|cannot\s+(?:check\s*out|acquire|open|find)|'
    r'failed\s+to\s+(?:check\s*out|acquire|declare|create|initialize|open)|'
    r'out\s+of\s+memory|cannot\s+allocate|no\s+space\s+left|'
    r'permission\s+denied|access\s+denied|segmentation\s+fault|core\s+dumped)')


# Failure wording that survives a warning-level prefix: a warning line that
# carries an explicit ERROR/FATAL channel, a vendor error code or a concrete
# failure statement is evidence, not a notice.
STRONG_FAILURE_PATTERN = re.compile(
    r'(?:\b(?:ERROR|FATAL|Error|Fatal)\s*[:\[)]|\*E,|Error-\[|\bUVM_(?:ERROR|FATAL)\b)'
    r'|(?i:(?:assertion\s+(?:failed|failure)|time limit exceeded|run limit exceeded'
    r'|exceeded\s+(?:the\s+)?(?:time|run)\s+limit|cpu limit exceeded'
    r'|not enough space|no space left on device|disk quota exceeded|filesystem full'
    r'|stale file handle|input/output error|command not found|unbound variable'
    r'|syntax error|invalid command name|permission denied|operation not permitted'
    r'|out of memory|cannot allocate|segmentation fault|core dumped'
    r'|test(?:case)? failed|simulation failed'
    r'|licen[cs]e[^\n]{0,80}(?:expired|denied|unavailable|not available|not granted)'
    r'|cannot\s+(?:obtain|check\s*out|get)\s+licen[cs]e))')


def is_benign_warning(line):
    """True when a warning-level line should not become root-cause evidence."""

    if not is_warning_level(line):
        return False

    if has_nonzero_error_count(line):
        return False

    if HARD_FAILURE_PATTERN.search(line or '') or STRONG_FAILURE_PATTERN.search(line or ''):
        return False

    return True


# A generated-head pattern must be specific enough to only match throwaway
# wrapper names (shared by ai_review's write gate and profile's load-time
# filter, so both agree and there is no circular import between them).
MIN_PATTERN_SPECIFICITY = 3


def is_over_broad_pattern(pattern):
    """Return True for a regex too broad to be a safe generated-head pattern.

    The consumer runs pattern.search(), so a pattern must be fully anchored
    ('^...$') and carry a literal core (>= MIN_PATTERN_SPECIFICITY chars after
    stripping anchors/wildcards/escapes). Otherwise a pattern like '^run_' or
    '^.*$' would mark almost every command as generated and collapse flow
    mining. Tune-generated canonical patterns satisfy both by construction, so
    this never rejects a real candidate.
    """

    text = str(pattern or '').strip()

    if not text:
        return True

    if not (text.startswith('^') and text.endswith('$')):
        return True

    literal = re.sub(r'(?<!\\)[.*+?()\[\]{}|]', '', text)
    literal = literal.replace('^', '').replace('$', '')

    return len(literal) < MIN_PATTERN_SPECIFICITY
