# -*- coding: utf-8 -*-
################################
# File Name   : scope_eval.py
# Author      : liyanqing.1987
# Created On  : 2026-11-03
# Description : Shadow evaluation for learned scope rules: new rules replay
#               over recent L0 and are promoted once stable with enough
#               evidence
################################

import collections
import datetime
import json
import os
import re
import sqlite3
import sys

from . import command, source, storage

PROMOTED = 'promoted'
SHADOW = 'shadow'
RETIRED = 'retired'

SCOPE_COLUMNS = ('user', 'cwd', 'project', 'command')
MAX_SHADOW_RULES = 32


def today_text():
    """Return today's date as YYYYMMDD."""

    return datetime.date.today().strftime('%Y%m%d')


def load_rules(flow_conn):
    """Return {pattern: row_dict} for every scope rule."""

    rules_dict = {}

    for row in flow_conn.execute('SELECT pattern, state, since, last_seen, pass_count,'
                                 ' metrics, updated FROM scope_rule'):
        rules_dict[row[0]] = {
            'pattern': row[0], 'state': row[1], 'since': row[2] or '',
            'last_seen': row[3] or '', 'pass_count': int(row[4] or 0),
            'metrics': row[5] or '{}', 'updated': row[6] or '',
        }

    return rules_dict


def save_rule(flow_conn, rule):
    """Insert or replace one scope rule row."""

    flow_conn.execute('INSERT OR REPLACE INTO scope_rule (pattern, state, since, last_seen,'
                      ' pass_count, metrics, updated) VALUES (?, ?, ?, ?, ?, ?, ?)',
                      (rule['pattern'], rule['state'], rule['since'], rule['last_seen'],
                       int(rule.get('pass_count', 0)), rule.get('metrics', '{}'),
                       rule.get('updated', today_text())))


def active_patterns(flow_conn):
    """Return the patterns currently effective."""

    return sorted(row[0] for row in flow_conn.execute(
        'SELECT pattern FROM scope_rule WHERE state = ?', (PROMOTED,)))


def seed_existing_rules(flow_conn, profile):
    """Migrate pre-existing auto-learned patterns to promoted baseline rules."""

    row = flow_conn.execute('SELECT COUNT(*) FROM scope_rule').fetchone()

    if row and row[0]:
        return

    patterns_list = list((getattr(profile, 'auto_data', {}) or {}).get('flow_scope_patterns') or [])
    today = today_text()

    for pattern in patterns_list:
        save_rule(flow_conn, {'pattern': pattern, 'state': PROMOTED, 'since': today,
                              'last_seen': today, 'pass_count': 0,
                              'metrics': '{}', 'updated': today})


def available_dates(root, cluster, dates_list):
    """Keep only dates that actually have data; empty days must not dilute stability."""

    available_list = []

    for date in dates_list:
        if (os.path.isfile(source.cluster_db(root, cluster, date))
                or os.path.isfile(storage.trace_day_path(root, cluster, date))):
            available_list.append(date)

    return available_list


def iter_records(root, cluster, dates_list, sample_limit):
    """Yield (date, record) from upstream L0, bounded per day.

    The upstream sampling database is preferred; a mined trace day database
    is the fallback when the sampling file is already gone.
    """

    for date in dates_list:
        db_path = source.cluster_db(root, cluster, date)

        if os.path.isfile(db_path):
            # iter_jobs is a lazy generator: its database open happens on the
            # first record read below, so the corrupt-day guard must wrap the
            # consuming loop, not only the assignment (same contract as
            # mine.scope_records).
            records_iter = source.iter_jobs(db_path, SCOPE_COLUMNS)

            try:
                for index, record in enumerate(records_iter):
                    if sample_limit and index >= sample_limit:
                        break

                    yield date, record
            except sqlite3.DatabaseError as error:
                print(f'*Warning*: scope day {date} skipped: {error}', file=sys.stderr)
                continue
        else:
            day_path = storage.trace_day_path(root, cluster, date)

            if not os.path.isfile(day_path):
                continue

            try:
                day_conn = storage.connect_ro(day_path)
            except sqlite3.DatabaseError as error:
                print(f'*Warning*: scope day {date} skipped: {error}', file=sys.stderr)
                continue

            try:
                records_iter = (dict(zip(SCOPE_COLUMNS, row)) for row in day_conn.execute(
                    'SELECT user, cwd, project, command FROM job WHERE date = ?',
                    (date,)).fetchall())
            except sqlite3.DatabaseError as error:
                print(f'*Warning*: scope day {date} skipped: {error}', file=sys.stderr)
                continue
            finally:
                day_conn.close()

            for index, record in enumerate(records_iter):
                if sample_limit and index >= sample_limit:
                    break

                yield date, record


SKELETON_SAMPLE_LIMIT = 2000
PAIR_SAMPLE_LIMIT = 5000


def _accumulate(records_iter, compiled_dict, profile):
    """Accumulate per-pattern evidence in one streaming pass."""

    stats_dict = {pattern: {'jobs': 0, 'users': set(), 'values': set(), 'days': set(),
                            'skeletons': collections.Counter(), 'skeleton_count': 0,
                            'pairs': set(), 'pair_count': 0}
                  for pattern in compiled_dict}

    for date, record in records_iter:
        cwd = record.get('cwd') or ''

        if not cwd:
            continue

        path = '/' + cwd

        for pattern, regex in compiled_dict.items():
            matched = regex.search(path)

            if not matched:
                continue

            stat = stats_dict[pattern]
            # A hand-written or migrated rule may have no capture group; the
            # full match is the scope then (same fallback as aggregate.flow_key).
            value = matched.group(1) if matched.lastindex else matched.group(0)
            stat['jobs'] += 1
            stat['users'].add(record.get('user'))
            stat['values'].add(value)
            stat['days'].add(date)

            # Skeleton counting is the expensive part; a bounded sample is
            # statistically sufficient for the dominance ratio.
            if stat['skeleton_count'] < SKELETON_SAMPLE_LIMIT:
                skeleton = command.main_segment(record.get('command') or '', profile)
                stat['skeletons'][skeleton] += 1
                stat['skeleton_count'] += 1
                pair = (value, skeleton)

                if pair not in stat['pairs'] and stat['pair_count'] < PAIR_SAMPLE_LIMIT:
                    stat['pairs'].add(pair)
                    stat['pair_count'] += 1

    return stats_dict


def _metrics_from_stats(stat, dates_list, config_dict):
    """Turn accumulated evidence into metrics and a pass/fail verdict."""

    if stat is None:
        return {'error': 'invalid regex'}, False

    jobs = stat['jobs']
    users = len(stat['users'])
    skeleton_total = stat['skeleton_count']
    top_share = (max(stat['skeletons'].values()) / skeleton_total) if skeleton_total else 0.0
    stability = (len(stat['days']) / len(dates_list)) if dates_list else 0.0
    new_flows = max(1, len(stat['pairs']))
    jobs_per_flow = jobs / new_flows
    jobs_per_value = jobs / max(1, len(stat['values']))

    metrics_dict = {
        'jobs': jobs, 'users': users, 'values': len(stat['values']),
        'days_seen': len(stat['days']), 'stability': round(stability, 3),
        'top_skeleton_share': round(top_share, 3),
        'skeletons': len(stat['skeletons']), 'new_flows': new_flows,
        'jobs_per_flow': round(jobs_per_flow, 1),
        'jobs_per_value': round(jobs_per_value, 1),
    }
    # A testbench family legitimately runs many different commands, so command
    # dominance is only reported, not required. Evidence per value (not the
    # top-command share) is what shows the family is a real, recurring scope.
    # Fragmentation is controlled by the archive admission rules
    # (archive_min_jobs/users) plus per-value evidence; new_flows is reported
    # for auditing but a sampled absolute cap would be misleading.
    passed = (jobs >= config_dict['min_jobs']
              and users >= config_dict['min_users']
              and stability >= config_dict['min_stability']
              and jobs_per_value >= config_dict['min_jobs_per_value'])

    return metrics_dict, passed


def refresh(root, cluster, dates_list, profile, candidates_list, flow_conn):
    """Evaluate shadow rules and return the patterns that are active now."""

    if not getattr(profile, 'auto_scope', True):
        return []

    seed_existing_rules(flow_conn, profile)

    dates_list = available_dates(root, cluster, dates_list)
    rules_dict = load_rules(flow_conn)
    today = today_text()

    for item in candidates_list:
        pattern = item['pattern']

        if pattern not in rules_dict:
            rules_dict[pattern] = {'pattern': pattern, 'state': SHADOW, 'since': today,
                                   'last_seen': '', 'pass_count': 0, 'metrics': '{}',
                                   'updated': today}

    compiled_dict = {}

    for pattern in rules_dict:
        try:
            compiled_dict[pattern] = re.compile(pattern)
        except re.error:
            continue

    stats_dict = _accumulate(iter_records(root, cluster, dates_list,
                                          getattr(profile, 'scope_eval_sample_limit', 20000)),
                             compiled_dict, profile)
    config_dict = {
        'min_jobs': getattr(profile, 'scope_min_jobs', 50),
        'min_users': getattr(profile, 'scope_min_users', 2),
        'min_stability': getattr(profile, 'scope_min_stability', 0.67),
        'min_jobs_per_value': getattr(profile, 'scope_min_jobs_per_value', 20),
    }
    shadow_days = max(1, getattr(profile, 'scope_shadow_days', 3))
    retire_days = max(1, getattr(profile, 'scope_retire_days', 30))

    for pattern, rule in sorted(rules_dict.items()):
        metrics_dict, passed = _metrics_from_stats(stats_dict.get(pattern), dates_list,
                                                   config_dict)

        if rule['state'] == RETIRED:
            # A retired family that starts appearing again gets a fresh shadow
            # trial instead of staying dead forever.
            if metrics_dict.get('days_seen'):
                rule['state'] = SHADOW
                rule['pass_count'] = 0
                rule['since'] = today
            else:
                continue

        rule['metrics'] = json.dumps(metrics_dict, sort_keys=True)
        rule['updated'] = today

        if metrics_dict.get('days_seen'):
            rule['last_seen'] = today

        if rule['state'] == SHADOW:
            rule['pass_count'] = int(rule.get('pass_count', 0)) + 1 if passed else 0

            # pass_count counts refreshes, not days. A single `--days 30`
            # backfill is one refresh over thirty days of evidence, so it
            # would never collect shadow_days passes and every learned family
            # would stay shadow forever (first-build scope never takes
            # effect). When one refresh already saw the evidence on at least
            # shadow_days distinct days and every threshold holds, that is
            # the same conclusion shadow_days separate runs would reach.
            covered_days = int(metrics_dict.get('days_seen') or 0)

            if rule['pass_count'] >= shadow_days or (passed and covered_days >= shadow_days):
                rule['state'] = PROMOTED
                rule['since'] = today
                rule['pass_count'] = 0
        elif rule['state'] == PROMOTED and rule.get('last_seen'):
            if (datetime.datetime.strptime(today, '%Y%m%d')
                    - datetime.datetime.strptime(rule['last_seen'], '%Y%m%d')).days > retire_days:
                rule['state'] = RETIRED

        save_rule(flow_conn, rule)

    shadow_patterns = [pattern for pattern, rule in rules_dict.items() if rule['state'] == SHADOW]

    def shadow_rank(pattern):
        """Evidence-first order: keep the best-supported shadow candidates."""

        try:
            metrics_dict = json.loads(rules_dict[pattern].get('metrics') or '{}')
            jobs = int(metrics_dict.get('jobs') or 0)
            users = int(metrics_dict.get('users') or 0)
        except (ValueError, TypeError, AttributeError):
            jobs, users = 0, 0

        return jobs, users, pattern

    # Trimming by pattern spelling kept whichever name sorted first; rank by
    # evidence so a promising candidate is not dropped for its alphabet.
    for pattern in sorted(shadow_patterns, key=shadow_rank)[:max(0, len(shadow_patterns) - MAX_SHADOW_RULES)]:
        rules_dict[pattern]['state'] = RETIRED
        save_rule(flow_conn, rules_dict[pattern])

    return sorted(pattern for pattern, rule in rules_dict.items() if rule['state'] == PROMOTED)
