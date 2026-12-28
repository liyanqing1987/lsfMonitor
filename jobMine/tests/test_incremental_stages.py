# -*- coding: utf-8 -*-
################################
# File Name   : test_incremental_stages.py
# Author      : liyanqing.1987
# Created On  : 2026-11-06
# Description : Incremental build stages: per-date episode rebuild, snapshot
#               found-list persistence, and end-of-build retention.
################################

import datetime
import json
import os
import re
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import jobmine_core, mine, snapshot, storage  # noqa: E402


def make_store(base, jobs, episodes):
    """Create a store skeleton with job rows and episode rows.

    jobs: list of (job, date, queue, command, outcome, flow_key).
    episodes: list of (date, user, [(seq, job), ...]) — one episode per entry.
    """

    root = os.path.join(base, 'lsf')
    flow_conn, _global_conn, _ = storage.open_store(root, 'C')

    try:
        for date in sorted({job[1] for job in jobs}):
            day_conn = storage.open_trace_day(root, 'C', date)
            day_conn.executemany(
                'INSERT OR REPLACE INTO job (job, cluster, date, queue, command, outcome, flow_key)'
                ' VALUES (?, "C", ?, ?, ?, ?, ?)',
                [job for job in jobs if job[1] == date])
            day_conn.commit()
            day_conn.close()

        for date, user, items in episodes:
            episode_id = f'e{date}{user}'
            flow_conn.execute(
                'INSERT OR REPLACE INTO episode (episode_id, cluster, user, project, cwd, date,'
                ' jobs) VALUES (?, "C", ?, "p", "w", ?, ?)', (episode_id, user, date, len(items)))
            flow_conn.executemany(
                'INSERT OR REPLACE INTO episode_job (episode_id, job, seq, date)'
                ' VALUES (?, ?, ?, ?)', [(episode_id, job, seq, date) for seq, job in items])

        flow_conn.commit()
    finally:
        flow_conn.close()
        _global_conn.close()

    return root


class EpisodeIncrementalTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.root = make_store(
            self.temp_dir.name,
            jobs=[('j1', '20261105', 'q', 'cmd one', 'fail', 'f1'),
                  ('j2', '20261105', 'q', 'cmd two', 'success', 'f1'),
                  ('j3', '20261106', 'q', 'cmd three', 'success', 'f1')],
            episodes=[('20261105', 'u', [(0, 'j1'), (1, 'j2')]),
                      ('20261106', 'u', [(0, 'j3')])])

    def _edges(self, date):
        flow_path = os.path.join(self.root, 'C', 'jobmine', 'flow.db')
        conn = sqlite3.connect(flow_path)

        try:
            return conn.execute(
                'SELECT count(*) FROM episode_edge WHERE episode_id IN'
                ' (SELECT episode_id FROM episode WHERE date = ?)', (date,)).fetchone()[0]
        finally:
            conn.close()

    def test_incremental_skips_unchanged_dates(self):
        result = mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)
        self.assertGreater(result['edges'], 0)
        self.assertEqual(result['rebuilt_dates'], 2)

        # Second pass: no L0 change, nothing is rebuilt.
        result = mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)
        self.assertEqual(result['rebuilt_dates'], 0)
        self.assertEqual(result['edges'], 0)

    def test_incremental_rebuilds_only_the_changed_date(self):
        mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)

        # A reclassification changes one date's L0 only. The queue change turns
        # the j1->j2 edge into queue_change (a success->success pair would now
        # store no edge at all: sequence edges are derived from episode_job.seq
        # instead of being stored).
        day_conn = storage.connect_rw(storage.trace_day_path(self.root, 'C', '20261105'))
        day_conn.execute("UPDATE job SET queue = 'q2' WHERE job = 'j1'")
        day_conn.commit()
        day_conn.close()

        result = mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)
        self.assertEqual(result['rebuilt_dates'], 1)
        self.assertGreaterEqual(result['edges'], 1)

    def test_logic_upgrade_rebuilds_unchanged_dates(self):
        # A classification-logic upgrade (episode_action or VOLATILE_PARAMS)
        # must invalidate every date's stamp: the automatic path is the
        # incremental rebuild, so unchanged inputs under new logic must not
        # stay skipped with the stale classification.
        mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)

        with mock.patch.object(mine, 'VOLATILE_PARAMS',
                               frozenset(('SEED', 'RANDOM_SEED', 'UUID', 'TIMESTAMP',
                                          'TIME', 'DATE', 'PWD', 'GENDIR', 'SIM_ID',
                                          'MODE'))):
            result = mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)

        self.assertEqual(result['rebuilt_dates'], 2)

    def test_kv_pattern_upgrade_rebuilds_unchanged_dates(self):
        # extract_params classifies through the command.KV_PATTERN regex: a
        # pattern upgrade is a classification-logic upgrade and must also
        # invalidate every stamp.
        from engine import command

        mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)

        with mock.patch.object(command, 'KV_PATTERN',
                               re.compile(r'([A-Z_][A-Z0-9_]*)=("[^"]*"|\S*)')):
            result = mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)

        self.assertEqual(result['rebuilt_dates'], 2)

    def test_rebuild_path_keeps_rusage_change(self):
        # A reservation bump after a failure must classify as rusage_change
        # on the rebuild path too, not degrade to retry: the rebuild SELECT
        # must feed episode_action the same fields as the mining path
        day_conn = storage.connect_rw(storage.trace_day_path(self.root, 'C', '20261105'))
        day_conn.execute("UPDATE job SET command = 'same cmd', rusage_mem = '32000' WHERE job = 'j1'")
        day_conn.execute("UPDATE job SET command = 'same cmd', rusage_mem = '48000' WHERE job = 'j2'")
        day_conn.commit()
        day_conn.close()

        mine.rebuild_episode_edges(self.root, 'C', 7, incremental=False)

        conn = sqlite3.connect(os.path.join(self.root, 'C', 'jobmine', 'flow.db'))

        try:
            edges = conn.execute(
                'SELECT relation, detail FROM episode_edge ee JOIN episode e'
                ' ON e.episode_id = ee.episode_id WHERE e.date = ?',
                ('20261105',)).fetchall()
        finally:
            conn.close()

        self.assertIn(('rusage_change', 'rusage_mem:32000->48000'), edges)

    def test_full_rebuild_ignores_stamps(self):
        mine.rebuild_episode_edges(self.root, 'C', 7, incremental=True)

        # The non-incremental pass is the repair path: it rebuilds everything.
        result = mine.rebuild_episode_edges(self.root, 'C', 7, incremental=False)
        self.assertEqual(result['rebuilt_dates'], 2)
        self.assertGreater(result['edges'], 0)


class SnapshotFindPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        from types import SimpleNamespace

        self.profile = SimpleNamespace(session_markers=(), max_snapshot_bytes=1024 * 1024,
                                       snapshot_log_globs=[], snapshot_find_depth=4,
                                       snapshot_find_max_files=5,
                                       snapshot_scan_files_per_level=50,
                                       snapshot_error_patterns=[],
                                       snapshot_cwd_timeout=60, snapshot_skip_paths=[])
        self.root = os.path.join(self.temp_dir.name, 'lsf')
        job_dir = os.path.join(self.root, 'C', 'job')
        os.makedirs(job_dir, exist_ok=True)
        self.cwd = os.path.join(self.temp_dir.name, 'work')
        os.makedirs(self.cwd, exist_ok=True)

        with open(os.path.join(self.cwd, 'run.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: boom\n')

        db_path = os.path.join(job_dir, '20261105.db')
        columns = ('job', 'job_name', 'user', 'cwd', 'exit_code', 'job_info')
        conn = sqlite3.connect(db_path)
        conn.execute('CREATE TABLE job (' + ', '.join(columns) + ')')
        conn.execute(f'INSERT INTO job ({", ".join(columns)}) VALUES (?, ?, ?, ?, ?, ?)',
                     ('j1', 'n', 'u', self.cwd, '1', ''))
        conn.commit()
        conn.close()
        self.db_path = db_path

    def _snapshot_find_rows(self):
        day_path = storage.trace_day_path(self.root, 'C', '20261105')
        conn = sqlite3.connect(day_path)

        try:
            return conn.execute('SELECT date, cwd, stamp, found FROM snapshot_find').fetchall()
        finally:
            conn.close()

    def test_second_run_with_same_stamp_skips_the_walk(self):
        # A constant stamp makes the persisted found list valid for run two.
        with mock.patch.object(snapshot, 'find_stamp', return_value='fixed'):
            stats = snapshot.snapshot_cluster(self.root, 'C', '20261105', self.profile)
            self.assertGreater(stats.get('find_saved', 0), 0)

            rows = self._snapshot_find_rows()
            self.assertEqual(len(rows), 1)
            found = json.loads(rows[0][3])
            self.assertEqual(found, [os.path.join(self.cwd, 'run.log')])

            # Run two: the walk must never run; the stored rows are reused.
            with mock.patch.object(snapshot, 'find_error_logs',
                                   side_effect=AssertionError('walk must be skipped')):
                stats = snapshot.snapshot_cluster(self.root, 'C', '20261105', self.profile)

            self.assertGreater(stats.get('find_reused', 0), 0)
            self.assertGreater(stats.get('already', 0), 0)

    def test_changed_stamp_forces_a_new_walk(self):
        with mock.patch.object(snapshot, 'find_stamp', return_value='stamp-one'):
            snapshot.snapshot_cluster(self.root, 'C', '20261105', self.profile)

        with mock.patch.object(snapshot, 'find_stamp', return_value='stamp-two'):
            stats = snapshot.snapshot_cluster(self.root, 'C', '20261105', self.profile)

        self.assertGreater(stats.get('find_saved', 0), 0)
        rows = self._snapshot_find_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], 'stamp-two')


class AutoRetentionTests(unittest.TestCase):
    def test_apply_retention_prunes_expired_rows_and_find_lists(self):
        from types import SimpleNamespace

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        # The retention cutoff is "today - 30 days", so both dates have to be
        # derived from today: a fixed recent date silently crosses the cutoff
        # and the retained-day assertion starts failing a month later.
        today = datetime.date.today()
        expired_date = (today - datetime.timedelta(days=60)).strftime('%Y%m%d')
        retained_date = (today - datetime.timedelta(days=5)).strftime('%Y%m%d')

        root = make_store(
            self.temp_dir.name,
            jobs=[('old', expired_date, 'q', 'c', 'success', 'f'),
                  ('new', retained_date, 'q', 'c', 'success', 'f')],
            episodes=[])

        # Expired jobs and their find lists live in the same day file, so one
        # file removal prunes both.
        config = SimpleNamespace(cleanup_expire_days={'job': 30, 'snapshot': 30},
                                  revision_keep=12, content_keep=8)
        jobmine_core.apply_retention(root, ['C'], config)

        self.assertFalse(os.path.exists(storage.trace_day_path(root, 'C', expired_date)))
        self.assertTrue(os.path.exists(storage.trace_day_path(root, 'C', retained_date)))

        day_conn = sqlite3.connect(storage.trace_day_path(root, 'C', retained_date))

        try:
            jobs = day_conn.execute('SELECT job FROM job ORDER BY job').fetchall()
        finally:
            day_conn.close()

        self.assertEqual(jobs, [('new',)])


class LegacyBackupMigrationTests(unittest.TestCase):
    def test_legacy_files_move_into_backup_and_bak_prunes(self):
        from engine import tune

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        base = self.temp_dir.name

        legacy_names = ('profile_auto.json.bak.20261105213907',
                        'profile_auto.json.bak.20261106081448',
                        'tune_report_2026-11-05T213907.json')

        for name in legacy_names:
            with open(os.path.join(base, name), 'w', encoding='utf-8') as handle:
                handle.write('{}')

        # Five older .bak copies already in backup/: only BAK_KEEP survive.
        backup_dir = os.path.join(base, 'backup')
        os.makedirs(backup_dir)

        for index in range(5):
            with open(os.path.join(backup_dir, f'profile_auto.json.bak.202610{index}01000000'),
                      'w', encoding='utf-8') as handle:
                handle.write('{}')

        moved = tune.migrate_legacy_backups(base)

        self.assertEqual(moved, 3)

        for name in legacy_names:
            self.assertFalse(os.path.exists(os.path.join(base, name)))
            self.assertTrue(os.path.exists(os.path.join(backup_dir, name)))

        kept = sorted(os.listdir(backup_dir))
        bak_files = [name for name in kept if '.bak.' in name]
        self.assertEqual(len(bak_files), tune.BAK_KEEP)
        # The two migrated copies are the newest: both survive the prune.
        self.assertIn('profile_auto.json.bak.20261106081448', bak_files)
        self.assertIn('profile_auto.json.bak.20261105213907', bak_files)

    def test_migration_is_idempotent(self):
        from engine import tune

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        # An already-clean store migrates nothing and creates nothing.
        self.assertEqual(tune.migrate_legacy_backups(self.temp_dir.name), 0)


class SessionJobCleanupTests(unittest.TestCase):
    def test_revision_cleanup_deletes_jobs_of_removed_sessions(self):
        # The positive path: a session that only the removed revision pointed
        # at must lose its flow_session_job rows, else they pile up forever.
        with tempfile.TemporaryDirectory() as base:
            flow_conn, _, _ = storage.open_store(base, 'C')
            flow_conn.executemany(
                'INSERT INTO flow_revision (flow_key, revision, first_seen, last_seen)'
                " VALUES (?, ?, '20261101', '20261102')",
                [('make run', 1), ('make run', 2)])
            flow_conn.executemany(
                'INSERT INTO flow_session (flow_key, revision, session_name, jobs)'
                ' VALUES (?, ?, ?, 1)',
                [('make run', 1, 'old_sess'), ('make run', 2, 'live_sess')])
            flow_conn.executemany(
                'INSERT INTO flow_session_job (flow_key, session_name, job_name, logical)'
                ' VALUES (?, ?, ?, ?)',
                [('make run', 'old_sess', 'j1', '1'), ('make run', 'live_sess', 'j2', '1')])
            flow_conn.commit()
            flow_path = os.path.join(base, 'C', 'jobmine', 'flow.db')
            flow_conn.close()

            storage.cleanup_revisions(flow_path, 1)

            check_conn = sqlite3.connect(flow_path)
            jobs = check_conn.execute(
                'SELECT session_name, job_name FROM flow_session_job').fetchall()
            check_conn.close()

            self.assertEqual(jobs, [('live_sess', 'j2')])


class FlowEntryHistoryTests(unittest.TestCase):
    def _flow_dict(self, cwd):
        return {'layout': {'cwd': cwd}, 'steps': [], 'tool_versions': [],
                'env_vars': {}, 'variables': []}

    def test_revision_cleanup_keeps_shared_session_jobs(self):
        # flow_session_job has no revision column and holds one copy per
        # session_name; dropping an old revision must not delete the job rows
        # a surviving revision still points at.
        with tempfile.TemporaryDirectory() as base:
            flow_conn, _, _ = storage.open_store(base, 'C')
            flow_conn.executemany(
                'INSERT INTO flow_revision (flow_key, revision, first_seen, last_seen)'
                " VALUES (?, ?, '20261101', '20261102')",
                [('make run', 1), ('make run', 2)])
            flow_conn.executemany(
                'INSERT INTO flow_session (flow_key, revision, session_name, jobs)'
                ' VALUES (?, ?, ?, 1)',
                [('make run', 1, 'sess_A'), ('make run', 2, 'sess_A')])
            flow_conn.executemany(
                'INSERT INTO flow_session_job (flow_key, session_name, job_name, logical)'
                ' VALUES (?, ?, ?, ?)',
                [('make run', 'sess_A', 'j1', '1'), ('make run', 'sess_A', 'j2', '2')])
            flow_conn.commit()
            flow_path = os.path.join(base, 'C', 'jobmine', 'flow.db')
            flow_conn.close()

            storage.cleanup_revisions(flow_path, 1)

            check_conn = sqlite3.connect(flow_path)
            sessions = check_conn.execute(
                'SELECT revision FROM flow_session WHERE flow_key = ?', ('make run',)).fetchall()
            jobs = check_conn.execute(
                'SELECT job_name FROM flow_session_job WHERE flow_key = ?', ('make run',)).fetchall()
            check_conn.close()

            self.assertEqual(sessions, [(2,)])
            self.assertEqual(sorted(row[0] for row in jobs), ['j1', 'j2'])

    def test_previous_cwds_survive_a_new_day(self):
        from engine.profile import Profile

        profile = Profile.load()

        with tempfile.TemporaryDirectory() as base:
            flow_conn, _, _ = storage.open_store(base, 'C')
            mine.write_flow_context(flow_conn, 'make run', 'rev1', '20261109',
                                    self._flow_dict('/p/a'),
                                    {'cwds': {'/p/a': 2}, 'jobs': 2, 'queues': {}}, profile)
            mine.write_flow_context(flow_conn, 'make run', 'rev1', '20261110',
                                    self._flow_dict('/p/b'),
                                    {'cwds': {'/p/b': 3}, 'jobs': 3, 'queues': {}}, profile)
            rows = flow_conn.execute(
                'SELECT cwd, first_seen, last_seen, jobs FROM flow_entry'
                ' WHERE flow_key = ? ORDER BY cwd', ('make run',)).fetchall()
            flow_conn.close()

        # The earlier cwd is history and must not be deleted by today's rebuild
        self.assertEqual(rows, [('/p/a', '20261109', '20261109', 2),
                                ('/p/b', '20261110', '20261110', 3)])

    def test_remiming_an_older_day_does_not_double_count(self):
        from engine.profile import Profile

        profile = Profile.load()

        with tempfile.TemporaryDirectory() as base:
            flow_conn, _, _ = storage.open_store(base, 'C')
            mine.write_flow_context(flow_conn, 'make run', 'rev1', '20261109',
                                    self._flow_dict('/p/a'),
                                    {'cwds': {'/p/a': 2}, 'jobs': 2, 'queues': {}}, profile)
            mine.write_flow_context(flow_conn, 'make run', 'rev1', '20261110',
                                    self._flow_dict('/p/a'),
                                    {'cwds': {'/p/a': 3}, 'jobs': 3, 'queues': {}}, profile)
            mine.write_flow_context(flow_conn, 'make run', 'rev1', '20261109',
                                    self._flow_dict('/p/a'),
                                    {'cwds': {'/p/a': 2}, 'jobs': 2, 'queues': {}}, profile)
            row = flow_conn.execute(
                'SELECT jobs FROM flow_entry WHERE flow_key = ? AND cwd = ?',
                ('make run', '/p/a')).fetchone()
            flow_conn.close()

        self.assertEqual(row[0], 5)

    def test_rebuilding_the_same_day_does_not_double_count(self):
        from engine.profile import Profile

        profile = Profile.load()

        with tempfile.TemporaryDirectory() as base:
            flow_conn, _, _ = storage.open_store(base, 'C')
            entry = {'cwds': {'/p/b': 3}, 'jobs': 3, 'queues': {}}
            mine.write_flow_context(flow_conn, 'make run', 'rev1', '20261110',
                                    self._flow_dict('/p/b'), entry, profile)
            mine.write_flow_context(flow_conn, 'make run', 'rev1', '20261110',
                                    self._flow_dict('/p/b'), entry, profile)
            row = flow_conn.execute(
                'SELECT jobs FROM flow_entry WHERE flow_key = ? AND cwd = ?',
                ('make run', '/p/b')).fetchone()
            flow_conn.close()

        self.assertEqual(row[0], 3)

    def test_tool_version_counts_accumulate_across_days(self):
        # The version distribution spans the whole revision, not just the last
        # day mined; a re-mine of the same day replaces that day's count.
        from engine.profile import Profile

        profile = Profile.load()
        flow_dict = self._flow_dict('/p/a')

        with tempfile.TemporaryDirectory() as base:
            flow_conn, _, _ = storage.open_store(base, 'C')
            mine.write_flow_context(
                flow_conn, 'cmd:xrun', 'rev1', '20261109', flow_dict,
                {'cwds': {'/p/a': 1}, 'jobs': 1, 'queues': {},
                 'tool_versions': {('xrun', '21.09', 'module'): 100}}, profile)
            mine.write_flow_context(
                flow_conn, 'cmd:xrun', 'rev1', '20261110', flow_dict,
                {'cwds': {'/p/a': 1}, 'jobs': 1, 'queues': {},
                 'tool_versions': {('xrun', '25.06', 'module'): 7}}, profile)
            rows = flow_conn.execute(
                'SELECT version, jobs FROM flow_tool_version'
                ' WHERE flow_key = ? AND revision = ? ORDER BY version',
                ('cmd:xrun', 'rev1')).fetchall()

            mine.write_flow_context(
                flow_conn, 'cmd:xrun', 'rev1', '20261110', flow_dict,
                {'cwds': {'/p/a': 1}, 'jobs': 1, 'queues': {},
                 'tool_versions': {('xrun', '25.06', 'module'): 9}}, profile)
            again = flow_conn.execute(
                'SELECT version, jobs FROM flow_tool_version'
                ' WHERE flow_key = ? AND revision = ? ORDER BY version',
                ('cmd:xrun', 'rev1')).fetchall()
            flow_conn.close()

        self.assertEqual(rows, [('21.09', 100), ('25.06', 7)])
        self.assertEqual(again, [('21.09', 100), ('25.06', 9)])

    def test_tool_version_same_version_adds_across_days(self):
        # The same version seen on two days adds up: the distribution is over
        # the whole revision, not only the day that was mined last.
        from engine.profile import Profile

        profile = Profile.load()
        flow_dict = self._flow_dict('/p/a')

        with tempfile.TemporaryDirectory() as base:
            flow_conn, _, _ = storage.open_store(base, 'C')
            mine.write_flow_context(
                flow_conn, 'cmd:xrun', 'rev1', '20261109', flow_dict,
                {'cwds': {'/p/a': 1}, 'jobs': 1, 'queues': {},
                 'tool_versions': {('xrun', '21.09', 'module'): 100}}, profile)
            mine.write_flow_context(
                flow_conn, 'cmd:xrun', 'rev1', '20261110', flow_dict,
                {'cwds': {'/p/a': 1}, 'jobs': 1, 'queues': {},
                 'tool_versions': {('xrun', '21.09', 'module'): 7}}, profile)
            row = flow_conn.execute(
                'SELECT jobs FROM flow_tool_version'
                ' WHERE flow_key = ? AND revision = ? AND version = ?',
                ('cmd:xrun', 'rev1', '21.09')).fetchone()
            flow_conn.close()

        self.assertEqual(row[0], 107)


class FindStampTests(unittest.TestCase):

    def _profile(self, full_bytes):
        return types.SimpleNamespace(snapshot_log_globs=['*.log'], snapshot_find_depth=4,
                                     snapshot_find_max_files=5, snapshot_scan_files_per_level=50,
                                     snapshot_scan_full_bytes=full_bytes,
                                     snapshot_scan_chunk_bytes=1024 * 1024,
                                     snapshot_error_patterns=['ERROR'])

    def test_scan_limits_change_the_stamp(self):
        handle = tempfile.NamedTemporaryFile(delete=False)
        handle.close()
        self.addCleanup(os.unlink, handle.name)

        first = snapshot.find_stamp(handle.name, self._profile(8 * 1024 * 1024))
        second = snapshot.find_stamp(handle.name, self._profile(64 * 1024 * 1024))
        self.assertNotEqual(first, second)


if __name__ == '__main__':
    unittest.main()
