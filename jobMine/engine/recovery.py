# -*- coding: utf-8 -*-
################################
# File Name   : recovery.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Failure-recovery knowledge: what people did after a failed job,
#               and did it work.
################################

import collections
import sqlite3
import sys

from . import storage
from .util import NOISE_PREFIXES, parse_time, window_bounds

MAX_SAMPLE_JOBS = 5
MANUAL_FIX_MIN_MINUTES = 10


def gap_minutes(previous, current):
    """Return the wall-clock gap in minutes between two job timestamps."""

    start_year = int(previous.get('date')[:4]) if (previous.get('date') or '')[:4].isdigit() else 0
    end_year = int(current.get('date')[:4]) if (current.get('date') or '')[:4].isdigit() else 0
    start = parse_time(previous.get('started_time'), start_year)
    end = parse_time(current.get('started_time'), end_year)

    if not start or not end:
        return None

    return (end - start).total_seconds() / 60.0


def _day_recovery_rows(flow_conn, day_conn, date):
    """Return one date's recovery inputs, joined in memory.

    Replaces the old cross-database JOIN: the day's job facts load with one
    sequential scan into a dict, then that date's episode edges join against
    it in Python. rows_list carries the same columns the old JOIN produced.
    """

    jobs_dict = {}

    for (job, flow_key, exit_code, term_signal, outcome, queue, structure_hash,
         started_time) in day_conn.execute(
            'SELECT job, flow_key, exit_code, term_signal, outcome, queue, structure_hash,'
            ' started_time FROM job'):
        jobs_dict[job] = (flow_key, exit_code, term_signal, outcome, queue, structure_hash,
                          started_time)

    rows_list = []

    for from_job, to_job, relation, detail in flow_conn.execute(
            '''SELECT e.from_job, e.to_job, e.relation, e.detail
                 FROM episode_edge e
                 JOIN episode ep ON ep.episode_id = e.episode_id
                WHERE ep.date = ? AND e.relation != 'sequence' ''', (date,)):
        from_row = jobs_dict.get(from_job)
        to_row = jobs_dict.get(to_job)

        if from_row is None or to_row is None:
            continue

        flow_key, exit_code, term_signal, from_outcome, from_queue, from_hash, from_started = from_row
        _flow_key, _exit_code, _term_signal, to_outcome, to_queue, to_hash, to_started = to_row

        if (from_outcome in ('success', 'incomplete')
                or (flow_key or '').startswith(NOISE_PREFIXES)):
            continue

        rows_list.append((from_job, to_job, relation, detail, flow_key, exit_code, term_signal,
                          from_outcome, to_outcome, from_queue, to_queue,
                          from_hash, to_hash, from_started, to_started, date, date))

    return rows_list


def _accumulate_rows(rows_list, aggregate, sample_dict):
    """Accumulate recovery actions over joined edge rows of any window days."""

    for (from_job, to_job, relation, detail, flow_key, exit_code, term_signal,
         from_outcome, to_outcome, from_queue, to_queue,
         from_hash, to_hash, from_started, to_started, from_date, to_date) in rows_list:
        signature = f'exit={exit_code or "-"} term={term_signal or "-"} ' \
                    f'outcome={from_outcome or "-"}'
        action_detail = detail or ''
        action_type = relation

        if from_hash and to_hash and from_hash != to_hash:
            action_type = 'script_change'
            action_detail = f'{from_hash}->{to_hash}'
        elif relation == 'retry' and (to_outcome or '') == 'success':
            gap = gap_minutes({'started_time': from_started, 'date': from_date},
                              {'started_time': to_started, 'date': to_date})

            if gap is not None and gap >= MANUAL_FIX_MIN_MINUTES:
                action_type = 'manual_fix'
                action_detail = f'waited {round(gap)}m'

        if action_type == 'queue_change' and not action_detail:
            action_detail = f'{from_queue or "-"}->{to_queue or "-"}'

        key = (flow_key or '', signature, action_type, action_detail[:300])
        entry = aggregate.setdefault(key, {'attempts': 0, 'successes': 0})
        entry['attempts'] += 1

        if (to_outcome or '') == 'success':
            entry['successes'] += 1

        if len(sample_dict[key]) < MAX_SAMPLE_JOBS:
            sample_dict[key].append(f'{from_job}->{to_job}')


def rebuild(root, cluster, window_days=30, end_date=''):
    """Rebuild failure_recovery for one cluster from episodes and L0.

    Episodes never span midnight, so each window day's edges join only that
    date's trace/<date>.db in memory; the aggregate spans the whole window.
    """

    flow_conn, trace_conn, case_conn = storage.open_store(root, cluster)

    try:
        start, end = window_bounds(storage.trace_dates(root, cluster), window_days, end_date)

        if not end:
            return {'actions': 0, 'start': '', 'end': ''}

        aggregate = {}
        sample_dict = collections.defaultdict(list)

        for date in storage.trace_dates(root, cluster, start, end):
            try:
                day_conn = storage.connect_ro(storage.trace_day_path(root, cluster, date))
            except sqlite3.Error as error:
                print(f'*Warning*: recovery day {date} skipped: {error}', file=sys.stderr)
                continue

            try:
                rows_list = _day_recovery_rows(flow_conn, day_conn, date)
            except Exception as error:  # noqa: BLE001 - keep the rest of the rebuild
                print(f'*Warning*: recovery day {date} skipped: {error}', file=sys.stderr)
                day_conn.close()
                continue

            day_conn.close()

            _accumulate_rows(rows_list, aggregate, sample_dict)

        # Rebuild only the flows seen in this window: an empty or narrow window
        # must not wipe the knowledge of every other flow.
        flow_keys_list = sorted({key[0] for key in aggregate})

        if flow_keys_list:
            flow_conn.executemany('DELETE FROM failure_recovery WHERE flow_key = ?',
                                  [(flow_key,) for flow_key in flow_keys_list])

        rows_list = []

        for key, entry in aggregate.items():
            flow_key, signature, relation, action_detail = key
            attempts = entry['attempts']
            successes = entry['successes']
            # Laplace smoothing so a single lucky attempt cannot outrank a
            # well-evidenced 90/100 action.
            confidence = round((successes + 1) / (attempts + 2), 3)

            if relation == 'manual_fix':
                confidence = round(min(confidence, 0.6), 3)

            rows_list.append((flow_key, signature, relation, action_detail,
                              attempts, successes, confidence,
                              ','.join(sample_dict[key]), end))

        flow_conn.executemany(
            '''INSERT OR REPLACE INTO failure_recovery
               (flow_key, failure_signature, action_type, action_detail, attempts,
                successes, confidence, sample_jobs, updated)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''', rows_list)
        storage.commit_with_retry(flow_conn)

        return {'actions': len(rows_list), 'start': start, 'end': end}
    finally:
        flow_conn.close()
        trace_conn.close()
        case_conn.close()
