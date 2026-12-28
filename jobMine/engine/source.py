# -*- coding: utf-8 -*-
################################
# File Name   : source.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Data sources: read job records from lsfMonitor sampling
#               databases.
################################

import os
import pwd
import re
import sqlite3
import subprocess

from .util import to_float

JOB_COLUMNS = ('job', 'job_name', 'job_description', 'user', 'project', 'status',
               'interactive_mode', 'queue', 'command', 'submitted_from',
               'submitted_time', 'cwd', 'processors_requested', 'requested_resources',
               'span_hosts', 'rusage_mem', 'specified_hosts', 'started_on',
               'started_time', 'finished_time', 'exit_code', 'term_signal',
               'cpu_time', 'idle_factor', 'mem', 'swap', 'run_limit', 'pids',
               'max_mem', 'avg_mem', 'job_info')

DEFAULT_COLUMNS = ('job', 'user', 'command', 'cwd', 'exit_code')

OUTPUT_FILE_PATTERN = re.compile(r'Output File <([^>]*)>')
ERROR_FILE_PATTERN = re.compile(r'Error File <([^>]*)>')
SUBMIT_HOST_PATTERN = re.compile(r'Submitted from host <([^>]*)>')
EXEC_HOST_PATTERN = re.compile(r'Started \d+ Task\(s\) on Host\(s\) <([^>]*)>')
EXEC_HOME_PATTERN = re.compile(r'Execution Home <([^>]*)>')
CPU_SECONDS_PATTERN = re.compile(r'The CPU time used is ([\d.]+) seconds')
MAX_MEM_PATTERN = re.compile(r'MAX MEM:\s*([\d.]+) Gbytes')
AVG_MEM_PATTERN = re.compile(r'AVG MEM:\s*([\d.]+) Gbytes')
RUN_LIMIT_PATTERN = re.compile(r'RUNLIMIT\s*\n\s*([\d.]+) min')
PENDING_PATTERN = re.compile(r'(Eligible|Ineligible) pending time \(seconds\):\s*([\d.]+)')
MEMORY_MODIFY_PATTERN = re.compile(r'Job Description <(MemoryModify\[[^\]]*\])>')
EVENT_PATTERN = re.compile(r'^(\w{3} \w{3} +\d+ \d+:\d+:\d+):\s*(.+)$')


def cluster_db(root, cluster, date):
    """Return the sampling database path of one cluster and date."""

    return os.path.join(root, cluster, 'job', f'{date}.db')


def list_clusters(root):
    """List cluster names under a lsfMonitor data root."""

    if not os.path.isdir(root):
        return []

    return sorted(name for name in os.listdir(root)

                  if (os.path.isdir(os.path.join(root, name, 'job'))
                      or os.path.isdir(os.path.join(root, name, 'jobmine'))))


_CURRENT_CLUSTER_CACHE = {}


def current_cluster(root):
    """Return the cluster this machine belongs to.

    Prefer lsid; fall back to the only cluster directory under root (handy for
    tests and single-cluster deployments without an LSF environment).
    """
    cache_key = os.path.abspath(root)

    if cache_key in _CURRENT_CLUSTER_CACHE:
        return _CURRENT_CLUSTER_CACHE[cache_key]

    clusters_list = list_clusters(root)
    lsid_cluster = ''

    try:
        result = subprocess.run(['lsid'], capture_output=True, text=True, timeout=10)
        matched = re.search(r'My\s+cluster\s+name\s+is\s+(\S+)', result.stdout or '')

        if matched:
            lsid_cluster = matched.group(1)
    except (OSError, subprocess.SubprocessError):
        pass

    if lsid_cluster:
        cluster = lsid_cluster if lsid_cluster in clusters_list else ''
    elif len(clusters_list) == 1:
        cluster = clusters_list[0]
    else:
        cluster = ''

    _CURRENT_CLUSTER_CACHE[cache_key] = cluster

    return cluster


def open_ro(db_path, timeout=30):
    """Open a sampling database read-only with a bounded busy wait."""

    connection = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=timeout)
    connection.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')

    return connection


def expand_job_cwd(cwd, user=''):
    """Expand $HOME / ~ in a job's cwd against the job owner's passwd entry.

    The sampling db is cluster-wide: resolving "$HOME" with this process's
    environment would file every other user's home-submitted job under the
    mining user's own home. An owner that has no passwd entry keeps the
    literal, so isdir() rejects it downstream exactly as before.

    "~otheruser" is not the owner's home and is left alone; so is a lookup
    that fails for a reason other than "no such user" (NSS backend down),
    because one bad record must not abort the whole day's mining.
    """

    cwd = cwd or ''

    if '$HOME' not in cwd and '${HOME}' not in cwd and '~' not in cwd:
        return cwd

    try:
        home = pwd.getpwnam(user).pw_dir
    except (KeyError, TypeError, OSError):
        return cwd

    if '$HOME' in cwd or '${HOME}' in cwd:
        return cwd.replace('${HOME}', home).replace('$HOME', home)

    if cwd == '~':
        return home

    if cwd.startswith('~/'):
        return home + cwd[1:]

    return cwd


def iter_jobs(db_path, columns=DEFAULT_COLUMNS, failures_only=False):
    """Yield job records as dicts from one sampling database.

    failures_only pushes the failure filter into SQL: a day's sampling db
    carries ~1.4GB of job_info over all jobs but only tens of MB for the
    failed ones, and filtering in Python makes the caller read it all.
    The SQL filter matches is_failure exactly (empty/'0'/'-'/'<empty>' after
    TRIM are success; NULL is success), and keeps signal/limit kills whose
    exit_code is empty.
    """

    connection = open_ro(db_path)

    try:
        # Older sampling schemas lack term_signal/status; a caller asking for
        # them must still get the rest of the row, not a "no such column" error.
        available = {row[1] for row in connection.execute('PRAGMA table_info(job)')}
        selected = tuple(column for column in columns if column in available)
        query = 'SELECT ' + ', '.join(selected) + ' FROM job'

        if failures_only:
            # A signal/limit kill carries an empty exit code, so the signal and
            # the EXIT/ZOMBI/UNKWN status are failure evidence too.
            # Same success set as SUCCESS_EXIT_CODES / FAILURE_SIGNALS, spelled
            # out as SQL literals ('' is a real trimmed success value).
            exit_placeholders = ', '.join(f"'{value}'" for value in ('',) + tuple(FAILURE_SIGNALS[1:]) + ('<empty>',))
            query += f" WHERE TRIM(COALESCE(exit_code, '')) NOT IN ({exit_placeholders})"

            if 'term_signal' in available:
                signal_placeholders = ', '.join(f"'{value}'" for value in ('',) + tuple(FAILURE_SIGNALS[1:]))
                query += f" OR TRIM(COALESCE(term_signal, '')) NOT IN ({signal_placeholders})"

            if 'status' in available:
                status_list = ', '.join(f"'{value}'" for value in sorted(FAILURE_STATUSES))
                query += f" OR UPPER(TRIM(COALESCE(status, ''))) IN ({status_list})"

        for row in connection.execute(query):
            record = dict(zip(selected, row))

            if 'cwd' in record:
                record['cwd'] = expand_job_cwd(record.get('cwd'), record.get('user'))

            yield record
    finally:
        connection.close()


def parse_job_info(text):
    """Extract structured fields from a bjobs -UF text blob.

    Missing fields stay absent; nothing is guessed.
    """

    parsed_dict = {}
    text = text or ''

    if not text:
        parsed_dict['events'] = []
        return parsed_dict

    for key, marker, pattern in (('output_file', 'Output File <', OUTPUT_FILE_PATTERN),
                                 ('error_file', 'Error File <', ERROR_FILE_PATTERN),
                                 ('submit_host', 'Submitted from host <', SUBMIT_HOST_PATTERN),
                                 ('exec_host', 'on Host(s) <', EXEC_HOST_PATTERN),
                                 ('exec_home', 'Execution Home <', EXEC_HOME_PATTERN),
                                 ('memory_modify', 'MemoryModify[', MEMORY_MODIFY_PATTERN)):
        if marker not in text:
            continue

        matched = pattern.search(text)

        if matched:
            parsed_dict[key] = matched.group(1).strip()

    if 'The CPU time used is' in text:
        matched = CPU_SECONDS_PATTERN.search(text)

        if matched:
            parsed_dict['cpu_seconds'] = to_float(matched.group(1))

    if 'MAX MEM:' in text:
        matched = MAX_MEM_PATTERN.search(text)

        if matched:
            parsed_dict['max_mem_gb'] = to_float(matched.group(1))

    if 'AVG MEM:' in text:
        matched = AVG_MEM_PATTERN.search(text)

        if matched:
            parsed_dict['avg_mem_gb'] = to_float(matched.group(1))

    if 'RUNLIMIT' in text:
        matched = RUN_LIMIT_PATTERN.search(text)

        if matched:
            parsed_dict['run_limit_min'] = to_float(matched.group(1))

    pending_seconds = 0.0

    if 'pending time (seconds)' in text:
        for matched in PENDING_PATTERN.finditer(text):
            # A malformed value (e.g. "1.2.3" captured by the loose [\d.]+ class)
            # must degrade to 0, not raise out of the per-day mine loop.
            pending_seconds += to_float(matched.group(2)) or 0

    if pending_seconds:
        parsed_dict['pending_seconds'] = pending_seconds

    events_list = []

    if ':' in text:
        for line in text.splitlines():
            matched = EVENT_PATTERN.match(line.strip())

            if matched:
                events_list.append({'time': matched.group(1), 'event': matched.group(2)[:200]})

    parsed_dict['events'] = events_list

    return parsed_dict


SUCCESS_EXIT_CODES = frozenset(('', '0', '-', '<empty>'))
# LSF reports a signal/limit kill with an empty exit code; the status and the
# term_signal column are then the only failure evidence.
FAILURE_SIGNALS = ('', '-', '0')
FAILURE_STATUSES = frozenset(('EXIT', 'ZOMBI', 'UNKWN'))


def is_failure_exit(exit_code, term_signal='', status=''):
    """Return True when a job's exit code, signal or status means failure.

    LSF sites differ: some leave the exit code empty on success, others write
    "0". Both, and the "-" placeholder, mean success. A job killed by a signal
    or limit (TERM_MEMLIMIT/RUNLIMIT/OWNER) carries an empty exit code, so the
    signal and the EXIT/ZOMBI/UNKWN status are failure evidence too; without
    them such jobs drop out of failure counts while classify_outcome still
    reports them as failed. This helper is the single definition used by all
    statistics so failure rates stay comparable.
    """

    if (exit_code or '').strip() not in SUCCESS_EXIT_CODES:
        return True

    if (term_signal or '').strip() not in FAILURE_SIGNALS:
        return True

    return (status or '').strip().upper() in FAILURE_STATUSES


def is_failure(record):
    """Return True when a job record carries a failing exit code, signal or status."""

    return is_failure_exit(record.get('exit_code'), record.get('term_signal'),
                           record.get('status'))
