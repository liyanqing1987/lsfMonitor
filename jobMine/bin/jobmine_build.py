# -*- coding: utf-8 -*-
################################
# File Name   : jobmine_build.py
# Author      : liyanqing.1987
# Created On  : 2026-11-01
# Description : jobMine write entry - turn sampled job history into knowledge.
#               Reads upstream sampling databases, writes the knowledge store.
################################

import argparse
import collections
import datetime
import json
import os
import signal
import socket
import sqlite3
import sys
import time
import traceback

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LSFMONITOR_INSTALL_PATH = os.environ.get('LSFMONITOR_INSTALL_PATH') or os.path.dirname(JOBMINE_ROOT)
BIN_ROOT = os.path.dirname(os.path.abspath(__file__))

os.environ['LSFMONITOR_INSTALL_PATH'] = LSFMONITOR_INSTALL_PATH
sys.path.insert(0, LSFMONITOR_INSTALL_PATH)
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, BIN_ROOT)

from common import common  # noqa: E402
from engine import (ai_review, jobmine_core as core, mine, persona, report,  # noqa: E402
                    rootcause, snapshot, stats, storage, tune)
from engine.defaults import AI_REVIEW_DRY_RUN, CLEANUP_INTERVAL_HOURS, STATS_WINDOW_DAYS  # noqa: E402

REFRESH_STAMP_KEY = 'refresh_stamp'
MINE_STAMP_PREFIX = 'mine_stamp_'
ROOTCAUSE_WINDOW_DAYS = 7

# refresh runs its three independent chains in parallel fork children unless
# the CPU count or a site setting says otherwise (env JOBMINE_REFRESH_SERIAL=1
# forces the old serial order, e.g. for debugging or a fork-hostile platform).
REFRESH_PARALLEL = os.environ.get('JOBMINE_REFRESH_SERIAL', '') != '1'

# Counters accumulate in completion order, so a bare dict() prints a different
# key order on every run; print in this documented order (see the user manual).
SNAPSHOT_STAT_ORDER = ('already', 'ok', 'no_error', 'snip_shared', 'find_saved',
                       'find_reused', 'skipped', 'skipped_path',
                       'too_big', 'unreadable', 'unreadable_log',
                       'timeout', 'error', 'skipped_days')


def log(message, indent=0, level=''):
    """Print one consistent timestamped progress line."""

    common.bprint(message, date_format='%Y-%m-%d %H:%M:%S', indent=indent, level=level)


def format_stats(stats_dict):
    """Render snapshot counters in a stable key order.

    Unknown keys are appended alphabetically instead of dropped, so a counter
    added elsewhere still shows up before the order list is updated.
    """

    known_dict = {key: stats_dict[key] for key in SNAPSHOT_STAT_ORDER if key in stats_dict}
    extra_dict = {key: value for key, value in sorted(stats_dict.items()) if key not in known_dict}

    return dict(known_dict, **extra_dict)


def parse_args(argv=None):
    """Parse the minimal write interface: one time selector plus the mode flags."""

    parser = argparse.ArgumentParser(
        prog='jobmine_build',
        description="""
jobmine_build — 从 LSF 采样数据构建 jobMine 知识库

读取 bsample 采集的作业数据，挖掘 flow、解构方法学、聚合失败案例与资源画像，
写入 <db_path>/lsf/<cluster>/jobmine/ 下的 SQLite 知识库。

--days N 是回看窗口上限；snapshot 跟随采样频率抢救失败作业日志，
mine 只挖已收尾日期（今天的数据次日出结果），episode/refresh 每天随
完整数据刷新一次。--force 可立即挖今天。
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例：

  jobmine_build                    # 回看窗口 1 天（默认）：只做 snapshot/cleanup，不 mine
  jobmine_build --days 2           # 日常推荐：终挖昨天 + 全部派生层刷新，未变化的日期按指纹跳过
  jobmine_build --days 30          # 回补历史：窗口越大首次构建越慢
  jobmine_build --force            # 立即挖今天（默认 --days 1 时等价于只挖今天）
  jobmine_build --cleanup          # 按保留策略清理过期数据并回收空间
  jobmine_build --report_only      # 只重新渲染 report.html（跳过构建各阶段）

建议 crontab 跟随 bsample -j 执行（例如 0/8/12/16/20 点采样后 40 分钟），
统一 --days 2 即可：指纹保证已处理过的日期自动跳过。首次上线请先手工执行一次。
""",
    )
    parser.add_argument('-d', '--days', type=int, default=1,
                        help='构建最近 N 个自然日（回看窗口上限；mine 只挖已收尾日期，'
                             '今天的日期次日出结果，--force 可立即挖今天），默认 1')
    parser.add_argument('--timeout', type=int, default=None,
                        help='超时 kill 的分钟数（>= 1）；不指定则按 --days 阶梯预算')
    parser.add_argument('--date', default='', help=argparse.SUPPRESS)
    parser.add_argument('--db-root', default='', help=argparse.SUPPRESS)
    parser.add_argument('--profile', default='', help=argparse.SUPPRESS)
    parser.add_argument('--force', action='store_true', default=False, help=argparse.SUPPRESS)
    parser.add_argument('--no-cleanup', action='store_true', default=False,
                        help=argparse.SUPPRESS)
    parser.add_argument('-s', '--status', action='store_true', default=False,
                        help='只打印当前构建进度（阶段、已处理作业数、耗时），不启动构建')
    parser.add_argument('-c', '--cleanup', action='store_true', default=False,
                        help='按保留策略清理过期数据并回收空间')
    parser.add_argument('-r', '--report_only', action='store_true', default=False,
                        help='只渲染 report.html，跳过 snapshot/mine/refresh 等构建阶段')
    args = parser.parse_args(argv)

    if args.days < 1:
        parser.error('--days 必须 >= 1（最近 N 天，含今天）')

    if args.timeout is not None and args.timeout < 1:
        parser.error('--timeout 必须 >= 1（单位分钟）')

    if args.date:
        try:
            datetime.datetime.strptime(args.date, '%Y%m%d')
        except ValueError:
            parser.error('--date 必须为 YYYYMMDD 格式')

    if args.status and args.cleanup:
        parser.error('--status 与 --cleanup 不能同时使用')

    return args


def build_namespace(args, config):
    """Fill the attributes shared by the core handlers."""

    namespace = argparse.Namespace(**vars(args))
    namespace.db_root = args.db_root or os.environ.get('JOBMINE_DB_ROOT', '')
    namespace.profile = (args.profile or os.environ.get('JOBMINE_PROFILE')
                         or getattr(config, 'profile', '') or '')
    namespace.window = None
    namespace.force = getattr(args, 'force', False)
    namespace.flow = ''
    namespace.job = ''
    namespace.limit = 0
    namespace.json = False
    namespace.out = ''
    namespace.revision = None
    namespace.at = ''
    namespace.include_dormant = False

    return namespace


def target_dates(args):
    """Return the dates to mine: one exact date, or the last N days."""

    if args.date:
        return [args.date]

    return mine.recent_dates(args.days)


def snapshot_dates(dates_list):
    """Always include today and yesterday: logs are lost once scratch is cleaned."""

    today = datetime.date.today()
    yesterday = today - datetime.timedelta(days=1)

    return sorted(set(dates_list) | {today.strftime('%Y%m%d'), yesterday.strftime('%Y%m%d')})


SNAPSHOT_PROFILE_KEYS = ('snapshot_log_globs', 'snapshot_find_depth',
                         'snapshot_find_max_files', 'snapshot_scan_files_per_level',
                         'snapshot_scan_max_entries',
                         'snapshot_scan_chunk_bytes', 'snapshot_scan_full_bytes',
                         'max_snapshot_bytes',
                         'snapshot_error_patterns',
                         'snapshot_context_lines', 'snapshot_head_lines',
                         'snapshot_tail_lines', 'snapshot_extract_max_bytes',
                         'session_markers',
                         'snapshot_cwd_timeout', 'snapshot_skip_paths')


def snapshot_stamp(root, cluster, date, profile):
    """Fingerprint one upstream day plus the profile keys that drive snapshots."""

    db_path = os.path.join(root, cluster, 'job', f'{date}.db')

    try:
        stat = os.stat(db_path)
        source_stamp = f'{stat.st_mtime_ns}:{stat.st_size}'
    except OSError:
        return ''

    data_dict = getattr(profile, 'manual_data', None)

    if data_dict is None:
        data_dict = getattr(profile, 'data', {}) or {}

    selected_dict = {key: data_dict[key] for key in SNAPSHOT_PROFILE_KEYS if key in data_dict}
    profile_stamp = mine.content_hash(json.dumps(selected_dict, sort_keys=True, default=str))

    return f'{source_stamp}|{profile_stamp}'


def snapshot_day_done(meta_dict, date, stamp, snapshot_dir):
    """Return True when this cluster-day is snapshotted and unchanged."""

    return bool(stamp) and meta_dict.get(f'snapshot_done_{date}') == stamp \
        and os.path.isdir(snapshot_dir)


def run_snapshot(root, clusters_list, dates_list, args):
    """Copy failure artifacts before the transient storage is cleaned."""

    total_dict = collections.Counter()
    t_start = time.time()
    log('>>> Snapshot ...')
    log('* Hint (snapshot): copies failure logs/sessions before /scratch cleanup; unchanged dates are skipped in seconds, a first full pass over NFS logs can take tens of minutes.', indent=4)

    for cluster in clusters_list:
        profile = core.profile_for(root, cluster, args)
        store_base = storage.store_dir(root, cluster)
        trace_path = os.path.join(store_base, 'trace.db')
        meta_dict = read_meta(trace_path)

        for date in dates_list:
            db_path = os.path.join(root, cluster, 'job', f'{date}.db')

            if not os.path.isfile(db_path):
                log(f'* snapshot {cluster} {date}: no upstream db, skipped', indent=4)
                continue

            stamp = snapshot_stamp(root, cluster, date, profile)
            snapshot_dir = os.path.join(store_base, 'snapshot', date)
            meta_key = f'snapshot_done_{date}'

            # A day is done once it has been walked with these inputs; the
            # stamp covers the upstream db and the profile, so new logs or a
            # changed setting still get their pass.
            if snapshot_day_done(meta_dict, date, stamp, snapshot_dir):
                log(f'* snapshot {cluster} {date}: unchanged, skipped', indent=4)
                total_dict['skipped_days'] += 1
                continue

            stats_dict = snapshot.snapshot_cluster(root, cluster, date, profile,
                                                   failures_only=True, limit=0)
            total_dict.update(stats_dict)

            # The counters describe the rows this pass wrote, so they are
            # printed whether or not the day ends up complete: the retry
            # warning alone would read as "this day produced nothing".
            log(f'* snapshot {cluster} {date}: {format_stats(stats_dict)}', indent=4)

            # A timeout/error group means that day's logs were not captured at
            # all; marking it done would skip the retry forever. The other
            # counters (too_big, unreadable, unreadable_log) describe a walk
            # that gave up for a static reason: the day got what it could, so
            # it is done.
            if stats_dict.get('timeout') or stats_dict.get('error'):
                failed = ' '.join(f'{key}={stats_dict[key]}'
                                  for key in ('timeout', 'error')
                                  if stats_dict.get(key))
                log(f'snapshot {cluster} {date}: incomplete ({failed}), will retry',
                    indent=4, level='Warning')
            else:
                write_meta(trace_path, {meta_key: stamp})
                meta_dict[meta_key] = stamp

    log(f'Done (snapshot: {format_stats(total_dict)}, {time.time() - t_start:.1f}s).')


def mine_date_stamp(root, cluster, date, profile):
    """Fingerprint one upstream day plus the profile that drives mining."""

    db_path = os.path.join(root, cluster, 'job', f'{date}.db')

    try:
        stat = os.stat(db_path)
        source_stamp = f'{stat.st_mtime_ns}:{stat.st_size}'
    except OSError:
        source_stamp = 'missing'

    return f'{source_stamp}|{mine.profile_hash_for_mining(profile)}'


def format_dates(dates_list):
    """Render a date list for progress output."""

    if len(dates_list) <= 3:
        return ','.join(dates_list)

    return f'{dates_list[0]}..{dates_list[-1]} ({len(dates_list)} dates)'


def run_mine(root, clusters_list, dates_list, args):
    """Mine sampled jobs into L0-L4, skipping unchanged upstream data."""

    stats_dict = collections.Counter()
    mined_any = False
    mined_complete = False
    today = datetime.date.today().strftime('%Y%m%d')
    t_start = time.time()
    log('>>> Mine ...')
    log('* Hint (mine): parses upstream job DBs and deconstructs flows; usually ~15 min/day.', indent=4)

    # Mine complete dates only: today's DB keeps changing with every sampling
    # cycle, so mining it intraday just replays the same day again and again.
    # Each date gets its final mine the morning after it closes.
    if not args.force:
        incomplete_dates = [date for date in dates_list if date >= today]

        if incomplete_dates:
            log(f'* mine: skip incomplete {format_dates(incomplete_dates)}'
                f' (today is mined the morning after; --force to mine it now)', indent=4)

        dates_list = [date for date in dates_list if date < today]

    for cluster in clusters_list:
        profile = core.profile_for(root, cluster, args)
        trace_path = os.path.join(storage.store_dir(root, cluster), 'trace.db')
        meta_dict = read_meta(trace_path)
        changed_dates = []
        missing_dates = []

        for date in dates_list:
            db_path = os.path.join(root, cluster, 'job', f'{date}.db')

            if not os.path.isfile(db_path):
                missing_dates.append(date)
                continue

            stamp = mine_date_stamp(root, cluster, date, profile)

            if not args.force and meta_dict.get(f'{MINE_STAMP_PREFIX}{date}') == stamp:
                continue

            changed_dates.append(date)

        if missing_dates:
            log(f'* mine {cluster}: {len(missing_dates)} dates without upstream db, skipped',
                indent=4)

        # Scope rules advance once per day (or when new data arrives); repeated
        # unchanged builds skip the replay so daily reruns stay fast.
        scope_eval_done = meta_dict.get('scope_eval_date') == today
        active_list = []

        if args.force or not scope_eval_done:
            _, active_list = mine.refresh_scope_rules(root, cluster, dates_list, profile,
                                                      learn=bool(changed_dates))
            write_meta(trace_path, {'scope_eval_date': today})
            meta_dict['scope_eval_date'] = today

        if active_list:
            log(f'* scope {cluster}: {len(active_list)} active rules', indent=4)

        if not changed_dates:
            log(f'* mine {cluster}: no changed dates, skipped', indent=4)
            continue

        log(f'* mine {cluster}: changed {format_dates(changed_dates)} ...', indent=4)
        t_cluster = time.time()
        mine.mine_dates(root, cluster, changed_dates, profile, stats_dict,
                        prepare_scopes=False)
        # A day whose trace file could not be opened was skipped inside
        # mine_dates: stamping it as mined would stop the daily retry (F9606).
        skipped_dates = set(stats_dict.get('skipped_dates', ()))
        fresh_profile = core.profile_for(root, cluster, args)
        write_meta(trace_path, {f'{MINE_STAMP_PREFIX}{date}':
                                mine_date_stamp(root, cluster, date, fresh_profile)
                                for date in changed_dates
                                if date not in skipped_dates})
        log(f'* mine {cluster}: done ({time.time() - t_cluster:.1f}s)', indent=4)
        mined_any = True

        if any(date < today for date in changed_dates if date not in skipped_dates):
            mined_complete = True

    if mined_any:
        log(f'Done (mine: {stats_dict["dates"]} cluster-days, {stats_dict["jobs"]} jobs,'
            f' {stats_dict["deconstructed"]} flows deconstructed,'
            f' {stats_dict["structural_promotions"]} promoted by structure,'
            f' {stats_dict["scope_patterns"]} scope patterns,'
            f' {stats_dict["degraded_revisions"]} degraded revisions,'
            f' {stats_dict["unresolved_flows"]} unresolved, {time.time() - t_start:.1f}s).')
    else:
        log('Done (mine: no upstream changes).')

    return stats_dict, mined_any, mined_complete


def run_episode_rebuild(root, clusters_list, window_days=7):
    """Rebuild episode action edges and failure_recovery from L0, incrementally."""

    t_start = time.time()
    episodes = edges = recovery = 0
    rebuilt_dates = 0
    log('>>> Rebuild episodes ...')
    log('* Hint (episodes): rebuilds action edges and failure_recovery for changed dates'
        ' only; unchanged dates cost one fingerprint query each.', indent=4)

    for cluster in clusters_list:
        result_dict = mine.rebuild_episode_edges(root, cluster, window_days, '', incremental=True)
        episodes += result_dict['episodes']
        edges += result_dict['edges']
        recovery += result_dict.get('recovery', 0)
        rebuilt_dates += result_dict.get('rebuilt_dates', 0)
        log(f'* episodes {cluster}: {result_dict["episodes"]} episodes,'
            f' {result_dict["edges"]} edges, {result_dict.get("recovery", 0)} recovery,'
            f' {result_dict.get("rebuilt_dates", 0)} rebuilt dates', indent=4)

    log(f'Done (episodes: {episodes} episodes, {edges} edges, {recovery} recovery,'
        f' {rebuilt_dates} rebuilt dates, {time.time() - t_start:.1f}s).')


def run_auto_cleanup(root, clusters_list, args, config):
    """Apply retention at the end of a build.

    The build owns the mine lock, so the cleanup runs inline through
    core.apply_retention (cmd_cleanup would refuse while the building flag is
    set). Returns True only when retention completed, so the caller can record
    the run; a failure must be retried by the next build instead of being
    remembered as done.
    """

    t_start = time.time()
    log('>>> Auto cleanup ...')
    log('* Hint (cleanup): deletes expired data and reclaims free pages; usually minutes.', indent=4)

    succeeded = True

    try:
        core.apply_retention(root, clusters_list, config)
    except Exception as error:  # noqa: BLE001 - cleanup must never fail the build
        succeeded = False
        log(f'*Warning*: auto cleanup failed: {error}')

    log(f'Done (auto cleanup: {time.time() - t_start:.1f}s).')

    return succeeded


def read_meta(trace_path):
    """Read the small meta table without opening the whole store."""

    if not os.path.isfile(trace_path):
        return {}

    try:
        connection = storage.connect_ro(trace_path)
    except Exception:
        return {}

    try:
        return dict(connection.execute('SELECT key, value FROM meta'))
    except sqlite3.Error:
        # A table-less file (e.g. left by a crash before the schema existed):
        # no meta yet, same as no file
        return {}
    finally:
        connection.close()


def write_meta(trace_path, values_dict):
    """Write refresh bookkeeping into trace.db.meta.

    Returns False when the meta could not be written. Stamping is bookkeeping:
    a corrupt/read-only/full trace.db costs a repeat pass next run, but must
    never abort the build - that would also skip retention, so the bad file
    could never be cleaned up (same contract as read_meta and snapshot_cluster).
    """

    # The day-file layout means no earlier phase guarantees the global
    # trace.db exists: create it (meta + host_role) instead of connecting to
    # an auto-created empty file and failing on the missing meta table
    try:
        connection = storage.connect(trace_path, storage.TRACE_GLOBAL_SCHEMA)
    except (sqlite3.Error, OSError) as warning:
        log(f'*Warning*: cannot write meta to "{trace_path}": {warning}')

        return False

    try:
        storage.set_meta(connection, values_dict)
    except (sqlite3.Error, OSError) as warning:
        log(f'*Warning*: cannot write meta to "{trace_path}": {warning}')

        return False
    finally:
        connection.close()

    return True


def refresh_stamp(root, cluster, dates_list, profile):
    """Fingerprint the inputs that make a refresh necessary.

    Only complete dates count: today's incomplete data must not trigger a
    refresh on every intraday run. The current date is part of the stamp so the
    sliding window still refreshes once a day.
    """

    trace_path = os.path.join(storage.store_dir(root, cluster), 'trace.db')

    if not os.path.isfile(trace_path):
        return ''

    today = datetime.date.today().strftime('%Y%m%d')
    complete_dates = [date for date in dates_list if date < today]

    if not complete_dates:
        return ''

    meta_dict = read_meta(trace_path)
    jobs = sum(int(meta_dict.get(f'jobs_{date}', 0) or 0) for date in complete_dates)
    failed = sum(int(meta_dict.get(f'failed_{date}', 0) or 0) for date in complete_dates)
    flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')
    rules_hash = ''
    rule_conn = None

    try:
        rule_conn = storage.connect_ro(flow_db)
        pattern_list = [row[0] for row in rule_conn.execute(
            "SELECT pattern FROM scope_rule WHERE state = 'promoted' ORDER BY pattern")]
        rules_hash = mine.content_hash('|'.join(pattern_list))
    except Exception:
        rules_hash = ''
    finally:
        if rule_conn is not None:
            rule_conn.close()

    return '|'.join((today, str(jobs), str(failed),
                     mine.profile_hash_for_mining(profile), rules_hash,
                     str(getattr(profile, 'rootcause_window_days', ROOTCAUSE_WINDOW_DAYS))))


def _refresh_stats_and_persona(root, cluster, profile, window_days, force):
    """Worker: rebuild stats, then persona (persona reads the tables stats writes)."""

    storage.touch_progress(root, cluster, 'refresh:stats')
    result = stats.rebuild(root, cluster, profile, window_days, '', force)

    # stats refused the window shrink: persona must not run on a stale window,
    # and the caller must skip the refresh stamp (F9603). Surface it as data —
    # a raise here would lose which phase failed.
    if result.get('skipped'):
        return {'skipped': True, 'seconds': 0.0}

    t_phase = time.time()
    storage.touch_progress(root, cluster, 'refresh:persona')
    persona.build_all(root, cluster, days=window_days, user_filter='')

    return {'skipped': False, 'seconds': time.time() - t_phase}


def _refresh_rootcause(root, cluster, profile, rootcause_days):
    """Worker: rebuild root_cause (reads day dbs, writes case.db only)."""

    storage.touch_progress(root, cluster, 'refresh:rootcause')
    rootcause.rebuild(root, cluster, rootcause_days, '', '', 0, profile)


def _refresh_tune_and_review(root, cluster, profile, config):
    """Worker: tune (reads flow.db + writes tune_report.json), then ai_review.

    tune reads the mine-owned flow/flow_step tables through a read-only
    connection. stats also UPDATEs the flow table (jobs/cum_* counters) but on
    a separate connection in its own process; with journal_mode=delete a tune
    read landing in stats' commit window can hit a brief lock. tune's reader
    tolerates that (busy_timeout, then a caught sqlite3.Error that degrades to
    no invoked_by attribution with a warning), so the two chains stay
    independent without a cross-process lock.
    """

    storage.touch_progress(root, cluster, 'refresh:tune')
    tune.tune_cluster(root, cluster, profile)
    storage.touch_progress(root, cluster, 'refresh:ai_review')

    return ai_review.run_review(root, cluster, config, dry_run=AI_REVIEW_DRY_RUN)


def _run_phase_chains(chains, beat=None):
    """Run several refresh chains concurrently in forked children.

    All children are forked first, then waited on, so they actually overlap
    (a fork-then-wait per chain would serialise them). Each child ships its
    return value back through its own pipe; a traceback is stringified so the
    parent can log which chain failed without the whole refresh aborting.

    Heartbeats are tied to real progress only: the caller beats per sub-phase
    before forking, each worker beats on entry, and beat() fires here when a
    child actually finishes. There is deliberately no periodic "parent is
    alive" beat — that would hide a child wedged in D-state NFS from the
    watchdog's stall detector.

    chains: list of (name, target_callable). Returns
    [(name, ok, seconds, value, error), ...] in the input order.
    """

    # Flush the parent's buffered stdout BEFORE forking: each child inherits a
    # copy of that buffer, and the child's own flush-before-exit would otherwise
    # re-emit the parent's pending lines once per child (duplicate cron log
    # under block buffering). Flushing here makes the inherited buffer empty.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - flush must never abort the refresh
        pass

    child_list = []

    for name, target in chains:
        read_end, write_end = os.pipe()
        pid = os.fork()

        if pid == 0:
            # Child: never let an exception escape as a bare traceback; ship it back.
            os.close(read_end)
            # Time the chain inside the child. The parent blocks reading pipes
            # in fork order, so a collector-side timestamp would charge a short
            # chain that finishes before a slow earlier one with the slow
            # chain's wall clock (all chains then report the same total).
            started = time.time()

            try:
                value = target()
                payload = json.dumps({'ok': True, 'value': value,
                                      'seconds': time.time() - started})
            except Exception as error:  # noqa: BLE001 - one chain must not abort refresh
                payload = json.dumps({'ok': False,
                                      'error': f'{type(error).__name__}: {error}',
                                      'seconds': time.time() - started})

            try:
                with os.fdopen(write_end, 'w') as handle:
                    handle.write(payload)
            finally:
                # os._exit skips the interpreter's atexit/buffer flush; under
                # cron stdout is a block-buffered file, so without this the
                # worker's bprint diagnostics (stats window-shrink Error, tune
                # coverage line) are dropped. Same reason _build_child flushes
                # before its own os._exit.
                try:
                    sys.stdout.flush()
                    sys.stderr.flush()
                except Exception:  # noqa: BLE001 - flush must never block exit
                    pass

                os._exit(0)

        os.close(write_end)
        child_list.append((name, pid, read_end))

    results = []

    for (name, pid, read_end) in child_list:
        # Blocking read to EOF: a child that is still working holds its write
        # end, so this parks until it finishes and writes its payload. A child
        # wedged in D-state NFS never writes and never closes, so this read
        # blocks — exactly the "no heartbeat" state the watchdog is built to
        # catch, matching the serial build (where a wedged phase stalls the
        # build child in place). Deliberately NO periodic parent-side beat here:
        # an unconditional "still alive" beat would keep the watchdog's mtime
        # fresh while a child is wedged and only die at the hard deadline
        # (180min+), not the far shorter stall line.
        #
        # The heartbeats that DO fire are real ones: the fork loop above beats
        # every sub-phase up front, each worker beats on entry, and the beat()
        # below fires when a child genuinely finishes.
        with os.fdopen(read_end, 'rb') as handle:
            encoded = handle.read()

        os.waitpid(pid, 0)

        # A finished child is real progress: refresh the heartbeat so a long
        # but healthy earlier chain does not count against a slower later one.
        if beat is not None:
            beat()

        try:
            data = json.loads(encoded or b'{}')
        except ValueError:
            data = {'ok': False, 'error': 'child produced no result'}

        results.append((name, data.get('ok', False), data.get('seconds'),
                        data.get('value'), data.get('error')))

    return results


def run_refresh(root, cluster, profile, config, force=False):
    """Rebuild the derived views for one cluster.

    The five sub-phases form three independent chains:
      stats -> persona   (persona reads the tables stats writes)
      rootcause          (reads day dbs, writes case.db)
      tune -> ai_review  (reads flow.db/mine-owned tables, writes tune_report.json)
    They write to three different files and read disjoint tables, so they run in
    parallel fork children; a serial fallback is kept for the degenerate case of
    a single CPU or an environment where fork is unavailable.
    """

    window_days = STATS_WINDOW_DAYS
    rootcause_days = getattr(profile, 'rootcause_window_days', ROOTCAUSE_WINDOW_DAYS)
    t_start = time.time()
    phase_seconds_list = []
    log(f'* refresh {cluster}: stats/rootcause/tune/persona'
        f' (stats window={window_days}d, rootcause window={rootcause_days}d) ...', indent=4)

    parallel = REFRESH_PARALLEL and (os.cpu_count() or 1) >= 3

    if parallel:
        # Beat once per sub-phase from the parent before forking: the watchdog
        # is fed by this process (a forked child's own touch_progress would not
        # register with a parent-side progress mock and, more importantly, each
        # sub-phase must announce itself before it can run tens of minutes).
        for phase in ('refresh:stats', 'refresh:rootcause', 'refresh:tune',
                      'refresh:ai_review', 'refresh:persona'):
            storage.touch_progress(root, cluster, phase)

        chains = [
            ('stats+persona', lambda: _refresh_stats_and_persona(
                root, cluster, profile, window_days, force)),
            ('rootcause', lambda: _refresh_rootcause(root, cluster, profile, rootcause_days)),
            ('tune+ai_review', lambda: _refresh_tune_and_review(root, cluster, profile, config)),
        ]
        results = _run_phase_chains(
            chains, beat=lambda: storage.touch_progress(root, cluster, 'refresh:running'))
        by_name = {name: (ok, seconds, value, error)
                   for name, ok, seconds, value, error in results}
    else:
        # Serial fallback: same order and semantics, one chain at a time.
        t_chain = time.time()
        storage.touch_progress(root, cluster, 'refresh:stats')
        stats_result = stats.rebuild(root, cluster, profile, window_days, '', force)
        stats_skipped = bool(stats_result.get('skipped'))
        storage.touch_progress(root, cluster, 'refresh:persona')

        if not stats_skipped:
            persona.build_all(root, cluster, days=window_days, user_filter='')

        stats_seconds = time.time() - t_chain
        t_chain = time.time()
        storage.touch_progress(root, cluster, 'refresh:rootcause')
        rootcause.rebuild(root, cluster, rootcause_days, '', '', 0, profile)
        rootcause_seconds = time.time() - t_chain
        t_chain = time.time()
        storage.touch_progress(root, cluster, 'refresh:tune')
        tune.tune_cluster(root, cluster, profile)
        storage.touch_progress(root, cluster, 'refresh:ai_review')
        review_dict = ai_review.run_review(root, cluster, config, dry_run=AI_REVIEW_DRY_RUN)
        tune_seconds = time.time() - t_chain
        by_name = {'stats+persona': (True, stats_seconds, {'skipped': stats_skipped}, None),
                   'rootcause': (True, rootcause_seconds, None, None),
                   'tune+ai_review': (True, tune_seconds, review_dict, None)}

    stats_ok, stats_seconds, stats_value, stats_error = by_name['stats+persona']

    if not stats_ok:
        log(f'* refresh {cluster}: stats failed: {stats_error}', indent=4, level='Error')

        return False

    if (stats_value or {}).get('skipped'):
        # The window shrink guard refused the rebuild. Returning the skip
        # lets the caller skip the refresh stamp: stamping a run whose stats
        # phase was skipped would freeze the derived views forever (F9603).
        return False

    any_failed = False

    for name in ('stats+persona', 'rootcause', 'tune+ai_review'):
        ok, seconds, _value, error = by_name[name]

        if not ok:
            # A failing chain must not lose the others' work, but it must be
            # retried on the next build: surface it as a refresh failure so the
            # caller does not write the refresh stamp (a stamped failed run
            # would be skipped as "unchanged" until the trace data changes).
            any_failed = True
            log(f'*Warning*: refresh {cluster} {name} failed: {error}', indent=4)
        else:
            phase_seconds_list.append((name, seconds if seconds is not None else 0.0))

    review_dict = by_name['tune+ai_review'][2] or {}

    if any_failed:
        log(f'* refresh {cluster}: incomplete (a chain failed), will retry next build',
            indent=4, level='Warning')

        return False

    if review_dict.get('skipped'):
        log(f'* ai-review {cluster}: {review_dict["skipped"]}', indent=4)
    elif review_dict.get('error'):
        log(f'* ai-review {cluster}: skipped ({review_dict["error"]})', indent=4, level='Warning')
    elif review_dict:
        log(f'* ai-review {cluster}: {len(review_dict.get("applied", []))} applied,'
            f' {review_dict.get("rejected", 0)} rejected,'
            f' {review_dict.get("decisions", 0)} decisions'
            f' ({review_dict.get("needs_review", 0)} needs_review)', indent=4)

    breakdown = ', '.join(f'{name} {seconds:.1f}s' for name, seconds in phase_seconds_list)
    mode = 'parallel' if parallel else 'serial'
    log(f'* refresh {cluster}: done ({time.time() - t_start:.1f}s [{mode}]; {breakdown})',
        indent=4)

    return True


def run_report(root, clusters_list, args):
    """Render the HTML report for the selected clusters.

    Return the clusters whose report was skipped (write_report returned None,
    e.g. the store is being rebuilt); an empty list means every report landed.
    """

    t_start = time.time()
    log('>>> Render report ...')
    skipped_list = []

    for cluster in clusters_list:
        # Rendering took 18.7 minutes on IC1 with no heartbeat; the watchdog
        # must see it is still working, not stalled on NFS.
        storage.touch_progress(root, cluster, f'report:{cluster}')
        path = report.write_report(root, cluster, core.profile_for(root, cluster, args))

        if path:
            log(f'* report {cluster}: {path}', indent=4)
        else:
            skipped_list.append(cluster)

    log(f'Done (report: {len(clusters_list)} clusters, {time.time() - t_start:.1f}s).')

    return skipped_list


WATCHDOG_POLL_SECONDS = 5
# Budget anchors: a 1-day build gets 3 hours, a 30-day first backfill 24 hours.
# Measured on IC1 (600k jobs/day, the largest known cluster) a FIRST build --
# no warm snapshot cache, empty store -- needs ~61 min for 1 day and ~83 min
# for 2, so the old 1-hour floor sat right on the edge: any cluster with twice
# the job volume would have been killed mid-build. The 3-hour floor leaves
# ~2-3x headroom at that scale while still fitting inside a 4-hourly cron
# interval, and 24 hours stays the ceiling so two runs can never overlap.
BUDGET_ANCHOR_DAYS = (1.0, 30.0)
BUDGET_ANCHOR_MINUTES = (180.0, 1440.0)
BUDGET_MIN_MINUTES = 180.0
BUDGET_MAX_MINUTES = 1440.0


def build_budget_minutes(days):
    """Automatic wall-clock budget for a build covering `days` dates."""

    effective_days = max(float(days or 1), 1.0)
    (day_low, day_high) = BUDGET_ANCHOR_DAYS
    (minute_low, minute_high) = BUDGET_ANCHOR_MINUTES

    if effective_days <= day_low:
        minutes = minute_low * effective_days / day_low
    else:
        span = (min(effective_days, day_high) - day_low) / (day_high - day_low)
        minutes = minute_low + (minute_high - minute_low) * span

    return min(BUDGET_MAX_MINUTES, max(BUDGET_MIN_MINUTES, minutes))


def build_timeout_seconds(days, override_minutes=None):
    """Deadline for one build: --timeout minutes if given, else the --days budget.

    A positive override always wins, so it can lift the budget ceiling for a
    long first backfill. There is no "disable" value: a zero deadline would
    also silence every stall guard in build(), which watch the same variable.
    """

    if override_minutes is not None:
        return max(1.0, float(override_minutes)) * 60.0

    return build_budget_minutes(days) * 60.0


def build_phases(root, clusters_list, dates_list, args, config):
    """The build body: every phase, running inside the watchdog child.

    Exit code is the only channel back to the parent, so this never raises:
    a crash becomes exit code 1 instead of a forked traceback abort. The
    building marker comes down before report, which skips its write whenever
    a build is marked running.
    """

    for cluster in clusters_list:
        storage.set_building(root, cluster, os.getpid())

    heartbeat_cluster = clusters_list[0] if clusters_list else ''
    storage.touch_progress(root, heartbeat_cluster, 'start')
    code = 0
    # Continuing past a failed phase keeps retention alive, but it must not
    # read as success: cron and LSF only see the exit code, and a build that
    # prints "Done" while its knowledge base silently stopped updating is the
    # worst outcome. Record the losses and fail the build after cleanup ran.
    failed_phases = []

    try:
        log('>>> jobmine_build ...')
        log(f'* clusters: {", ".join(clusters_list)}', indent=4)
        log(f'* dates: {dates_list[0]}..{dates_list[-1]}', indent=4)

        for cluster in clusters_list:
            # migrate/snapshot/mine sit before retention too: a deterministic
            # failure here would fail every build at the same point and block
            # cleanup forever, so degrade to a warning like the phases below.
            try:
                migrated = storage.migrate_trace_split(root, cluster)

                if migrated:
                    log(f'* migrate {cluster}: split trace.db into {migrated} day files', indent=4)
            except Exception as warning:  # noqa: BLE001 - retention must still run
                failed_phases.append(f'migrate {cluster}')
                log(f'*Warning*: migrate {cluster} failed, continuing: {warning}', indent=4)

        storage.touch_progress(root, heartbeat_cluster, 'snapshot')

        try:
            run_snapshot(root, clusters_list, snapshot_dates(dates_list), args)
        except Exception as warning:  # noqa: BLE001 - retention must still run
            failed_phases.append('snapshot')
            log(f'*Warning*: snapshot failed, continuing: {warning}', indent=4)

        storage.touch_progress(root, heartbeat_cluster, 'mine')
        mined_any, mined_complete = False, False

        try:
            _, mined_any, mined_complete = run_mine(root, clusters_list, dates_list, args)
        except Exception as warning:  # noqa: BLE001 - retention must still run
            failed_phases.append('mine')
            log(f'*Warning*: mine failed, continuing: {warning}', indent=4)

        today = datetime.date.today().strftime('%Y%m%d')
        has_complete_date = any(date < today for date in dates_list)

        # Today-only builds already get their episode edges from mine.write_episodes;
        # rebuilding the full 7-day window here is pure overhead.
        if mined_complete:
            storage.touch_progress(root, heartbeat_cluster, 'episodes')

            # Episode rebuild and refresh must never abort the build: retention
            # runs after them and is the phase that reclaims space. A day db
            # that fails deterministically would otherwise fail every build at
            # the same point and permanently block cleanup, filling the disk.
            try:
                run_episode_rebuild(root, clusters_list)
            except Exception as warning:  # noqa: BLE001 - retention must still run
                failed_phases.append('episode rebuild')
                log(f'*Warning*: episode rebuild failed, continuing: {warning}', indent=4)

        should_refresh = has_complete_date
        refreshed_any = False

        if should_refresh:
            storage.touch_progress(root, heartbeat_cluster, 'refresh')
            log('>>> Refresh views ...')
            log('* Hint (refresh): stats/rootcause/tune/ai_review/persona; each phase is timed'
                ' in the "done" line (rootcause is usually the slowest).', indent=4)
            t_refresh = time.time()
            refreshed_count = 0
            failed_count = 0

            for cluster in clusters_list:
                try:
                    profile = core.profile_for(root, cluster, args)
                    trace_path = os.path.join(storage.store_dir(root, cluster), 'trace.db')
                    current_stamp = refresh_stamp(root, cluster, dates_list, profile)

                    if not args.force and read_meta(trace_path).get(REFRESH_STAMP_KEY) == current_stamp:
                        log(f'* refresh {cluster}: data unchanged, skipped', indent=4)
                        continue

                    if run_refresh(root, cluster, profile, config, force=args.force):
                        fresh_profile = core.profile_for(root, cluster, args)
                        write_meta(trace_path, {REFRESH_STAMP_KEY: refresh_stamp(
                            root, cluster, dates_list, fresh_profile)})
                        refreshed_any = True
                        refreshed_count += 1
                except Exception as warning:  # noqa: BLE001 - retention must still run
                    failed_count += 1
                    failed_phases.append(f'refresh {cluster}')
                    log(f'*Warning*: refresh {cluster} failed, continuing: {warning}', indent=4)

            if refreshed_any:
                skipped_count = len(clusters_list) - refreshed_count - failed_count
                log(f'Done (refresh: {refreshed_count} refreshed, {skipped_count} skipped,'
                    f' {failed_count} failed, {time.time() - t_refresh:.1f}s).')
            elif failed_count:
                # A run where every cluster raised is not "unchanged": say so,
                # else a log scraper reading only the Done line sees "up to date".
                log(f'Done (refresh: unchanged, {failed_count} failed).')
            else:
                log('Done (refresh: unchanged, skipped).')

        storage.touch_progress(root, heartbeat_cluster, 'post-refresh')

        # The marker comes down before report because write_report skips
        # whenever a build is marked running. Report must not abort the build:
        # retention runs after it and is the phase that reclaims space, so
        # letting a full disk or a locked db escape here would disable the
        # cleanup that the same failure most needs.
        for cluster in clusters_list:
            storage.clear_building(root, cluster)

        if refreshed_any:
            storage.touch_progress(root, heartbeat_cluster, 'report')

            try:
                run_report(root, clusters_list, args)
            except Exception as warning:  # noqa: BLE001 - retention must still run
                failed_phases.append('report')
                log(f'*Warning*: report failed: {warning}')

        # Retention is decoupled from sampling: only the build that finds the
        # store older than the configured interval cleans, so frequent builds
        # no longer each pay the full scan. The interval still guarantees the
        # store stays bounded without a manual `--cleanup` cron; --no-cleanup
        # opts out entirely.
        if not args.no_cleanup and any(storage.cleanup_due(root, cluster, CLEANUP_INTERVAL_HOURS)
                                         for cluster in clusters_list):
            storage.touch_progress(root, heartbeat_cluster, 'cleanup')

            if run_auto_cleanup(root, clusters_list, args, config):
                for cluster in clusters_list:
                    storage.mark_cleanup_done(root, cluster)
    except KeyboardInterrupt:
        code = 130
    except Exception:  # noqa: BLE001 - the exit code is the only channel
        traceback.print_exc()
        code = 1
    finally:
        for cluster in clusters_list:
            storage.clear_building(root, cluster)

        if failed_phases and code == 0:
            log(f'*Failed* phases (retention still ran): {", ".join(failed_phases)}', level='Warning')
            code = 1

    return code


def _build_child(root, clusters_list, dates_list, args, config, lock_fd):
    """Forked child: run build_phases without holding the mine lock fd.

    The mine lock stays owned by the parent's file description alone, so a
    timed-out parent can release it while this child is still parked in an
    uninterruptible NFS write.
    """

    try:
        os.close(lock_fd)
    except OSError:
        pass

    code = build_phases(root, clusters_list, dates_list, args, config)

    # os._exit skips normal shutdown; flush buffered cron logs first
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass

    os._exit(code)


def build(root, clusters_list, dates_list, args, config):
    """Run the build body in a forked child under a wall-clock watchdog.

    A stalled NFS export parks the build in uninterruptible disk sleep (D
    state: SIGKILL lands only after the I/O returns). The parent holds the
    mine lock instead of the child, so when the watchdog fires the lock is
    released and later crontab runs start instead of skipping until the
    stall clears. Databases written by the killed child stay locked until
    the stall clears and the child dies - the next build skips writing
    those, but the lock itself never blocks another run again.
    """

    # One lock per cluster: a build touches every listed cluster's store,
    # and a build for other clusters under the same root must not be blocked.
    # Acquire in order; on the first conflict release what we hold and skip.
    lock_handles = []

    for cluster in clusters_list:
        handle = core.acquire_mine_lock(root, cluster)

        if handle is None:
            for taken in lock_handles:
                taken.close()

            log(f'another jobmine_build is running on cluster {cluster}, skipped.', level='Warning')
            return 1

        if handle:
            lock_handles.append(handle)

    # False means flock() is unsupported here and we run without overlap
    # protection; the contract is "continue", so never call handle methods.
    lock_handle = lock_handles[0] if lock_handles else False
    lock_fd = lock_handle.fileno() if lock_handle else -1

    # --timeout only replaces the deadline; every warning threshold below is
    # still derived from the --days budget.
    budget_minutes = build_budget_minutes(len(dates_list) or getattr(args, 'days', 1))
    timeout_seconds = build_timeout_seconds(len(dates_list) or getattr(args, 'days', 1),
                                            getattr(args, 'timeout', None))
    t_build = time.time()
    progress_path = os.path.join(
        storage.store_dir(root, clusters_list[0]) if clusters_list else root,
        '.jobmine-progress')
    warn_minutes = budget_minutes * 0.7
    stall_warn_minutes = max(30.0, budget_minutes * 0.25)
    stall_error_minutes = max(60.0, budget_minutes * 0.5)
    warned_budget = False
    last_stall_warn = 0.0

    # A stale heartbeat from a killed/rebooted previous build would make the
    # first poll look stalled; reset it before forking the child.
    try:
        os.remove(progress_path)
    except OSError:
        pass

    pid = os.fork()

    if pid == 0:
        _build_child(root, clusters_list, dates_list, args, config, lock_fd)

    exit_code = 0

    try:
        deadline = time.time() + timeout_seconds

        while True:
            waited_pid, status = os.waitpid(pid, os.WNOHANG)

            if waited_pid:
                exit_code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 1

                return exit_code

            now = time.time()

            # "Obviously slow": still inside the deadline, but past 70% of it.
            # The budget is what --days implies; the deadline may have been
            # lifted by --timeout, so both are worth stating.
            if (timeout_seconds and not warned_budget
                    and (now - t_build) / 60.0 >= warn_minutes):
                log(f'build has run {(now - t_build) / 60:.0f} minutes of its'
                    f' ~{budget_minutes:.0f}-minute budget for'
                    f' {len(dates_list)} date(s)'
                    f' (deadline {timeout_seconds / 60:.0f} minutes);'
                    ' still running.', level='Warning')
                warned_budget = True

            # "Obviously stuck": no heartbeat from the child for a long time.
            try:
                heartbeat = os.path.getmtime(progress_path)
            except OSError:
                heartbeat = t_build

            # Only silence after this build started counts as a stall.
            heartbeat = max(heartbeat, t_build)
            stall_minutes = (now - heartbeat) / 60.0

            if timeout_seconds and stall_minutes >= stall_error_minutes:
                log(f'build made no progress for {stall_minutes:.0f} minutes'
                    ' (stalled NFS export?); killing it.', level='Warning')
                os.kill(pid, signal.SIGKILL)

                # Do not reap a D-state child: the wait itself would park the
                # parent in the same stalled I/O. Reap whatever already died;
                # init collects the rest once the stall clears.
                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass

                exit_code = 2

                return exit_code

            if (timeout_seconds and stall_minutes >= stall_warn_minutes
                    and now - last_stall_warn >= 300):
                log(f'build made no progress for {stall_minutes:.0f} minutes;'
                    ' still waiting (NFS?).', level='Warning')
                last_stall_warn = now

            # Deadline is the last-resort guard, intentionally loose.
            if timeout_seconds and now >= deadline:
                log(f'build exceeded {timeout_seconds / 60:.0f} minutes'
                    ' (deadline), killing it.', level='Warning')
                os.kill(pid, signal.SIGKILL)

                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass

                exit_code = 2

                return exit_code

            time.sleep(WATCHDOG_POLL_SECONDS)
    finally:
        try:
            os.remove(progress_path)
        except OSError:
            pass

        for cluster in clusters_list:
            storage.clear_building(root, cluster)

        for taken in lock_handles:
            taken.close()

        if exit_code:
            log(f'Failed (jobmine_build: exit {exit_code}, {time.time() - t_build:.1f}s).',
                level='Warning')
        else:
            log(f'Done (jobmine_build: {time.time() - t_build:.1f}s).')


def cleanup(root, args, config):
    """Apply retention with a lock so it cannot interleave with a build."""

    lock_handles = []
    clusters_list = core.resolve_clusters(args, root)

    for cluster in clusters_list:
        handle = core.acquire_mine_lock(root, cluster)

        if handle is None:
            for taken in lock_handles:
                taken.close()

            log(f'jobmine_build is running on cluster {cluster}, cleanup skipped.', level='Warning')
            return 1

        if handle:
            lock_handles.append(handle)

    t_start = time.time()
    log('>>> Cleanup ...')
    log('* Hint (cleanup): deletes expired data and reclaims free pages; usually minutes.', indent=4)

    try:
        profile = core.profile_for(root, clusters_list[0] if clusters_list else '', args)
        result = core.cmd_cleanup(args, profile, config)

        if result == 0:
            # A manual run counts as the last cleanup: without this the next
            # build would consider the store due again and scan it right after
            # the cron already did.
            for cluster in clusters_list:
                storage.mark_cleanup_done(root, cluster)

            log(f'Done (cleanup: {time.time() - t_start:.1f}s).')
        else:
            log('cleanup skipped or failed.', level='Warning')

        return result
    finally:
        for taken in lock_handles:
            taken.close()


def print_status(root, clusters_list):
    """Print the live build progress without taking the mine lock.

    Reports per cluster: markers and heartbeats live under each cluster's
    own store directory, so builds on different clusters are independent.
    """

    if not clusters_list:
        print(f'jobmine_build: no cluster found under "{root}".')

        return 0

    for cluster in clusters_list:
        _print_status_one(root, cluster)

    return 0


def _print_status_one(root, cluster):
    """Print one cluster's build status."""

    progress_path = os.path.join(storage.store_dir(root, cluster), '.jobmine-progress')
    running = storage.is_building(root, cluster)
    print(f'jobmine_build [{cluster}]: {"running" if running else "not running"}')

    # is_building trusts a marker from another host for up to 7 days because
    # that PID cannot be inspected here. Saying just "running" then hides that
    # the liveness is a guess; name the owner and say so explicitly.
    owner = storage.building_marker_owner(root, cluster)

    if running and owner and owner[0] != socket.gethostname():
        print(f'  owner: {owner[0]} (pid {owner[1] or "unknown"})')
        print(f'  liveness: unverifiable from {socket.gethostname()};'
              f' the marker is trusted for up to {storage.BUILDING_MARKER_MAX_AGE // 86400}'
              ' days. Check the progress heartbeat below or the owner host.')

    try:
        with open(progress_path, encoding='utf-8') as handle:
            parts_list = handle.read().strip().split()
    except OSError:
        print('  progress: no progress file (not started, or already finished).')
        return 0

    if not parts_list:
        print('  progress: empty.')
        return 0

    try:
        stamp = float(parts_list[0])
    except (TypeError, ValueError):
        stamp = 0.0

    phase = parts_list[1] if len(parts_list) > 1 else '?'
    detail = ' '.join(parts_list[2:])
    print(f'  phase: {phase}')

    if detail:
        print(f'  detail: {detail}')

    print(f'  last update: {max(0, int(time.time() - stamp))}s ago')

    if running:
        try:
            started = os.path.getmtime(storage.building_marker(root, cluster))
            print(f'  running for: {max(0, int(time.time() - started))}s')
        except OSError:
            pass

    return 0


def main(argv=None):
    """Entry point."""

    args = parse_args(argv)
    config = core.load_jobmine_config()
    args = build_namespace(args, config)
    root = core.resolve_root(args, config)

    clusters_list = core.resolve_clusters(args, root)

    if getattr(args, 'status', False):
        return print_status(root, clusters_list)

    if not clusters_list:
        log(f'no cluster found under "{root}".', level='Warning')
        return 1

    if args.cleanup:
        return cleanup(root, args, config)

    try:
        if args.report_only:
            # Skip every build stage; only render the report from the
            # existing store. An unwritable target (e.g. a store owned by the
            # build account) must be a clear error, not a traceback.
            try:
                skipped_list = run_report(root, clusters_list, args)
            except OSError as error:
                log(f'report failed: {error}', level='Error')
                return 1

            if skipped_list:
                # A skipped write (store being rebuilt, or render returned
                # nothing) must not look like success to cron/scripts.
                log(f'report skipped for: {", ".join(skipped_list)}', level='Error')

                return 1

            return 0

        return build(root, clusters_list, target_dates(args), args, config)
    finally:
        core.briefing.close_connections()


if __name__ == '__main__':
    sys.exit(main())
