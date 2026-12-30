# -*- coding: utf-8 -*-
################################
# File Name   : stats.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Rebuild windowed statistics and per-day evidence from L0.
################################

import collections
import datetime
import json
import statistics

from common import common
from . import aggregate, source, storage
from .util import NOISE_PREFIXES, parse_time, to_float, window_bounds

MAX_VALUES = aggregate.MAX_VALUES
MAX_MEM_SAMPLES = 50000
RUNTIME_BUCKETS = (('<1m', 0, 60), ('1-10m', 60, 600), ('10-60m', 600, 3600),
                   ('1-24h', 3600, 86400), ('>24h', 86400, None))

# Outcomes a failure-log snapshot is expected to cover; the captured count that
# report shows is "failed jobs that also have an ok evidence snapshot".
CAPTURED_FAILURE_OUTCOMES = ('tool_error', 'infra_signal', 'infra_oom', 'infra_kill')
# meta key carrying the window's captured-failure count, written by rebuild and
# read by report.render so it never re-scans every day db.
CAPTURED_FAILURES_KEY = 'captured_failures'
# meta key carrying the window's (status, kind) snapshot counts as JSON, so
# report.render builds its snapshot summary table without a per-day GROUP BY.
# NOTE: this covers the stats window only. It matches the old per-day scan as
# long as the job day-db retention (config_lsf cleanup_expire_days['job']) is
# <= STATS_WINDOW_DAYS; both are 30 today, so the window spans every day db.
# If retention is later widened past the window, re-check this table's scope.
SNAPSHOT_COUNTS_KEY = 'snapshot_status_kind_counts'


def _snapshot_facts_for_day(root, cluster, date):
    """Return (evidence_jobs, status_kind_counter) for one day db in one pass.

    A single sequential read of that day's snapshot table (~1.6s measured)
    yields both things report render used to derive by scanning every day db:
      - the set of jobs with an ok evidence snapshot (for the captured-failure
        tally, replacing the far slower NFS-random job JOIN snapshot);
      - the (status, kind) count map (report's snapshot summary table).
    An unreadable day returns (set(), empty Counter) — the same "contributes
    nothing" contract the rest of rebuild uses for a skipped day.
    """

    day_path = storage.trace_day_path(root, cluster, date)
    counter = collections.Counter()

    try:
        connection = storage.connect_ro(day_path)
    except Exception:  # noqa: BLE001 - an unreadable day is already handled upstream
        return set(), counter

    evidence = set()

    try:
        for job, status, kind in connection.execute('SELECT job, status, kind FROM snapshot'):
            counter[(status, kind)] += 1

            if status == 'ok' and (kind in ('output', 'error') or kind.startswith('cwd_log:')):
                evidence.add(job)
    except Exception:  # noqa: BLE001 - same contract: a bad day contributes nothing
        return set(), collections.Counter()
    finally:
        connection.close()

    return evidence, counter


def runtime_bucket(seconds):
    """Map a wall-clock runtime to a human-readable bucket."""

    if seconds is None:
        return 'unknown'

    value = max(float(seconds), 0.0)

    for label, lower, upper in RUNTIME_BUCKETS:
        if value >= lower and (upper is None or value < upper):
            return label

    return '>24h'


def percentile(values_list, fraction):
    """Return a percentile without external dependencies."""

    if not values_list:
        return None

    ordered = sorted(values_list)
    index = min(int(round((len(ordered) - 1) * fraction)), len(ordered) - 1)

    return ordered[index]


def runtime_seconds(started_time, finished_time, date):
    """Return the wall-clock runtime of one job in seconds."""

    year = int(date[:4]) if (date or '')[:4].isdigit() else datetime.date.today().year
    start = parse_time(started_time, year)
    end = parse_time(finished_time, year)

    if not start or not end:
        return None

    if end < start:
        end += datetime.timedelta(days=1)

    return (end - start).total_seconds()


def outcome_of(exit_code, outcome):
    """Use the stored outcome, falling back to exit-code semantics."""

    if outcome:
        return outcome

    code = (exit_code or '').strip()

    return 'success' if (not code or code in ('0', '-')) else 'tool_error'


def refresh_runtime(flow_conn, trace_conn, cluster, date):
    """Rebuild one day's runtime buckets and the cluster-wide distribution."""

    buckets = collections.Counter()

    for started_time, finished_time in trace_conn.execute(
            'SELECT started_time, finished_time FROM job WHERE date = ?', (date,)):
        buckets[runtime_bucket(runtime_seconds(started_time, finished_time, date))] += 1

    flow_conn.execute('DELETE FROM runtime_day WHERE cluster = ? AND date = ?', (cluster, date))
    flow_conn.executemany('INSERT OR REPLACE INTO runtime_day (cluster, date, bucket, jobs)'
                          ' VALUES (?, ?, ?, ?)',
                          [(cluster, date, bucket, jobs) for bucket, jobs in buckets.items()])
    flow_conn.execute('DELETE FROM runtime_bucket WHERE cluster = ?', (cluster,))
    flow_conn.execute('INSERT OR REPLACE INTO runtime_bucket (cluster, bucket, jobs)'
                      ' SELECT ?, bucket, SUM(jobs) FROM runtime_day'
                      ' WHERE cluster = ? GROUP BY bucket', (cluster, cluster))
    storage.commit_with_retry(flow_conn)


def rebuild(root, cluster, profile, window_days=30, end_date='', force=False):
    """Rebuild flow_param/resource/user/exit/project for one cluster."""

    flow_conn, trace_conn, case_conn = storage.open_store(root, cluster)

    try:
        start, end = window_bounds(storage.trace_dates(root, cluster), window_days, end_date)

        if not end:
            return {'flows': 0, 'start': '', 'end': '', 'skipped': False}

        if getattr(profile, 'scope_read_failed', False):
            # Without the promoted scope rules every scoped flow re-keys to its
            # unscoped name, and the orphan sweep deletes the scoped rows. Skip
            # this round (same "skipped" contract as the window shrink guard,
            # which also refuses to stamp the refresh) and retry next build.
            common.bprint(f'stats {cluster}: scope rules unavailable, rebuild skipped',
                          date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)

            return {'flows': 0, 'start': '', 'end': '', 'skipped': True}

        previous_row = flow_conn.execute("SELECT value FROM meta WHERE key = 'stats_window_days'").fetchone()

        if (previous_row and str(previous_row[0]).isdigit()
                and window_days < int(previous_row[0]) and not force):
            common.bprint(f'stats window shrinks from {previous_row[0]} to {window_days} days;'
                          ' use --force to replace the wider windowed view.',
                          date_format='%Y-%m-%d %H:%M:%S', level='Error', indent=4)

            return {'flows': 0, 'start': '', 'end': '', 'skipped': True}

        archived_set = {row[0] for row in flow_conn.execute('SELECT flow_key FROM flow')}
        stats_dict = {}
        day_dict = {}
        day_user_set = set()
        queue_dict = {}
        runtime_dict = collections.Counter()
        runtime_day_dict = collections.Counter()
        query = ('SELECT command, cwd, user, project, exit_code, queue, rusage_mem, date,'
                 ' max_mem, cpu_seconds, started_time, finished_time, outcome, pending_seconds,'
                 ' job'
                 ' FROM job WHERE date >= ? AND date <= ?')

        window_dates = storage.trace_dates(root, cluster, start, end)
        skipped_dates = set()
        # Per-day set of jobs that have an ok evidence-bearing snapshot, filled
        # in window_rows so the main loop can tally "failed jobs we captured a
        # log for" without re-scanning the day db. report.render used to run a
        # job JOIN snapshot COUNT(DISTINCT) over every day db; on NFS that join
        # random-reads ~2 days' worth per db (measured 16-40s/day, ~390s over 31
        # days). Counting it here during stats' single sequential pass removes
        # that whole scan.
        evidence_by_date = {}
        # (status, kind) → count over the window, from the same per-day snapshot
        # read. report.render used to rebuild this with a GROUP BY over every
        # day db (~66s on 31 NFS dbs); it is stored in meta so report renders it
        # from one key.
        snapshot_counter = collections.Counter()

        def window_rows():
            """Stream the window's job rows, one whole day at a time.

            A day that raises mid-iteration (half-copied file) has already
            yielded part of its rows before iter_day_rows swallows the error
            and records the date in skipped_dates — the error never reaches
            this frame. Buffering per day and checking skipped_dates after
            the day drained keeps a partially-read day out of every
            accumulator below: a skipped day then means "zero rows of this
            day participate", matching what the flow_day rewrite assumes.
            """

            for date in window_dates:
                buffer_list = []

                for row in storage.iter_day_rows(root, cluster, [date],
                                                query, (start, end), label='stats',
                                                skipped_dates=skipped_dates):
                    buffer_list.append(row)

                if date in skipped_dates:
                    continue

                # Load this day's evidence-bearing jobs only when the day has a
                # failure at all; a clean day needs no set. One sequential
                # snapshot read (~1.6s) is cheaper than the NFS-random join.
                evidence_jobs, day_counter = _snapshot_facts_for_day(root, cluster, date)
                evidence_by_date[date] = evidence_jobs
                snapshot_counter.update(day_counter)

                yield from buffer_list

        captured_failure_count = 0
        # flow_key runs a regex per scope pattern, and every job in a flow
        # shares the same (command, cwd): re-derive it once per pair, as mine's
        # collect_date already does. profile is fixed for this rebuild.
        flow_key_cache = {}

        for (command, cwd, user, project, exit_code, queue, mem_text, date,
             max_mem_text, cpu_seconds, started_time, finished_time, outcome,
             pending_seconds, job) in window_rows():
            if outcome in CAPTURED_FAILURE_OUTCOMES and job in evidence_by_date.get(date, ()):
                captured_failure_count += 1

            cache_key = (command, cwd)
            flow_key = flow_key_cache.get(cache_key)

            if flow_key is None:
                flow_key = aggregate.flow_key(command, cwd, profile)

                # Bounded like mine's cache: a 30-day window can hold many
                # distinct command strings, and this dict must not grow with it.
                if len(flow_key_cache) < 200000:
                    flow_key_cache[cache_key] = flow_key

            # flow_day is a per-flow table: keep it in step with mine.write_flows,
            # which never writes noise/gen/junk keys. Queue and runtime tables
            # below stay on the full L0 set on purpose — that is why the filter
            # is scoped to these two accumulators instead of a loop-level skip.
            if not flow_key.startswith(NOISE_PREFIXES):
                day_entry = day_dict.setdefault((flow_key, date), {'jobs': 0, 'users': set(), 'fails': 0})
                day_entry['jobs'] += 1
                day_entry['users'].add(user)

                if outcome in CAPTURED_FAILURE_OUTCOMES or source.is_failure_exit(exit_code):
                    day_entry['fails'] += 1

                day_user_set.add((flow_key, date, user))

            runtime_value = runtime_seconds(started_time, finished_time, date)
            bucket = runtime_bucket(runtime_value)
            runtime_dict[bucket] += 1
            runtime_day_dict[(date, bucket)] += 1

            queue_name = (queue or '').strip()
            queue_entry = queue_dict.setdefault(queue_name, {
                'jobs': 0, 'users': set(), 'projects': set(), 'mem_req': [], 'mem_actual': [],
                'runtime': [], 'cpu': [], 'pending': [],
            })
            queue_entry['jobs'] += 1
            queue_entry['users'].add(user)
            queue_entry['projects'].add(project)
            requested_mem = to_float(mem_text)
            actual_mem = to_float(max_mem_text)

            if requested_mem and len(queue_entry['mem_req']) < MAX_MEM_SAMPLES:
                queue_entry['mem_req'].append(requested_mem)

            if actual_mem and len(queue_entry['mem_actual']) < MAX_MEM_SAMPLES:
                queue_entry['mem_actual'].append(actual_mem)

            if pending_seconds is not None and len(queue_entry['pending']) < MAX_MEM_SAMPLES:
                queue_entry['pending'].append(float(pending_seconds))

            cpu_value = to_float(cpu_seconds)

            if runtime_value is not None and len(queue_entry['runtime']) < MAX_MEM_SAMPLES:
                queue_entry['runtime'].append(runtime_value)

            if cpu_value is not None and len(queue_entry['cpu']) < MAX_MEM_SAMPLES:
                queue_entry['cpu'].append(cpu_value)

            if flow_key not in archived_set:
                continue

            entry = stats_dict.setdefault(flow_key, {
                'jobs': 0, 'users': collections.Counter(), 'exit': collections.Counter(),
                'params': collections.defaultdict(collections.Counter),
                'queues': collections.Counter(), 'queue_mem': collections.defaultdict(list),
                'mem_list': [], 'projects': {}, 'outcomes': collections.Counter(),
                'queue_runtime': collections.defaultdict(list),
                'queue_cpu': collections.defaultdict(list),
                'last_seen': '',
            })
            entry['jobs'] += 1
            entry['users'][user] += 1
            # Signal/limit kills can carry an empty or "0" exit code; key them
            # by outcome so is_failure_exit keeps counting them as failures.
            exit_key = exit_code or '<empty>'

            if exit_key in source.SUCCESS_EXIT_CODES and outcome in CAPTURED_FAILURE_OUTCOMES:
                exit_key = f'signal:{outcome}'

            entry['exit'][exit_key] += 1

            for param_key, param_value in aggregate.extract_params(command,
                                                                   drop_rusage=True).items():
                entry['params'][param_key][param_value] += 1

            if queue_name:
                entry['queues'][queue_name] += 1

            # Peak memory percentiles must describe actual usage; a missing
            # max_mem must not silently fall back to the requested value.
            if actual_mem and actual_mem > 0:
                if queue_name and len(entry['queue_mem'][queue_name]) < MAX_MEM_SAMPLES:
                    entry['queue_mem'][queue_name].append(actual_mem)

                if len(entry['mem_list']) < MAX_MEM_SAMPLES:
                    entry['mem_list'].append(actual_mem)

            if queue_name and runtime_value is not None \
                    and len(entry['queue_runtime'][queue_name]) < MAX_MEM_SAMPLES:
                entry['queue_runtime'][queue_name].append(runtime_value)

            if queue_name and cpu_value is not None \
                    and len(entry['queue_cpu'][queue_name]) < MAX_MEM_SAMPLES:
                entry['queue_cpu'][queue_name].append(cpu_value)

            entry['outcomes'][outcome_of(exit_code, outcome)] += 1

            project_name = project or '<unknown>'
            project_entry = entry['projects'].setdefault(project_name, {
                'jobs': 0, 'users': set(), 'last_seen': '',
            })
            project_entry['jobs'] += 1
            project_entry['users'].add(user)

            if date > project_entry['last_seen']:
                project_entry['last_seen'] = date

            if date > entry['last_seen']:
                entry['last_seen'] = date

        # 用 L0 重写这些日期的逐日证据（idempotent），修复 scope 变更后的 key 漂移。
        # A skipped (corrupt) day is deleted too: every other stats table below is
        # rebuilt from the healthy days only, so keeping the skipped day's old
        # flow_day rows would put two different date domains in one report.
        for date in set(window_dates) | skipped_dates:
            flow_conn.execute('DELETE FROM flow_day WHERE date = ?', (date,))
            flow_conn.execute('DELETE FROM flow_day_user WHERE date = ?', (date,))

        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_day (flow_key, date, jobs, users, fails)'
            ' VALUES (?, ?, ?, ?, ?)',
            [(flow_key, date, entry['jobs'], len(entry['users']), entry['fails'])
             for (flow_key, date), entry in day_dict.items()])
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_day_user (flow_key, date, user) VALUES (?, ?, ?)',
            sorted(day_user_set))

        flow_conn.execute('''UPDATE flow SET
            cum_jobs = COALESCE((SELECT SUM(jobs) FROM flow_day d WHERE d.flow_key = flow.flow_key), 0),
            cum_days = COALESCE((SELECT COUNT(DISTINCT date) FROM flow_day d
                                 WHERE d.flow_key = flow.flow_key), 0),
            cum_users = COALESCE((SELECT COUNT(DISTINCT user) FROM flow_day_user u
                                  WHERE u.flow_key = flow.flow_key), 0),
            last_active = COALESCE((SELECT MAX(date) FROM flow_day d
                                    WHERE d.flow_key = flow.flow_key), last_active),
            first_seen = CASE WHEN (SELECT MIN(date) FROM flow_day d
                                    WHERE d.flow_key = flow.flow_key) IS NOT NULL
                              AND (first_seen = '' OR first_seen > (SELECT MIN(date) FROM flow_day d
                                                                    WHERE d.flow_key = flow.flow_key))
                         THEN (SELECT MIN(date) FROM flow_day d WHERE d.flow_key = flow.flow_key)
                         ELSE first_seen END,
            last_seen = CASE WHEN (SELECT MAX(date) FROM flow_day d
                                   WHERE d.flow_key = flow.flow_key) IS NOT NULL
                              AND last_seen < (SELECT MAX(date) FROM flow_day d
                                               WHERE d.flow_key = flow.flow_key)
                         THEN (SELECT MAX(date) FROM flow_day d WHERE d.flow_key = flow.flow_key)
                         ELSE last_seen END''')

        # Rewriting flow_day above can leave a key with no evidence at all
        # (a scope rule moved its jobs to a scoped key); drop it now so no
        # report counts those jobs twice. A skipped (corrupt) day's flow_day
        # rows were deleted on purpose: a flow whose last_active sits on such a
        # day is not an orphan, it is a flow we could not read today. The set
        # is persisted so the mine path, whose window may not reach the bad
        # day, protects the same flows (F10226).
        storage.remember_skipped_dates(flow_conn, skipped_dates, window=window_dates)
        orphan_count = storage.drop_orphan_flows(flow_conn, skip_dates=skipped_dates)

        if orphan_count:
            common.bprint(f'* stats {cluster}: dropped {orphan_count} orphan flow(s)',
                          date_format='%Y-%m-%d %H:%M:%S', indent=4)

        for table in ('flow_param', 'flow_resource', 'flow_user', 'flow_exit', 'flow_project',
                      'flow_resource_stat', 'flow_outcome'):
            flow_conn.execute(f'DELETE FROM {table}')

        flow_conn.execute('DELETE FROM flow_stats WHERE cluster = ?', (cluster,))

        param_rows, resource_rows, user_rows, exit_rows, project_rows = [], [], [], [], []
        stat_rows, outcome_rows = [], []
        stats_rows = []

        for flow_key, entry in stats_dict.items():
            jobs = entry['jobs']
            fails = sum(count for code, count in entry['exit'].items()
                        if source.is_failure_exit(code))
            fail_rate = round(100 * fails / jobs, 2) if jobs else 0.0
            users = len(entry['users'])
            mem_median = statistics.median(entry['mem_list']) if entry['mem_list'] else None

            for param_key, counter in entry['params'].items():
                for value, count in counter.most_common(MAX_VALUES):
                    param_rows.append((flow_key, param_key, value[:300], count))

            for queue_name, count in entry['queues'].most_common(10):
                mem_list = entry['queue_mem'].get(queue_name) or []
                runtime_list = entry['queue_runtime'].get(queue_name) or []
                cpu_list = entry['queue_cpu'].get(queue_name) or []
                resource_rows.append((flow_key, queue_name, count,
                                      round(statistics.median(mem_list)) if mem_list else None,
                                      round(max(mem_list)) if mem_list else None))
                stat_rows.append((flow_key, queue_name, count,
                                  percentile(mem_list, 0.50), percentile(mem_list, 0.95),
                                  percentile(runtime_list, 0.50), percentile(runtime_list, 0.95),
                                  percentile(cpu_list, 0.95),
                                  # updated is a build timestamp, not a job date.
                                  datetime.datetime.now().isoformat(timespec='seconds')))

            for user, count in entry['users'].most_common(20):
                user_rows.append((flow_key, user, count))

            for code, count in entry['exit'].most_common(10):
                exit_rows.append((flow_key, code, count))

            for outcome, count in entry['outcomes'].items():
                outcome_rows.append((flow_key, outcome, count))

            for project_name, project_entry in sorted(
                    entry['projects'].items(), key=lambda item: -item[1]['jobs'])[:20]:
                project_rows.append((flow_key, project_name, project_entry['jobs'],
                                     len(project_entry['users']), project_entry['last_seen']))

            stats_rows.append((flow_key, cluster, jobs, users, fail_rate, mem_median,
                               entry['last_seen']))

            flow_conn.execute(
                'UPDATE flow SET jobs = ?, users = ?, fail_rate = ? WHERE flow_key = ?',
                (jobs, users, fail_rate, flow_key))

        # 窗口内没有作业的 flow：展示指标归零，历史累计仍保留在 cum_* 中
        for flow_key in archived_set - set(stats_dict):
            flow_conn.execute('UPDATE flow SET jobs = 0, users = 0, fail_rate = 0.0'
                              ' WHERE flow_key = ?', (flow_key,))

        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_param (flow_key, param, value, count)'
            ' VALUES (?, ?, ?, ?)', param_rows)
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_resource (flow_key, queue, jobs, avg_mem_mb, peak_mem_mb)'
            ' VALUES (?, ?, ?, ?, ?)', resource_rows)
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_user (flow_key, user, jobs) VALUES (?, ?, ?)', user_rows)
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_exit (flow_key, code, jobs) VALUES (?, ?, ?)', exit_rows)
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_project (flow_key, project, jobs, users, last_seen)'
            ' VALUES (?, ?, ?, ?, ?)', project_rows)
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_resource_stat (flow_key, queue, samples, mem_p50, mem_p95,'
            ' runtime_p50, runtime_p95, cpu_p95, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            stat_rows)
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_outcome (flow_key, outcome, jobs) VALUES (?, ?, ?)',
            outcome_rows)
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_stats (flow_key, cluster, jobs, users, fail_rate,'
            ' median_mem_mb, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)', stats_rows)

        queue_rows = []

        for queue_name, queue_entry in queue_dict.items():
            if not queue_name:
                continue

            runtime_p95 = percentile(queue_entry['runtime'], 0.95)
            cpu_p95 = percentile(queue_entry['cpu'], 0.95)
            # Mean parallelism over the window: a ratio of two percentiles is
            # not an efficiency (it stays ~1.0 on any mixed-core queue).
            runtime_sum = sum(queue_entry['runtime'])
            cpu_sum = sum(queue_entry['cpu'])
            efficiency = round(cpu_sum / runtime_sum, 3) if runtime_sum and cpu_sum else None
            queue_rows.append((queue_name, queue_entry['jobs'], len(queue_entry['users']),
                               len(queue_entry['projects']),
                               percentile(queue_entry['mem_req'], 0.50),
                               percentile(queue_entry['mem_actual'], 0.50),
                               percentile(queue_entry['mem_actual'], 0.95),
                               percentile(queue_entry['runtime'], 0.50), runtime_p95, cpu_p95,
                               percentile(queue_entry['pending'], 0.50),
                               percentile(queue_entry['pending'], 0.95), efficiency,
                               start, end, datetime.datetime.now().isoformat(timespec='seconds')))

        flow_conn.execute('DELETE FROM queue_stat')
        flow_conn.executemany(
            'INSERT OR REPLACE INTO queue_stat (queue, jobs, users, projects, mem_req_p50,'
            ' mem_actual_p50, mem_actual_p95, runtime_p50, runtime_p95, cpu_p95, pending_p50,'
            ' pending_p95, efficiency, window_start, window_end, updated)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', queue_rows)

        flow_conn.execute('DELETE FROM runtime_bucket WHERE cluster = ?', (cluster,))
        flow_conn.executemany('INSERT OR REPLACE INTO runtime_bucket (cluster, bucket, jobs)'
                              ' VALUES (?, ?, ?)', [(cluster, bucket, jobs)
                                                    for bucket, jobs in runtime_dict.items()])
        flow_conn.execute('DELETE FROM runtime_day WHERE cluster = ? AND date >= ? AND date <= ?',
                          (cluster, start, end))
        flow_conn.executemany('INSERT OR REPLACE INTO runtime_day (cluster, date, bucket, jobs)'
                              ' VALUES (?, ?, ?, ?)', [(cluster, date, bucket, jobs)
                                                        for (date, bucket), jobs in runtime_day_dict.items()])

        storage.set_meta(flow_conn, {'stats_window_days': str(window_days),
                                     'stats_start': start, 'stats_end': end,
                                     CAPTURED_FAILURES_KEY: str(captured_failure_count),
                                     SNAPSHOT_COUNTS_KEY: json.dumps(
                                         {f'{status}\x1f{kind}': count
                                          for (status, kind), count in snapshot_counter.items()},
                                         ensure_ascii=False)})
        storage.commit_with_retry(flow_conn)

        return {'flows': len(stats_dict), 'start': start, 'end': end, 'skipped': False,
                'captured_failures': captured_failure_count}
    finally:
        for connection in (flow_conn, trace_conn, case_conn):
            connection.close()
