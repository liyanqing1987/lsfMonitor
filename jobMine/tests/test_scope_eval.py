# -*- coding: utf-8 -*-
################################
# File Name   : test_scope_eval.py
# Author      : liyanqing.1987
# Created On  : 2026-11-03
# Description : Tests for self-evolving scope rules (shadow evaluation, stamp
#               stability and loading promoted rules into a cluster profile).
################################

import json
import os
import sys
import tempfile
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import mine, scope, scope_eval, storage  # noqa: E402
from engine.profile import Profile  # noqa: E402

PATTERN = r'/(tb_[A-Za-z0-9_.-]+)(?:/|$)'


def simple_profile(**overrides):
    profile = Profile.load()
    profile.auto_data = {}
    profile.flow_scope_patterns = []
    profile.scope_eval_sample_limit = 20000
    profile.scope_shadow_days = 3
    profile.scope_min_stability = 0.67
    profile.scope_min_jobs = 5
    profile.scope_min_users = 2
    profile.scope_min_jobs_per_value = 20
    profile.scope_retire_days = 30

    for key, value in overrides.items():
        setattr(profile, key, value)

    return profile


class CaptureGroupFallbackTests(unittest.TestCase):
    def test_pattern_without_capture_group_uses_full_match(self):
        # A hand-written or migrated rule may have no capture group; _accumulate
        # must fall back to the full match instead of raising IndexError (F10233).
        import re

        records = [('20261120', {'cwd': '/proj/p/tb_a', 'user': 'u', 'command': 'x'})]
        compiled = {'tb_[a-z]+': re.compile('tb_[a-z]+')}
        stats_dict = scope_eval._accumulate(records, compiled, simple_profile())

        self.assertEqual(stats_dict['tb_[a-z]+']['values'], {'tb_a'})


class NormalizeValueTests(unittest.TestCase):
    def test_date_and_version_suffixes_are_removed(self):
        self.assertEqual(scope.normalize_value('rv_core_2p0_25_1223'), 'rv_core_2p0')
        self.assertEqual(scope.normalize_value('tb_chn_20261030'), 'tb_chn')
        self.assertEqual(scope.normalize_value('tb_su_v2p0_regr'), 'tb_su_v2p0_regr')
        self.assertEqual(scope.normalize_value('20261030'), '20261030')


class ScopeEvalTests(unittest.TestCase):
    def _store(self, base):
        cluster_dir = os.path.join(base, 'C', 'jobmine')
        flow_conn = storage.connect(os.path.join(cluster_dir, 'flow.db'), storage.FLOW_SCHEMA)

        return flow_conn

    def _insert_jobs(self, base, dates_list, commands, values=('tb_a', 'tb_b', 'tb_c')):
        job_id = 0

        for date in dates_list:
            rows = []

            for value in values:
                for user in ('u1', 'u2'):
                    for command in commands:
                        job_id += 1
                        rows.append((str(job_id), 'C', date, user, 'p',
                                     command, f'/proj/p/users/{user}/{value}/sim'))

            day_conn = storage.connect(storage.trace_day_path(base, 'C', date),
                                       storage.TRACE_DAY_SCHEMA)
            day_conn.executemany('INSERT INTO job (job, cluster, date, user, project, command, cwd)'
                                 ' VALUES (?, ?, ?, ?, ?, ?, ?)', rows)
            day_conn.commit()
            day_conn.close()

    def test_stable_candidate_is_promoted_after_shadow_days(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_conn = self._store(root)
            dates_list = ['20261101', '20261102', '20261103']
            self._insert_jobs(root, dates_list, ['make sim_run'])
            profile = simple_profile(scope_min_jobs_per_value=1)
            candidates = [{'pattern': PATTERN}]

            for _ in range(3):
                active = scope_eval.refresh(root, 'C', dates_list, profile, candidates, flow_conn)

            self.assertIn(PATTERN, active)
            state = flow_conn.execute('SELECT state FROM scope_rule WHERE pattern = ?',
                                      (PATTERN,)).fetchone()[0]
            self.assertEqual(state, 'promoted')
            flow_conn.close()

    def test_single_backfill_promotes_when_evidence_covers_shadow_days(self):
        # A one-shot `--days 30` build refreshes once. pass_count would stay
        # at 1 and every learned family kept shadow forever, so a first build
        # could never use the scope it just learned. When that single refresh
        # already saw the family on >= shadow_days distinct days with every
        # threshold passing, it must promote — the same verdict three separate
        # daily runs would have reached.
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_conn = self._store(root)
            dates_list = ['20261101', '20261102', '20261103']
            self._insert_jobs(root, dates_list, ['make sim_run'])
            profile = simple_profile(scope_min_jobs_per_value=1)
            candidates = [{'pattern': PATTERN}]

            active = scope_eval.refresh(root, 'C', dates_list, profile, candidates, flow_conn)

            self.assertIn(PATTERN, active)
            state = flow_conn.execute('SELECT state FROM scope_rule WHERE pattern = ?',
                                      (PATTERN,)).fetchone()[0]
            self.assertEqual(state, 'promoted')
            flow_conn.close()

    def test_single_backfill_does_not_promote_sparse_days(self):
        # Covering only one of three days is not the same evidence: the family
        # may be a one-off. days_seen < shadow_days must stay in shadow.
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_conn = self._store(root)
            dates_list = ['20261101', '20261102', '20261103']
            # Only day one gets the family; the other days carry a different
            # cwd that does not match PATTERN.
            self._insert_jobs(root, dates_list[:1], ['make sim_run'])
            self._insert_jobs(root, dates_list[1:], ['make sim_run'], values=('other',))
            profile = simple_profile(scope_min_jobs_per_value=1,
                                     scope_min_stability=0.3)
            candidates = [{'pattern': PATTERN}]

            active = scope_eval.refresh(root, 'C', dates_list, profile, candidates, flow_conn)

            self.assertNotIn(PATTERN, active)
            state = flow_conn.execute('SELECT state FROM scope_rule WHERE pattern = ?',
                                      (PATTERN,)).fetchone()[0]
            self.assertEqual(state, 'shadow')
            flow_conn.close()

    def test_inconsistent_candidate_stays_in_shadow(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_conn = self._store(root)
            dates_list = ['20261101', '20261102', '20261103']
            self._insert_jobs(root, dates_list, ['make a', 'make b', 'make c', 'make d'])
            profile = simple_profile(scope_min_jobs_per_value=1000)
            candidates = [{'pattern': PATTERN}]

            for _ in range(3):
                scope_eval.refresh(root, 'C', dates_list, profile, candidates, flow_conn)

            state = flow_conn.execute('SELECT state FROM scope_rule WHERE pattern = ?',
                                      (PATTERN,)).fetchone()[0]
            self.assertEqual(state, 'shadow')
            flow_conn.close()

    def test_stale_promoted_rule_is_retired(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_conn = self._store(root)
            flow_conn.execute('INSERT INTO scope_rule (pattern, state, since, last_seen,'
                              ' pass_count, metrics, updated) VALUES (?, ?, ?, ?, ?, ?, ?)',
                              (PATTERN, 'promoted', '20200101', '20200101', 0, '{}', '20200101'))
            flow_conn.commit()
            profile = simple_profile()

            scope_eval.refresh(root, 'C', ['20261103'], profile, [], flow_conn)

            state = flow_conn.execute('SELECT state FROM scope_rule WHERE pattern = ?',
                                      (PATTERN,)).fetchone()[0]
            self.assertEqual(state, 'retired')
            flow_conn.close()

    def test_shadow_trim_keeps_highest_evidence(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_conn = self._store(root)
            # 33 shadow rules: the one with the most jobs must survive trimming
            # even though its pattern sorts first (and used to be the one cut).
            patterns_list = [f'/aaa_tb_{index}(?:/|$)' for index in range(32)]
            patterns_list.append(PATTERN)

            for index, pattern in enumerate(patterns_list):
                jobs = 1 if pattern == PATTERN else 0

                flow_conn.execute('INSERT INTO scope_rule (pattern, state, since, last_seen,'
                                  ' pass_count, metrics, updated) VALUES (?, ?, ?, ?, ?, ?, ?)',
                                  (pattern, 'shadow', '20261103', '', 0,
                                   json.dumps({'jobs': jobs, 'users': 2}), '20261103'))

            flow_conn.commit()
            dates_list = ['20261101', '20261102', '20261103']
            self._insert_jobs(root, dates_list, ['make sim_run'])
            profile = simple_profile(scope_min_jobs=1000000, scope_min_users=1000000)

            scope_eval.refresh(root, 'C', dates_list, profile, [], flow_conn)

            retired = flow_conn.execute("SELECT pattern FROM scope_rule WHERE state = 'retired'"
                                        ).fetchall()
            self.assertEqual(len(retired), 1)
            self.assertNotIn(PATTERN, [row[0] for row in retired])
            flow_conn.close()

    def test_zero_sample_limit_means_unbounded(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_conn = self._store(root)
            dates_list = ['20261101']
            self._insert_jobs(root, dates_list, ['make sim_run'])

            rows = list(scope_eval.iter_records(root, 'C', dates_list, 0))
            limited = list(scope_eval.iter_records(root, 'C', dates_list, 2))

            self.assertEqual(len(rows), 6)
            self.assertEqual(len(limited), 2)
            flow_conn.close()

    def test_candidates_are_written_to_shadow_not_active(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            cluster_dir = os.path.join(root, 'C', 'jobmine')
            os.makedirs(cluster_dir)
            path = os.path.join(cluster_dir, 'profile_auto.json')
            candidates = [{'pattern': PATTERN, 'values': 3, 'users': 2, 'jobs': 100,
                           'samples': ['tb_a']}]

            with open(path, 'w', encoding='utf-8') as handle:
                json.dump({'flow_scope_patterns': ['manual']}, handle)

            mine.persist_scope_candidates(root, 'C', candidates)

            with open(path, encoding='utf-8') as handle:
                data = json.load(handle)

            self.assertEqual(data['flow_scope_patterns'], ['manual'])
            self.assertEqual(data['scope_shadow'], [PATTERN])
            self.assertIn(PATTERN, data['scope_evidence'])


class MiningStampTests(unittest.TestCase):
    def test_auto_layer_does_not_change_mining_stamp(self):
        base_data = {'noise_commands': ['x'], 'flow_scope_patterns': ['manual']}
        profile = Profile(dict(base_data))
        profile.manual_data = dict(base_data)
        profile.auto_data = {'flow_scope_patterns': ['/(auto_[A-Za-z0-9_.-]+)(?:/|$)']}
        first = mine.profile_hash_for_mining(profile)

        profile.auto_data['flow_scope_patterns'].append('/(other_[A-Za-z0-9_.-]+)(?:/|$)')
        second = mine.profile_hash_for_mining(profile)
        self.assertEqual(first, second)

        profile.manual_data['noise_commands'] = ['x', 'y']
        third = mine.profile_hash_for_mining(profile)
        self.assertNotEqual(first, third)


class PromotedScopeProfileTests(unittest.TestCase):
    def test_profile_for_includes_promoted_scope(self):
        import sqlite3
        import types

        from engine import jobmine_core

        with tempfile.TemporaryDirectory() as root:
            store_dir = os.path.join(root, 'C1', 'jobmine')
            os.makedirs(store_dir)
            connection = sqlite3.connect(os.path.join(store_dir, 'flow.db'))
            connection.execute('CREATE TABLE scope_rule (pattern TEXT, state TEXT, since TEXT,'
                               ' last_seen TEXT, pass_count INTEGER, metrics TEXT, updated TEXT)')
            connection.execute('INSERT INTO scope_rule (pattern, state) VALUES (?, ?)',
                               (PATTERN, 'promoted'))
            connection.commit()
            connection.close()

            args = types.SimpleNamespace(profile=None)
            profile = jobmine_core.profile_for(root, 'C1', args)

            self.assertIn(PATTERN, profile.flow_scope_patterns)


if __name__ == '__main__':
    unittest.main()
