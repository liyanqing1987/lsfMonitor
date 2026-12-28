# -*- coding: utf-8 -*-
################################
# File Name   : storage.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Knowledge store: sqlite schemas and helpers for the L0-L4
#               knowledge layers.
################################

import datetime
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import time

from common import common, common_sqlite3

SCHEMA_VERSION = '8'

# Snapshot rows that count as failure-log evidence. cwd_log rows carry the
# captured file name ("cwd_log:sim.log"), so a bare IN ('cwd_log') never
# matches; every consumer of failure-log coverage must use this clause.
SNAPSHOT_EVIDENCE_CLAUSE = "(kind IN ('output', 'error') OR kind LIKE 'cwd_log:%')"

TRACE_GLOBAL_SCHEMA = '''
CREATE TABLE IF NOT EXISTS host_role (
    host TEXT PRIMARY KEY, submits INTEGER, execs INTEGER, role TEXT, last_seen TEXT
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
'''

TRACE_DAY_SCHEMA = '''
CREATE TABLE IF NOT EXISTS job (
    job TEXT PRIMARY KEY, cluster TEXT, date TEXT,
    job_name TEXT, job_description TEXT, user TEXT, project TEXT,
    status TEXT, queue TEXT, command TEXT, cwd TEXT,
    submitted_time TEXT, started_time TEXT, finished_time TEXT,
    exit_code TEXT, term_signal TEXT, rusage_mem TEXT, max_mem TEXT,
    avg_mem TEXT, cpu_time TEXT, run_limit TEXT,
    exec_host TEXT, submit_host TEXT, output_file TEXT, error_file TEXT,
    cpu_seconds REAL, pending_seconds REAL, memory_modify TEXT, submit_origin TEXT,
    flow_key TEXT DEFAULT '', flow_revision INTEGER DEFAULT 0,
    structure_hash TEXT DEFAULT '', stage TEXT DEFAULT '', outcome TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS job_param (
    job TEXT, param TEXT, value TEXT, source TEXT,
    PRIMARY KEY (job, param, value, source)
);
CREATE INDEX IF NOT EXISTS idx_job_param_job ON job_param(job);
-- idx_job_param_param_value (param, value) is NOT created here: building it on
-- an empty table and maintaining it through the bulk load fragments it and
-- only reaches ~25-30s on the converge query. converge_job_params builds it
-- after the day is written (2-3s). The old param-only index is superseded by
-- it, which covers every param-prefixed lookup.

CREATE TABLE IF NOT EXISTS snapshot (
    job TEXT, kind TEXT, src_path TEXT, dst_path TEXT, size INTEGER,
    mtime TEXT, taken_at TEXT, status TEXT,
    PRIMARY KEY (job, kind)
);

CREATE TABLE IF NOT EXISTS snapshot_find (
    date TEXT, cwd TEXT, stamp TEXT, found TEXT,
    PRIMARY KEY (date, cwd)
);

CREATE TABLE IF NOT EXISTS origin_stat (
    date TEXT, origin TEXT, jobs INTEGER, PRIMARY KEY (date, origin)
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
'''

FLOW_SCHEMA = '''
CREATE TABLE IF NOT EXISTS flow (
    flow_key TEXT PRIMARY KEY, entry_command TEXT, stage TEXT, scope TEXT,
    clusters TEXT, jobs INTEGER, users INTEGER, fail_rate REAL,
    first_seen TEXT, last_seen TEXT, step_chain_hash TEXT,
    resolution_status TEXT, current_revision INTEGER DEFAULT 0,
    cum_jobs INTEGER DEFAULT 0, cum_days INTEGER DEFAULT 0,
    cum_users INTEGER DEFAULT 0, last_active TEXT DEFAULT '',
    status TEXT DEFAULT 'active', is_dispatch INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS flow_param (
    flow_key TEXT, param TEXT, value TEXT, count INTEGER,
    PRIMARY KEY (flow_key, param, value)
);

CREATE TABLE IF NOT EXISTS flow_revision (
    flow_key TEXT, revision INTEGER, structure_hash TEXT, entry_command TEXT,
    step_chain_hash TEXT, profile_version TEXT,
    first_seen TEXT, last_seen TEXT,
    changed_steps INTEGER, changed_vars INTEGER, changed_configs INTEGER,
    env_fingerprint TEXT DEFAULT '', change_origin TEXT DEFAULT '',
    is_current INTEGER DEFAULT 0,
    PRIMARY KEY (flow_key, revision)
);
CREATE INDEX IF NOT EXISTS idx_revision_hash ON flow_revision(structure_hash);

CREATE TABLE IF NOT EXISTS flow_step (
    flow_key TEXT, revision INTEGER, seq INTEGER, step TEXT, target TEXT,
    tool TEXT, args TEXT, source_file TEXT, source_line INTEGER,
    PRIMARY KEY (flow_key, revision, seq)
);

CREATE TABLE IF NOT EXISTS flow_variable (
    flow_key TEXT, revision INTEGER, name TEXT, value TEXT, source_file TEXT,
    source_line INTEGER, overridden_by TEXT,
    PRIMARY KEY (flow_key, revision, name, source_file, source_line)
);

CREATE TABLE IF NOT EXISTS flow_config_ref (
    flow_key TEXT, revision INTEGER, path TEXT, hash TEXT,
    PRIMARY KEY (flow_key, revision, path)
);

CREATE TABLE IF NOT EXISTS config_file (
    hash TEXT, path TEXT, kind TEXT, parsed TEXT,
    first_seen TEXT, last_seen TEXT, is_current INTEGER DEFAULT 0,
    real_path TEXT DEFAULT '',
    PRIMARY KEY (hash, path)
);

CREATE TABLE IF NOT EXISTS flow_layout (
    flow_key TEXT, cwd TEXT, subdirs TEXT,
    PRIMARY KEY (flow_key, cwd)
);

CREATE TABLE IF NOT EXISTS flow_methodology (
    flow_key TEXT, revision INTEGER, hash TEXT, path TEXT,
    PRIMARY KEY (flow_key, revision, hash, path)
);

CREATE TABLE IF NOT EXISTS methodology_file (
    hash TEXT, path TEXT, kind TEXT, lines INTEGER, excerpt TEXT,
    shared_by_flows INTEGER, scope TEXT, clusters TEXT,
    first_seen TEXT, last_seen TEXT, is_current INTEGER DEFAULT 0,
    real_path TEXT DEFAULT '',
    PRIMARY KEY (hash, path)
);

CREATE TABLE IF NOT EXISTS runtime_bucket (
    cluster TEXT, bucket TEXT, jobs INTEGER,
    PRIMARY KEY (cluster, bucket)
);

CREATE TABLE IF NOT EXISTS runtime_day (
    cluster TEXT, date TEXT, bucket TEXT, jobs INTEGER,
    PRIMARY KEY (cluster, date, bucket)
);

CREATE TABLE IF NOT EXISTS flow_project (
    flow_key TEXT, project TEXT, jobs INTEGER, users INTEGER, last_seen TEXT,
    PRIMARY KEY (flow_key, project)
);

CREATE TABLE IF NOT EXISTS flow_stats (
    flow_key TEXT, cluster TEXT, jobs INTEGER, users INTEGER,
    fail_rate REAL, median_mem_mb REAL, last_seen TEXT,
    PRIMARY KEY (flow_key, cluster)
);

CREATE TABLE IF NOT EXISTS flow_day (
    flow_key TEXT, date TEXT, jobs INTEGER, users INTEGER, fails INTEGER,
    PRIMARY KEY (flow_key, date)
);

CREATE TABLE IF NOT EXISTS flow_day_user (
    flow_key TEXT, date TEXT, user TEXT,
    PRIMARY KEY (flow_key, date, user)
);

CREATE TABLE IF NOT EXISTS flow_session (
    flow_key TEXT, revision INTEGER, session_name TEXT, jobs INTEGER,
    parallel INTEGER, groups TEXT, tests TEXT, updated TEXT,
    dispatch_params TEXT DEFAULT '', log_path TEXT DEFAULT '',
    queuing_policy TEXT DEFAULT '', tools TEXT DEFAULT '', logical_jobs INTEGER DEFAULT 0,
    PRIMARY KEY (flow_key, revision, session_name)
);

CREATE TABLE IF NOT EXISTS flow_session_job (
    flow_key TEXT, session_name TEXT, job_name TEXT, logical TEXT,
    cmd_type TEXT, tool TEXT, dispatch_params TEXT, estimated_seconds INTEGER,
    log_hint TEXT, outcome TEXT DEFAULT '', exit_code TEXT DEFAULT '', updated TEXT,
    PRIMARY KEY (flow_key, session_name, job_name)
);

CREATE INDEX IF NOT EXISTS idx_flow_session_job_flow ON flow_session_job(flow_key);

CREATE TABLE IF NOT EXISTS flow_pending (
    flow_key TEXT PRIMARY KEY, first_seen TEXT, last_seen TEXT,
    days INTEGER, jobs INTEGER, users INTEGER, fail_rate REAL,
    entry_command TEXT
);

CREATE TABLE IF NOT EXISTS flow_condition (
    flow_key TEXT, revision INTEGER, condition TEXT, target TEXT,
    source_file TEXT, source_line INTEGER,
    PRIMARY KEY (flow_key, revision, condition, target, source_file, source_line)
);

CREATE TABLE IF NOT EXISTS scope_rule (
    pattern TEXT PRIMARY KEY, state TEXT, since TEXT, last_seen TEXT,
    pass_count INTEGER, metrics TEXT, updated TEXT
);

CREATE TABLE IF NOT EXISTS flow_resource (
    flow_key TEXT, queue TEXT, jobs INTEGER, avg_mem_mb REAL, peak_mem_mb REAL,
    PRIMARY KEY (flow_key, queue)
);

CREATE TABLE IF NOT EXISTS flow_user (
    flow_key TEXT, user TEXT, jobs INTEGER,
    PRIMARY KEY (flow_key, user)
);

CREATE TABLE IF NOT EXISTS flow_exit (
    flow_key TEXT, code TEXT, jobs INTEGER,
    PRIMARY KEY (flow_key, code)
);

-- Execution context (phase 1: imitation)
CREATE TABLE IF NOT EXISTS flow_tool_version (
    flow_key TEXT, revision INTEGER, tool TEXT, version TEXT, source TEXT,
    jobs INTEGER DEFAULT 0, last_seen TEXT DEFAULT '',
    PRIMARY KEY (flow_key, revision, tool, version, source)
);

CREATE TABLE IF NOT EXISTS flow_env (
    flow_key TEXT, revision INTEGER, name TEXT, value TEXT, source TEXT,
    PRIMARY KEY (flow_key, revision, name, source)
);

CREATE TABLE IF NOT EXISTS flow_entry (
    flow_key TEXT, cwd TEXT, entry_type TEXT, entry_path TEXT, entry_target TEXT,
    interpreter TEXT, first_seen TEXT, last_seen TEXT, jobs INTEGER,
    PRIMARY KEY (flow_key, cwd)
);

CREATE TABLE IF NOT EXISTS flow_resource_stat (
    flow_key TEXT, queue TEXT, samples INTEGER,
    mem_p50 REAL, mem_p95 REAL, runtime_p50 REAL, runtime_p95 REAL, cpu_p95 REAL,
    updated TEXT, PRIMARY KEY (flow_key, queue)
);

CREATE TABLE IF NOT EXISTS flow_outcome (
    flow_key TEXT, outcome TEXT, jobs INTEGER,
    PRIMARY KEY (flow_key, outcome)
);

-- Cluster-level queue health (written by "jobmine_build"): request vs actual
-- memory, runtime/CPU percentiles, pending time and CPU efficiency.
CREATE TABLE IF NOT EXISTS queue_stat (
    queue TEXT PRIMARY KEY, jobs INTEGER, users INTEGER, projects INTEGER,
    mem_req_p50 REAL, mem_actual_p50 REAL, mem_actual_p95 REAL,
    runtime_p50 REAL, runtime_p95 REAL, cpu_p95 REAL,
    pending_p50 REAL, pending_p95 REAL, efficiency REAL,
    window_start TEXT, window_end TEXT, updated TEXT
);

-- Learning graph (phase 2: internalization)
CREATE TABLE IF NOT EXISTS flow_revision_change (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    flow_key TEXT, revision INTEGER, kind TEXT, name TEXT,
    old_value TEXT, new_value TEXT, source TEXT
);
CREATE INDEX IF NOT EXISTS idx_revision_change ON flow_revision_change(flow_key, revision);

CREATE TABLE IF NOT EXISTS flow_stage (
    flow_key TEXT, stage TEXT, jobs INTEGER, evidence TEXT, confidence TEXT,
    PRIMARY KEY (flow_key, stage)
);

CREATE TABLE IF NOT EXISTS flow_step_edge (
    flow_key TEXT, revision INTEGER, from_seq INTEGER, to_seq INTEGER,
    relation TEXT, PRIMARY KEY (flow_key, revision, from_seq, to_seq, relation)
);

CREATE TABLE IF NOT EXISTS flow_template (
    flow_key TEXT, revision INTEGER, template_id TEXT,
    entry_type TEXT, entry_path TEXT, entry_target TEXT,
    required_vars TEXT, optional_vars TEXT, resources TEXT, created TEXT,
    PRIMARY KEY (flow_key, revision)
);

CREATE TABLE IF NOT EXISTS episode (
    episode_id TEXT PRIMARY KEY, cluster TEXT, user TEXT, project TEXT, cwd TEXT,
    date TEXT, start_time TEXT, end_time TEXT, jobs INTEGER, updated TEXT
);
CREATE INDEX IF NOT EXISTS idx_episode_date ON episode(date);

CREATE TABLE IF NOT EXISTS episode_job (
    episode_id TEXT, job TEXT, seq INTEGER, date TEXT, flow_key TEXT,
    PRIMARY KEY (episode_id, job)
);

CREATE TABLE IF NOT EXISTS episode_edge (
    episode_id TEXT, from_job TEXT, to_job TEXT, relation TEXT, detail TEXT DEFAULT '',
    PRIMARY KEY (episode_id, from_job, to_job, relation)
);

CREATE TABLE IF NOT EXISTS failure_recovery (
    flow_key TEXT, failure_signature TEXT, action_type TEXT, action_detail TEXT,
    attempts INTEGER, successes INTEGER, confidence REAL,
    sample_jobs TEXT, updated TEXT,
    PRIMARY KEY (flow_key, failure_signature, action_type, action_detail)
);

CREATE INDEX IF NOT EXISTS idx_flow_stage ON flow(stage);
CREATE INDEX IF NOT EXISTS idx_flow_last_seen ON flow(last_seen);
CREATE INDEX IF NOT EXISTS idx_flow_entry_flow ON flow_entry(flow_key);
CREATE INDEX IF NOT EXISTS idx_flow_stage_flow ON flow_stage(flow_key);
CREATE INDEX IF NOT EXISTS idx_flow_outcome_flow ON flow_outcome(flow_key);
CREATE INDEX IF NOT EXISTS idx_flow_resource_stat_flow ON flow_resource_stat(flow_key);
CREATE INDEX IF NOT EXISTS idx_flow_template_flow ON flow_template(flow_key);
CREATE INDEX IF NOT EXISTS idx_episode_user ON episode(user);
CREATE INDEX IF NOT EXISTS idx_episode_project ON episode(project);
CREATE INDEX IF NOT EXISTS idx_episode_cwd ON episode(cwd);
CREATE INDEX IF NOT EXISTS idx_episode_job_flow ON episode_job(flow_key);
CREATE INDEX IF NOT EXISTS idx_episode_job_date ON episode_job(date);
CREATE INDEX IF NOT EXISTS idx_episode_edge_episode ON episode_edge(episode_id);
CREATE INDEX IF NOT EXISTS idx_flow_user_user ON flow_user(user);
CREATE INDEX IF NOT EXISTS idx_flow_project_project ON flow_project(project);

-- (path, last_seen) makes every "WHERE path = ?" lookup a SEARCH instead of a
-- full scan. It serves the per-day mine upserts (UPDATE ... WHERE path = ?) and
-- the content-retention ordering (ORDER BY last_seen DESC per path). Without it
-- each such lookup on NFS costs ~10-900 ms depending on the plan.
CREATE INDEX IF NOT EXISTS idx_methodology_file_path ON methodology_file(path, last_seen);
CREATE INDEX IF NOT EXISTS idx_config_file_path ON config_file(path, last_seen);
-- write_flows recomputes shared_by_flows/is_current with a correlated subquery
-- keyed on (hash, path). Without this index each methodology_file row scans
-- the whole flow_methodology table twice (measured 489s on a 6GB store).
CREATE INDEX IF NOT EXISTS idx_flow_methodology_hash_path ON flow_methodology(hash, path);

-- Current-version views: every default query reads these, history is explicit.
CREATE VIEW IF NOT EXISTS v_flow_step_current AS
    SELECT s.* FROM flow_step s JOIN flow f
      ON f.flow_key = s.flow_key AND f.current_revision = s.revision;
CREATE VIEW IF NOT EXISTS v_flow_variable_current AS
    SELECT v.* FROM flow_variable v JOIN flow f
      ON f.flow_key = v.flow_key AND f.current_revision = v.revision;
CREATE VIEW IF NOT EXISTS v_flow_config_current AS
    SELECT r.flow_key, r.path, c.kind, c.parsed
      FROM flow_config_ref r JOIN flow f
        ON f.flow_key = r.flow_key AND f.current_revision = r.revision
      JOIN config_file c ON c.hash = r.hash AND c.path = r.path;
CREATE VIEW IF NOT EXISTS v_flow_methodology_current AS
    SELECT m.* FROM flow_methodology m JOIN flow f
      ON f.flow_key = m.flow_key AND f.current_revision = m.revision;
CREATE VIEW IF NOT EXISTS v_methodology_current AS
    SELECT * FROM methodology_file WHERE is_current = 1;
CREATE VIEW IF NOT EXISTS v_config_current AS
    SELECT * FROM config_file WHERE is_current = 1;
CREATE VIEW IF NOT EXISTS v_flow_tool_version_current AS
    SELECT t.* FROM flow_tool_version t JOIN flow f
      ON f.flow_key = t.flow_key AND f.current_revision = t.revision;
CREATE VIEW IF NOT EXISTS v_flow_env_current AS
    SELECT e.* FROM flow_env e JOIN flow f
      ON f.flow_key = e.flow_key AND f.current_revision = e.revision;
CREATE VIEW IF NOT EXISTS v_flow_stage_current AS
    SELECT s.* FROM flow_stage s WHERE s.flow_key IN (SELECT flow_key FROM flow);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
'''

CASE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS failure_case (
    case_id TEXT PRIMARY KEY, flow_key TEXT, cluster TEXT,
    group_name TEXT, case_name TEXT, signature TEXT,
    jobs INTEGER, fails INTEGER, fail_rate REAL,
    first_seen TEXT, last_seen TEXT, sample_jobs TEXT,
    resource_profile TEXT, log_excerpt TEXT,
    outcome TEXT DEFAULT '', artifact_path TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_failure_case_flow ON failure_case(flow_key);
CREATE INDEX IF NOT EXISTS idx_failure_case_fails ON failure_case(fails);
CREATE INDEX IF NOT EXISTS idx_failure_case_flow_rate ON failure_case(flow_key, fail_rate DESC);
CREATE INDEX IF NOT EXISTS idx_failure_case_flow_fails ON failure_case(flow_key, fails DESC);

CREATE TABLE IF NOT EXISTS root_cause (
    cluster TEXT, flow_key TEXT, category TEXT, jobs INTEGER,
    evidence TEXT, sample_jobs TEXT, window_start TEXT, window_end TEXT, updated TEXT,
    PRIMARY KEY (cluster, flow_key, category)
);
CREATE INDEX IF NOT EXISTS idx_root_cause_category ON root_cause(category);
CREATE INDEX IF NOT EXISTS idx_root_cause_flow ON root_cause(flow_key);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
'''


WARNED_SCHEMA_DRIFT = set()


def warn_schema_drift(stored_version, database='flow.db'):
    """Warn when a store was written by a different schema version.

    Readers only ever checked that a version existed, so an upgrade that
    changed a metric's definition left old rows readable and silently mixed
    with new ones. This does not block or delete anything: it names the drift
    and the repair, and the caller decides.

    One command may open the same store several times (main checks up front,
    find_flows checks again), so each database warns once per process.
    """

    stored = (stored_version or '').strip()

    if stored == SCHEMA_VERSION or (database, stored) in WARNED_SCHEMA_DRIFT:
        return

    WARNED_SCHEMA_DRIFT.add((database, stored))
    print(f'*Warning*: {database} schema is v{stored or "unknown"} but this code'
          f' expects v{SCHEMA_VERSION}; column semantics may have changed.'
          ' Rebuild with "jobmine_build --days N --force" to refresh it.',
          file=sys.stderr)


def stored_schema_version(connection):
    """Read the schema_version row of an open knowledge database, if any.

    A missing version row means "never written" and returns None; a failed
    read must not degrade into that same answer, so it raises and the
    caller's handler says "schema check skipped" instead.
    """

    row = connection.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'").fetchone()

    return row[0] if row else None


def ensure_schema(root, cluster, migrate=True):
    """Open the knowledge stores once so pending schema migrations run.

    Read-only callers pass migrate=False: taking the write lock while a
    builder (mine) is running would block for the whole busy timeout.
    """

    if not migrate:
        flow_db = os.path.join(store_dir(root, cluster), 'flow.db')

        if not os.path.isfile(flow_db):
            return

        try:
            connection = connect_ro(flow_db)
            version = stored_schema_version(connection)
            connection.close()
        except (sqlite3.Error, OSError) as warning:
            print(f'*Warning*: schema check skipped ({warning})', file=sys.stderr)

            return

        if not version:
            print('*Warning*: knowledge schema is not initialized; run "jobmine_build" first.',
                  file=sys.stderr)

            return

        warn_schema_drift(version)

        return

    connections = list(open_store(root, cluster))

    try:
        for database, connection in zip(('flow.db', 'trace.db', 'case.db'), connections):
            # A fresh store has no version row yet; only an existing row can
            # disagree with the running code.
            version = stored_schema_version(connection)

            if version:
                warn_schema_drift(version, database)
    except (sqlite3.Error, OSError) as warning:
        print(f'*Warning*: schema check skipped ({warning})', file=sys.stderr)
    finally:
        # open_store opened all three up front; a raise mid-loop must still
        # close every one of them (the normal path is not the only one).
        for connection in connections:
            connection.close()


def store_dir(root, cluster):
    """Return the knowledge directory of one cluster."""

    return os.path.join(root, cluster, 'jobmine')


def trace_day_path(root, cluster, date):
    """Return the per-day trace database path of one cluster-day."""

    return os.path.join(store_dir(root, cluster), 'trace', f'{date}.db')


def iter_day_rows(root, cluster, dates_list, query, parameters=(), label='jobmine',
                  skipped_dates=None):
    """Stream rows from each per-day trace database, skipping unreadable days.

    One corrupt, half-copied or unreadable day database must degrade to "skip
    this day" instead of aborting the whole rebuild: a rebuild that aborts
    every run also blocks retention cleanup, so the bad day could never be
    cleaned up (same contract as briefing.read_rows, see
    tests/test_corrupt_db.py). Both the connection and the query are guarded —
    an NFS hiccup surfaces at connect time, a corrupt file at execute time.

    ``label`` prefixes the warning so the failing phase is identifiable.
    ``skipped_dates``, when a set is passed in, collects the dates that were
    skipped: a caller whose downstream tables cover the whole window needs
    them to keep every table on one consistent date domain.
    """

    for date in dates_list:
        try:
            day_conn = connect_ro(trace_day_path(root, cluster, date))

            try:
                for row in day_conn.execute(query, parameters):
                    yield row
            finally:
                day_conn.close()
        except sqlite3.DatabaseError as error:
            # DatabaseError (not the wider sqlite3.Error) so that an
            # InterfaceError — a misuse of this module rather than a bad
            # database — still surfaces as a real bug.
            print(f'*Warning*: {label} day {date} skipped: {error}', file=sys.stderr)

            if skipped_dates is not None:
                skipped_dates.add(date)


def open_trace_day(root, cluster, date):
    """Open (creating if needed) the per-day trace database."""

    return connect(trace_day_path(root, cluster, date), TRACE_DAY_SCHEMA)


def touch_progress(root, cluster, phase):
    """Record build progress so the watchdog can distinguish slow from stalled.

    One tiny file rewritten at phase boundaries and every 100k mined jobs:
    cheap enough for NFS, frequent enough that a 30-minute silence means the
    build is parked in uninterruptible I/O rather than working.

    Cluster-scoped under <root>/<cluster>/jobmine/ so concurrent builds on
    different clusters sharing one root do not overwrite each other's file.
    """

    try:
        os.makedirs(store_dir(root, cluster), exist_ok=True)

        with open(os.path.join(store_dir(root, cluster), '.jobmine-progress'), 'w', encoding='utf-8') as handle:
            handle.write(f'{time.time():.0f} {phase}\n')
    except OSError:
        pass


def last_cleanup_marker(root, cluster):
    """Timestamp file recording the last successful retention pass."""

    return os.path.join(store_dir(root, cluster), '.jobmine-last-cleanup')


def cleanup_due(root, cluster, interval_hours=20):
    """True when the last successful cleanup is older than interval_hours.

    A missing marker means no cleanup has run against this root yet, so the
    first build after deployment cleans. An unreadable one does the same:
    failing open runs cleanup more often than needed, never less.
    """

    if interval_hours <= 0:
        return True

    try:
        mtime = os.path.getmtime(last_cleanup_marker(root, cluster))
    except OSError:
        return True

    return (time.time() - mtime) > interval_hours * 3600


def mark_cleanup_done(root, cluster):
    """Record a successful cleanup (best effort)."""

    try:
        os.makedirs(store_dir(root, cluster), exist_ok=True)

        with open(last_cleanup_marker(root, cluster), 'w', encoding='utf-8') as handle:
            handle.write(datetime.datetime.now().isoformat(timespec='seconds'))
    except OSError:
        pass


def is_trace_day_path(path):
    """Return True when path points at a trace/<date>.db day database."""

    base_name = os.path.basename(path)

    return (os.path.basename(os.path.dirname(path)) == 'trace'
            and base_name.endswith('.db') and base_name[:-3].isdigit())


def valid_trace_date(name):
    """Return True when a file name looks like a YYYYMMDD trace date."""

    return len(name) == 8 and name.isdigit()


def trace_day_files(base):
    """List the per-day trace database paths under one store (ascending)."""

    trace_root = os.path.join(base, 'trace')

    try:
        names_list = os.listdir(trace_root)
    except OSError:
        return []

    return [os.path.join(trace_root, name) for name in sorted(names_list)
            if name.endswith('.db') and valid_trace_date(name[:-3])]


def trace_dates(root, cluster, start='', end=''):
    """List the mined dates (ascending), optionally clamped to a window."""

    dates_list = [os.path.basename(path)[:-3]
                  for path in trace_day_files(store_dir(root, cluster))]

    if start:
        dates_list = [date for date in dates_list if date >= start]

    if end:
        dates_list = [date for date in dates_list if date <= end]

    return dates_list


def find_job_date(root, cluster, job):
    """Locate the mined date of one job by probing each day database.

    Jobs are looked up newest first: an interactive query is usually about a
    recent job. Each probe is a primary-key hit, so the whole scan costs
    milliseconds even with a full retention window of day databases.
    """

    for date in reversed(trace_dates(root, cluster)):
        # A corrupt day must read as "job not here", not as a traceback: this
        # lookup backs every job-level query (diagnose, get_job_context), and
        # the corrupt-store contract is to read as empty, never to raise.
        try:
            connection = connect_ro(trace_day_path(root, cluster, date))

            try:
                row = connection.execute('SELECT 1 FROM job WHERE job = ? LIMIT 1',
                                         (str(job),)).fetchone()
            finally:
                connection.close()
        except sqlite3.DatabaseError as warning:
            print(f'*Warning*: locate day {date} skipped: {warning}', file=sys.stderr)
            continue

        if row:
            return date

    return ''


def valid_cluster_name(name):
    """Return True when a cluster name is a safe single path component."""

    return bool(name) and os.path.basename(name) == name and name not in ('.', '..')


def building_marker(root, cluster):
    """Marker file written while `jobmine_build` rebuilds the knowledge store.

    Cluster-scoped under <root>/<cluster>/jobmine/ so builds on different
    clusters sharing one root do not block each other.
    """

    return os.path.join(store_dir(root, cluster), '.jobmine-building')


BUILDING_MARKER_MAX_AGE = 7 * 24 * 3600


def _read_marker(marker):
    """Return (text, signature, mtime), or None when unreadable."""

    try:
        with open(marker) as handle:
            text = handle.read(512).strip()
            stat = os.fstat(handle.fileno())
    except OSError:
        return None

    return text, (stat.st_ino, stat.st_mtime_ns, stat.st_size), stat.st_mtime


def _marker_owner(text):
    """Return (host, pid_text) parsed from the marker text."""

    host, separator, pid_text = text.rpartition(':')

    if not separator:
        host, pid_text = socket.gethostname(), text

    return host, pid_text


def building_marker_owner(root, cluster):
    """Return (host, pid) recorded in the build marker, or None when absent.

    The marker names the host that owns the build. Readers on another host
    cannot inspect that PID, so ``--status`` must report the build as
    unverifiable instead of claiming it is running.
    """

    data = _read_marker(building_marker(root, cluster))

    if data is None:
        return None

    host, pid_text = _marker_owner(data[0])
    pid = int(pid_text) if pid_text.isdigit() and len(pid_text) <= 10 else 0

    return host, pid


def _pid_is_build(pid):
    """Return True when the local PID still belongs to jobmine_build."""

    try:
        with open(f'/proc/{pid}/cmdline', 'rb') as handle:
            return b'jobmine_build' in handle.read(65536)
    except OSError:
        # /proc may be unavailable; keep the conservative answer.
        return True


def _remove_marker_if_unchanged(marker, signature):
    """Remove the marker only when it is still the file we inspected."""

    try:
        stat = os.stat(marker)
    except OSError:
        return

    if (stat.st_ino, stat.st_mtime_ns, stat.st_size) != signature:
        return

    try:
        os.remove(marker)
    except OSError:
        pass


def is_building(root, cluster):
    """True while a live mine process is rebuilding the knowledge store.

    A marker left behind by a killed build (timeout, SIGKILL) must not block
    readers forever: verify the recorded PID on this host before trusting it.
    Markers from another host or with an unreadable PID fall back to a timeout
    because their process cannot be inspected here.
    """

    marker = building_marker(root, cluster)
    data = _read_marker(marker)

    if data is None:
        return os.path.exists(marker)

    text, signature, mtime = data
    host, pid_text = _marker_owner(text)
    pid = 0

    if pid_text.isdigit() and len(pid_text) <= 10:
        pid = int(pid_text)

    if host == socket.gethostname() and pid > 0:
        if pid == os.getpid():
            return True

        try:
            os.kill(pid, 0)
        except (ProcessLookupError, OverflowError):
            _remove_marker_if_unchanged(marker, signature)

            return False
        except PermissionError:
            if time.time() - mtime > BUILDING_MARKER_MAX_AGE:
                _remove_marker_if_unchanged(marker, signature)

                return False

            return True

        if not _pid_is_build(pid):
            _remove_marker_if_unchanged(marker, signature)

            return False

        return True

    if time.time() - mtime > BUILDING_MARKER_MAX_AGE:
        _remove_marker_if_unchanged(marker, signature)

        return False

    return True


def set_building(root, cluster, pid=None):
    """Create the building marker atomically (best effort)."""

    marker = building_marker(root, cluster)
    marker_dir = os.path.dirname(marker)
    temp_path = ''

    try:
        os.makedirs(marker_dir, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix='.jobmine-building.', dir=marker_dir)

        with os.fdopen(fd, 'w') as handle:
            os.chmod(temp_path, 0o644)
            handle.write(f'{socket.gethostname()}:{pid or os.getpid()}')

        os.replace(temp_path, marker)
    except OSError:
        if temp_path:
            try:
                os.remove(temp_path)
            except OSError:
                pass


def clear_building(root, cluster):
    """Remove the building marker (best effort)."""

    try:
        os.remove(building_marker(root, cluster))
    except OSError:
        pass


def connect(path, schema):
    """Open (creating if needed) one knowledge database with its schema."""

    os.makedirs(os.path.dirname(path), exist_ok=True)
    connection = connect_rw(path)

    # Must be set before the first table is created; existing databases keep
    # their original mode (changing it requires a full VACUUM).
    if connection.execute('PRAGMA auto_vacuum').fetchone()[0] == 0:
        connection.execute('PRAGMA auto_vacuum = INCREMENTAL')

    connection.executescript(schema)

    base_name = os.path.basename(path)

    if base_name == 'flow.db':
        # flow_key_history never got a writer nor a reader; drop the dead table
        connection.execute('DROP TABLE IF EXISTS flow_key_history')
        migrate_flow_storage(connection)
        ensure_flow_lifecycle_columns(connection)
        ensure_flow_link_columns(connection)
        ensure_columns(connection, 'flow_revision',
                       (('env_fingerprint', "TEXT DEFAULT ''"),
                        ('change_origin', "TEXT DEFAULT ''")))
        ensure_columns(connection, 'episode_edge', (('detail', "TEXT DEFAULT ''"),))
        ensure_columns(connection, 'flow_session',
                       (('dispatch_params', "TEXT DEFAULT ''"), ('log_path', "TEXT DEFAULT ''"),
                        ('queuing_policy', "TEXT DEFAULT ''"), ('tools', "TEXT DEFAULT ''"),
                        ('logical_jobs', 'INTEGER DEFAULT 0')))
        ensure_columns(connection, 'flow_tool_version',
                       (('jobs', 'INTEGER DEFAULT 0'), ('last_seen', "TEXT DEFAULT ''")))
    elif is_trace_day_path(path):
        ensure_columns(connection, 'job',
                       (('flow_key', "TEXT DEFAULT ''"), ('flow_revision', 'INTEGER DEFAULT 0'),
                        ('structure_hash', "TEXT DEFAULT ''"), ('stage', "TEXT DEFAULT ''"),
                        ('outcome', "TEXT DEFAULT ''")))
        # Legacy redundant indexes: idx_job_flow is the prefix of
        # idx_job_flow_date, idx_job_date the prefix of idx_job_date_outcome
        connection.execute('DROP INDEX IF EXISTS idx_job_flow')
        connection.execute('DROP INDEX IF EXISTS idx_job_date')

        # pending_reasons: bjobs -UF has no such field for finished jobs, the
        # column was always empty; drop it on legacy databases
        if 'pending_reasons' in flow_columns(connection, 'job'):
            try:
                connection.execute('ALTER TABLE job DROP COLUMN pending_reasons')
            except sqlite3.Error as warning:
                print(f'*Warning*: cannot drop job.pending_reasons ({warning})')

        connection.execute('CREATE INDEX IF NOT EXISTS idx_job_flow_date ON job(flow_key, date)')
        connection.execute('CREATE INDEX IF NOT EXISTS idx_job_date_outcome ON job(date, outcome)')
        commit_with_retry(connection)
    elif base_name == 'case.db':
        ensure_columns(connection, 'failure_case',
                       (('outcome', "TEXT DEFAULT ''"), ('artifact_path', "TEXT DEFAULT ''")))

    return connection


def connect_rw(path, timeout=120):
    """Open a read-write SQLite connection (shared implementation)."""

    return common_sqlite3.connect_rw(path, timeout=timeout)


def connect_ro(path, timeout=30):
    """Open a read-only SQLite connection (shared implementation)."""

    return common_sqlite3.connect_ro(path, timeout=timeout)


def ensure_columns(connection, table, columns_list):
    """Add missing columns to an existing table (idempotent migration)."""

    existing_set = flow_columns(connection, table)

    for name, definition in columns_list:
        if name not in existing_set:
            connection.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')

    commit_with_retry(connection)


def flow_columns(connection, table):
    """Return the column names of one table."""

    return {row[1] for row in connection.execute(f'PRAGMA table_info({table})')}


def ensure_flow_lifecycle_columns(connection):
    """Add cumulative counters and lifecycle state to an existing flow.db."""

    existing_set = flow_columns(connection, 'flow')
    added = False

    for name, definition in (('cum_jobs', 'INTEGER DEFAULT 0'), ('cum_days', 'INTEGER DEFAULT 0'),
                             ('cum_users', 'INTEGER DEFAULT 0'), ('last_active', "TEXT DEFAULT ''"),
                             ('status', "TEXT DEFAULT 'active'"),
                             ('is_dispatch', 'INTEGER DEFAULT 0')):
        if name not in existing_set:
            connection.execute(f'ALTER TABLE flow ADD COLUMN {name} {definition}')
            added = True

    if added:
        # 新建列时从逐日累计表回填一次，避免老 flow 被误判为休眠

        connection.execute('''UPDATE flow SET
            cum_jobs = COALESCE((SELECT SUM(jobs) FROM flow_day d WHERE d.flow_key = flow.flow_key), 0),
            cum_days = COALESCE((SELECT COUNT(DISTINCT date) FROM flow_day d
                                 WHERE d.flow_key = flow.flow_key), 0),
            cum_users = COALESCE((SELECT COUNT(DISTINCT user) FROM flow_day_user u
                                  WHERE u.flow_key = flow.flow_key), 0),
            last_active = CASE WHEN last_active = '' THEN last_seen ELSE last_active END''')

    connection.execute('CREATE INDEX IF NOT EXISTS idx_flow_status ON flow(status)')
    commit_with_retry(connection)

    return added


def ensure_flow_link_columns(connection):
    """Add the resolved-target column to methodology/config file tables."""

    added = False

    for table in ('methodology_file', 'config_file'):
        if 'real_path' not in flow_columns(connection, table):
            connection.execute(f"ALTER TABLE {table} ADD COLUMN real_path TEXT DEFAULT ''")
            added = True

    if added:
        commit_with_retry(connection)

    return added


def flow_key_tables(connection):
    """Return every flow.db table that carries a flow_key column."""

    tables_list = []

    for (name,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"):
        columns_list = [row[1] for row in connection.execute(f'PRAGMA table_info({name})')]

        if 'flow_key' in columns_list:
            tables_list.append(name)

    return tables_list


def remember_skipped_dates(connection, dates, window=()):
    """Record the skipped days seen inside ``window``, keeping earlier ones.

    A day that becomes readable again must leave the set, or its flows stay
    protected from the orphan sweep forever. Only days inside the caller's
    window are replaced: a day that slid out of this build's window is still
    unreadable and must keep protecting its flows (F10226).
    """

    stored = read_skipped_dates(connection)
    merged = (stored - set(window or ())) | set(dates or ())

    if merged != stored:
        set_meta(connection, {SKIPPED_DATES_KEY: ' '.join(sorted(merged))})

    return merged


def read_skipped_dates(connection):
    """Return the persistent skipped-day set recorded in meta."""

    try:
        row = connection.execute('SELECT value FROM meta WHERE key = ?', (SKIPPED_DATES_KEY,)).fetchone()
    except sqlite3.Error:
        return set()

    return set((row[0] if row else '').split())


def drop_orphan_flows(connection, drop_resource=False, skip_dates=None):
    """Delete flows whose own last-active day no longer holds evidence.

    A profile change (a new script suffix, a scope rule splitting one key into
    several) re-mines every day under new keys. The stale key keeps being
    refreshed, but only the keys that actually ran get a flow_day row, so it
    ends up claiming activity on a day it has no evidence for. last_active is
    by definition the last day a flow was written to flow_day, so that
    contradiction identifies the leftover exactly and no older flow_day row
    can mask it.

    Both mine.write_flows and stats.rebuild rewrite flow_day, so each calls
    this when it is done; otherwise the row lingers forever and every report
    counts its jobs twice.

    flow_resource is left alone when stats.rebuild is about to rebuild the
    whole table anyway; a caller that is not rebuilding it passes
    drop_resource=True so the stale key's resource rows do not outlive it.

    skip_dates names days whose flow_day rows were deliberately removed (a
    corrupt/skipped trace day). A flow whose last_active is such a day has no
    flow_day row for a reason the rebuild cannot fix: its only evidence day
    could not be read, so last_active stayed on it. Treating that as an orphan
    deletes the whole flow (and its revision history) irreversibly.
    """

    skip_set = set(skip_dates or ()) | read_skipped_dates(connection)

    orphan_list = [row[0] for row in connection.execute(
        'SELECT f.flow_key, f.last_active FROM flow f'
        " WHERE f.last_active != ''"
        ' AND NOT EXISTS (SELECT 1 FROM flow_day d'
        '                  WHERE d.flow_key = f.flow_key AND d.date = f.last_active)')
        if row[1] not in skip_set]

    if not orphan_list:
        return 0

    key_rows = [(flow_key,) for flow_key in orphan_list]

    # episode_job and failure_recovery are L0 evidence (a job's episode
    # membership, a learned recovery action), not state derived from the flow
    # row: dropping a stale key must not erase them.
    skipped_set = ['flow', 'episode_job', 'failure_recovery']

    if not drop_resource:
        skipped_set.append('flow_resource')

    for table in flow_key_tables(connection):
        if table in skipped_set:
            continue

        connection.executemany(f'DELETE FROM {table} WHERE flow_key = ?', key_rows)

    connection.executemany('DELETE FROM flow WHERE flow_key = ?', key_rows)

    return len(orphan_list)


def purge_flow_keys(connection, flow_keys_list, drop_resource=False):
    """Delete an archived flow and all of its derived rows.

    Used when a flow no longer clears the admission threshold (for example
    after the threshold is tightened): the flow goes back to flow_pending and
    the stale L1/L2 rows must not linger. L0 evidence (episode_job,
    failure_recovery), the per-day evidence (flow_day, flow_day_user) and the
    revision history (flow_revision, flow_revision_change) are preserved: the
    demoted flow may come back, and its revisions cannot be rebuilt from
    flow_day.
    """

    key_rows = [(flow_key,) for flow_key in flow_keys_list if flow_key]

    if not key_rows:
        return 0

    skipped_set = ['flow', 'episode_job', 'failure_recovery',
                   'flow_day', 'flow_day_user', 'flow_pending',
                   'flow_revision', 'flow_revision_change']

    if not drop_resource:
        skipped_set.append('flow_resource')

    for table in flow_key_tables(connection):
        if table in skipped_set:
            continue

        connection.executemany(f'DELETE FROM {table} WHERE flow_key = ?', key_rows)

    connection.executemany('DELETE FROM flow WHERE flow_key = ?', key_rows)

    return len(key_rows)


def mark_dormant(flow_path, dormant_days=90, keep_jobs=50, keep_users=2):
    """Demote weakly evidenced flows that have been inactive for too long."""

    if not os.path.isfile(flow_path):
        return 0

    cutoff = (datetime.date.today() - datetime.timedelta(days=int(dormant_days))).strftime('%Y%m%d')
    connection = connect_rw(flow_path)

    try:
        cursor = connection.execute(
            "UPDATE flow SET status = 'dormant' WHERE status = 'active'"
            " AND last_active != '' AND last_active < ?"
            " AND cum_users < ? AND cum_jobs < ?", (cutoff, keep_users, keep_jobs))
        commit_with_retry(connection)

        return cursor.rowcount
    finally:
        connection.close()


def migrate_flow_storage(connection):
    """Upgrade a schema-1 flow.db in place: revision columns, content-addressed
    configs, current-version views. Existing rows become revision 1.

    Returns True when a migration ran. Idempotent: a migrated database is
    detected by the revision column on flow_step.
    """

    columns_set = flow_columns(connection, 'flow_step')

    if not columns_set or 'revision' in columns_set:
        return False

    views_list = ('v_flow_step_current', 'v_flow_variable_current', 'v_flow_config_current',
                  'v_flow_methodology_current', 'v_methodology_current', 'v_config_current')

    for view in views_list:
        connection.execute(f'DROP VIEW IF EXISTS {view}')

    commit_with_retry(connection)
    connection.execute('BEGIN')

    if 'current_revision' not in flow_columns(connection, 'flow'):
        connection.execute('ALTER TABLE flow ADD COLUMN current_revision INTEGER DEFAULT 0')

    connection.execute('''CREATE TABLE flow_step_v2 (
        flow_key TEXT, revision INTEGER, seq INTEGER, step TEXT, target TEXT,
        tool TEXT, args TEXT, source_file TEXT, source_line INTEGER,
        PRIMARY KEY (flow_key, revision, seq))''')
    connection.execute('''INSERT INTO flow_step_v2
        (flow_key, revision, seq, step, target, tool, args, source_file, source_line)
        SELECT flow_key, 1, seq, step, target, tool, args, source_file, source_line FROM flow_step''')
    connection.execute('DROP TABLE flow_step')
    connection.execute('ALTER TABLE flow_step_v2 RENAME TO flow_step')

    connection.execute('''CREATE TABLE flow_variable_v2 (
        flow_key TEXT, revision INTEGER, name TEXT, value TEXT, source_file TEXT,
        source_line INTEGER, overridden_by TEXT,
        PRIMARY KEY (flow_key, revision, name, source_file, source_line))''')
    connection.execute('''INSERT INTO flow_variable_v2
        (flow_key, revision, name, value, source_file, source_line, overridden_by)
        SELECT flow_key, 1, name, value, source_file, source_line, overridden_by FROM flow_variable''')
    connection.execute('DROP TABLE flow_variable')
    connection.execute('ALTER TABLE flow_variable_v2 RENAME TO flow_variable')

    connection.execute('''CREATE TABLE IF NOT EXISTS flow_config_ref (
        flow_key TEXT, revision INTEGER, path TEXT, hash TEXT,
        PRIMARY KEY (flow_key, revision, path))''')

    for flow_key, path, kind, parsed in connection.execute(
            'SELECT flow_key, path, kind, parsed FROM flow_config').fetchall():
        digest = hashlib.sha256((parsed or '').encode('utf-8', errors='replace')).hexdigest()[:16]
        connection.execute('''INSERT OR IGNORE INTO config_file
            (hash, path, kind, parsed, first_seen, last_seen, is_current)
            VALUES (?, ?, ?, ?, '', '', 1)''', (digest, path, kind, parsed))
        connection.execute('INSERT OR REPLACE INTO flow_config_ref (flow_key, revision, path, hash)'
                           ' VALUES (?, 1, ?, ?)', (flow_key, path, digest))

    connection.execute('DROP TABLE flow_config')

    connection.execute('''CREATE TABLE flow_methodology_v2 (
        flow_key TEXT, revision INTEGER, hash TEXT, path TEXT,
        PRIMARY KEY (flow_key, revision, hash, path))''')
    connection.execute('''INSERT INTO flow_methodology_v2 (flow_key, revision, hash, path)
        SELECT flow_key, 1, hash, path FROM flow_methodology''')
    connection.execute('DROP TABLE flow_methodology')
    connection.execute('ALTER TABLE flow_methodology_v2 RENAME TO flow_methodology')

    if 'is_current' not in flow_columns(connection, 'methodology_file'):
        connection.execute('ALTER TABLE methodology_file ADD COLUMN is_current INTEGER DEFAULT 0')

    connection.execute('''INSERT OR REPLACE INTO flow_revision
        (flow_key, revision, structure_hash, entry_command, step_chain_hash, profile_version,
         first_seen, last_seen, changed_steps, changed_vars, changed_configs, is_current)
        SELECT flow_key, 1, COALESCE(step_chain_hash, ''), COALESCE(entry_command, ''), '',
               '', COALESCE(first_seen, ''), COALESCE(last_seen, ''), 0, 0, 0, 1
          FROM flow
         WHERE flow_key IN (SELECT DISTINCT flow_key FROM flow_step)''')
    connection.execute('''UPDATE flow SET current_revision = 1
        WHERE flow_key IN (SELECT flow_key FROM flow_revision WHERE revision = 1)''')
    connection.execute('''UPDATE methodology_file SET is_current = CASE WHEN rowid IN (
            SELECT m1.rowid FROM methodology_file m1 WHERE m1.last_seen = (
                SELECT MAX(m2.last_seen) FROM methodology_file m2 WHERE m2.path = m1.path))
        THEN 1 ELSE 0 END''')
    commit_with_retry(connection)
    connection.executescript(FLOW_SCHEMA)
    stamp(connection, 'jobmine migrate')

    return True


def open_store(root, cluster):
    """Open all three knowledge databases of one cluster.

    Returns (flow_connection, trace_connection, case_connection).
    """

    base = store_dir(root, cluster)

    return (connect(os.path.join(base, 'flow.db'), FLOW_SCHEMA),
            connect(os.path.join(base, 'trace.db'), TRACE_GLOBAL_SCHEMA),
            connect(os.path.join(base, 'case.db'), CASE_SCHEMA))


def commit_with_retry(connection, attempts=30, base_delay=1.0, max_delay=10.0):
    """Commit with lock retry (shared implementation)."""

    return common_sqlite3.commit_with_retry(connection, attempts=attempts,
                                            base_delay=base_delay, max_delay=max_delay)


TRACE_DAY_TABLES = ('job', 'job_param', 'snapshot', 'snapshot_find',
                    'origin_stat')


def migrate_trace_split(root, cluster):
    """Split a legacy monolithic trace.db into trace/<date>.db day files.

    Each day's tables are copied into a temp file that is renamed atomically,
    so a killed migration never leaves a half-written day database behind.
    The legacy trace.db drops its day tables only after every date landed,
    keeping host_role and meta as the small global database. Idempotent: an
    existing day file means that date already migrated. Returns the number of
    day files written this call.
    """

    base = store_dir(root, cluster)
    legacy_path = os.path.join(base, 'trace.db')

    if not os.path.isfile(legacy_path):
        return 0

    connection = connect_rw(legacy_path)

    try:
        if not flow_columns(connection, 'job'):
            return 0

        dates_list = [row[0] for row in connection.execute(
            'SELECT DISTINCT date FROM job WHERE date != "" ORDER BY date')]
        migrated = 0

        for date in dates_list:
            dst_path = trace_day_path(root, cluster, date)

            if os.path.isfile(dst_path):
                continue

            tmp_path = dst_path + '.migrate'

            if os.path.isfile(tmp_path):
                os.remove(tmp_path)

            day_conn = connect(tmp_path, TRACE_DAY_SCHEMA)

            try:
                day_conn.execute('BEGIN')

                # snapshot/snapshot_find rows for one day: the per-day copy
                # condition reuses the same job/date scoping for tables with
                # and without a date column.
                copy_map = (
                    ('job', 'date = ?', (date,)),
                    ('job_param', 'job IN (SELECT job FROM job WHERE date = ?)', (date,)),
                    ('origin_stat', 'date = ?', (date,)),
                    ('snapshot', 'job IN (SELECT job FROM job WHERE date = ?)', (date,)),
                    ('snapshot_find', 'date = ?', (date,)),
                )

                for table, where_sql, params in copy_map:
                    # A legacy table may carry columns the day schema dropped
                    # (pending_reasons) or be missing entirely (snapshot_find
                    # in older releases). Copy the column intersection only:
                    # extra legacy columns would make the INSERT fail, and a
                    # missing table would produce an empty column list.
                    legacy_columns_list = [row[1] for row in
                                           connection.execute(f'PRAGMA table_info({table})')]
                    day_columns_set = flow_columns(day_conn, table)
                    columns_list = [name for name in legacy_columns_list
                                    if name in day_columns_set]

                    if not columns_list:
                        continue

                    names_text = ','.join(columns_list)
                    marks_text = ','.join('?' for _ in columns_list)
                    day_conn.executemany(
                        f'INSERT OR REPLACE INTO {table} ({names_text}) VALUES ({marks_text})',
                        connection.execute(f'SELECT {names_text} FROM {table} WHERE {where_sql}',
                                           params))

                commit_with_retry(day_conn)
            finally:
                day_conn.close()

            os.replace(tmp_path, dst_path)
            # Open the day path once so the trace-day branch creates its
            # indexes; the temp .migrate name never matched that branch
            connect(dst_path, TRACE_DAY_SCHEMA).close()
            migrated += 1

        # Only after every date landed: drop the day tables, leaving the small
        # global host_role/meta database behind, and reclaim the freed pages.
        for table in TRACE_DAY_TABLES:
            connection.execute(f'DROP TABLE IF EXISTS {table}')

        # The input-file fingerprint feature was removed; drop its legacy table
        # so the global trace.db can actually shrink.
        connection.execute('DROP TABLE IF EXISTS job_input_file')

        stamp(connection, 'jobmine migrate trace split')
        commit_with_retry(connection)
    finally:
        connection.close()

    reclaim_space(legacy_path)

    return migrated


def set_meta(connection, values_dict):
    """Write key/value rows into a meta table."""

    connection.executemany('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)',
                           list(values_dict.items()))
    commit_with_retry(connection)


def stamp(connection, tool='jobmine'):
    """Record generation metadata."""

    set_meta(connection, {'schema_version': SCHEMA_VERSION, 'generated_by': tool,
                          'generated_at': datetime.datetime.now().isoformat(timespec='seconds')})


def cleanup_snapshot_files(base, cutoff):
    """Remove snapshot/<date> directories older than the cutoff date."""

    snapshot_root = os.path.join(base, 'snapshot')

    if not os.path.isdir(snapshot_root):
        return 0

    removed = 0

    try:
        names_list = os.listdir(snapshot_root)
    except OSError as warning:
        print(f'*Warning*: cannot list "{snapshot_root}": {warning}')

        return 0

    for name in names_list:
        path = os.path.join(snapshot_root, name)

        if os.path.isdir(path) and name.isdigit() and name < cutoff:
            shutil.rmtree(path, ignore_errors=True)

            if not os.path.exists(path):
                removed += 1
            else:
                print(f'*Warning*: cannot remove snapshot dir "{path}"', file=sys.stderr)

    return removed


def cleanup_snapshot_rows(day_path, date):
    """Mark snapshot rows of one day whose artifact no longer exists.

    Rows of expired days are gone with their day file; here a retained day's
    captured artifact that vanished is marked so readers ignore it while the
    history stays auditable. Legacy 'skipped' rows (source vanished, no
    artifact) are deleted: snapshot no longer writes them, and no reader uses
    them. Returns the number of rows newly marked.
    """

    if not os.path.isfile(day_path):
        return 0

    connection = connect_rw(day_path)
    marked = 0

    try:
        connection.execute("DELETE FROM snapshot WHERE status = 'skipped'")

        rows_list = connection.execute('SELECT rowid, dst_path, status FROM snapshot').fetchall()

        for rowid, dst_path, status in rows_list:
            if dst_path and os.path.exists(dst_path):
                continue

            # Only a previously captured artifact can go missing; a
            # skipped/too_large/error row never created dst_path.
            if status not in ('ok', 'missing'):
                continue

            # A transient NFS hiccup must not erase the record; mark it so
            # readers ignore the artifact but the history stays auditable.
            cursor = connection.execute("UPDATE snapshot SET status = 'missing'"
                                       " WHERE rowid = ? AND status != 'missing'", (rowid,))

            if cursor.rowcount:
                marked += cursor.rowcount

        commit_with_retry(connection)
    finally:
        connection.close()

    if marked:
        # The completed-day marker must not survive a missing artifact,
        # otherwise the date-level skip never retries it.
        delete_day_marker(os.path.dirname(os.path.dirname(day_path)), date)

    return marked


def delete_day_marker(base, date):
    """Drop the snapshot_done_<date> marker from the global trace database."""

    marker_conn = connect_rw(os.path.join(base, 'trace.db'))

    try:
        marker_conn.execute('DELETE FROM meta WHERE key = ?', (f'snapshot_done_{date}',))
        commit_with_retry(marker_conn)
    finally:
        marker_conn.close()


JOB_PARAM_CONVERGE_THRESHOLD = 1000

# write_l0 records which params a full-table GROUP BY would converge (one value
# across >= threshold jobs) into this meta key of the day database. Reading it
# costs nothing; re-deriving it SCANs every job_param row, which on NFS is the
# single slowest cleanup step (~60-120s per large day file).
JOB_PARAM_TALLY_KEY = 'job_param_tally'

# One-shot meta marker: the legacy "sequence" episode edges were purged.
SEQUENCE_EDGE_PURGE_KEY = 'sequence_edge_purged'

# Days whose trace database could not be read (corrupt/half-copied). Stored in
# the flow db's meta because the set is per-build in memory otherwise: the next
# build mines a different window, sees an empty set and drops every flow whose
# only evidence sits on such a day (F10226).
SKIPPED_DATES_KEY = 'skipped_dates'

# The converge query groups by param and needs value for COUNT(DISTINCT value).
# On the param-only index every group row is a random heap lookup, which on NFS
# costs 65-80s per day database. A (param, value) covering index answers it from
# the index alone (2-3s). The index is built AFTER the day's rows are written:
# built on an empty table and maintained during the bulk insert it fragments and
# only reaches ~25-30s, and any later full rewrite of the day fragments it again.
# JOB_PARAM_INDEX_MAX_ROWID records the max rowid the index was built against;
# a rewrite assigns new rowids, so a mismatch means the index must be dropped
# and rebuilt before it can be trusted.
JOB_PARAM_COVERING_INDEX = 'idx_job_param_param_value'
JOB_PARAM_INDEX_STAMP_KEY = 'job_param_index_rowid'


def _ensure_covering_index(connection):
    """Rebuild the covering index when missing or stale after a day rewrite."""

    index_names_set = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'job_param'")}
    current_rowid = connection.execute('SELECT MAX(rowid) FROM job_param').fetchone()[0] or 0
    stamped_rowid = connection.execute(
        'SELECT value FROM meta WHERE key = ?', (JOB_PARAM_INDEX_STAMP_KEY,)).fetchone()

    if (JOB_PARAM_COVERING_INDEX in index_names_set and stamped_rowid is not None
            and stamped_rowid[0] == str(current_rowid)):
        return

    # Drop first: a fragmenting rewrite can leave the index worse than absent.
    connection.execute(f'DROP INDEX IF EXISTS {JOB_PARAM_COVERING_INDEX}')
    # Superseded by (param, value): every param-prefixed lookup still resolves,
    # and dropping it removes its share of write amplification and disk.
    connection.execute('DROP INDEX IF EXISTS idx_job_param_param')
    connection.execute(
        f'CREATE INDEX {JOB_PARAM_COVERING_INDEX} ON job_param(param, value)')


def _stamp_covering_index(connection):
    """Record MAX(rowid) after the day settled, so the stamp matches next run."""

    settled_rowid = connection.execute('SELECT MAX(rowid) FROM job_param').fetchone()[0] or 0
    set_meta(connection, {JOB_PARAM_INDEX_STAMP_KEY: str(settled_rowid)})


def converge_job_params(trace_path, threshold=JOB_PARAM_CONVERGE_THRESHOLD):
    """Delete cluster-constant params from one day's job_param.

    Called per trace/<date>.db day database, so the threshold applies within
    one day: a param observed on at least "threshold" jobs of that day with a
    single distinct value carries no per-job information — it is flow-level
    knowledge and stays visible in flow_param (rebuilt from the command line,
    not from job_param). Constant values are recorded into the day's
    meta("job_param_converged") for traceability. Self-correcting: re-run
    periodically; once the value diverges, the param no longer matches the
    single-value rule and its rows are kept.

    Returns the number of deleted rows.
    """

    if not os.path.isfile(trace_path):
        return 0

    connection = connect_rw(trace_path)
    deleted_rows = 0

    try:
        # Fast path: write_l0 already tallied which params a full-table GROUP BY
        # would converge. It is exact for the day as written, so skip the scan.
        tally_row = connection.execute(
            'SELECT value FROM meta WHERE key = ?', (JOB_PARAM_TALLY_KEY,)).fetchone()

        if tally_row is not None:
            # The tally only says which params converge; verifying each one is
            # still a per-param lookup, which needs the (param, value) index to
            # be a SEARCH instead of a full scan. Settle it here too, otherwise
            # the fast path is slower than the scan it replaces.
            _ensure_covering_index(connection)
            deleted_rows = _apply_tally(connection, json.loads(tally_row[0]))
            _stamp_covering_index(connection)

            return deleted_rows

        # Fallback for stores written before the tally existed, or a build that
        # was interrupted after writing rows but before the tally landed. This is
        # the slow path, so also settle the covering index it benefits from.
        _ensure_covering_index(connection)

        rows_list = connection.execute(
            'SELECT param, COUNT(*), MIN(value) FROM job_param GROUP BY param'
            ' HAVING COUNT(*) >= ? AND COUNT(DISTINCT value) = 1', (threshold,)).fetchall()

        if not rows_list:
            # Nothing to delete: the table is settled, so stamp it now. Leaving
            # it unstamped would rebuild the index on every cleanup pass.
            _stamp_covering_index(connection)
            # Record the empty tally so this store self-heals onto the fast path.
            # The GROUP BY above proved nothing converges, so {} is exact; without
            # it a pre-tally store would rescan here on every cleanup pass.
            set_meta(connection, {JOB_PARAM_TALLY_KEY: '{}'})

            return 0

        converged_dict = {}

        for param, count, value in rows_list:
            converged_dict[param] = value
            connection.execute('DELETE FROM job_param WHERE param = ?', (param,))
            deleted_rows += count

        # Also persist the tally so the next pass takes the fast path. The values
        # are these params' single current value; _apply_tally re-checks each one
        # (and skips params already deleted here, COUNT(*)=0), so this cannot
        # delete anything the slow path would keep.
        set_meta(connection, {'job_param_converged':
                               json.dumps(converged_dict, ensure_ascii=False),
                              JOB_PARAM_TALLY_KEY:
                               json.dumps(converged_dict, ensure_ascii=False)})
        _stamp_covering_index(connection)
    finally:
        connection.close()

    return deleted_rows


def _apply_tally(connection, converged_dict):
    """Delete the tallied constant params; return rows removed.

    The tally records what the day held when write_l0 ran. Re-check each param
    before deleting so a later partial edit cannot remove informative rows: a
    param is only dropped when its current rows still carry one single value.
    """

    deleted_rows = 0
    applied_dict = {}

    # Verify per param, not with a table-wide GROUP BY: each "WHERE param = ?"
    # is an index SEARCH over only that param's rows, and the tally holds a
    # handful of entries, so this never scans the whole table.
    for param, value in converged_dict.items():
        current = connection.execute(
            'SELECT COUNT(*), MIN(value), COUNT(DISTINCT value) FROM job_param'
            ' WHERE param = ?', (param,)).fetchone()

        if not current[0] or current[2] != 1 or current[1] != value:
            continue

        connection.execute('DELETE FROM job_param WHERE param = ?', (param,))
        deleted_rows += current[0]
        applied_dict[param] = value

    if applied_dict:
        set_meta(connection, {'job_param_converged':
                               json.dumps(applied_dict, ensure_ascii=False)})

    commit_with_retry(connection)

    return deleted_rows


def cleanup(store_paths_dict, expire_days_dict, revision_keep=12, content_keep=8):
    """Apply the retention policy to one cluster's knowledge databases.

    store_paths_dict maps a knowledge kind (job/flow/case) to a
    (database path, table) pair; a retention of 0 means keep forever.
    The 'job' kind is file-level: expired trace/<date>.db day files (and their
    snapshot directories) are deleted whole, so their job, job_param,
    origin_stat, snapshot and snapshot_find rows go with them.
    revision_keep bounds the full-detail versions kept per flow, content_keep
    bounds the stored versions of one methodology/config path.
    """

    removed_dict = {}
    today = datetime.date.today()
    # Phase timings: cleanup used to log only start/end, so a 30-minute pass
    # gave no hint which stage owned it. Each phase is timed and printed as it
    # finishes (flush) so a slow or killed pass still shows what it got through.
    phase_start = time.perf_counter()

    def phase_done(label, detail=''):
        nonlocal phase_start
        elapsed = time.perf_counter() - phase_start
        phase_start = time.perf_counter()
        common.bprint(f'* cleanup phase {label}: {elapsed:.1f}s{" " + detail if detail else ""}',
                      date_format='%Y-%m-%d %H:%M:%S', indent=4, end='\n')

    for kind, expire_days in expire_days_dict.items():
        # 'episode' is expired in the episode block below, which needs the
        # episode rows to still exist when it looks up the ids of their edges.
        # 'flow' is the L1 main table: expiring it by last_seen would orphan
        # every flow_* derived table, so it is keep-forever by design.
        if not expire_days or kind not in store_paths_dict or kind in ('job', 'episode', 'flow'):
            continue

        db_path, table, date_column = store_paths_dict[kind]

        if not os.path.isfile(db_path):
            continue

        cutoff = (today - datetime.timedelta(days=int(expire_days))).strftime('%Y%m%d')
        connection = None

        try:
            connection = connect_rw(db_path)
            cursor = connection.execute(
                f'DELETE FROM {table} WHERE {date_column} != "" AND {date_column} < ?', (cutoff,))
            removed_dict[kind] = cursor.rowcount
            commit_with_retry(connection)
        except (sqlite3.Error, OSError) as warning:
            print(f'*Warning*: cleanup "{kind}" failed: {warning}')
        finally:
            if connection is not None:
                connection.close()

    phase_done('row-retention')

    flow_entry = store_paths_dict.get('flow')

    if flow_entry and os.path.isfile(flow_entry[0]):
        try:
            removed_dict.update(cleanup_revisions(flow_entry[0], revision_keep, content_keep))
        except sqlite3.Error as warning:
            print(f'*Warning*: cleanup revisions failed: {warning}')

        phase_done('revisions')

        try:
            connection = connect_rw(flow_entry[0])
            # Episode family retention by date. The old code deleted only
            # "episode" rows and then found orphans with
            # "episode_job.episode_id NOT IN (SELECT ...)", which SCANs all
            # 21M episode_job rows (450s on NFS) to delete usually zero. Because
            # an episode_id is a per-date hash, episode_job.date aligns 1:1 with
            # episode.date, so both can be expired by their own date index.
            episode_days = expire_days_dict.get('episode')

            if episode_days:
                episode_cutoff = (today - datetime.timedelta(
                    days=int(episode_days))).strftime('%Y%m%d')
                cursor = connection.execute(
                    'DELETE FROM episode_job WHERE date != "" AND date < ?', (episode_cutoff,))
                removed_dict['episode_job'] = cursor.rowcount
                commit_with_retry(connection)
                # Edges carry no date, so expire them by the episode ids that are
                # about to be dropped. Chunked IN lists keep each statement on
                # idx_episode_edge_episode without a full scan.
                expired_ids = [row[0] for row in connection.execute(
                    'SELECT episode_id FROM episode WHERE date != "" AND date < ?',
                    (episode_cutoff,))]
                edge_deleted = 0

                for start in range(0, len(expired_ids), 500):
                    chunk = expired_ids[start:start + 500]
                    marks = ','.join('?' for _ in chunk)
                    cursor = connection.execute(
                        f'DELETE FROM episode_edge WHERE episode_id IN ({marks})', chunk)
                    edge_deleted += cursor.rowcount

                removed_dict['episode_edge'] = edge_deleted
                # The generic date-retention loop skips 'episode' so the ids
                # above stay readable; expire the rows here instead.
                cursor = connection.execute(
                    'DELETE FROM episode WHERE date != "" AND date < ?', (episode_cutoff,))
                removed_dict['episode'] = cursor.rowcount
                commit_with_retry(connection)

            # Legacy: sequence edges are no longer written (they derive from
            # episode_job.seq). This DELETE has no usable index, so it SCANned
            # all 1.2M episode_edge rows (44s on NFS) every pass to delete zero.
            # Clear it once and record a meta marker, so later passes skip it.
            legacy_done = connection.execute(
                'SELECT 1 FROM meta WHERE key = ?', (SEQUENCE_EDGE_PURGE_KEY,)).fetchone()

            if legacy_done is not None:
                removed_dict['sequence_edges'] = 0
            else:
                cursor = connection.execute(
                    "DELETE FROM episode_edge WHERE relation = 'sequence'")
                removed_dict['sequence_edges'] = cursor.rowcount
                connection.executemany('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)',
                                       [(SEQUENCE_EDGE_PURGE_KEY, 'done')])

            commit_with_retry(connection)
            connection.close()
        except sqlite3.Error as warning:
            print(f'*Warning*: cleanup episodes failed: {warning}')

        phase_done('episodes')

    job_entry = store_paths_dict.get('job')

    if job_entry and trace_day_files(os.path.dirname(job_entry[0])):
        base = os.path.dirname(job_entry[0])
        job_days = expire_days_dict.get('job')
        # A 'job' retention of 0 keeps every day, so the missing-artifact
        # marking below must run for every day database.
        job_cutoff = (today - datetime.timedelta(
            days=int(job_days))).strftime('%Y%m%d') if job_days else ''

        if job_days:
            # File-level retention: one expired day file replaces the old
            # per-table row deletes plus their reclaim.
            removed_dict.update(cleanup_trace_day_files(base, job_cutoff))

        # Retained days still need their vanished artifacts marked and their
        # cluster-constant params converged; expired rows are gone already.
        removed_dict['snapshot_rows'] = 0

        for day_path in trace_day_files(base):
            date = os.path.basename(day_path)[:-3]

            # job_days == 0 (keep every day) leaves job_cutoff empty; compare
            # only when a cutoff actually exists instead of relying on '' being
            # the string minimum.
            if job_days and date < job_cutoff:
                continue

            # A corrupt retained day must skip this day, not abort the whole
            # cleanup pass (same contract as iter_day_rows): aborting would
            # also block the expired-file deletion that eventually removes
            # the bad day itself.
            try:
                day_start = time.perf_counter()
                removed_dict['snapshot_rows'] += cleanup_snapshot_rows(day_path, date)
                removed_dict['job_param_converged'] = (
                    removed_dict.get('job_param_converged', 0)
                    + converge_job_params(day_path))
                # Per-day line: with ~30 retained day files the total is the sum
                # of these, so the slowest dates are identified directly.
                common.bprint(f'* cleanup phase day {date}: {time.perf_counter() - day_start:.1f}s'
                              f' ({os.path.getsize(day_path) // 1024 // 1024}MB)',
                              date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except sqlite3.DatabaseError as warning:
                print(f'*Warning*: cleanup day {date} skipped: {warning}', file=sys.stderr)

    # base is only bound inside the block above; count the files the same way
    # from job_entry so an empty/absent trace dir still reports this phase.
    trace_day_count = len(trace_day_files(os.path.dirname(job_entry[0]))) if job_entry else 0
    phase_done('trace-days', f'({trace_day_count} day files)')

    reclaim_dict = {}

    db_paths_list = sorted({entry[0] for entry in store_paths_dict.values()
                            if os.path.isfile(entry[0])})

    if job_entry:
        db_paths_list += [path for path in trace_day_files(os.path.dirname(job_entry[0]))
                          if path not in db_paths_list]

    for db_path in sorted(db_paths_list):
        try:
            reclaim_dict[os.path.basename(db_path)] = reclaim_space(db_path)
        except sqlite3.Error as warning:
            print(f'*Warning*: reclaim space failed for "{db_path}": {warning}')

    if reclaim_dict:
        removed_dict['reclaim'] = reclaim_dict

    phase_done('reclaim')

    snapshot_days = expire_days_dict.get('snapshot')

    if snapshot_days and job_entry:
        cutoff = (today - datetime.timedelta(days=int(snapshot_days))).strftime('%Y%m%d')
        base = os.path.dirname(job_entry[0])
        removed_dict['snapshot_dirs'] = cleanup_snapshot_files(base, cutoff)

    phase_done('snapshot-dirs', f'({removed_dict.get("snapshot_dirs", 0)} removed)')

    return removed_dict


def cleanup_trace_day_files(base, cutoff):
    """Delete per-day trace databases older than the cutoff date."""

    removed_dict = {'job_days': 0}

    for day_path in trace_day_files(base):
        if os.path.basename(day_path)[:-3] >= cutoff:
            continue

        try:
            os.remove(day_path)
            removed_dict['job_days'] += 1
        except OSError as warning:
            print(f'*Warning*: cannot remove "{day_path}": {warning}')

    return removed_dict


def cleanup_revisions(flow_path, revision_keep=12, content_keep=8):
    """Trim old revision details and unreferenced content versions.

    flow_revision summary rows are never dropped, so the change history stays
    readable; only the heavy per-version details are removed.
    """

    removed_dict = {}
    connection = connect_rw(flow_path)

    try:
        if revision_keep:
            stale_list = connection.execute(
                '''SELECT r.flow_key, r.revision FROM flow_revision r
                    WHERE r.revision <= COALESCE((SELECT MAX(m.revision) FROM flow_revision m
                                                  WHERE m.flow_key = r.flow_key), 0) - ?''',
                (int(revision_keep),)).fetchall()

            for flow_key, revision in stale_list:
                # flow_session_job has no revision column and keeps only the
                # newest copy per session_name, so a session still referenced by
                # a surviving revision must keep its job rows. Collect the
                # candidate names, drop the parent rows, then delete only the
                # names no revision references any more.
                stale_sessions = [row[0] for row in connection.execute(
                    'SELECT session_name FROM flow_session WHERE flow_key = ? AND revision = ?',
                    (flow_key, revision)).fetchall()]

                for table in ('flow_step', 'flow_variable', 'flow_config_ref', 'flow_methodology',
                              'flow_tool_version', 'flow_env', 'flow_step_edge', 'flow_condition',
                              'flow_template', 'flow_revision_change', 'flow_session'):
                    cursor = connection.execute(
                        f'DELETE FROM {table} WHERE flow_key = ? AND revision = ?', (flow_key, revision))
                    removed_dict[table] = removed_dict.get(table, 0) + cursor.rowcount

                if stale_sessions:
                    cursor = connection.executemany(
                        'DELETE FROM flow_session_job'
                        ' WHERE flow_key = ? AND session_name = ?'
                        ' AND NOT EXISTS (SELECT 1 FROM flow_session s'
                        '                 WHERE s.flow_key = flow_session_job.flow_key'
                        '                   AND s.session_name = flow_session_job.session_name)',
                        [(flow_key, name) for name in stale_sessions])
                    removed_dict['flow_session_job'] = (
                        removed_dict.get('flow_session_job', 0) + cursor.rowcount)

        if content_keep:
            # Two bulk reads replace the per-path lookup loop. The old loop ran
            # one query per distinct path (12k+9k on a large flow.db) and each
            # cost 10-900 ms on NFS; here the referenced (hash, path) pairs are
            # loaded once and the per-path recency ordering is applied from a
            # single grouped read, so the cost is two scans regardless of how
            # many paths exist.
            for table, ref_table in (('methodology_file', 'flow_methodology'),
                                     ('config_file', 'flow_config_ref')):
                referenced_set = set(connection.execute(
                    f'SELECT hash, path FROM {ref_table}').fetchall())
                # path IS NOT NULL: the old per-path loop bound NULL with "=",
                # which never matches, so NULL-path rows were never considered.
                # Keep that behaviour instead of silently deleting them.
                rows_list = connection.execute(
                    f'SELECT path, hash FROM {table} WHERE path IS NOT NULL'
                    ' ORDER BY path, last_seen DESC, rowid DESC').fetchall()
                hash_by_path_dict = {}

                for path, hash_value in rows_list:
                    hash_by_path_dict.setdefault(path, []).append(hash_value)

                for path, hash_list in hash_by_path_dict.items():
                    for hash_value in hash_list[int(content_keep):]:
                        if (hash_value, path) in referenced_set:
                            continue

                        cursor = connection.execute(
                            f'DELETE FROM {table} WHERE hash = ? AND path = ?', (hash_value, path))
                        removed_dict[table] = removed_dict.get(table, 0) + cursor.rowcount

        commit_with_retry(connection)
    finally:
        connection.close()

    return removed_dict


def reclaim_space(db_path, target_ratio=0.05, time_budget=300, batch_pages=1000):
    """Reclaim free pages in small batches, keeping each lock interval short.

    Databases are created with auto_vacuum=INCREMENTAL, so deleted pages move
    to the freelist instead of shrinking the file. incremental_vacuum() returns
    a bounded number of pages per call; stopping on a time budget keeps the
    database writable between batches.
    """

    connection = connect_rw(db_path)
    started = time.monotonic()
    reclaimed = 0

    try:
        page_count = connection.execute('PRAGMA page_count').fetchone()[0] or 0
        free_count = connection.execute('PRAGMA freelist_count').fetchone()[0] or 0

        while page_count and free_count / page_count > target_ratio:
            if time.monotonic() - started > time_budget:
                break

            # fetchall() is required: without stepping the result only one page
            # is reclaimed per call in Python's sqlite3 module.
            connection.execute(f'PRAGMA incremental_vacuum({batch_pages})').fetchall()
            commit_with_retry(connection)
            new_free = connection.execute('PRAGMA freelist_count').fetchone()[0] or 0
            reclaimed += max(free_count - new_free, 0)
            page_count = connection.execute('PRAGMA page_count').fetchone()[0] or 0

            if new_free >= free_count:
                break

            free_count = new_free
    finally:
        connection.close()

    return {'reclaimed_pages': reclaimed, 'freelist_pages': free_count,
            'page_count': page_count, 'path': db_path}


def cleanup_targets(root, cluster):
    """Return the retention targets of one cluster's knowledge store.

    The 'job' entry only anchors the store directory: job retention is
    file-level (trace/<date>.db day files), never a row delete.
    """

    base = store_dir(root, cluster)

    return {
        'job': (os.path.join(base, 'trace.db'), 'job', 'date'),
        'pending': (os.path.join(base, 'flow.db'), 'flow_pending', 'last_seen'),
        'flow_day': (os.path.join(base, 'flow.db'), 'flow_day', 'date'),
        'flow_day_user': (os.path.join(base, 'flow.db'), 'flow_day_user', 'date'),
        'episode': (os.path.join(base, 'flow.db'), 'episode', 'date'),
        'flow': (os.path.join(base, 'flow.db'), 'flow', 'last_seen'),
        'case': (os.path.join(base, 'case.db'), 'failure_case', 'last_seen'),
    }
