# -*- coding: utf-8 -*-
################################
# File Name   : snapshot.py
# Author      : liyanqing.1987
# Created On  : 2026-10-19
# Description : Snapshot the scratch artifacts of finished jobs before they are
#               cleaned up; static copy only, the first stage of jobmine_build
################################

import collections
import datetime
import errno
import fnmatch
import hashlib
import json
import multiprocessing
import os
import re
import shutil
import sqlite3
import time

from common import common
from . import source, storage
from .util import LOG_SIGNALS, is_benign_warning

SNAPSHOT_COLUMNS = ('job', 'job_name', 'user', 'cwd', 'exit_code', 'term_signal',
                    'status', 'job_info')
OUTPUT_KIND = 'output'
ERROR_KIND = 'error'
SESSION_KIND = 'session'
CWD_LOG_KIND = 'cwd_log'
# Snapshot workers per spare core: a worker is IO-bound, so several of them
# share one core while each waits on NFS.
WORKER_PER_CORE = 0.5
WORKER_MAX = 16

# Default error tokens for the information-driven sniff. Substring match, fast
# on NFS. The list and every budget below are overridable in the profile; the
# goal is a cheap superset of what root-cause classifies on: a sniff hit the
# analyzer misses is fine (just an unused snippet), the other way is data loss.
DEFAULT_LOG_GLOBS = ('*.log', '*.LOG', '*.out')
DEFAULT_ERROR_PATTERNS = (
    'Error', 'ERROR', 'error:', 'FATAL', 'Fatal', 'fatal:', 'CRITICAL',
    'Critical', 'critical:', 'core dumped', 'coredump', 'COREDUMP',
    'Segmentation fault', 'segfault', 'Out of memory', 'out of memory',
    'OOM', 'std::bad_alloc', 'Killed', 'UVM_ERROR', 'UVM_FATAL',
    'Assertion', 'assertion failed', 'No such file', 'No space left',
    'Stale file handle', 'Input/output error', 'command not found',
    'TIMED OUT', 'timed out', 'TIMEOUT',
)

# A line that reports an error COUNT is judged by the number, not by the word:
# "Errors: 0" says nothing went wrong while "Errors: 5" does. Both word orders
# occur ("Total errors: 3", "3 errors", "errors=0"). Hex (0x1234) is a code,
# not a count, so it is left to the token path.
# The count must END its item (separator or end of line): "Errors: 0," is a
# count of zero while "Fatal: 0 device(s) responded" counts devices.
# A ZERO must end its item (separator or line end) — "Fatal: 0 device(s)
# responded" counts devices, and "Errors: 0.5x" is a non-integer margin. A
# non-zero count is taken freely; slightly over-reading a number costs one
# unused snippet, missing it loses the file.
# A count must end its item: the number is followed by a separator or the
# line end, and not by more digits/letters or a decimal point. Hence
# "Errors: 0," / "Fatal: 0" / "Errors: 0 / Fatal: 0" are counts, while
# "Fatal: 0 device(s)" counts devices and "Errors: 0.5x" is a margin.
# A separator, optionally preceded by spaces — but a bare space is NOT a
# separator ("Fatal: 0 device(s)"). Multi-column tables separate with two or
# more spaces, which the \s{2,} arm covers.
# The number itself is captured whole (a decimal point belongs to it), then
# the item must end: a separator, the line end, or a run of spaces. A single
# space followed by a word means the number belongs to that word
# ("Fatal: 0 device(s)"), so it is not a count of fatals.
_COUNT_END = r'(?=\s*(?:[,;)\]/\|%]|$)|\s{2,})'
_COUNT_WORDS = r'(?:errors?|failures?|violations?|fatals?)'
COUNT_AFTER = re.compile(
    r'(?i)\b' + _COUNT_WORDS + r'\b\s*[:=]?\s*(?!0[xX])(\d+(?:\.\d+)?)' + _COUNT_END +
    r'|\b' + _COUNT_WORDS + r'\s+(?:detected|found|reported)\s*:?\s*(\d+(?:\.\d+)?)' + _COUNT_END)
COUNT_BEFORE = re.compile(
    r'(?i)(?<![\w.])(\d+(?:\.\d+)?)\s+' + _COUNT_WORDS + r'\b')

# "no errors", "error-free", "without failures" — the absence of a count is
# itself the message.
ABSENCE_LINE = re.compile(
    r'(?i)\b(?:no|zero|without|free\s+of)\s+(?:errors?|failures?|violations?|fatals?)\b'
    r'|\berror[- ]free\b'
    r'|\b(?:errors?|failures?|fatals?)\s*[:=]\s*(?:none|n/?a|nil)\b')

# Timing/QoR reports say "Critical Path Slack: -0.12"; "critical" there is a
# path name, not a severity. Same for "Critical Path Length".
BENIGN_CRITICAL_LINE = re.compile(r'(?i)\bcritical\s+(?:path|chain|net|cell)\b')

# Lowercase vendor phrasings that carry a real diagnostic without the
# punctuation the token list relies on ("3 errors detected in module top",
# "syntax error near unexpected token"). Snapshot must stay a cheap SUPERSET
# of what rootcause classifies: losing a line here is permanent (logs are
# gone in 30 days), keeping a benign one only costs one unused snippet.
LOWERCASE_ERROR_LINE = re.compile(
    r'(?i)\b(?:error|errors|fatal|fatals|failure|failures|critical|violation|violations)\b')

# ...but the bare word is also how logs say nothing went wrong. These are the
# shapes that must not become evidence; they are matched, not guessed, so the
# token list can keep the lowercase coverage above.
BENIGN_ERROR_LINE = re.compile(
    r'(?i)'
    # banners and counters that mention "error" without a failure
    r'error[\s_-]*(?:checking|free|handling|reporting|detection|count|log)\b'
    r'|error[\s_-]*code\s*[:=]?\s*0\b'
    r'|error\.log\b'
    # zero / absent counts, however they are phrased
    r'|\b0\s+(?:errors?|exceptions?)\b'
    r'|\bno\s+(?:errors?|exceptions?)\b'
    r'|\b(?:errors?|failures?|violations?|exceptions?)\s*[:=]\s*(?:0(?![.\d])|none|n/?a|nil)\b'
    r'|\bexceptions?\s+(?:handling|handler|count|table|report)\b'
    # "errors: 0x1234" (all-lowercase plural label) is a code, not a count;
    # the analyzer keys on the singular word, so any singular
    # "Error: 0x8000" / "error: 0x1" diagnostic survives
    r'|(?-i:\berrors\s*[:=]\s*0[xX][0-9a-fA-F]+\b|\bfailures\s*[:=]\s*0[xX][0-9a-fA-F]+\b)'
    # variable names and Tcl idioms
    r'|\$error\b'
    r'|\berror_?(?:count|code|handler|flag|status|level|msg|message)\b'
    r'|\b(?:catch|if)\s*\{[^}]*\}\s*error\b'
    r'|\berror\s+variable\b')

# Lowercase substrings that must appear for a LOG_SIGNALS match to be
# possible — a cheap necessary condition for the block-level gate. Kept wider
# than the regexes on purpose: a false positive only costs one regex pass.
SIGNAL_HINTS = (
    'error', 'fatal', 'fail', 'licen', 'flexlm', 'memory', 'alloc', 'oom', 'limit',
    'exceed', 'wall', 'cpu', 'space', 'quota', 'filesystem', 'file handle',
    'input/output', 'endpoint', 'timed out', 'timeout', 'nfs', 'command',
    'such file', 'variable', 'path', 'syntax', 'command name', 'unexpected',
    'parse', 'read "', 'operand', 'assert', 'test', 'simulation', 'permission',
    'denied', 'permitted', 'exception', 'segmentation', 'core dumped', 'kill',
    'violation',
)

# Bytes read from the file end for the snippet tail lines.
DEFAULT_TAIL_READ_BYTES = 64 * 1024

# Chunks of previous text kept so a match near a chunk boundary still has its
# context lines.
CARRY_BYTES = 16 * 1024

# Applied cwd groups per snapshot ledger commit: bounded batches keep a
# killed run's rollback loss small without paying an fsync per group.
SNAPSHOT_COMMIT_GROUPS = 32


# Real logs outrank command/script dumps when both match the globs and both
# carry a token: the script's own text is a poor witness for what the tool did.
_LOG_SUFFIXES = ('.log', '.lis', '.out')


def _path_priority(name):
    """Sort key: 0 for real logs, 1 for anything else (e.g. *.cmd)."""

    lowered = name.lower()

    if lowered == 'transcript' or lowered.endswith(_LOG_SUFFIXES) \
            or re.match(r'.*\.(?:log|lis|out)\d+$', lowered):
        return 0

    return 1


def _line_error_count(line):
    """Largest error count the line reports; None when it reports none.

    A count is authoritative: "Errors: 0" is benign however the rest of the
    line reads, "Total errors: 3" is a failure, and "Errors: 5, Warnings: 0"
    keeps both numbers apart instead of one wiping the line.
    """

    counts = [float(next(g for g in groups if g)) for groups in COUNT_AFTER.findall(line)]
    counts += [float(m) for m in COUNT_BEFORE.findall(line)]

    if not counts:
        return None

    return max(counts)


def _signals_failure(line):
    """True when the analyzer's own signals fire on this line.

    Reuses LOG_SIGNALS instead of a parallel token list: whatever root-cause
    can classify must also make the snapshot keep the file.
    """

    return any(pattern.search(line) for _category, pattern in LOG_SIGNALS)


def _has_failure_outside_counts(line):
    """True when the line reports a failure besides its error counts.

    Strips the count phrasings and the benign shapes, then asks the shared
    signals — "0 errors, then ERROR: boom" keeps its ERROR.
    """

    remaining = BENIGN_CRITICAL_LINE.sub(' ', line)
    remaining = COUNT_AFTER.sub(' ', remaining)
    remaining = COUNT_BEFORE.sub(' ', remaining)
    remaining = ABSENCE_LINE.sub(' ', remaining)
    remaining = BENIGN_ERROR_LINE.sub(' ', remaining)

    # An uppercase tag left on its own is still a diagnostic.
    return _signals_failure(remaining)


def _line_has_error(line, pattern_list):
    """True when a line carries evidence of a failure.

    Order matters — a reported count beats any keyword:
      1. an error count on the line (0 = benign, >0 = failure)
      2. "no errors" / "error-free" phrasing (benign)
      3. a timing-report path name, which is not a severity (benign)
      4. otherwise the configured tokens, then lowercase vendor phrasings
         the token list has no match for ("3 errors detected in module top")
    """

    if is_benign_warning(line):
        return False

    count = _line_error_count(line)

    if count is not None and count > 0:
        return True

    # A reported count of zero settles the line unless something else on it
    # proves a failure ("0 errors, then ERROR: boom").
    if count == 0:
        return _has_failure_outside_counts(line)

    # "no errors; ERROR: cannot open file" — the benign half must not hide
    # the failing half.
    if ABSENCE_LINE.search(line) or BENIGN_CRITICAL_LINE.search(line):
        return _has_failure_outside_counts(line)

    # Banners and variable names ("error checking mode", "set error_count 0")
    # are not failures, but a real diagnostic on the same line still is.
    stripped = BENIGN_ERROR_LINE.sub(' ', line)

    if _signals_failure(stripped):
        return True

    # The pre-check admits a lowercase plural line ("errors: 3 in module top",
    # "failure: cannot open file input.v"); the per-line judgment must accept
    # it too, or the file is archived as no_error and the evidence is lost.
    if LOWERCASE_ERROR_LINE.search(stripped):
        return True

    # Keep honouring any extra tokens a site put in the profile, so a local
    # vendor format does not need a code change.
    return any(token in stripped for token in pattern_list)


def _has_error_token(text, pattern_list):
    """True when any line of `text` carries a real error token.

    The pre-check must be a superset of every way `_line_has_error` can say
    yes, or a file whose only evidence is a count line ("Total errors: 3")
    would be skipped before the per-line pass ever sees it. Hence the count
    words are part of the pre-check too.
    """

    # The pre-check must be a superset of the per-line judgment, which now
    # delegates to LOG_SIGNALS. Asking the same signals here keeps the two in
    # lock-step: a chunk they would reject cannot be skipped in advance.
    # Block gate and per-line gate must use the SAME predicate, or the block
    # gate short-circuits lines the per-line pass would have accepted. The
    # substring probe is deliberately wider than LOG_SIGNALS so it can only
    # skip blocks that hold no signal word at all — the costly regexes then
    # run on the survivors.
    if not any(hint in text.lower() for hint in SIGNAL_HINTS) \
            and not any(token in text for token in pattern_list):
        return False

    # Per line, repeat the cheap gates before the full signal sweep: a chunk
    # that mentions "error" once should not pay 10 regexes for every other
    # line in it.
    for line in text.splitlines():
        if not LOWERCASE_ERROR_LINE.search(line) \
                and not any(token in line for token in pattern_list) \
                and not _signals_failure(line):
            continue

        if _line_has_error(line, pattern_list):
            return True

    return False


def read_tail_text(handle, size):
    """Read the last DEFAULT_TAIL_READ_BYTES of an open binary file."""

    handle.seek(max(0, size - DEFAULT_TAIL_READ_BYTES), os.SEEK_SET)

    return handle.read(DEFAULT_TAIL_READ_BYTES).decode('utf-8', 'replace')


def assemble_snippet(head_text, match_text, tail_text, profile):
    """Build the stored snippet: short head + error lines with context + tail."""

    pattern_list = tuple(getattr(profile, 'snapshot_error_patterns', None)
                         or DEFAULT_ERROR_PATTERNS)
    context_lines = int(getattr(profile, 'snapshot_context_lines', 3) or 3)
    head_lines = int(getattr(profile, 'snapshot_head_lines', 8) or 8)
    tail_lines = int(getattr(profile, 'snapshot_tail_lines', 6) or 6)

    line_list = match_text.splitlines()
    matched_set = set()

    for index, line in enumerate(line_list):
        if _line_has_error(line, pattern_list):
            for offset in range(-context_lines, context_lines + 1):
                # Clamp to the real line range: a negative index would wrap
                # around in Python and pull in lines from the file end.
                matched_set.add(min(max(index + offset, 0), len(line_list) - 1))

    chunk_list = ['... [head, first %d lines] ...\n' % head_lines]

    for line in head_text.splitlines()[:head_lines]:
        chunk_list.append(line + '\n')

    previous = None

    for index in sorted(matched_set):
        if previous is not None and index > previous + 1:
            chunk_list.append('... [skipped %d lines] ...\n' % (index - previous - 1))

        chunk_list.append(line_list[index] + '\n')
        previous = index

    if tail_lines and tail_text:
        tail_list = tail_text.splitlines()

        chunk_list.append('... [tail, last %d lines] ...\n' % tail_lines)

        for line in tail_list[-tail_lines:]:
            chunk_list.append(line + '\n')

    snippet = ''.join(chunk_list)
    max_bytes = int(getattr(profile, 'snapshot_extract_max_bytes', 256 * 1024)
                    or 256 * 1024)

    if len(snippet.encode('utf-8', 'replace')) > max_bytes:
        keep = snippet[:max_bytes]
        snippet = keep + '\n... [snapshot extract truncated] ...\n'

    return snippet


def extract_error_snippet(src_path, profile):
    """Extract the error-driven snippet of one log file, early-exit.

    The file head is read in chunks and the scan stops at the first chunk
    containing an error token — the root-cause stage needs the first error
    line, not the whole file, and reading whole logs over a busy NFS export
    is what made snapshots crawl. A file with no token within
    snapshot_scan_full_bytes is 'no_error'.
    Returns (status, snippet): 'ok' with the snippet, 'no_error', 'skipped' or
    'error'.
    """

    if os.path.islink(src_path) or not os.path.isfile(src_path):
        return 'skipped', ''

    chunk_bytes = int(getattr(profile, 'snapshot_scan_chunk_bytes', 1024 * 1024)
                      or 1024 * 1024)
    max_bytes = int(getattr(profile, 'snapshot_scan_full_bytes', 8 * 1024 * 1024)
                    or 8 * 1024 * 1024)
    pattern_list = tuple(getattr(profile, 'snapshot_error_patterns', None)
                         or DEFAULT_ERROR_PATTERNS)
    carry = ''
    head_text = ''
    scanned = 0

    try:
        with open(src_path, 'rb') as handle:
            size = os.fstat(handle.fileno()).st_size

            while scanned < max_bytes:
                raw = handle.read(chunk_bytes)

                if not raw:
                    break

                scanned += len(raw)
                text = carry + raw.decode('utf-8', 'replace')

                if not head_text:
                    head_text = text

                if _has_error_token(text, pattern_list):
                    tail_text = read_tail_text(handle, size)

                    return 'ok', assemble_snippet(head_text, text, tail_text, profile)

                carry = text[-CARRY_BYTES:]
    except OSError as error:
        # A permission problem is static (retrying tomorrow changes nothing),
        # so it is reported like an unreadable cwd log instead of as the
        # transient error that keeps a day from ever being marked done.
        if error.errno in (errno.EACCES, errno.EPERM):
            return 'unreadable', ''

        if error.errno == errno.ENOENT:
            return 'skipped', ''

        return 'error', ''

    return 'no_error', ''


def scan_max_entries(profile):
    """Return the walk budget, falling back to the default when unusable.

    A negative or zero value is a configuration mistake, not a request to
    give up: clamping it to 1 would truncate every real cwd at its second
    entry and persist an empty found list that is then trusted until the
    stamp changes. The walk and the stamp both read the value through here,
    so they can never disagree about which budget a found list was built for.
    """

    value = int(getattr(profile, 'snapshot_scan_max_entries', 20000) or 20000)

    return value if value > 0 else 20000


def find_error_logs(cwd, profile, scan_cache, walk_state=None):
    """Level-by-level search for the first error-bearing logs under one cwd.

    Each directory level is sniffed in order: the first level whose log files
    contain an error stops the descent (deeper levels are never visited), and
    levels whose logs are error-free only cost their own bounded sniff. Each
    sniff result lands in scan_cache, so snapshot_log stores it without a
    second read. Returns the list of error-bearing source paths (empty when
    no level up to snapshot_find_depth has one).

    snapshot_scan_max_entries bounds the whole walk. A memory-compiler pool
    has hundreds of thousands of entries one level down: without the bound the
    walk outlives snapshot_cwd_timeout and the killed child loses the rows it
    already collected. On the bound the walk stops early, keeps what it found,
    and records walk_state['truncated'] so the caller can report it. An
    unreadable directory records walk_state['unreadable'], and a candidate
    log that cannot be opened records walk_state['read_error'], the same way.
    The
    returned (partial) list still persists as the found cache, so a rerun with
    an unchanged stamp never walks that cwd again.
    """

    walk_state = walk_state if walk_state is not None else {}
    max_depth = int(getattr(profile, 'snapshot_find_depth', 4) or 4)
    max_files = int(getattr(profile, 'snapshot_find_max_files', 5) or 5)
    per_level = int(getattr(profile, 'snapshot_scan_files_per_level', 50) or 50)
    max_entries = scan_max_entries(profile)
    glob_list = tuple(getattr(profile, 'snapshot_log_globs', None) or DEFAULT_LOG_GLOBS)
    error_list = []
    pending = [cwd]
    seen = 0

    try:
        for _level in range(max_depth + 1):
            next_pending = []
            sniffed = 0

            for dir_path in sorted(pending):
                file_names = []
                sub_dirs = []

                # Stream instead of list(): a 200k-entry directory must not be
                # materialized before the budget can stop it.
                try:
                    with os.scandir(dir_path) as iterator:
                        for entry in iterator:
                            seen += 1

                            if seen > max_entries:
                                walk_state['truncated'] = dir_path

                                break

                            if entry.is_dir(follow_symlinks=False):
                                sub_dirs.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                file_names.append(entry.name)
                except OSError:
                    # Unreadable directory (usually a 0700 private temp dir of
                    # another user): the walk keeps what it already found.
                    walk_state['unreadable'] = dir_path

                # Real logs first: classify() takes the first file that has
                # evidence, and `<tool>.cmd` is a Tcl script whose
                # "catch {...} error" would otherwise outrank `<tool>.log` on
                # the alphabet ('c' < 'l').
                file_names.sort(key=lambda name: (_path_priority(name), name))

                for name in file_names:
                    if not any(fnmatch.fnmatch(name, pattern) for pattern in glob_list):
                        continue

                    if sniffed >= per_level:
                        break

                    sniffed += 1
                    src_path = os.path.join(dir_path, name)

                    if src_path not in scan_cache:
                        scan_cache[src_path] = extract_error_snippet(src_path, profile)

                    if scan_cache[src_path][0] in ('error', 'unreadable'):
                        walk_state['read_error'] = dir_path

                    if scan_cache[src_path][0] == 'ok':
                        error_list.append(src_path)

                        if len(error_list) >= max_files:
                            return error_list

                # The budget is spent: this directory's own logs are already
                # sniffed above, and descending further would only spend more
                # NFS on a pool that is too large to walk in time.
                if walk_state.get('truncated'):
                    return error_list

                next_pending.extend(sorted(sub_dirs))

            # First error-bearing level: every sibling of this level has now
            # been sniffed, so stop before descending (deeper levels are never
            # visited). Returning inside the dir loop would skip a level's
            # remaining siblings and cache an incomplete found list.
            if error_list:
                return error_list

            if not next_pending:
                break

            pending = next_pending
    except OSError:
        pass

    return error_list


def copy_artifact(src_path, dst_path, max_bytes):
    """Copy one small artifact whole (session markers), refusing symlinks."""

    if os.path.islink(src_path) or not os.path.isfile(src_path):
        return 'skipped'

    try:
        if os.path.getsize(src_path) > max_bytes:
            return 'too_large'

        os.makedirs(os.path.dirname(dst_path), exist_ok=True)
        shutil.copy2(src_path, dst_path)
    except OSError as warning:
        common.bprint(f'cannot snapshot "{src_path}": {warning}',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
        return 'error'

    return 'ok'


def existing_snapshot(store_conn, job, kind, existing_map):
    """Return the recorded (status, dst_path) of one artifact, if any."""

    if existing_map is not None:
        existing = existing_map.get((job, kind))
    else:
        existing = store_conn.execute('SELECT status, dst_path FROM snapshot'
                                      ' WHERE job = ? AND kind = ?',
                                      (job, kind)).fetchone()

    return (existing[0], existing[1]) if existing else (None, '')


def snapshot_log(store_conn, job, kind, src_path, snapshot_dir, profile,
                 stats_dict, sniff_cache, existing_map, scan_cache=None):
    """Store the error snippet of one log file; first-write-wins.

    A job's log cannot legitimately change after the job finished, so the first
    observation is final: 'ok' keeps its snippet forever, 'no_error' is also
    final (the log is static — sniffing it again can never find new errors).
    A missing 'ok' copy is rebuilt when the source still exists: first-write-
    wins forbids overwriting, not restoring.
    """

    status, existing_dst = existing_snapshot(store_conn, job, kind, existing_map)

    if status == 'ok':
        if existing_dst and os.path.isfile(existing_dst):
            stats_dict['already'] += 1

            return

        # The recorded copy is gone: fall through and rebuild it.
    elif status == 'no_error':
        stats_dict['no_error'] += 1

        return

    cached = sniff_cache.get(src_path)

    # A cache hit with a dst means this row reuses an existing snippet file
    # (same source log as a previous job in this run); count it so the run
    # summary reflects the real sharing, not only the cross-file hash hits.
    if cached is not None and cached[1]:
        stats_dict['snip_shared'] += 1

    if cached is None:
        scan_cache = scan_cache if scan_cache is not None else {}

        if src_path in scan_cache:
            status, snippet = scan_cache[src_path]
        else:
            status, snippet = extract_error_snippet(src_path, profile)
            scan_cache[src_path] = (status, snippet)

        dst_path = ''

        if snippet:
            # Content-addressed: jobs failing with the same error share one
            # snippet file, so one repeated error across thousands of jobs
            # costs one copy. The pool lives inside the date directory, so the
            # day-level cleanup still removes everything in one shot.
            digest = hashlib.sha256(snippet.encode('utf-8', 'replace')).hexdigest()[:20]
            dst_path = os.path.join(snapshot_dir, '.snip', f'{digest}.log')

            try:
                expected_size = len(snippet.encode('utf-8', 'replace'))

                # "File exists" must mean "complete", because anything that
                # lands here is trusted as evidence and never rewritten (first
                # write wins). A write interrupted by a kill or a full disk
                # would otherwise leave a truncated file that every later job
                # with the same digest reuses as a valid snippet.
                if os.path.isfile(dst_path) and os.path.getsize(dst_path) == expected_size:
                    stats_dict['snip_shared'] += 1
                else:
                    os.makedirs(os.path.dirname(dst_path), exist_ok=True)

                    # Write to a per-process temp file, fsync, then atomically
                    # rename: the final name only ever appears fully written.
                    tmp_path = f'{dst_path}.tmp.{os.getpid()}'

                    try:
                        with open(tmp_path, 'w', encoding='utf-8') as handle:
                            handle.write(snippet)
                            handle.flush()
                            os.fsync(handle.fileno())

                        os.chmod(tmp_path, 0o755)
                        os.replace(tmp_path, dst_path)
                    finally:
                        if os.path.exists(tmp_path):
                            os.unlink(tmp_path)

                cached = (status, dst_path)
            except OSError as warning:
                common.bprint(f'cannot snapshot "{src_path}": {warning}',
                              date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                cached = ('error', '')
        else:
            cached = (status, '')

        sniff_cache[src_path] = cached

    status, dst_path = cached

    # A vanished source carries no information: the file is gone, the retry
    # window re-stats it anyway and no reader looks at skipped rows, so only
    # the counter is kept instead of one dead row per job per pass.
    if status == 'skipped':
        stats_dict[status] += 1

        return

    # An unopenable file (another user's 0600 output) is a static permission
    # problem: count it with the cwd logs the walker could not read, never as
    # 'error', or the day would never get its done marker.
    if status == 'unreadable':
        stats_dict['unreadable_log'] += 1

        return

    # A snippet file can vanish between the isfile check and here (parallel
    # worker replace / cleanup / NFS ESTALE). One unreadable size must lose
    # only this row's size, not abort the whole cwd group's already-collected
    # rows.
    size = None

    if dst_path:
        try:
            size = os.path.getsize(dst_path)
        except OSError:
            size = None

    store_conn.execute('INSERT OR REPLACE INTO snapshot (job, kind, src_path, dst_path, size,'
                       ' mtime, taken_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (job, kind, src_path, dst_path, size, '',
                        now_text(), status))
    stats_dict[status] += 1


def snapshot_session(store_conn, job, marker, src_path, snapshot_dir, profile,
                     stats_dict, existing_map, mtime='', copy_cache=None):
    """Store one session marker file whole; first-write-wins.

    Array jobs share one marker file per cwd, so the copy is shared through
    copy_cache: the first job of the group holds the only physical copy and
    the other jobs' rows reference the same dst file.
    """

    copy_cache = copy_cache if copy_cache is not None else {}
    status, existing_dst = existing_snapshot(store_conn, job,
                                              f'{SESSION_KIND}:{marker}', existing_map)

    if status == 'ok':
        if existing_dst and os.path.isfile(existing_dst):
            stats_dict['already'] += 1

            return

    cached = copy_cache.get(src_path)

    if cached is None:
        dst_path = os.path.join(snapshot_dir, f'{job}_{marker}')
        status = copy_artifact(src_path, dst_path, profile.max_snapshot_bytes)
        copy_cache[src_path] = (status, dst_path)
    else:
        status, dst_path = cached

    size = None

    if status == 'ok':
        try:
            size = os.path.getsize(dst_path)
        except OSError:
            size = None

    store_conn.execute('INSERT OR REPLACE INTO snapshot (job, kind, src_path, dst_path, size,'
                       ' mtime, taken_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (job, f'{SESSION_KIND}:{marker}', src_path, dst_path,
                        size, mtime, now_text(), status))
    stats_dict[status] += 1


def snapshot_job(store_conn, record, snapshot_dir, profile, stats_dict,
                 sniff_cache=None, find_cache=None, existing_map=None,
                 copy_cache=None, scan_cache=None):
    """Snapshot the artifacts of one job record."""

    job = str(record.get('job'))
    parsed_dict = source.parse_job_info(record.get('job_info'))
    cwd = record.get('cwd') or ''
    sniff_cache = sniff_cache if sniff_cache is not None else {}
    find_cache = find_cache if find_cache is not None else {}
    copy_cache = copy_cache if copy_cache is not None else {}
    scan_cache = scan_cache if scan_cache is not None else {}

    # The job's own LSF output/error files first: they are the primary logs.
    for kind, src_path in ((OUTPUT_KIND, parsed_dict.get('output_file')),
                           (ERROR_KIND, parsed_dict.get('error_file'))):
        if src_path:
            snapshot_log(store_conn, job, kind, src_path, snapshot_dir, profile,
                         stats_dict, sniff_cache, existing_map, scan_cache=scan_cache)

    # Log files found under cwd: level-by-level find shared across jobs of one
    # cwd; only the first error-bearing level is snapshotted.
    if cwd and os.path.isdir(cwd):
        found_list = find_cache.get(cwd)

        if found_list is None:
            walk_state = {}
            found_list = find_error_logs(cwd, profile, scan_cache, walk_state)
            find_cache[cwd] = found_list

            # A walk that gave up part-way is not "this cwd has no more logs",
            # but none of the causes is transient: a pool over the budget, a
            # 0700 directory of another user and an unopenable log all repeat
            # identically on a retry. They are reported for what they are and
            # the day still gets its done marker.
            if walk_state.get('truncated'):
                stats_dict['too_big'] += 1

            if walk_state.get('unreadable'):
                stats_dict['unreadable'] += 1

            if walk_state.get('read_error'):
                stats_dict['unreadable_log'] += 1

        for src_path in found_list:
            # db_safe here keeps the lookup key the same shape as the stored
            # row (written sanitized): without it a non-UTF-8 name never
            # matches its existing row and is re-read from scratch each pass.
            kind = f'{CWD_LOG_KIND}:{db_safe(os.path.relpath(src_path, cwd))}'
            snapshot_log(store_conn, job, kind, src_path, snapshot_dir, profile,
                         stats_dict, sniff_cache, existing_map, scan_cache=scan_cache)

    if not cwd:
        return

    for marker in profile.session_markers:
        src_path = os.path.join(cwd, marker)

        if not os.path.isfile(src_path):
            continue

        mtime = ''

        try:
            mtime = datetime.datetime.fromtimestamp(os.path.getmtime(src_path)).isoformat(
                timespec='seconds')
        except OSError:
            pass

        snapshot_session(store_conn, job, marker, src_path, snapshot_dir, profile,
                         stats_dict, existing_map, mtime=mtime,
                         copy_cache=copy_cache)


def now_text():
    """Return the current timestamp as text."""

    return datetime.datetime.now().isoformat(timespec='seconds')


class _RowCollector:
    """Collects snapshot INSERT statements instead of executing them.

    The cwd-group child process must not touch the parent's sqlite
    connections, so snapshot_job/snapshot_log write into this collector and
    the parent replays the collected rows after the child exits cleanly.
    """

    def __init__(self):
        self.rows = []

    def execute(self, sql, params):
        self.rows.append((sql, tuple(db_safe(param) for param in params)))


def db_safe(value):
    """Make a value storable: SQLite cannot bind a surrogate-escaped str (a
    non-UTF-8 file name from scandir), so one odd name costs its own row's
    fidelity, never the whole pass."""

    if not isinstance(value, str):
        return value

    return value.encode('utf-8', 'replace').decode('utf-8')


def preload_existing(store_conn, jobs):
    """Preload the recorded snapshot rows of a group's jobs.

    The child process cannot query the store, so the parent loads the
    (job, kind) -> (status, dst_path) map before forking.
    """

    existing_map = {}
    chunk_size = 500

    for start in range(0, len(jobs), chunk_size):
        chunk = jobs[start:start + chunk_size]
        marks = ','.join('?' * len(chunk))

        for job, kind, status, dst_path in store_conn.execute(
                f'SELECT job, kind, status, dst_path FROM snapshot WHERE job IN ({marks})',
                chunk):
            existing_map[(job, kind)] = (status, dst_path)

    return existing_map


def _cwd_group_worker(conn, cwd, records, snapshot_dir, profile, existing_map,
                      found_override=None):
    """Child process: every NFS-touching artifact operation of one cwd group.

    Runs with forked-inherited memory (records/profile stay plain objects).
    found_override (a persisted found list with an unchanged stamp) seeds the
    find cache, so the NFS walk is skipped entirely. Sends ('ok', rows, stats,
    found) back through the pipe — found is the freshly walked list, or None
    when the walk was skipped or never happened — or ('error', message).
    """

    try:
        collector = _RowCollector()
        stats_dict = collections.Counter()
        sniff_cache = {}
        find_cache = {}
        copy_cache = {}
        scan_cache = {}

        if found_override is not None:
            find_cache[cwd] = list(found_override)
            stats_dict['find_reused'] += 1

        for record in records:
            snapshot_job(collector, record, snapshot_dir, profile, stats_dict,
                         sniff_cache, find_cache, existing_map,
                         copy_cache=copy_cache, scan_cache=scan_cache)

        found = None if found_override is not None else find_cache.get(cwd)

        conn.send(('ok', collector.rows, dict(stats_dict), found))
    except Exception as error:  # noqa: BLE001 - the child must never die silently
        try:
            conn.send(('error', str(error)))
        except Exception:  # noqa: BLE001 - a broken pipe must not mask the original error
            pass
    finally:
        conn.close()


def worker_count():
    """Parallel cwd-group workers, derived from the cores this host has spare.

    Reading NFS logs is IO-bound: a worker spends almost all of its time
    blocked waiting on the server, not on CPU, so it needs far less than one
    core each. The spare cores are therefore multiplied by WORKER_PER_CORE
    (over-subscription is what buys the speedup) and capped so a very large
    host cannot open hundreds of NFS streams at once. Measured on IC1
    (96 cores): 1 -> 16 workers scales ~18x on stat-only probes and ~2x on
    real 4-level walks, and 32 is no better than 16.

    The load average is sampled once per call, so a host already running
    other work gets fewer workers instead of adding to it. A host that cannot
    report its load is assumed fully busy.
    """

    cpus = os.cpu_count() or 4

    try:
        load = os.getloadavg()[0]
    except OSError:
        load = float(cpus)

    spare = max(0, cpus - load)

    return max(1, min(WORKER_MAX, int(spare * WORKER_PER_CORE)))


def run_cwd_groups(groups_items, snapshot_dir, profile, trace_conn, stats_dict,
                   timeout, apply_group):
    """Run the cwd groups in parallel forked children with a per-group timeout.

    /scratch is a hard-mounted NFS export: a stalled export makes every
    stat()/read() block forever and no in-process timeout can break it. A
    child process can be killed, so a hung group only costs its timeout —
    the group is skipped and the pass continues. A killed child stuck in
    kernel IO stays behind as a harmless orphan until the export responds.
    groups_items entries are (cwd, records, existing_map, found_override);
    apply_group(cwd, records, result) is called from this process as each
    group finishes (or times out, with result None).
    """

    context = multiprocessing.get_context('fork')
    limit = min(worker_count(), len(groups_items))
    pending = list(groups_items)
    inflight = []  # (process, parent_conn, cwd, records, deadline)

    try:
        while pending or inflight:
            while pending and len(inflight) < limit:
                item = pending.pop(0)
                cwd, records, existing_map = item[0], item[1], item[2]
                found_override = item[3] if len(item) > 3 else None

                parent_conn = child_conn = None

                try:
                    parent_conn, child_conn = context.Pipe(duplex=False)
                    process = context.Process(target=_cwd_group_worker,
                                               args=(child_conn, cwd, records, snapshot_dir,
                                                     profile, existing_map,
                                                     found_override),
                                               daemon=True)
                    process.start()
                except OSError as error:
                    # Fork/Pipe fails when processes or fds run out (EMFILE/
                    # EAGAIN, e.g. an NPROC-limited host). A failed spawn
                    # costs only this group — same contract as a timed-out
                    # or dying child — and must never abort the whole build,
                    # because an aborting build skips retention cleanup.
                    # Close whatever the failed spawn created: Pipe may have
                    # succeeded before start() failed, and leaked fds only
                    # speed up the next EMFILE.
                    for conn in (parent_conn, child_conn):

                        if conn is not None:
                            try:
                                conn.close()
                            except OSError:
                                pass

                    common.bprint(f'snapshot could not spawn worker on "{cwd}"'
                                  f' ({error}), skipped {len(records)} job(s)',
                                  date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                    apply_group(cwd, records, None)
                    continue

                child_conn.close()
                inflight.append((process, parent_conn, cwd, records,
                                 time.monotonic() + timeout))

            for item in list(inflight):
                process, parent_conn, cwd, records, deadline = item

                if parent_conn.poll(0.05):
                    result = None

                    try:
                        result = parent_conn.recv()
                    except (EOFError, OSError):
                        # The child died without reporting (OOM killer or an
                        # external kill -9 reaches the pipe as EOF): it costs
                        # only this group, exactly like a timeout.
                        common.bprint(f'snapshot child died on "{cwd}" without reporting,'
                                      f' skipped {len(records)} job(s)',
                                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                    finally:
                        process.join(10)
                        parent_conn.close()

                    inflight.remove(item)
                    apply_group(cwd, records, result)
                elif time.monotonic() > deadline:
                    process.kill()
                    process.join(5)
                    parent_conn.close()
                    inflight.remove(item)

                    common.bprint(f'snapshot timed out ({timeout:.0f}s) on "{cwd}",'
                                  f' skipped {len(records)} job(s)',
                                  date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                    apply_group(cwd, records, None)
    except KeyboardInterrupt:
        # The user stopped the build: kill the running children, then re-raise.
        for process, parent_conn, _cwd, _records, _deadline in inflight:
            process.kill()

            try:
                parent_conn.close()
            except OSError:
                pass

        raise


def find_stamp(db_path, profile):
    """Fingerprint the inputs a walk's found list depends on.

    The found list depends on the cwd tree state (proxied by the sampling db
    mtime/size — new jobs only appear through it) and the find-side profile
    keys; an unchanged stamp means a persisted found list is still valid.
    """

    try:
        info = os.stat(db_path)
        marker = f'{int(info.st_mtime)}:{info.st_size}'
    except OSError:
        marker = 'missing'

    keys = (tuple(getattr(profile, 'snapshot_log_globs', None) or DEFAULT_LOG_GLOBS),
            getattr(profile, 'snapshot_find_depth', 4), getattr(profile, 'snapshot_find_max_files', 5),
            getattr(profile, 'snapshot_scan_files_per_level', 50),
            # The budget decides where a bounded walk gave up, so its found
            # list is only valid for that budget: raising it is the documented
            # way to recover a truncated cwd, and must invalidate the cache.
            scan_max_entries(profile),
            getattr(profile, 'snapshot_scan_full_bytes', 8 * 1024 * 1024),
            getattr(profile, 'snapshot_scan_chunk_bytes', 1024 * 1024),
            tuple(getattr(profile, 'snapshot_error_patterns', None) or DEFAULT_ERROR_PATTERNS))

    return f'{marker}:{keys}'


def snapshot_cluster(root, cluster, date, profile, failures_only=True, limit=0):
    """Snapshot the artifacts of one cluster-day.

    Failure jobs are grouped by cwd; the groups run in parallel forked
    children (at most worker_count() of them), each with a timeout
    (profile.snapshot_cwd_timeout): a stalled NFS export blocks one group
    only, instead of freezing the whole pass. Walked found lists persist in
    snapshot_find keyed by a stamp, so a re-run with unchanged inputs skips
    the NFS walk of every group it already walked.
    """

    db_path = source.cluster_db(root, cluster, date)

    if not os.path.isfile(db_path):
        common.bprint(f'sampling database not found, skipped: {db_path}',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
        return collections.Counter()

    # The day's snapshot rows and found lists belong to that date's
    # trace/<date>.db, so the whole day's ledger stays with its day file.
    # A corrupt day file must skip this day, not abort the whole build: an
    # aborting build never reaches retention cleanup, so the bad day could
    # never be cleaned up (same contract as briefing.read_rows).
    # The error key keeps this distinct from a genuinely empty-but-good day:
    # the caller must not mark the day done, or its artifacts are never
    # collected (F9607).
    try:
        trace_conn = storage.open_trace_day(root, cluster, date)
    except sqlite3.DatabaseError as error:
        common.bprint(f'snapshot day {date} skipped: {error}',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
        return collections.Counter({'error': 1})

    snapshot_dir = os.path.join(storage.store_dir(root, cluster), 'snapshot', date)
    stats_dict = collections.Counter()
    seen_set = set()
    skip_paths = tuple(str(path) for path in getattr(profile, 'snapshot_skip_paths', None) or ()
                      if path)
    timeout = float(getattr(profile, 'snapshot_cwd_timeout', 300) or 300)
    stamp = find_stamp(db_path, profile)
    applied_groups = 0
    finished_groups = 0

    def apply_group(cwd, records, result):
        """Apply one finished group's collected rows (called per completion)."""

        nonlocal applied_groups
        nonlocal finished_groups

        if result is None:
            stats_dict['timeout'] += len(records)
        elif result[0] == 'ok':
            for sql, params in result[1]:
                trace_conn.execute(sql, params)

            for key, value in result[2].items():
                stats_dict[key] += value

            # A freshly walked found list persists with its stamp: the next
            # run with unchanged inputs reuses it and skips the NFS walk.
            if result[3] is not None:
                trace_conn.execute(
                    'INSERT OR REPLACE INTO snapshot_find (date, cwd, stamp, found)'
                    ' VALUES (?, ?, ?, ?)',
                    # ensure_ascii escapes surrogate-escaped file names into
                    # pure ASCII, which json.loads restores losslessly
                    (date, cwd, stamp, json.dumps(result[3])))
                stats_dict['find_saved'] += 1

            # Commit in bounded batches: a killed run loses at most the last
            # batch of groups instead of the whole day's ledger — the NFS scan
            # behind an uncommitted day is an hour or more on a busy cluster.
            applied_groups += 1

            if applied_groups % SNAPSHOT_COMMIT_GROUPS == 0:
                storage.commit_with_retry(trace_conn)
        else:
            stats_dict['error'] += len(records)
            common.bprint(f'snapshot failed on "{cwd}": {result[1]}',
                          date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)

        # A first full pass walks NFS for tens of minutes with no other
        # heartbeat; without this "jobmine_build --status" reports a stale
        # phase and the watchdog cannot tell slow from stalled. Timeouts count
        # too: a day whose groups all stall must still prove it is working.
        finished_groups += 1

        if finished_groups % SNAPSHOT_COMMIT_GROUPS == 0:
            storage.touch_progress(root, cluster,
                                   f'snapshot {cluster} {date} {finished_groups} groups')

    try:
        # Group the failure jobs by cwd first: unique cwds are the units of
        # isolation, and the walk of one cwd is shared by all its jobs.
        groups = collections.OrderedDict()

        # A corrupt sampling db must skip this day like a corrupt trace db
        # above: an aborting build never reaches retention cleanup, so the
        # bad day could never be cleaned up.
        try:
            job_records = list(source.iter_jobs(db_path, SNAPSHOT_COLUMNS, failures_only=True))
        except sqlite3.DatabaseError as error:
            common.bprint(f'snapshot day {date} skipped: {error}',
                          date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
            return collections.Counter({'error': 1})

        # failures_only keeps the fat job_info column unread for the ~94%
        # non-failed jobs; the Python check below stays as a semantic guard.
        for record in job_records:
            if failures_only and not source.is_failure(record):
                continue

            job = str(record.get('job'))

            if job in seen_set:
                continue

            seen_set.add(job)

            if limit and len(seen_set) > limit:
                break

            groups.setdefault(record.get('cwd') or '', []).append(record)

        # Preload the persisted found lists of this stamp: a re-run with
        # unchanged sampling db and profile reuses them and skips every walk.
        found_map = {}

        for cwd, found in trace_conn.execute(
                'SELECT cwd, found FROM snapshot_find WHERE date = ? AND stamp = ?', (date, stamp)):
            try:
                found_map[cwd] = json.loads(found)
            except (TypeError, ValueError):
                continue

        # Preload each group's existing rows before dispatching (the children
        # must not touch the store), skipping groups under skip_paths.
        groups_items = []
        applied_groups = 0

        for cwd, records in groups.items():
            if any(cwd.startswith(path) for path in skip_paths):
                stats_dict['skipped_path'] += len(records)
                common.bprint(f'snapshot skipped {len(records)} job(s) under "{cwd}"'
                              ' (snapshot_skip_paths)',
                              date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                continue

            existing_map = preload_existing(trace_conn, [str(record.get('job'))
                                                          for record in records])
            groups_items.append((cwd, records, existing_map, found_map.get(cwd)))

        run_cwd_groups(groups_items, snapshot_dir, profile, trace_conn, stats_dict,
                       timeout, apply_group)

        storage.commit_with_retry(trace_conn)
    finally:
        trace_conn.close()

    # The date directory doubles as the "this day was snapshotted" marker, even
    # when every artifact was skipped, so a later run can skip the whole day.
    try:
        os.makedirs(snapshot_dir, exist_ok=True)
    except OSError:
        pass

    return stats_dict
