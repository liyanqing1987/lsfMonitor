# -*- coding: utf-8 -*-
################################
# File Name   : common_sqlite3.py
# Author      : liyanqing.1987
# Created On  : 2026-09-02
# Description : SQLite helpers: connect / preprocess, malformed-db self-heal, and
#               table create / insert / update / query
################################

import os
import sys
import stat
import time
import json
import hashlib
import sqlite3

if 'LSFMONITOR_INSTALL_PATH' in os.environ:
    sys.path.append(str(os.environ['LSFMONITOR_INSTALL_PATH']))

from common import common

# (column, index prefix) on license usage.db feature tables: sample_second for
# historical range queries, start_time for per-checkout dedup. The prefix keeps
# the two index names distinct. license_sample's self-heal owns both creation
# and catch-up, so this list is the single source of what "already indexed" means.
LICENSE_USAGE_INDEX_TARGET_LIST = [('sample_second', 'idx_license'), ('start_time', 'idx_license_time')]

# A malformed db is only archived after this many *consecutive* quick_check
# failures, so a transient glitch (NFS hiccup, a still-running write, OOM kill
# of the previous sampler) does NOT cause premature archiving + data loss
# Counters persist across sampler processes via on-disk files under
# <db_dir>/.malformed-suspect/. Reset to 0 on any successful quick_check
MALFORMED_CONFIRM_THRESHOLD = 3

# Only confirmed corruption may trigger the archive/rebuild path. Lock and I/O
# errors are transient: treating them as corruption could delete a healthy
# shared database while another process is writing it.
CORRUPTION_MARKERS = ('malformed', 'not a database', 'file is encrypted',
                      'database corruption', 'database schema is corrupt')
TRANSIENT_MARKERS = ('database is locked', 'database table is locked',
                     'database is busy', 'database or disk is full',
                     'disk i/o error', 'unable to open database file',
                     'readonly database', 'attempt to write a readonly database',
                     'stale file handle', 'input/output error', 'nfs')


def must_write(ok, what):
    """
    Raise unless a create/insert/update call reported success.

    The write helpers return False for a non-corruption failure (locked, disk
    full, readonly, missing table) and leave the connection usable, so a
    following commit() succeeds and the caller silently loses the rows. Every
    write site must consume the flag through this helper; ignoring it is what
    made a failed sampler exit 0 with an empty database.
    """
    if not ok:
        raise RuntimeError(f'{what}: write failed (database locked, disk full, readonly, or missing table).')

    return ok


def _is_corruption_error(error):
    """Return True only for errors that mean the file itself is corrupt."""

    text = str(error).lower()

    return any(marker in text for marker in CORRUPTION_MARKERS)


def _quick_check_malformed(check_result):
    """Classify one quick_check row; None/locked results are not corruption."""

    text = str(check_result[0] if check_result else '').strip().lower()

    if not text or text == 'ok':
        return False

    if any(marker in text for marker in TRANSIENT_MARKERS):
        return False

    return True


def _malformed_suspect_count(db_file, mode='read'):
    """Read/write the consecutive-malformed failure count for db_file.

    mode='read'  → return current count (0 if no counter file).
    mode='bump'  → increment by 1, return the new count.
    mode='reset' → delete the counter file, return 0.
    Counter files live in a hidden subdir next to the db so they don't
    pollute the data dir and are easy to clean up.
    """
    db_dir = os.path.dirname(db_file)
    suspect_dir = os.path.join(db_dir, '.malformed-suspect')

    if mode == 'reset':
        count_file = os.path.join(suspect_dir, os.path.basename(db_file) + '.count')

        try:
            os.remove(count_file)
        except OSError:
            pass

        return 0

    count_file = os.path.join(suspect_dir, os.path.basename(db_file) + '.count')

    if mode == 'read':
        try:
            with open(count_file) as CF:
                return int(CF.read().strip() or 0)
        except (OSError, ValueError):
            return 0

    if mode == 'bump':
        try:
            os.makedirs(suspect_dir, exist_ok=True)
            current = 0

            try:
                with open(count_file) as CF:
                    current = int(CF.read().strip() or 0)
            except (OSError, ValueError):
                current = 0

            current += 1

            with open(count_file, 'w') as CF:
                CF.write(str(current))

            return current
        except OSError:
            # Can't persist counter (read-only fs, perms) — assume threshold
            # reached so we still archive a genuinely malformed file
            return MALFORMED_CONFIRM_THRESHOLD

    return 0


# Max seconds to spend row-recovering a malformed db before archiving. Bounds
# sampler latency on very large job_data files (millions of rows). Whatever was
# recovered by then is kept; the rest is lost with the archived file
MALFORMED_RECOVER_TIMEOUT = 60

# Recovery is serialized per db file so two samplers cannot rebuild the same
# file at once. A crashed recovery leaves a lock that is cleared after this
RECOVERY_LOCK_STALE_SECONDS = 600
RECOVERY_LOCK_SUFFIX = '.recovery.lock'

# Refuse to start a recovery that cannot fit the recovered copy plus margin
RECOVERY_DISK_MARGIN = 1.2

# The sampler parent watches these markers and exits non-zero when a db was
# healed/quarantined during the run
HEAL_MARKER_SUFFIX = '.healed'


def _recover_malformed_db(old_db_file, new_conn):
    """Row-by-row recover what's readable from a malformed db into new_conn.

    .recover (sqlite3 CLI dot-command) isn't available (CLI missing / no
    libreadline.so.6), and conn.iterdump() bails on the first malformed page.
    This walks each table's rows with fetchone(), which yields everything up to
    the first corrupt page, then stops. Inserted into the already-empty new db
    with INSERT OR IGNORE so partial PK collisions don't fail.
    Returns the number of rows recovered across all tables.
    """
    recovered = 0

    try:
        src = sqlite3.connect(old_db_file)
        src.execute('PRAGMA busy_timeout=30000')
    except Exception:
        return 0

    start_second = time.time()

    try:
        # Discover tables (sqlite_master is usually intact even when data
        # pages are corrupt — schema lives in page 1)
        try:
            tables = [row[0] for row in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
        except Exception:
            tables = []

        for table in tables:
            if time.time() - start_second > MALFORMED_RECOVER_TIMEOUT:
                break

            # Read the CREATE statement so the new db gets the same schema
            try:
                create_sql = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()

                if create_sql and create_sql[0]:
                    new_conn.execute(create_sql[0])
            except Exception:
                # Can't read schema for this table — skip it
                continue

            # Get column list for this table
            try:
                col_info = src.execute(f'PRAGMA table_info("{table}")').fetchall()
                cols = [c[1] for c in col_info]

                if not cols:
                    continue

                col_list = ', '.join(cols)
                placeholders = ', '.join(['?'] * len(cols))
            except Exception:
                continue

            # Walk rows with fetchone(); the first corrupt page raises
            # DatabaseError, which ends recovery for this table
            try:
                cursor = src.execute(f'SELECT {col_list} FROM "{table}"')
                batch = []

                while True:
                    if time.time() - start_second > MALFORMED_RECOVER_TIMEOUT:
                        break

                    try:
                        row = cursor.fetchone()
                    except sqlite3.DatabaseError:
                        break

                    if row is None:
                        break

                    batch.append(row)

                    if len(batch) >= 1000:
                        new_conn.executemany(f'INSERT OR IGNORE INTO "{table}" ({col_list}) VALUES ({placeholders})', batch)
                        recovered += len(batch)
                        batch = []

                if batch:
                    new_conn.executemany(f'INSERT OR IGNORE INTO "{table}" ({col_list}) VALUES ({placeholders})', batch)
                    recovered += len(batch)
            except Exception:
                # Best-effort: keep whatever we got so far, move on
                pass

        new_conn.commit()
    except Exception:
        pass
    finally:
        try:
            src.close()
        except Exception:
            pass

    return recovered


def _recovery_lock_path(db_file):
    return str(db_file) + RECOVERY_LOCK_SUFFIX


def _acquire_recovery_lock(db_file):
    """Acquire a per-db recovery lock; return (lock_file, token) or ('', '').

    A lock older than RECOVERY_LOCK_STALE_SECONDS is treated as left by a
    crashed process and removed. The inode is re-checked before removal so a
    process cannot delete a lock another process just created.
    """

    lock_file = _recovery_lock_path(db_file)

    for _attempt in range(2):
        try:
            fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            try:
                stat_before = os.stat(lock_file)
                age = time.time() - stat_before.st_mtime
            except OSError:
                return '', ''

            if age <= RECOVERY_LOCK_STALE_SECONDS:
                return '', ''

            try:
                stat_after = os.stat(lock_file)
            except OSError:
                continue

            if (stat_after.st_ino, stat_after.st_mtime) != (stat_before.st_ino, stat_before.st_mtime):
                continue

            try:
                os.remove(lock_file)
            except OSError:
                return '', ''

            continue
        except OSError:
            return '', ''

        token = f'{os.getpid()} {time.time_ns()}'

        try:
            os.write(fd, (token + '\n').encode('utf-8'))
        except OSError:
            token = ''
        finally:
            os.close(fd)

        if not token:
            try:
                os.remove(lock_file)
            except OSError:
                pass

            return '', ''

        return lock_file, token

    return '', ''


def _release_recovery_lock(lock_file, token):
    if not lock_file or not token:
        return

    try:
        with open(lock_file, encoding='utf-8') as handle:
            content = handle.read().strip()
    except OSError:
        return

    # Only the owner may remove the lock; a stale-break race may have replaced it
    if content != token:
        return

    try:
        os.remove(lock_file)
    except OSError:
        pass


def _has_recovery_space(db_file):
    """Best-effort free-space check before writing a recovered copy."""

    try:
        import shutil

        free = shutil.disk_usage(os.path.dirname(db_file) or '.').free
        size = os.path.getsize(db_file)

        return free >= size * RECOVERY_DISK_MARGIN
    except OSError:
        return True


def _write_heal_marker(db_file, event, **detail):
    """Write a marker the sampler parent consumes for a non-zero exit."""

    marker = str(db_file) + HEAL_MARKER_SUFFIX

    try:
        with open(marker, 'a') as MF:
            MF.write(json.dumps({'ts': datetime_strftime(), 'epoch': time.time(),
                                 'event': event, 'detail': detail},
                                ensure_ascii=False) + '\n')
    except OSError:
        pass


def consume_heal_markers(root, since):
    """Remove heal markers under root; return the count created at/after since."""

    if not root or not os.path.isdir(root):
        return 0

    healed = 0

    for dirpath, dirnames, filenames in os.walk(root):
        # Snapshot dirs hold only raw .json.gz/.json snapshots (no db, so no
        # heal marker); walking their tens of thousands of files on NFS cost
        # ~47s per sample for zero markers. If a db ever lands under a
        # "snapshot" dir, this pruning must be revisited.
        dirnames[:] = [name for name in dirnames if name != 'snapshot']

        for name in filenames:
            if not name.endswith(HEAL_MARKER_SUFFIX):
                continue

            path = os.path.join(dirpath, name)
            epochs = []

            # Compare the marker's own epoch, not its mtime: the DB may live on
            # NFS whose server clock differs from the sampler host
            try:
                with open(path, encoding='utf-8') as handle:
                    for line in handle:
                        try:
                            record = json.loads(line)

                            # Old-format markers have no epoch; leave the list
                            # empty so the mtime fallback below still applies
                            if 'epoch' in record:
                                epochs.append(float(record['epoch']))
                        except (ValueError, TypeError):
                            continue
            except OSError:
                pass

            try:
                if epochs:
                    if max(epochs) >= since:
                        healed += 1
                elif os.path.getmtime(path) >= since:
                    healed += 1

                os.remove(path)
            except OSError:
                pass

    return healed


def _quarantine_db(db_file, reason):
    """Rename a corrupt db out of the way; the next connect creates a new one."""

    quarantine = str(db_file) + '.corrupt.' + str(int(time.time()))

    try:
        os.replace(db_file, quarantine)
    except OSError as error:
        common.bprint(f'Failed to quarantine corrupt db "{db_file}": {error}', level='Error')
        _write_heal_marker(db_file, 'quarantine_failed', reason=reason)
        return False

    common.bprint(f'Quarantined corrupt db "{db_file}" as "{quarantine}" ({reason}).', level='Error')
    log_malformed_event('quarantine', db_file, reason=reason, preserved_as=quarantine)
    _write_heal_marker(db_file, 'quarantine', reason=reason, preserved_as=quarantine)

    return True


# Connections whose transaction was abandoned after a heal. sqlite3.Connection
# does not allow custom attributes, so identity membership is used instead;
# holding the object also prevents id reuse during the caller's batch
_HEALED_CONNECTIONS = set()


def _mark_healed_connection(conn):
    try:
        _HEALED_CONNECTIONS.add(conn)
    except TypeError:
        pass


def _is_healed_connection(conn):
    return conn in _HEALED_CONNECTIONS


def commit_shared(conn):
    """Commit a caller-owned connection unless a heal abandoned it.

    A heal closes the caller's connection; committing it would raise
    ProgrammingError and abort the whole sampling batch. Returns True when
    committed, False when the transaction was already abandoned.
    """

    if _is_healed_connection(conn):
        return False

    conn.commit()

    return True


def _heal_shared_connection(db_file, conn, error):
    """Handle a corruption error reported on a caller-owned shared connection.

    The caller's transaction cannot continue after the file is rebuilt, so the
    connection is marked invalid (connect_preprocess turns later writes into
    no-ops) and closed before the recovery flow runs.
    """

    _mark_healed_connection(conn)

    try:
        conn.close()
    except Exception:
        pass

    log_malformed_event('shared_conn_corruption', db_file, error=str(error)[:300])
    (heal_result, healed_conn) = _heal_malformed_db(db_file, '')

    if healed_conn != '':
        try:
            healed_conn.close()
        except Exception:
            pass

    return heal_result


# Suspect counter files older than this (seconds) are removed by
# cleanup_suspect_counters, so the .malformed-suspect/ dir doesn't accumulate
# stale entries for db files that stopped being sampled
SUSPECT_COUNTER_STALE_SECONDS = 7 * 86400


def cleanup_suspect_counters(db_dir):
    """Remove stale/orphaned malformed-suspect counter files under db_dir.

    Called from bsample/license_sample -c cleanup. A counter file is removed if:
      - its db file no longer exists (orphan: db was deleted by -c cleanup), or
      - it hasn't been touched in SUSPECT_COUNTER_STALE_SECONDS (stale: that
        range stopped sampling and the counter was never reset by a success).
    """
    suspect_dir = os.path.join(db_dir, '.malformed-suspect')

    if not os.path.isdir(suspect_dir):
        return 0

    removed = 0
    now = time.time()

    for name in os.listdir(suspect_dir):
        if not name.endswith('.count'):
            continue

        count_file = os.path.join(suspect_dir, name)

        # Each counter is named "<db_file_basename>.count" — recover the db path
        db_name = name[:-len('.count')]
        db_file = os.path.join(db_dir, db_name)

        try:
            is_orphan = not os.path.exists(db_file)
            is_stale = (now - os.path.getmtime(count_file)) > SUSPECT_COUNTER_STALE_SECONDS
        except OSError:
            is_orphan = True
            is_stale = False

        if is_orphan or is_stale:
            try:
                os.remove(count_file)
                removed += 1
            except OSError:
                pass

    # Remove the suspect dir itself if empty (keep things tidy)
    try:
        os.rmdir(suspect_dir)
    except OSError:
        pass

    if removed > 0:
        log_malformed_event('suspect_cleanup', db_dir, removed=removed)

    return removed


def _malformed_event_log_path():
    """Resolve the JSONL event log path for db-health events.

    Lives under <db_path>/log/malformed_event.log (same dir as log.db), falling
    back to ~/.lsfMonitor/db/log/ when the shared dir isn't writable — mirrors
    common_app_log.init_app_log_db's resolution so the log always lands
    somewhere, never blocks the caller.
    """
    try:
        from common import common_db_path

        shared_dir = common_db_path.resolve_db_path(None, 'log')
        fallback_dir = os.path.expanduser('~/.lsfMonitor/db/log')

        if os.path.isdir(shared_dir):
            log_dir = shared_dir if os.access(shared_dir, os.W_OK) else fallback_dir
        else:
            try:
                os.makedirs(shared_dir, exist_ok=True)
                log_dir = shared_dir
            except PermissionError:
                log_dir = fallback_dir
                os.makedirs(log_dir, exist_ok=True)

        return os.path.join(log_dir, 'malformed_event.log')
    except Exception:
        return os.path.join(os.path.expanduser('~/.lsfMonitor/db/log'), 'malformed_event.log')


def log_malformed_event(event, db_file, **detail):
    """Append a db-health event as one JSON line to malformed_event.log.

    Best-effort: any failure is swallowed so logging never blocks the sampler.
    Events:
      - quick_check_fail   : quick_check failed (detail: fail_count, threshold)
      - recover_ok         : rows recovered before rebuild (detail: rows_recovered)
      - archive_rebuild    : corrupt file replaced by recovered/empty db
      - suspect_cleanup    : stale/orphan counter files removed (detail: removed)
    Each line: {"ts": "...", "event": "...", "db_file": "...", "user": "...",
                 "detail": {...}}
    """
    try:
        log_path = _malformed_event_log_path()

        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
        except OSError:
            pass

        record = {
            'ts': datetime_strftime(),
            'event': event,
            'db_file': str(db_file),
            'user': _safe_getuser(),
            'detail': detail,
        }

        with open(log_path, 'a') as LF:
            LF.write(json.dumps(record, ensure_ascii=False) + '\n')
    except Exception:
        pass


def datetime_strftime():
    """Timestamp "YYYY-MM-DD HH:MM:SS" for log records (avoids importing
    datetime at top)."""
    import datetime

    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _safe_getuser():
    """getpass.getuser with a fallback (never raises)."""
    try:
        import getpass

        return getpass.getuser()
    except Exception:
        return ''


def connect_rw(db_file, timeout=120):
    """Open a read-write connection with a bounded busy wait.

    Unlike connect_db_file(mode='write'), this does NOT treat an existing
    journal as a hard conflict; callers add their own policy (skip or retry).
    """

    conn = sqlite3.connect(db_file, timeout=timeout)
    conn.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')

    return conn


def connect_ro(db_file, timeout=30):
    """Open a read-only connection with a bounded busy wait."""

    conn = sqlite3.connect(f'file:{db_file}?mode=ro', uri=True, timeout=timeout)
    conn.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')

    return conn


def commit_with_retry(connection, attempts=30, base_delay=1.0, max_delay=10.0):
    """Commit, retrying with exponential backoff on lock contention.

    Long-running builders (jobMine) must not abandon work because another
    process briefly holds the write lock. Sampling callers keep using
    connect_db_file()'s skip-on-journal policy instead.
    """

    for attempt in range(attempts):
        try:
            connection.commit()
            return
        except sqlite3.OperationalError as error:
            message = str(error).lower()

            if ('locked' not in message and 'busy' not in message) or attempt == attempts - 1:
                raise

            if attempt == 3:
                common.bprint('Waiting for SQLite write lock (another process is writing)...',
                              level='Warning')

            time.sleep(min(base_delay * (2 ** attempt), max_delay))


def connect_db_file(db_file, mode='read'):
    """
    Connect db_file in 'read' or 'write' mode (default 'read').
    Returns (result, conn).

    Any mode other than 'write' is treated as 'read'. Without this, an
    unknown/empty mode would skip the existence check and fall through to a
    plain RW connect, which auto-creates a missing db file — a read-only
    caller would silently mutate the filesystem and mask "db not found".
    """
    if mode != 'write':
        mode = 'read'

    result = 'passed'
    conn = ''

    if mode == 'write':
        # A live -journal only means another writer holds the lock or a
        # previous writer crashed. Both are handled by SQLite itself once
        # connected: hot journals roll back automatically on open, and
        # busy_timeout=30000 below waits out a concurrent writer. Refusing
        # to connect here turned every VACUUM/cleanup window into a hard
        # sampling failure (whole rounds lost to "locked").
        journal_db_file = str(db_file) + '-journal'

        if os.path.exists(journal_db_file):
            try:
                journal_age = time.time() - os.path.getmtime(journal_db_file)
            except OSError:
                journal_age = 0

            common.bprint(f'Journal file "{journal_db_file}" exists (age: {int(journal_age)}s), connecting anyway (SQLite rolls back a hot journal; busy_timeout waits out a live writer).', level='Warning')
    elif mode == 'read':
        if not os.path.exists(db_file):
            common.bprint(f'"{db_file}" No such database file.', level='Error')
            result = 'failed'
            return result, conn

    try:
        # sqlite3.connect auto-creates the file; track existence beforehand
        db_file_existed = os.path.exists(db_file)

        if mode == 'read':
            # Read-only via URI so concurrent readers never hold a write lock
            # (connect_ro). Write mode still needs a plain RW connection.
            conn = sqlite3.connect(f'file:{db_file}?mode=ro', uri=True)
        else:
            conn = sqlite3.connect(db_file)

        conn.execute('PRAGMA busy_timeout=30000')

        # New db files: 0o644 so the sampler owner writes, others only read
        # Shared multi-user logs (log.db / run_log.db) re-chmod to 0o666 themselves
        if mode == 'write' and not db_file_existed and os.path.exists(db_file):
            try:
                os.chmod(db_file, 0o644)
            except OSError:
                pass

        # Self-heal is passive: quick_check is O(db size) and prohibitive on
        # multi-GB NFS dbs, so it is NOT run on every connect. A malformed db
        # fails on the first write; the write wrappers catch that and call
        # _heal_malformed_db (quick_check → archive → recover → rebuild) then
        # retry once. Zero cost on the healthy path
    except Exception as error:
        common.bprint(f'Failed on connecting database file "{db_file}".', level='Error')
        common.bprint(error, color='red', display_method=1, indent=9)
        result = 'failed'

        if conn != '':
            try:
                conn.close()
            except Exception:
                pass

            conn = ''

    return result, conn


def _heal_malformed_db(db_file, conn):
    """Passive self-heal: called by the write wrappers when a write fails.

    quick_checks the db; if malformed, follows the same archive → recover →
    rebuild flow that connect_db_file used to run eagerly on every connect.
    Returns (result, new_conn):
      - ('passed', conn)  : db was healthy (transient error); caller may retry
                             the write on the original conn (closed+reopened).
      - ('locked', '')     : malformed under MALFORMED_CONFIRM_THRESHOLD, or a
                             transient lock/I/O error prevented reconnecting;
                             caller should skip this write (next run retries).
      - ('failed', '')      : the heal failed, or the rebuilt db could not be
                             connected; caller should give up this write (the
                             next run reconnects via connect_db_file).
    """
    # Caller's conn is no longer trusted after a failed write — close it and
    # open a fresh one for quick_check
    if conn is not None and conn != '':
        try:
            conn.close()
        except Exception:
            pass

    is_malformed = False
    transient = False

    for _attempt in range(2):
        try:
            conn = sqlite3.connect(db_file)
            conn.execute('PRAGMA busy_timeout=30000')
            check_result = conn.execute('PRAGMA quick_check').fetchone()
            is_malformed = _quick_check_malformed(check_result)
            transient = not is_malformed
            break
        except Exception as error:
            try:
                conn.close()
            except Exception:
                pass

            if _is_corruption_error(error):
                is_malformed = True
                transient = False
                break

            transient = True

    # A lock/busy/I/O failure is not corruption: reset the suspect counter and
    # let the caller retry (or skip this write) without rebuilding the file.
    if transient:
        _malformed_suspect_count(db_file, mode='reset')

        try:
            conn.close()
        except Exception:
            pass

        try:
            conn = sqlite3.connect(db_file)
            conn.execute('PRAGMA busy_timeout=30000')
        except Exception:
            return ('locked', '')

        return ('passed', conn)

    fail_count = _malformed_suspect_count(db_file, mode='bump')

    if fail_count < MALFORMED_CONFIRM_THRESHOLD:
        common.bprint(f'Database file "{db_file}" failed quick_check ({fail_count}/{MALFORMED_CONFIRM_THRESHOLD}), skipping this write.', level='Warning')
        log_malformed_event('quick_check_fail', db_file, fail_count=fail_count, threshold=MALFORMED_CONFIRM_THRESHOLD)

        try:
            conn.close()
        except Exception:
            pass

        return ('locked', '')

    (lock_file, lock_token) = _acquire_recovery_lock(db_file)

    if not lock_file:
        common.bprint(f'Database file "{db_file}" needs recovery, but another process holds the recovery lock.', level='Warning')
        log_malformed_event('recovery_busy', db_file, fail_count=fail_count)

        return ('locked', '')

    try:
        common.bprint(f'Database file "{db_file}" is malformed after {fail_count} consecutive failures, recovering and rebuilding it.', level='Warning')
        log_malformed_event('archive_rebuild', db_file, fail_count=fail_count)

        try:
            conn.close()
        except Exception:
            pass

        _malformed_suspect_count(db_file, mode='reset')

        if not _has_recovery_space(db_file):
            _quarantine_db(db_file, 'insufficient_disk_space')

            return ('failed', '')

        # Recover readable rows into a temp db, then swap it in for the
        # corrupt one. .recover (CLI) isn't available here; row-by-row
        # fetchone yields everything up to the first corrupt page.
        # The corrupt file is preserved as <db>.corrupt.<ts>, never deleted
        recovered_db = str(db_file) + '.recovering.' + str(int(time.time()))
        recovered_rows = 0
        recovery_failed = False
        recovery_error = ''
        new_conn = None

        try:
            new_conn = sqlite3.connect(recovered_db)
            new_conn.execute('PRAGMA busy_timeout=30000')
            recovered_rows = _recover_malformed_db(db_file, new_conn)
            new_conn.close()
            new_conn = None
        except Exception as error:
            common.bprint(f'Failed on recovering malformed db file "{db_file}": {error}', level='Error')
            recovery_failed = True
            recovery_error = str(error)[:300]

            if new_conn is not None:
                try:
                    new_conn.close()
                except Exception:
                    pass

        # A failed recovery attempt must leave the original in place so the
        # next run can retry; only a completed attempt may quarantine it
        if recovery_failed:
            try:
                if os.path.exists(recovered_db):
                    os.remove(recovered_db)
            except OSError:
                pass

            log_malformed_event('recovery_failed', db_file, error=recovery_error)
            _write_heal_marker(db_file, 'recovery_failed', error=recovery_error)

            return ('failed', '')

        corrupt_backup = str(db_file) + '.corrupt.' + str(int(time.time()))

        # Shared dbs (log.db / run_log.db are 0o666 by design so every user
        # can write) must keep their mode across a rebuild: restoring a fixed
        # 0o644 would silently lock all other users out of their own logs
        try:
            previous_mode = stat.S_IMODE(os.stat(db_file).st_mode)
        except OSError:
            previous_mode = 0o644

        try:
            os.replace(db_file, corrupt_backup)
        except OSError as error:
            common.bprint(f'Failed to preserve corrupt db "{db_file}": {error}', level='Error')
            _write_heal_marker(db_file, 'recovery_failed', reason='preserve_failed')

            try:
                if os.path.exists(recovered_db):
                    os.remove(recovered_db)
            except OSError:
                pass

            return ('failed', '')

        if not os.path.exists(recovered_db):
            # Safety net: a successful connect always creates the file, so this
            # only happens if it vanished mid-flight. Put the original back and
            # retry on the next run instead of quarantining a recoverable db
            try:
                os.replace(corrupt_backup, db_file)
            except OSError:
                pass

            log_malformed_event('recovery_failed', db_file, reason='missing_recovered_db')
            _write_heal_marker(db_file, 'recovery_failed', reason='missing_recovered_db')

            return ('failed', '')

        try:
            os.replace(recovered_db, db_file)
        except OSError as error:
            common.bprint(f'Failed to install recovered db "{db_file}": {error}', level='Error')
            _write_heal_marker(db_file, 'recovery_failed', reason='install_failed')

            # Put the original back so the next run can retry
            try:
                os.replace(corrupt_backup, db_file)
            except OSError:
                pass

            try:
                if os.path.exists(recovered_db):
                    os.remove(recovered_db)
            except OSError:
                pass

            return ('failed', '')

        if recovered_rows > 0:
            common.bprint(f'Recovered {recovered_rows} rows from malformed db "{db_file}" (original kept as "{corrupt_backup}").', level='Warning')

        log_malformed_event('recover_ok', db_file, rows_recovered=recovered_rows, preserved_as=corrupt_backup)
        _write_heal_marker(db_file, 'recover_ok', rows_recovered=recovered_rows)

        # Connect the rebuilt db
        try:
            conn = sqlite3.connect(db_file)
            conn.execute('PRAGMA busy_timeout=30000')

            if os.path.exists(db_file):
                try:
                    os.chmod(db_file, previous_mode)
                except OSError:
                    pass
        except Exception as error:
            common.bprint(f'Failed on connecting rebuilt db file "{db_file}".', level='Error')
            common.bprint(error, color='red', display_method=1, indent=9)

            return ('failed', '')

        return ('passed', conn)
    finally:
        _release_recovery_lock(lock_file, lock_token)


def connect_preprocess(db_file, orig_conn, mode='read'):
    """
    Extension for connect_db_file(), can use orig_conn instead of repeated connection.
    """
    if orig_conn == '':
        (result, conn) = connect_db_file(db_file, mode)
    elif _is_healed_connection(orig_conn):
        # A previous write on this shared connection hit corruption and the
        # db was healed/replaced; the caller's transaction is no longer usable
        return 'locked', orig_conn, None
    else:
        result = 'passed'
        conn = orig_conn

    if result == 'failed' or result == 'locked':
        return result, conn, None

    curs = conn.cursor()

    return result, conn, curs


def sql_index_name(table_name, column, index_prefix='idx'):
    """Return a deterministic, safe index name for table_name(column).

    Feature-table names can contain '-', '.', etc., which are illegal in an
    unquoted identifier; hashing keeps the generated name within
    [A-Za-z0-9_] regardless of the source table name.
    """
    digest = hashlib.sha1(str(table_name).encode('utf-8')).hexdigest()[:12]

    return f'{index_prefix}_{column}_{digest}'


def create_sql_index(db_file, orig_conn, table_name, column, index_prefix='idx', commit=True):
    """Create an index on table_name(column) if it does not exist.

    Returns the index name, or '' when the connection or the CREATE failed.
    """
    index_name = sql_index_name(table_name, column, index_prefix)
    quoted_table = str(table_name).replace('"', '""')
    (result, conn, curs) = connect_preprocess(db_file, orig_conn, mode='write')

    if (result == 'failed') or (result == 'locked'):
        return ''

    try:
        curs.execute(f'CREATE INDEX IF NOT EXISTS "{index_name}" ON "{quoted_table}"("{column}")')

        if commit:
            conn.commit()
    except Exception as error:
        common.bprint(f'Failed on creating index "{index_name}" on table "{table_name}" of db_file "{db_file}".', level='Warning')
        common.bprint(error, color='yellow', display_method=1, indent=11)
        index_name = ''
    finally:
        if curs is not None:
            curs.close()

        if orig_conn == '':
            conn.close()

    return index_name


def heal_missing_indexes(db_file, orig_conn, table_list, index_target_list, max_tables=0):
    """Create the missing (table, column) indexes from index_target_list.

    Each index is committed on its own so a long catch-up run never holds one
    write transaction open: an uncommitted batch blocks readers for the whole
    batch and any reader that hits "database schema has changed" gets an empty
    result instead of an error. A non-zero max_tables caps one call so the
    remaining work rolls over to the next sampling round.

    Returns the number of tables that gained at least one index.
    """
    if not table_list:
        return 0

    (result, conn, curs) = connect_preprocess(db_file, orig_conn, mode='write')

    if (result == 'failed') or (result == 'locked'):
        return 0

    healed = 0

    try:
        existing_index_set = {row[0] for row in curs.execute("SELECT name FROM sqlite_master WHERE type='index'")}

        for table_name in table_list:
            if max_tables and healed >= max_tables:
                break

            missing_list = [item for item in index_target_list if sql_index_name(table_name, item[0], item[1]) not in existing_index_set]

            if not missing_list:
                continue

            table_healed = False

            for (column, index_prefix) in missing_list:
                index_name = sql_index_name(table_name, column, index_prefix)
                quoted_table = str(table_name).replace('"', '""')

                try:
                    curs.execute(f'CREATE INDEX IF NOT EXISTS "{index_name}" ON "{quoted_table}"("{column}")')
                    conn.commit()
                    existing_index_set.add(index_name)
                    table_healed = True
                except Exception as error:
                    common.bprint(f'Failed on creating index "{index_name}" on table "{table_name}" of db_file "{db_file}".', level='Warning')
                    common.bprint(error, color='yellow', display_method=1, indent=11)

            if table_healed:
                healed += 1
    except Exception as error:
        common.bprint(f'Failed on healing indexes of db_file "{db_file}".', level='Warning')
        common.bprint(error, color='yellow', display_method=1, indent=11)
    finally:
        if curs is not None:
            curs.close()

        if orig_conn == '':
            conn.close()

    return healed


def get_sql_table_list(db_file, orig_conn):
    """
    Get all of the tables from the specified db file.
    """
    table_list = []
    (result, conn, curs) = connect_preprocess(db_file, orig_conn)

    if result != 'passed':
        return table_list

    try:
        command = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        results = curs.execute(command)
        all_items = results.fetchall()

        for item in all_items:
            (key,) = item
            table_list.append(key)
    except Exception as error:
        common.bprint(f'Failed on getting table list on db_file "{db_file}".', level='Error')
        common.bprint(error, color='red', display_method=1, indent=9)
    finally:
        # Close the cursor even when execute() raises (it was previously closed
        # only on the success path, leaking on exceptions). conn is closed only
        # when this call opened it (orig_conn == '').
        if curs is not None:
            curs.close()

        if orig_conn == '':
            conn.close()

    return table_list


def get_sql_table_key_list(db_file, orig_conn, table_name, key):
    """
    Get key list from the specified table on specified db file.
    """
    key_list = []
    (result, conn, curs) = connect_preprocess(db_file, orig_conn)

    # 'locked' (fresh -journal) and 'failed' both mean unusable; return early
    # so we never call .execute() / .close() on conn='' / curs=None
    if result != 'passed':
        return key_list

    try:
        command = "SELECT " + str(key) + " FROM '" + str(table_name) + "'"
        curs.execute(command)
        key_list = [row[0] for row in curs.fetchall()]
    except Exception as error:
        common.bprint(f'Failed on getting table key list on db_file "{db_file}".', level='Error')
        common.bprint(error, color='red', display_method=1, indent=9)
    finally:
        if curs is not None:
            curs.close()

        if orig_conn == '':
            conn.close()

    return key_list


def get_sql_table_data(db_file, orig_conn, table_name, key_list=None, select_condition='', select_params=None):
    """
    With specified db_file-table_name, get all data from specified key_list.
    """
    data_dic = {}
    (result, conn, curs) = connect_preprocess(db_file, orig_conn)

    # 'locked' (fresh -journal) and 'failed' both mean unusable; return early
    # so we never call .execute() / .close() on conn='' / curs=None
    if result != 'passed':
        return data_dic

    try:
        command = "SELECT * FROM '" + str(table_name) + "'"

        if select_condition:
            command = str(command) + ' ' + str(select_condition)

        if select_params:
            results = curs.execute(command, select_params)
        else:
            results = curs.execute(command)

        all_items = results.fetchall()
        table_key_list = [row[0] for row in curs.description]

        if not key_list:
            key_list = table_key_list
        else:
            for key in key_list:
                if key not in table_key_list:
                    common.bprint(f'"{key}": invalid key on specified key list.', level='Error')
                    return data_dic

        for item in all_items:
            value_list = list(item)

            for i in range(len(table_key_list)):
                key = table_key_list[i]

                if key in key_list:
                    value = value_list[i]

                    if key in data_dic.keys():
                        data_dic[key].append(value)
                    else:
                        data_dic[key] = [value, ]
    except Exception as error:
        # A missing table just means this user/queue had no data that day.
        if 'no such table' not in str(error).lower():
            common.bprint(f'Failed on getting table info from table "{table_name}" of db_file "{db_file}".', level='Warning')
            common.bprint(error, color='yellow', display_method=1, indent=11)
    finally:
        if curs is not None:
            curs.close()

        if orig_conn == '':
            conn.close()

    return data_dic


def create_sql_table(db_file, orig_conn, table_name, init_string, commit=True):
    """
    Create the table if it does not exist, using init_string as the column
    definition. Returns False when the write failed (or was skipped on a
    locked connection) so samplers can honor the loud-failure contract.
    """
    (result, conn, curs) = connect_preprocess(db_file, orig_conn, mode='write')

    if (result == 'failed') or (result == 'locked'):
        return False

    try:
        command = "CREATE TABLE IF NOT EXISTS '" + str(table_name) + "' " + str(init_string)
        curs.execute(command)
        curs.close()

        if commit:
            conn.commit()
    except Exception as error:
        common.bprint(f'Failed on creating table "{table_name}" on db file "{db_file}".', level='Error')
        common.bprint(error, color='red', display_method=1, indent=9)

        # Passive self-heal: heal malformed db and retry once. Skipped for
        # orig_conn callers (healing a shared conn mid-transaction is unsafe)
        retry_ok = False

        if orig_conn == '':
            (heal_result, healed_conn) = _heal_malformed_db(db_file, conn)

            if heal_result == 'passed' and healed_conn != '':
                try:
                    healed_curs = healed_conn.cursor()
                    healed_curs.execute(command)
                    healed_curs.close()

                    if commit:
                        healed_conn.commit()

                        # Only a committed retry is a durable success; with
                        # commit=False the retry lands on healed_conn, whose
                        # close() below rolls it back — report failure so the
                        # caller's own commit path surfaces the problem
                        retry_ok = True
                except Exception as retry_error:
                    common.bprint(f'Retry after heal also failed on creating table "{table_name}" on db file "{db_file}".', level='Error')
                    common.bprint(retry_error, color='red', display_method=1, indent=9)

                try:
                    healed_conn.close()
                except Exception:
                    pass
        elif _is_corruption_error(error):
            _heal_shared_connection(db_file, conn, error)

        return retry_ok
    finally:
        if orig_conn == '':
            conn.close()

    return True


def insert_into_sql_table(db_file, orig_conn, table_name, value_string, commit=True):
    """
    Insert new value into sql table. Returns False when the write failed (or
    was skipped on a locked connection) so samplers can honor the
    loud-failure contract.
    """
    (result, conn, curs) = connect_preprocess(db_file, orig_conn, mode='write')

    if (result == 'failed') or (result == 'locked'):
        return False

    try:
        command = "INSERT OR IGNORE INTO '" + str(table_name) + "' VALUES " + str(value_string)
        curs.execute(command)
        curs.close()

        if commit:
            conn.commit()
    except Exception as error:
        common.bprint(f'Failed on inserting specified values into table "{table_name}" on db file "{db_file}".', level='Error')
        common.bprint(error, color='red', display_method=1, indent=9)

        # Passive self-heal: heal malformed db and retry once. Skipped for
        # orig_conn callers (healing a shared conn mid-transaction is unsafe)
        retry_ok = False

        if orig_conn == '':
            (heal_result, healed_conn) = _heal_malformed_db(db_file, conn)

            if heal_result == 'passed' and healed_conn != '':
                try:
                    healed_curs = healed_conn.cursor()
                    healed_curs.execute(command)
                    healed_curs.close()

                    if commit:
                        healed_conn.commit()

                        # Only a committed retry is a durable success; with
                        # commit=False the retry lands on healed_conn, whose
                        # close() below rolls it back — report failure so the
                        # caller's own commit path surfaces the problem
                        retry_ok = True
                except Exception as retry_error:
                    common.bprint(f'Retry after heal also failed on inserting into table "{table_name}" on db file "{db_file}".', level='Error')
                    common.bprint(retry_error, color='red', display_method=1, indent=9)

                try:
                    healed_conn.close()
                except Exception:
                    pass
        elif _is_corruption_error(error):
            _heal_shared_connection(db_file, conn, error)

        return retry_ok
    finally:
        if orig_conn == '':
            conn.close()

    return True


def update_sql_table_data(db_file, orig_conn, table_name, set_condition='', where_condition='', commit=True):
    """
    Update sql table with set_condition on where_condition. Returns False when
    the write failed (or was skipped on a locked connection) so samplers can
    honor the loud-failure contract.
    """
    if set_condition and where_condition:
        (result, conn, curs) = connect_preprocess(db_file, orig_conn, mode='write')

        if (result == 'failed') or (result == 'locked'):
            return False

        try:
            command = "UPDATE '" + str(table_name) + "' " + str(set_condition) + " " + str(where_condition)
            curs.execute(command)
            curs.close()

            if commit:
                conn.commit()
        except Exception as error:
            common.bprint(f'Failed on updating table "{table_name}" on db file "{db_file}".', level='Error')
            common.bprint(error, color='red', display_method=1, indent=9)

            # Passive self-heal: a write failure may indicate a malformed db
            # (the common case this catches). quick_check → recover → rebuild, then
            # retry the write once on the rebuilt connection. orig_conn callers
            # manage their own connection — for them, just report and let the next
            # run retry (healing a shared orig_conn mid-transaction is unsafe)
            retry_ok = False

            if orig_conn == '':
                (heal_result, healed_conn) = _heal_malformed_db(db_file, conn)

                if heal_result == 'passed' and healed_conn != '':
                    try:
                        healed_curs = healed_conn.cursor()
                        healed_curs.execute(command)
                        healed_curs.close()

                        if commit:
                            healed_conn.commit()

                            # Only a committed retry is a durable success;
                            # with commit=False the retry lands on healed_conn,
                            # whose close() below rolls it back — report
                            # failure so the caller's own commit path surfaces
                            # the problem
                            retry_ok = True
                    except Exception as retry_error:
                        common.bprint(f'Retry after heal also failed on updating table "{table_name}" on db file "{db_file}".', level='Error')
                        common.bprint(retry_error, color='red', display_method=1, indent=9)

                    try:
                        healed_conn.close()
                    except Exception:
                        pass
            elif _is_corruption_error(error):
                _heal_shared_connection(db_file, conn, error)

            return retry_ok
        finally:
            if orig_conn == '':
                conn.close()

        return True

    return True


def gen_sql_table_key_string(key_list, key_type_list=None):
    """
    Switch the input key_list into the sqlite table key string.
    """
    key_string = '('

    for i in range(len(key_list)):
        key = key_list[i]

        if key_type_list and len(key_type_list) == len(key_list):
            key_type = key_type_list[i]
        else:
            key_type = 'TEXT'

        if i > 0:
            key_string += ' '

        key_string = str(key_string) + "'" + str(key) + "' " + str(key_type)

        if i < len(key_list) - 1:
            key_string = str(key_string) + ","
        else:
            key_string = str(key_string) + ");"

    return key_string


def gen_sql_table_value_string(value_list, autoincrement=False):
    """
    Switch the input value_list into the sqlite table value string.
    """
    value_string = '('

    for i in range(len(value_list)):
        value = str(value_list[i]).replace("'", "''")

        if i == 0:
            if autoincrement and (value == 'NULL'):
                value_string = str(value_string) + 'NULL,'
            else:
                value_string = str(value_string) + "'" + str(value) + "',"
        elif i == len(value_list) - 1:
            if autoincrement and (value == 'NULL'):
                value_string = str(value_string) + ' NULL);'
            else:
                value_string = str(value_string) + " '" + str(value) + "');"
        else:
            if autoincrement and (value == 'NULL'):
                value_string = str(value_string) + ' NULL,'
            else:
                value_string = str(value_string) + " '" + str(value) + "',"

    return value_string
