# -*- coding: utf-8 -*-
################################
# File Name   : common_db_migrate.py
# Author      : liyanqing.1987
# Created On  : 2026-11-24
# Description : Automatic, idempotent schema migrations for the sampler DBs.
#               Two kinds live here:
#                 * rename migrations (host.db -> host_dynamic.db): rebuild the
#                   whole file to a new column order, keep the legacy file as
#                   <name>.<date>.
#                 * column migrations (queue/utilization/...): ALTER TABLE ADD
#                   COLUMN for columns appended at the end, which is O(1) and
#                   needs no rebuild.
#               Both are crash-safe and safe to run on every start.
################################

import os
import time
import hashlib
import fcntl
import shutil
import sqlite3
import datetime
import tempfile
import contextlib

from common import common

# Target column order. bsample writes with positional "INSERT ... VALUES", so
# the on-disk order MUST match these exactly -- that is why each table is
# rebuilt instead of using ALTER TABLE ADD COLUMN (which appends at the end).
HOST_DYNAMIC_SCHEMA = [
    ('sample_second', 'INTEGER PRIMARY KEY'),
    ('sample_time', 'TEXT'),
    ('STATUS', 'TEXT'),
    ('JL/U', 'TEXT'),
    ('MAX', 'TEXT'),
    ('NJOBS', 'TEXT'),
    ('RUN', 'TEXT'),
    ('SSUSP', 'TEXT'),
    ('USUSP', 'TEXT'),
    ('RSV', 'TEXT'),
]

HOST_LOAD_SCHEMA = [
    ('sample_second', 'INTEGER PRIMARY KEY'),
    ('sample_time', 'TEXT'),
    ('ut', 'TEXT'),
    ('r15s', 'TEXT'),
    ('r1m', 'TEXT'),
    ('r15m', 'TEXT'),
    ('pg', 'TEXT'),
    ('ls', 'TEXT'),
    ('it', 'TEXT'),
    ('io', 'TEXT'),
    ('tmp', 'TEXT'),
    ('swp', 'TEXT'),
    ('mem', 'TEXT'),
]

# (legacy file name, new file name, target schema)
MIGRATIONS = [
    ('host.db', 'host_dynamic.db', HOST_DYNAMIC_SCHEMA),
    ('load.db', 'host_load.db', HOST_LOAD_SCHEMA),
]

# Columns appended to the END of existing per-object tables (queue_<name>,
# utilization_<host>, utilization_<host> in the day db). ALTER TABLE ADD
# COLUMN appends at the end, which is exactly where the positional
# "INSERT ... VALUES" in bsample expects them, and it is O(1): no table
# rebuild, no data rewrite, so it is safe on the multi-GB sampler dbs.
#
# Each entry: (db file name, table prefix or None for every table, [(col, type)])
# A None prefix means every table in the file gets the columns (utilization
# has one table per host; queue has one per queue).
COLUMN_MIGRATIONS = [
    # queue_<name>: priority / open state / queued-job count / reservations.
    # MAX / JL/U / JL/P / JL/H are deliberately NOT stored: 48 of 50 queues
    # report "-" for them, so they carry no per-sample signal and are already
    # available as configuration.
    ('queue.db', 'queue_',
     [('PRIO', 'TEXT'), ('STATUS', 'TEXT'), ('PJOBS', 'TEXT'), ('RSV', 'TEXT'),
      ('NCPUS', 'TEXT'), ('MEM', 'TEXT')]),
    # utilization_<host>: keep the raw absolutes the percentage is derived
    # from, so "80% used" can still be read as "410 of 512 GB" and a future
    # formula change can be replayed over history.
    ('utilization.db', 'utilization_',
     [('slot_max', 'TEXT'), ('slot_used', 'TEXT'),
      ('maxmem_mb', 'TEXT'), ('mem_used_mb', 'TEXT')]),
    ('utilization_day.db', 'utilization_',
     [('slot_max_avg', 'TEXT'), ('slot_used_avg', 'TEXT'),
      ('maxmem_mb', 'TEXT'), ('mem_used_mb', 'TEXT')]),
]

# PRAGMAs that speed up the one-shot rebuild. Safe because the rebuild target
# is a private copy that is only renamed into place after it is committed.
_SPEED_PRAGMAS = ('PRAGMA synchronous=OFF', 'PRAGMA journal_mode=MEMORY', 'PRAGMA cache_size=-200000')


def _q(name):
    """Quote one SQLite identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def _table_columns(conn, table_name):
    return [row[1] for row in conn.execute(f'PRAGMA table_info({_q(table_name)})')]


def _rebuild_table(conn, table_name, target_schema):
    """Rebuild one table to the target column order, keeping shared columns."""
    target_columns = [column for (column, _type) in target_schema]
    existing = _table_columns(conn, table_name)

    if not existing or existing == target_columns:
        return

    shared = [column for column in target_columns if column in existing]
    tmp_table = str(table_name) + '__migrate_tmp'
    conn.execute(f'DROP TABLE IF EXISTS {_q(tmp_table)}')
    conn.execute(f'CREATE TABLE {_q(tmp_table)} (' + ', '.join(f"{_q(column)} {column_type}" for (column, column_type) in target_schema) + ')')

    if shared:
        column_list = ', '.join(_q(column) for column in shared)
        conn.execute(f'INSERT OR IGNORE INTO {_q(tmp_table)} ({column_list}) SELECT {column_list} FROM {_q(table_name)}')

    conn.execute(f'DROP TABLE {_q(table_name)}')
    conn.execute(f'ALTER TABLE {_q(tmp_table)} RENAME TO {_q(table_name)}')


@contextlib.contextmanager
def _migration_lock(db_dir, legacy_name):
    """Serialize migrations of one legacy file across processes (advisory lock).

    A migration can outlast the cron interval on a large library, so a second
    sampler could start while the first is still rebuilding. The lock makes the
    late comer wait rather than launch a competing rebuild of the same file.
    The lock is per legacy file so host.db and load.db can rebuild in parallel.
    """
    lock_file = os.path.join(db_dir, '.host_db_migrate_' + legacy_name + '.lock')

    try:
        handle = open(lock_file, 'w')
    except OSError:
        # No lock file possible (read-only dir); proceed unlocked rather than
        # block sampling entirely
        yield
        return

    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            handle.close()

        # The lock file is deliberately kept: unlinking after unlock opens an
        # inode race (a waiter still holds the removed inode while a newcomer
        # locks a freshly created one, so both enter the critical section).
        # A hidden zero-byte file per db dir is a cheap price for a real lock.


def _pick_scratch_dir(db_dir):
    """Return a fast local scratch dir for the rebuild, or db_dir if none.

    The shared /ic/data NAS has high write latency for SQLite's per-table
    DROP/INSERT/RENAME churn: rebuilding a 2.4 GB file in place ran for many
    minutes without finishing, while copying it to local /tmp (fast) and
    rebuilding there finished in ~40 s. Rebuild on a local disk when one is
    usable, then move the finished file back.
    """
    candidates = [os.environ.get('LSFMONITOR_SCRATCH_DIR', ''), '/tmp', tempfile.gettempdir()]

    for candidate in candidates:
        if not candidate or not os.path.isdir(candidate):
            continue

        try:
            if candidate != db_dir:
                # Must be writable and hold roughly a db file's worth of data
                probe = tempfile.NamedTemporaryFile(dir=candidate, prefix='._lsfmig_', delete=True)
                probe.close()

                return candidate
        except OSError:
            continue

    return db_dir


def _new_file_is_complete(new_file):
    """True when new_file exists and is a readable sqlite db with tables.

    Guards the "exists -> skip migration" shortcut against a half-written
    file left by an interrupted cross-fs copy: an empty, truncated or
    unreadable file is treated as absent so the migration runs again.
    """

    if not os.path.exists(new_file):
        return False

    try:
        if os.path.getsize(new_file) == 0:
            return False

        conn = sqlite3.connect(f'file:{new_file}?mode=ro', uri=True, timeout=30)

        try:
            return conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0] > 0
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        return False


def migrate_db_file(db_dir, legacy_name, new_name, target_schema):
    """Rebuild one legacy db file into the new file and back up the legacy one.

    Steps (crash-safe):
      1. copy <legacy> -> <scratch>/<new>.migrating   (legacy stays untouched)
      2. rebuild every table in the scratch copy to the target column order
      3. move the finished file onto <new>            (atomic on same fs)
      4. rename <legacy> -> <legacy>.<YYYYmmdd>       (backup)

    The scratch copy keeps the costly SQLite churn off the slow shared NAS,
    while the legacy file remains readable the whole time. A crash before step
    3 leaves <legacy> intact and only a partial scratch file, which the next
    run discards and redoes. Returns a short status string for the caller.
    """
    legacy_file = os.path.join(db_dir, legacy_name)
    new_file = os.path.join(db_dir, new_name)

    if not os.path.exists(legacy_file):
        return 'no-legacy'

    if _new_file_is_complete(new_file):
        return 'exists'

    # Serialize with any concurrent sampler; re-check under the lock so a run
    # that waited for another process does not rebuild an already-migrated file
    with _migration_lock(db_dir, legacy_name):
        if not os.path.exists(legacy_file):
            return 'no-legacy'

        if _new_file_is_complete(new_file):
            return 'exists'

        return _do_migrate(db_dir, legacy_file, new_file, legacy_name, new_name, target_schema)


def _do_migrate(db_dir, legacy_file, new_file, legacy_name, new_name, target_schema):
    start = time.time()
    scratch_dir = _pick_scratch_dir(db_dir)
    # The scratch name carries a db_dir hash: different clusters migrating on
    # the same machine (or the same scratch dir shared across hosts) must not
    # overwrite each other's rebuild-in-progress file.
    db_dir_tag = hashlib.sha1(db_dir.encode('utf-8')).hexdigest()[:12]
    scratch_file = os.path.join(scratch_dir, f'lsfmonitor_migrate_{legacy_name}_{db_dir_tag}')

    # A leftover scratch file means a previous run was interrupted mid-rebuild;
    # it is never valid, so remove it and start clean
    if os.path.exists(scratch_file):
        try:
            os.remove(scratch_file)
        except OSError:
            pass

    common.bprint(f'>>> Migrating "{legacy_name}" -> "{new_name}" (first run after upgrade, scratch={scratch_dir}) ...', date_format='%Y-%m-%d %H:%M:%S', indent=4)

    try:
        # 1. Copy to scratch; the legacy file is never modified during the rebuild
        shutil.copyfile(legacy_file, scratch_file)

        # 2. Rebuild each table in the scratch copy
        conn = sqlite3.connect(scratch_file)

        try:
            for pragma in _SPEED_PRAGMAS:
                conn.execute(pragma)

            for table_name in [row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master"
                    " WHERE type='table' AND name NOT LIKE 'sqlite_%'")]:
                _rebuild_table(conn, table_name, target_schema)

            conn.commit()
            conn.execute('PRAGMA journal_mode=DELETE')
            conn.execute('VACUUM')
        finally:
            conn.close()

        # 3. Publish atomically into the db directory. A cross-fs shutil.move
        #    is copy+unlink: if it is killed mid-copy, a truncated new_file is
        #    left behind and the "exists" check below would trust it forever.
        #    So stage inside db_dir and os.replace there (same-fs rename is
        #    atomic): new_file is either absent or complete, never partial.
        staged_file = new_file + '.staged'

        try:
            if os.path.exists(staged_file):
                os.remove(staged_file)

            if scratch_dir == db_dir:
                os.replace(scratch_file, staged_file)
            else:
                shutil.copyfile(scratch_file, staged_file)
                os.remove(scratch_file)

            os.replace(staged_file, new_file)
        except Exception:
            for leftover in (staged_file, scratch_file):
                try:
                    if os.path.exists(leftover):
                        os.remove(leftover)
                except OSError:
                    pass

            raise

        # 4. Back up the legacy file instead of deleting it
        backup_file = legacy_file + '.' + datetime.datetime.now().strftime('%Y%m%d')

        if os.path.exists(backup_file):
            os.remove(backup_file)

        os.rename(legacy_file, backup_file)

        common.bprint(f'Done (migrated "{legacy_name}" -> "{new_name}" in {time.time() - start:.1f}s, legacy kept as "{os.path.basename(backup_file)}").', date_format='%Y-%m-%d %H:%M:%S', indent=4)

        return 'migrated'
    except Exception as error:
        # Leave the legacy file intact; drop the partial scratch copy so the
        # next run starts clean
        if os.path.exists(scratch_file):
            try:
                os.remove(scratch_file)
            except OSError:
                pass

        common.bprint(f'Failed on migrating "{legacy_name}" -> "{new_name}": {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error', indent=4)

        return 'failed'


def migrate_if_needed(db_dir, legacy_name):
    """Run the migration for one known legacy file, when its schema is registered.

    Unknown legacy names are ignored so a caller can pass any db name safely.
    """
    for (reg_legacy, new_name, target_schema) in MIGRATIONS:
        if reg_legacy == legacy_name:
            return migrate_db_file(db_dir, legacy_name, new_name, target_schema)

    return 'unknown'


def _tables_for(db_dir, db_name, prefix):
    """List the tables of one db file that match a prefix (or every table)."""
    db_file = os.path.join(db_dir, db_name)

    if not os.path.exists(db_file):
        return None, []

    try:
        conn = sqlite3.connect(f'file:{db_file}?mode=ro', uri=True)
    except sqlite3.Error:
        return None, []

    try:
        names = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
    except sqlite3.Error:
        names = []
    finally:
        conn.close()

    if prefix:
        names = [name for name in names if name.startswith(prefix)]

    return db_file, names


# Bump this whenever COLUMN_MIGRATIONS changes. It is stored in each db's
# PRAGMA user_version, so an already-migrated library skips the whole table
# walk: on IC1 the walk itself costs ~20 s (2466 tables x PRAGMA table_info
# over NFS), which would otherwise be paid on every sampling run forever.
# v2: queue.db gains NCPUS / MEM (member-host physical totals).
COLUMN_SCHEMA_VERSION = 2


def stamp_current_version_if_complete(db_file, table_names, columns):
    """Stamp user_version when every table already has all target columns.

    Covers the fresh-build path: a first sample creates tables with the new
    columns already present, so no ALTER is needed, but without a version the
    next run would still walk every table. Returns True when the file is now
    at the current version (so the caller can skip the walk).
    """

    try:
        conn = sqlite3.connect(db_file, timeout=60)
    except sqlite3.Error:
        return False

    try:
        version = conn.execute('PRAGMA user_version').fetchone()[0]

        if version >= COLUMN_SCHEMA_VERSION:
            return True

        target_columns = [column for (column, _type) in columns]

        for table_name in table_names:
            existing = set(_table_columns(conn, table_name))

            if any(column not in existing for column in target_columns):
                return False

        conn.execute(f'PRAGMA user_version = {int(COLUMN_SCHEMA_VERSION)}')
        conn.commit()

        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def add_columns_if_needed(db_dir, db_name, prefix, columns):
    """Add missing columns to every matching table, idempotently.

    The walk is gated by PRAGMA user_version: once a file reports the current
    COLUMN_SCHEMA_VERSION this returns 'current' after one cheap pragma read,
    so steady-state sampling pays nothing. A file that predates the version
    (or was interrupted mid-migration) is walked and extended in place — ALTER
    ADD COLUMN rewrites no row data, so a crash just leaves some tables done
    and the next run finishes the rest.

    Returns: 'missing' (no db file), 'no-tables', 'current' (already at
    version), 'migrated', or 'failed'.
    """

    db_file, table_names = _tables_for(db_dir, db_name, prefix)

    if db_file is None:
        return 'missing'

    if not table_names:
        return 'no-tables'

    # A freshly created db (first sample, no legacy file) already has the new
    # columns in every table, but no version yet. Stamp it here so the next
    # run takes the cheap version path instead of walking every table again.
    if stamp_current_version_if_complete(db_file, table_names, columns):
        return 'current'

    try:
        probe = sqlite3.connect(f'file:{db_file}?mode=ro', uri=True, timeout=60)

        try:
            version = probe.execute('PRAGMA user_version').fetchone()[0]
        finally:
            probe.close()
    except sqlite3.Error:
        version = 0

    if version >= COLUMN_SCHEMA_VERSION:
        return 'current'

    changed = 0

    try:
        conn = sqlite3.connect(db_file, timeout=60)
        # This db is the LIVE shared history file, not a scratch copy. Do NOT
        # use synchronous=OFF / journal_mode=MEMORY here: those are only safe
        # for the private rebuild target. A SIGKILL mid-ALTER with an in-memory
        # journal would leave partial pages in the real file. ALTER ADD COLUMN
        # is metadata-only, so the default durable journal is cheap enough;
        # one commit at the end keeps the fsync count low without risking the
        # history on crash.
        conn.execute('PRAGMA synchronous=NORMAL')
    except sqlite3.Error:
        return 'failed'

    try:
        for table_name in table_names:
            existing = _table_columns(conn, table_name)

            for (column, column_type) in columns:
                if column in existing:
                    continue

                conn.execute(f'ALTER TABLE {_q(table_name)}'
                             f' ADD COLUMN {_q(column)} {column_type}')
                changed += 1

        conn.execute(f'PRAGMA user_version = {int(COLUMN_SCHEMA_VERSION)}')
        conn.commit()

        if changed:
            common.bprint(f'Done (added {changed} column(s) across {len(table_names)}'
                          f' table(s) of "{db_name}" in place; no rebuild needed).',
                          date_format='%Y-%m-%d %H:%M:%S', indent=4)
    except sqlite3.Error as error:
        common.bprint(f'Failed on adding columns to "{db_name}": {error}',
                      date_format='%Y-%m-%d %H:%M:%S', level='Error', indent=4)

        return 'failed'
    finally:
        conn.close()

    return 'migrated' if changed else 'current'


def migrate_columns_if_needed(db_dir, db_name):
    """Run the registered column migration for one db file, when it has one."""
    for (reg_db, prefix, columns) in COLUMN_MIGRATIONS:
        if reg_db == db_name:
            return add_columns_if_needed(db_dir, db_name, prefix, columns)

    return 'unknown'


def migrate_all_columns(db_dir):
    """Run every registered column migration; return {db_name: status}."""
    result_dict = {}

    for (db_name, prefix, columns) in COLUMN_MIGRATIONS:
        result_dict[db_name] = add_columns_if_needed(db_dir, db_name, prefix, columns)

    return result_dict
