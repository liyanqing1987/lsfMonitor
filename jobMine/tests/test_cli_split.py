# -*- coding: utf-8 -*-
################################
# File Name   : test_cli_split.py
# Author      : liyanqing.1987
# Created On  : 2026-11-02
# Description : Regression tests for the split CLI entry points and space
#               reclamation.
################################

import contextlib
import io
import json
import os
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import storage  # noqa: E402


class AutoVacuumTests(unittest.TestCase):
    def test_new_database_uses_incremental_auto_vacuum(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'trace', '20261105.db')
            connection = storage.connect(path, storage.TRACE_DAY_SCHEMA)

            try:
                self.assertEqual(connection.execute('PRAGMA auto_vacuum').fetchone()[0], 2)
            finally:
                connection.close()

    def test_reclaim_space_reduces_page_count(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'payload.db')
            connection = storage.connect(path, 'CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT);')

            try:
                connection.executemany('INSERT INTO t (v) VALUES (?)',
                                       [('x' * 500,) for _ in range(5000)])
                connection.commit()
                before = connection.execute('PRAGMA page_count').fetchone()[0]
                connection.execute('DELETE FROM t WHERE id <= 4000')
                connection.commit()
            finally:
                connection.close()

            result = storage.reclaim_space(path, time_budget=30)
            connection = storage.connect_ro(path)

            try:
                after = connection.execute('PRAGMA page_count').fetchone()[0]
            finally:
                connection.close()

            self.assertGreater(result['reclaimed_pages'], 0)
            self.assertLess(after, before)


class EntryPointTests(unittest.TestCase):
    def test_build_parser_rejects_zero_days(self):
        from jobmine_build import parse_args

        with self.assertRaises(SystemExit):
            parse_args(['--days', '0'])

    def test_build_parser_rejects_path_date(self):
        from jobmine_build import parse_args

        with self.assertRaises(SystemExit):
            parse_args(['--date', '../../../../tmp/evil'])

    def test_build_parser_accepts_valid_date(self):
        from jobmine_build import parse_args

        self.assertEqual(parse_args(['--date', '20261101']).date, '20261101')

    def test_snapshot_stamp_tracks_max_snapshot_bytes(self):
        # max_snapshot_bytes decides whether a session file is copied or only
        # counted as too_large, and too_large does not block the done marker:
        # the key has to be in the stamp or raising it never re-copies.
        from types import SimpleNamespace
        from jobmine_build import snapshot_stamp

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'C', 'job'))
            open(os.path.join(root, 'C', 'job', '20261101.db'), 'w').close()
            small = SimpleNamespace(data={'max_snapshot_bytes': 1024})
            large = SimpleNamespace(data={'max_snapshot_bytes': 64 * 1024 * 1024})

            self.assertNotEqual(snapshot_stamp(root, 'C', '20261101', small),
                                snapshot_stamp(root, 'C', '20261101', large))

    def test_resolve_clusters_uses_current_cluster(self):
        from types import SimpleNamespace
        from engine import jobmine_core, source

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'C', 'job'))

            with mock.patch.object(source, 'current_cluster', return_value='C'):
                self.assertEqual(jobmine_core.resolve_clusters(SimpleNamespace(), root), ['C'])

    def test_current_cluster_ignores_cluster_without_data(self):
        from types import SimpleNamespace
        from engine import source

        result = SimpleNamespace(stdout='My cluster name is C', returncode=0)

        with mock.patch.dict(source._CURRENT_CLUSTER_CACHE, clear=True), \
             mock.patch.object(source, 'list_clusters', return_value=['A', 'B']), \
             mock.patch.object(source.subprocess, 'run', return_value=result):
            self.assertEqual(source.current_cluster('/no/such/root'), '')

    def test_current_cluster_does_not_fallback_to_another_cluster(self):
        from types import SimpleNamespace
        from engine import source

        result = SimpleNamespace(stdout='My cluster name is B', returncode=0)

        with mock.patch.dict(source._CURRENT_CLUSTER_CACHE, clear=True), \
             mock.patch.object(source, 'list_clusters', return_value=['A']), \
             mock.patch.object(source.subprocess, 'run', return_value=result):
            self.assertEqual(source.current_cluster('/no/such/root'), '')

    def test_current_cluster_falls_back_to_single_dir_without_lsid(self):
        from engine import source

        with mock.patch.dict(source._CURRENT_CLUSTER_CACHE, clear=True), \
             mock.patch.object(source, 'list_clusters', return_value=['A']), \
             mock.patch.object(source.subprocess, 'run', side_effect=OSError('missing')):
            self.assertEqual(source.current_cluster('/no/such/root'), 'A')

    def test_recent_dates_includes_today(self):
        import datetime
        from engine import mine

        today = datetime.date.today()
        yesterday = today - datetime.timedelta(days=1)
        self.assertEqual(mine.recent_dates(1), [today.strftime('%Y%m%d')])
        self.assertEqual(mine.recent_dates(2), [yesterday.strftime('%Y%m%d'),
                                                today.strftime('%Y%m%d')])

    def test_build_parser_accepts_cleanup(self):
        from jobmine_build import parse_args

        self.assertTrue(parse_args(['--cleanup']).cleanup)
        self.assertTrue(parse_args(['-c']).cleanup)
        self.assertFalse(parse_args([]).cleanup)

    def test_build_parser_short_flags(self):
        from jobmine_build import parse_args

        self.assertEqual(parse_args(['-d', '3']).days, 3)
        self.assertEqual(parse_args(['--days', '3']).days, 3)
        self.assertTrue(parse_args(['-s']).status)
        self.assertTrue(parse_args(['--status']).status)

    def test_build_parser_rejects_removed_cleanup_subcommand(self):
        # The manual promises the old positional form now fails loudly
        # instead of being silently ignored.
        from jobmine_build import parse_args

        with self.assertRaises(SystemExit):
            parse_args(['cleanup'])

    def test_status_cleanup_combination_is_rejected(self):
        # main returns from the status branch before reaching the cleanup
        # branch, so `-c -s` would skip the cleanup and still exit 0. The
        # parser rejects the pair instead, matching the old subcommand form.
        from jobmine_build import parse_args

        with self.assertRaises(SystemExit):
            parse_args(['-c', '-s'])

        with self.assertRaises(SystemExit):
            parse_args(['--cleanup', '--status'])

    def test_main_dispatches_cleanup_without_building(self):
        from types import SimpleNamespace

        import jobmine_build
        from engine import jobmine_core

        with mock.patch.object(jobmine_core, 'load_jobmine_config', return_value=SimpleNamespace()), \
                mock.patch.object(jobmine_core, 'resolve_root', return_value='/tmp/unused'), \
                mock.patch.object(jobmine_core, 'resolve_clusters', return_value=['C']), \
                mock.patch.object(jobmine_build, 'cleanup', return_value=0) as cleanup_mock, \
                mock.patch.object(jobmine_build, 'build') as build_mock:
            self.assertEqual(jobmine_build.main(['--cleanup']), 0)

        self.assertEqual(cleanup_mock.call_count, 1)
        self.assertEqual(build_mock.call_count, 0)

    def test_view_parser_accepts_show_section(self):
        from jobmine_view import parse_args

        for section in ('overview', 'template', 'resource', 'history', 'steps', 'params'):
            args = parse_args(['show', 'make run', section])
            self.assertEqual(args.section, section)

    def test_view_parser_accepts_user_episodes(self):
        from jobmine_view import parse_args

        args = parse_args(['user', 'alice', '--episodes'])
        self.assertEqual(args.name, 'alice')
        self.assertTrue(args.episodes)


class WrapperCandidateTests(unittest.TestCase):
    def test_wrappers_command_lists_tune_candidates(self):
        from engine import source
        from jobmine_view import main

        with tempfile.TemporaryDirectory() as root:
            data_dir = os.path.join(root, 'C', 'jobmine')
            os.makedirs(data_dir)

            with open(os.path.join(data_dir, 'tune_report.json'), 'w', encoding='utf-8') as handle:
                json.dump({'wrapper_candidates': [
                    {'command': 'wrapper_x', 'jobs': 12, 'users': 2,
                     'payload_tools': {'vcs': 10, 'verdi': 2}},
                ]}, handle)

            output = io.StringIO()

            with mock.patch.object(source, 'current_cluster', return_value='C'), \
                 contextlib.redirect_stdout(output):
                rc = main(['--db-root', root, 'wrappers', '--json'])

        self.assertEqual(rc, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload['candidates'][0]['command'], 'wrapper_x')
        self.assertEqual(payload['candidates'][0]['payload_tools'], {'vcs': 10, 'verdi': 2})


class SnapshotArtifactTests(unittest.TestCase):
    def test_extract_snippet_keeps_error_line_with_context(self):
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            src_path = os.path.join(base, 'sim.log')
            line_list = [f'head line {index}' for index in range(8)]
            line_list += ['filler before', 'ERROR: boom in the middle', 'filler after']
            line_list += [f'tail line {index}' for index in range(6)]

            with open(src_path, 'w', encoding='utf-8') as handle:
                handle.write('\n'.join(line_list) + '\n')

            profile = SimpleNamespace()
            status, snippet = snapshot.extract_error_snippet(src_path, profile)

            self.assertEqual(status, 'ok')
            self.assertIn('ERROR: boom in the middle', snippet)
            self.assertIn('filler before', snippet)
            self.assertIn('head line 0', snippet)
            self.assertIn('tail line 5', snippet)
            self.assertIn('[head', snippet)
            self.assertIn('[tail', snippet)

    def test_extract_snippet_skips_error_free_log(self):
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            src_path = os.path.join(base, 'make.log')

            with open(src_path, 'w', encoding='utf-8') as handle:
                handle.write('all good\nnothing to see\n')

            status, snippet = snapshot.extract_error_snippet(src_path, SimpleNamespace())

            self.assertEqual(status, 'no_error')
            self.assertEqual(snippet, '')

    def test_extract_snippet_stops_at_first_error_chunk(self):
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            src_path = os.path.join(base, 'huge.log')
            filler = 'filler ' * 30 + '\n'

            with open(src_path, 'w', encoding='utf-8') as handle:
                handle.write('ERROR: early failure\n')
                handle.write(filler * 400)

            # Tiny chunk and give-up caps: the match sits in the first chunk,
            # so the scan stops there and the snippet holds the only error.
            profile = SimpleNamespace(snapshot_scan_chunk_bytes=256,
                                      snapshot_scan_full_bytes=1024)
            status, snippet = snapshot.extract_error_snippet(src_path, profile)

            self.assertEqual(status, 'ok')
            self.assertIn('ERROR: early failure', snippet)
            self.assertIn('[head', snippet)
            # The tail still comes from the file end, past the matched chunk.
            self.assertIn('filler', snippet)
            self.assertIn('[tail', snippet)

    def test_extract_snippet_gives_up_beyond_scan_cap(self):
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            src_path = os.path.join(base, 'quiet.log')
            filler = 'quiet ' * 30 + '\n'

            with open(src_path, 'w', encoding='utf-8') as handle:
                handle.write(filler * 200)
                handle.write('ERROR: far beyond the cap\n')

            # No token inside the 1KB cap: treated as error-free.
            profile = SimpleNamespace(snapshot_scan_chunk_bytes=256,
                                      snapshot_scan_full_bytes=1024)
            status, snippet = snapshot.extract_error_snippet(src_path, profile)

            self.assertEqual(status, 'no_error')
            self.assertEqual(snippet, '')

    def test_find_error_logs_is_level_and_depth_bounded(self):
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            cwd = os.path.join(base, 'tb')
            os.makedirs(os.path.join(cwd, 'd1', 'd2', 'd3'))

            for rel_path in ('plain.csv', 'd1/d2/d3/too_deep.log'):
                with open(os.path.join(cwd, rel_path), 'w', encoding='utf-8') as handle:
                    handle.write('Error: buried\n')

            # Depth 2 keeps level 3 beyond the search: nothing shallower has
            # an error-bearing log, so the search descends and finds nothing.
            profile = SimpleNamespace(snapshot_find_depth=2)
            self.assertEqual(snapshot.find_error_logs(cwd, profile, {}), [])

            with open(os.path.join(cwd, 'd1', 'sim.log'), 'w', encoding='utf-8') as handle:
                handle.write('Error: reachable\n')

            found_list = snapshot.find_error_logs(cwd, profile, {})
            self.assertEqual(found_list, [os.path.join(cwd, 'd1', 'sim.log')])

    def test_snapshot_job_reuses_shared_source_and_skips_repeat(self):
        from collections import Counter
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            cwd = os.path.join(base, 'tb')
            snapshot_dir = os.path.join(base, 'snapshot')
            os.makedirs(cwd)
            os.makedirs(snapshot_dir)

            with open(os.path.join(cwd, 'sim.log'), 'w', encoding='utf-8') as handle:
                handle.write('ERROR: boom\n')

            trace_path = os.path.join(base, 'trace', '20261105.db')
            connection = storage.connect(trace_path, storage.TRACE_DAY_SCHEMA)
            profile = SimpleNamespace(session_markers=[], max_snapshot_bytes=1024 * 1024)
            stats_dict = Counter()
            sniff_cache = {}

            for job in ('1', '2'):
                snapshot.snapshot_job(connection, {'job': job, 'cwd': cwd, 'job_info': ''},
                                      snapshot_dir, profile, stats_dict, sniff_cache)

            rows = connection.execute(
                'SELECT job, kind, dst_path, status FROM snapshot ORDER BY job').fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(len({row[2] for row in rows}), 1)
            self.assertEqual(stats_dict['ok'], 2)

            snapshot.snapshot_job(connection, {'job': '1', 'cwd': cwd, 'job_info': ''},
                                  snapshot_dir, profile, stats_dict, sniff_cache)
            self.assertEqual(stats_dict['already'], 1)
            connection.close()

    def test_snapshot_job_dedups_identical_error_content(self):
        from collections import Counter
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            cwd_a = os.path.join(base, 'tb_a')
            cwd_b = os.path.join(base, 'tb_b')
            snapshot_dir = os.path.join(base, 'snapshot')
            os.makedirs(cwd_a)
            os.makedirs(cwd_b)
            os.makedirs(snapshot_dir)

            # Different cwds, different log names, identical error content:
            # the repeated-error case that dominates real failure data.
            content = 'starting flow\nERROR: license checkout failed\nstopping flow\n'

            for cwd, log_name in ((cwd_a, 'run.log'), (cwd_b, 'sim.log')):
                with open(os.path.join(cwd, log_name), 'w', encoding='utf-8') as handle:
                    handle.write(content)

            trace_path = os.path.join(base, 'trace', '20261105.db')
            connection = storage.connect(trace_path, storage.TRACE_DAY_SCHEMA)
            profile = SimpleNamespace(session_markers=[], max_snapshot_bytes=1024 * 1024)
            stats_dict = Counter()

            for job, cwd in (('1', cwd_a), ('2', cwd_b)):
                snapshot.snapshot_job(connection, {'job': job, 'cwd': cwd, 'job_info': ''},
                                      snapshot_dir, profile, stats_dict)

            rows = connection.execute(
                'SELECT job, kind, dst_path, status FROM snapshot ORDER BY job').fetchall()

            self.assertEqual(len(rows), 2)
            self.assertEqual({row[2] for row in rows}.__len__(), 1)
            self.assertTrue(rows[0][2].endswith('.log'))
            self.assertIn('.snip', rows[0][2])
            self.assertEqual(stats_dict['snip_shared'], 1)
            connection.close()

    def test_snapshot_job_stores_nothing_for_error_free_cwd(self):
        from collections import Counter
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            cwd = os.path.join(base, 'tb')
            snapshot_dir = os.path.join(base, 'snapshot')
            os.makedirs(cwd)
            os.makedirs(snapshot_dir)

            with open(os.path.join(cwd, 'sim.log'), 'w', encoding='utf-8') as handle:
                handle.write('all good\n')

            trace_path = os.path.join(base, 'trace', '20261105.db')
            connection = storage.connect(trace_path, storage.TRACE_DAY_SCHEMA)
            profile = SimpleNamespace(session_markers=[], max_snapshot_bytes=1024 * 1024)
            stats_dict = Counter()
            record = {'job': '1', 'cwd': cwd, 'job_info': ''}

            # Error-free logs are not recorded at all: only error-bearing
            # files are stored, so an error-free cwd leaves no rows.
            snapshot.snapshot_job(connection, record, snapshot_dir, profile, stats_dict, {})

            rows = connection.execute('SELECT count(*) FROM snapshot WHERE job = ?',
                                      ('1',)).fetchone()[0]
            self.assertEqual(rows, 0)

    def test_snapshot_job_keeps_first_copy_after_source_change(self):
        from collections import Counter
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            cwd = os.path.join(base, 'tb')
            snapshot_dir = os.path.join(base, 'snapshot')
            os.makedirs(cwd)
            os.makedirs(snapshot_dir)

            src_path = os.path.join(cwd, 'sim.log')

            with open(src_path, 'w', encoding='utf-8') as handle:
                handle.write('ERROR: first\n')

            trace_path = os.path.join(base, 'trace', '20261105.db')
            connection = storage.connect(trace_path, storage.TRACE_DAY_SCHEMA)
            profile = SimpleNamespace(session_markers=[], max_snapshot_bytes=1024 * 1024)
            stats_dict = Counter()
            record = {'job': '1', 'cwd': cwd, 'job_info': ''}

            snapshot.snapshot_job(connection, record, snapshot_dir, profile, stats_dict, {})

            with open(src_path, 'a', encoding='utf-8') as handle:
                handle.write('second\n')

            future = os.path.getmtime(src_path) + 10
            os.utime(src_path, (future, future))

            snapshot.snapshot_job(connection, record, snapshot_dir, profile, stats_dict, {})

            dst_path, = connection.execute(
                'SELECT dst_path FROM snapshot WHERE job = ? AND kind LIKE ?',
                ('1', 'cwd_log%')).fetchone()

            self.assertEqual(stats_dict['ok'], 1)
            self.assertEqual(stats_dict['already'], 1)

            with open(dst_path, encoding='utf-8') as handle:
                content = handle.read()

            self.assertIn('first', content)
            self.assertNotIn('second', content)

            connection.close()

    def test_vanished_source_keeps_its_skipped_row(self):
        from collections import Counter
        from types import SimpleNamespace
        from engine import snapshot

        # A source that no longer exists carries no information: the row keeps
        # its first observation and the pass only counts it.
        with tempfile.TemporaryDirectory() as base:
            snapshot_dir = os.path.join(base, 'snapshot')
            os.makedirs(snapshot_dir)

            trace_path = os.path.join(base, 'trace', '20261105.db')
            connection = storage.connect(trace_path, storage.TRACE_DAY_SCHEMA)
            connection.execute("INSERT INTO snapshot (job, kind, src_path, dst_path, size,"
                               " mtime, taken_at, status) VALUES ('1', 'output', '/gone',"
                               " '/gone', NULL, '', '2026-10-01T00:00:00', 'skipped')")
            connection.commit()
            profile = SimpleNamespace(max_snapshot_bytes=1024 * 1024)
            stats_dict = Counter()

            snapshot.snapshot_log(connection, '1', 'output', '/gone', snapshot_dir,
                                  profile, stats_dict, {},
                                  existing_map={('1', 'output'): ('skipped', '/gone')})

            row = connection.execute("SELECT status, taken_at FROM snapshot"
                                     " WHERE job = '1' AND kind = 'output'").fetchone()
            self.assertEqual(stats_dict['skipped'], 1)
            self.assertEqual(row[0], 'skipped')
            self.assertEqual(row[1], '2026-10-01T00:00:00')
            connection.close()

    def test_snapshot_job_restores_missing_copy(self):
        from collections import Counter
        from types import SimpleNamespace
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            cwd = os.path.join(base, 'tb')
            snapshot_dir = os.path.join(base, 'snapshot')
            os.makedirs(cwd)
            os.makedirs(snapshot_dir)

            src_path = os.path.join(cwd, 'sim.log')

            with open(src_path, 'w', encoding='utf-8') as handle:
                handle.write('ERROR: boom\n')

            trace_path = os.path.join(base, 'trace', '20261105.db')
            connection = storage.connect(trace_path, storage.TRACE_DAY_SCHEMA)
            profile = SimpleNamespace(session_markers=[], max_snapshot_bytes=1024 * 1024)
            stats_dict = Counter()
            record = {'job': '1', 'cwd': cwd, 'job_info': ''}

            snapshot.snapshot_job(connection, record, snapshot_dir, profile, stats_dict, {})

            dst_path, = connection.execute(
                'SELECT dst_path FROM snapshot WHERE job = ? AND kind LIKE ?',
                ('1', 'cwd_log%')).fetchone()
            os.remove(dst_path)

            snapshot.snapshot_job(connection, record, snapshot_dir, profile, stats_dict, {})

            self.assertEqual(stats_dict['ok'], 2)
            self.assertEqual(stats_dict['already'], 0)
            self.assertTrue(os.path.isfile(dst_path))

            connection.close()

    def test_snapshot_day_done_requires_stamp_and_directory(self):
        from jobmine_build import snapshot_day_done

        with tempfile.TemporaryDirectory() as base:
            meta_dict = {'snapshot_done_20260101': 'stamp'}

            self.assertTrue(snapshot_day_done(meta_dict, '20260101', 'stamp', base))
            self.assertFalse(snapshot_day_done({}, '20260101', 'stamp', base))
            self.assertFalse(snapshot_day_done(meta_dict, '20260101', 'other', base))
            self.assertFalse(snapshot_day_done(meta_dict, '20260101', 'stamp',
                                               os.path.join(base, 'missing')))
            self.assertFalse(snapshot_day_done(meta_dict, '20260101', '', base))

    def test_snapshot_cluster_commits_in_bounded_batches(self):
        # The day's ledger is committed in batches of SNAPSHOT_COMMIT_GROUPS
        # applied groups, so a killed run loses the last batch only.
        import sqlite3
        import tempfile
        import traceback
        from types import SimpleNamespace
        from engine import snapshot, storage

        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'root')
            cluster = 'TEST_CLUSTER'
            scratch = os.path.join(base, 'scratch')
            group_count = snapshot.SNAPSHOT_COMMIT_GROUPS + 8

            for index in range(group_count):
                cwd = os.path.join(scratch, 'tb_%02d' % index)
                os.makedirs(cwd)

                with open(os.path.join(cwd, 'run.log'), 'w', encoding='utf-8') as handle:
                    handle.write('ERROR: boom %d\n' % index)

            db_dir = os.path.join(root, cluster, 'job')
            os.makedirs(db_dir)
            db_path = os.path.join(db_dir, '20261101.db')
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE job (job TEXT, job_name TEXT, user TEXT, cwd TEXT,'
                         ' exit_code TEXT, job_info TEXT)')

            for index in range(group_count):
                conn.execute('INSERT INTO job VALUES (?, ?, ?, ?, ?, ?)',
                             (str(index), 'e2e_flow', 'u1',
                              os.path.join(scratch, 'tb_%02d' % index), '2', ''))

            conn.commit()
            conn.close()

            # Ensure the store schema up front: its column migrations commit
            # too, and they would mask the batch-commit count below.
            for connection in storage.open_store(root, cluster):
                connection.close()

            commits = []
            real_commit = storage.commit_with_retry

            def counting_commit(connection, *args, **kwargs):
                # Only commits issued directly by snapshot.py count: every
                # storage.connect also commits its (idempotent) schema check,
                # which would mask the batch-commit behavior under test.
                stack = traceback.extract_stack()

                if stack[-2].filename.endswith('snapshot.py'):
                    commits.append(len(commits) + 1)

                real_commit(connection, *args, **kwargs)

            with mock.patch.object(storage, 'commit_with_retry', new=counting_commit):
                profile = SimpleNamespace(session_markers=[], snapshot_find_depth=2,
                                           snapshot_find_max_files=5,
                                           snapshot_scan_files_per_level=50)
                stats = snapshot.snapshot_cluster(root, cluster, '20261101', profile)

            self.assertEqual(stats['ok'], group_count)
            # One mid-run batch commit (at the 32nd applied group) plus the
            # final commit; a whole-day single transaction would show exactly 1.
            self.assertGreaterEqual(len(commits), 2)


class SnapshotDoneMarkerTests(unittest.TestCase):
    def test_marked_day_is_skipped_on_the_next_run(self):
        import datetime
        from collections import Counter
        from types import SimpleNamespace
        from unittest import mock
        import jobmine_build as jb
        from engine import storage

        # A day that got its data is done for good: a later run with unchanged
        # inputs must not walk it again, however recent the day is.
        with tempfile.TemporaryDirectory() as root:
            cluster = 'C'
            date = (datetime.date.today() - datetime.timedelta(days=1)).strftime('%Y%m%d')
            os.makedirs(os.path.join(root, cluster, 'job'))
            open(os.path.join(root, cluster, 'job', f'{date}.db'), 'w').close()
            base = storage.store_dir(root, cluster)
            os.makedirs(os.path.join(base, 'snapshot', date))

            profile = SimpleNamespace(data={})
            flow_conn, trace_conn, case_conn = storage.open_store(root, cluster)
            trace_conn.execute(
                'INSERT INTO meta (key, value) VALUES (?, ?)',
                (f'snapshot_done_{date}', jb.snapshot_stamp(root, cluster, date, profile)))
            trace_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

            args = SimpleNamespace(profile='')

            with mock.patch.object(jb.core, 'profile_for', return_value=profile), \
                 mock.patch.object(jb.snapshot, 'snapshot_cluster',
                                   return_value=Counter()) as mocked:
                jb.run_snapshot(root, [cluster], [date], args)

            self.assertEqual(mocked.call_count, 0)


class MineCompleteDateTests(unittest.TestCase):
    def setUp(self):
        import datetime

        self.today = datetime.date.today().strftime('%Y%m%d')
        self.yesterday = (datetime.date.today() - datetime.timedelta(days=1)).strftime('%Y%m%d')
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.cluster = 'TEST_CLUSTER'
        os.makedirs(os.path.join(self.root, self.cluster, 'job'))
        os.makedirs(os.path.join(self.root, self.cluster, 'jobmine'))

        for date in (self.today, self.yesterday):
            with open(os.path.join(self.root, self.cluster, 'job', f'{date}.db'),
                      'w', encoding='utf-8') as handle:
                handle.write('x')

        trace_path = os.path.join(self.root, self.cluster, 'jobmine', 'trace.db')
        storage.connect(trace_path, storage.TRACE_GLOBAL_SCHEMA).close()

    def tearDown(self):
        self.tmp.cleanup()

    def _run_mine(self, dates_list, force=False):
        import types

        import jobmine_build

        args = types.SimpleNamespace(force=force, profile='')

        with mock.patch.object(jobmine_build.mine, 'mine_dates') as mine_dates, \
                mock.patch.object(jobmine_build.mine, 'refresh_scope_rules',
                                  return_value=([], [])), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            result = jobmine_build.run_mine(self.root, [self.cluster], dates_list, args)

        return result, mine_dates, stdout.getvalue()

    def test_today_only_target_mines_nothing(self):
        (_stats, mined_any, mined_complete), mine_dates, stdout = self._run_mine([self.today])

        mine_dates.assert_not_called()
        self.assertFalse(mined_any)
        self.assertFalse(mined_complete)
        self.assertIn('skip incomplete', stdout)

    def test_yesterday_is_mined_and_today_filtered_out(self):
        (_stats, mined_any, mined_complete), mine_dates, stdout = self._run_mine(
            [self.yesterday, self.today])

        mine_dates.assert_called_once()
        self.assertEqual(mine_dates.call_args[0][2], [self.yesterday])
        self.assertTrue(mined_any)
        self.assertTrue(mined_complete)
        self.assertIn('skip incomplete', stdout)

    def test_force_mines_today(self):
        (_stats, mined_any, _complete), mine_dates, _stdout = self._run_mine(
            [self.today], force=True)

        mine_dates.assert_called_once()
        self.assertEqual(mine_dates.call_args[0][2], [self.today])
        self.assertTrue(mined_any)

    def test_stamp_skips_unchanged_yesterday(self):
        self._run_mine([self.yesterday])
        (_stats, mined_any, _complete), mine_dates, _stdout = self._run_mine([self.yesterday])

        mine_dates.assert_not_called()
        self.assertFalse(mined_any)


class BuildWatchdogTests(unittest.TestCase):
    def setUp(self):
        import time as time_module
        import types

        import jobmine_build as build_module
        from engine import jobmine_core

        self.build_module = build_module
        self.time_module = time_module
        self.jobmine_core = jobmine_core

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        self.dates_list = ['20261105']
        self.args = types.SimpleNamespace(force=False, profile='', no_cleanup=True)
        self.config = types.SimpleNamespace()

        # A tiny poll keeps the timeout test fast; the real poll is 5s.
        self.poll_patcher = mock.patch.object(build_module, 'WATCHDOG_POLL_SECONDS', 0.05)
        self.poll_patcher.start()
        self.addCleanup(self.poll_patcher.stop)

    def _lock_handle(self):
        handle = self.jobmine_core.acquire_mine_lock(self.root, 'C')
        self.assertNotIn(handle, (None, False))

        return handle

    def test_child_exit_code_is_returned(self):
        handle = self._lock_handle()
        handle.close()

        with mock.patch.object(self.build_module, 'build_phases', return_value=7):
            code = self.build_module.build(self.root, ['C'], self.dates_list, self.args,
                                            self.config)

        self.assertEqual(code, 7)

    def test_failed_build_does_not_log_done(self):
        # A killed/failed run must not end with "Done (jobmine_build: ...)":
        # operators grep that line to tell a successful run from a dead one.
        handle = self._lock_handle()
        handle.close()

        with mock.patch.object(self.build_module, 'build_phases', return_value=1), \
                mock.patch.object(self.build_module, 'log') as log:
            self.build_module.build(self.root, ['C'], self.dates_list, self.args,
                                    self.config)

        messages = ' '.join(str(call.args[0]) for call in log.call_args_list)

        self.assertNotIn('Done (jobmine_build', messages)
        self.assertIn('Failed (jobmine_build: exit 1', messages)

    def test_locked_build_is_skipped(self):
        handle = self._lock_handle()
        self.addCleanup(handle.close)

        with mock.patch.object(self.build_module, 'build_phases') as build_phases:
            code = self.build_module.build(self.root, ['C'], self.dates_list, self.args,
                                            self.config)

        build_phases.assert_not_called()
        self.assertEqual(code, 1)

    def test_timeout_arg_reaches_the_watchdog_deadline(self):
        handle = self._lock_handle()
        handle.close()

        # Drive build() without replacing build_timeout_seconds, so the
        # getattr(args, 'timeout') wiring is what decides the deadline. Wrap
        # the real function to see what build() actually asked for.
        real_timeout = self.build_module.build_timeout_seconds
        asked = []

        def spy_timeout(days, override_minutes=None):
            asked.append(override_minutes)

            return real_timeout(days, override_minutes)

        args = self.args
        args.days = 1
        args.timeout = 2880

        with mock.patch.object(self.build_module, 'build_timeout_seconds',
                               side_effect=spy_timeout), \
                mock.patch.object(self.build_module, 'build_phases', return_value=0):
            self.build_module.build(self.root, ['C'], self.dates_list, args, self.config)

        # The CLI value must be the override build() passes through, not None.
        self.assertEqual(asked, [2880])

    def test_stalled_child_is_killed_and_the_lock_is_released(self):
        handle = self._lock_handle()
        handle.close()

        def stalled_build(*_args, **_kwargs):
            self.time_module.sleep(30)

        # The budget is derived from --days, so shrink the anchors instead of
        # a config knob: a 1-day build gets a sub-second deadline here.
        with mock.patch.object(self.build_module, 'build_timeout_seconds', return_value=0.2), \
                mock.patch.object(self.build_module, 'build_phases', side_effect=stalled_build):
            code = self.build_module.build(self.root, ['C'], self.dates_list, self.args,
                                           self.config)

        self.assertEqual(code, 2)

        # The watchdog parent released the mine lock, so the next run starts
        # instead of skipping: that is the whole point of the split.
        next_handle = self.jobmine_core.acquire_mine_lock(self.root, 'C')
        self.assertNotIn(next_handle, (None, False))
        next_handle.close()

    def test_mine_lock_is_cluster_scoped(self):
        # The mine lock moved from <root>/.jobmine-mine.lock to
        # <root>/<cluster>/jobmine/.jobmine-mine.lock so builds on different
        # clusters sharing one root do not block each other. Holding cluster C's
        # lock must not stop cluster D from acquiring its own.
        handle_c = self.jobmine_core.acquire_mine_lock(self.root, 'C')
        self.addCleanup(handle_c.close)
        self.assertNotIn(handle_c, (None, False))

        handle_d = self.jobmine_core.acquire_mine_lock(self.root, 'D')

        if handle_d is False:
            # flock unsupported here (e.g. some NFS mounts): the contract is
            # "continue without protection". Skip explicitly instead of passing
            # silently, so an environment that disables locking shows up as a
            # skip rather than a false-green — and a real regression that made
            # cluster D's acquire return False is distinguishable from this case
            # by checking handle_c above already took a lock.
            self.skipTest('flock unsupported on this filesystem; lock isolation not exercised')

        self.assertNotIn(handle_d, (None, False))
        handle_d.close()


class BuildTimeoutTests(unittest.TestCase):
    """Deadline is automatic by --days (1 day = 3 hours, 30 days = 24 hours).

    --timeout replaces that deadline only, so it can lift the ceiling for a
    long first backfill. There is deliberately no "disable" value: every stall
    guard in build() is keyed on the same variable, so a zero deadline would
    silently switch the stalled-NFS protection off as well.
    """

    def test_timeout_values(self):
        from jobmine_build import build_budget_minutes, build_timeout_seconds

        for days in (1, 2, 7, 30):
            self.assertAlmostEqual(build_timeout_seconds(days), build_budget_minutes(days) * 60)

        self.assertAlmostEqual(build_timeout_seconds(1), 180 * 60)
        self.assertAlmostEqual(build_timeout_seconds(30), 1440 * 60)

    def test_timeout_override_replaces_deadline(self):
        from jobmine_build import build_timeout_seconds

        # A long first backfill outgrows the --days 30 ceiling; --timeout
        # lifts it, and the --days argument no longer matters.
        self.assertAlmostEqual(build_timeout_seconds(30, 2880), 2880 * 60)
        self.assertAlmostEqual(build_timeout_seconds(1, 2880), 2880 * 60)

    def test_timeout_override_never_disables_the_watchdog(self):
        from jobmine_build import build_timeout_seconds

        # A non-positive override would turn every stall guard off, so it is
        # rejected on the CLI and clamped when the function is called directly.
        for override in (0, -60):
            self.assertGreaterEqual(build_timeout_seconds(30, override), 60.0)

    def test_cli_rejects_non_positive_timeout(self):
        from jobmine_build import parse_args

        with self.assertRaises(SystemExit):
            parse_args(['--timeout', '0'])

        with self.assertRaises(SystemExit):
            parse_args(['--timeout', '-60'])


class RefreshTimingTests(unittest.TestCase):
    """run_refresh must time each sub-phase separately.

    Refresh dominates a build and two of its phases (rootcause, tune) dwarf
    the rest; a single total hides which one to look at.
    """

    def test_each_sub_phase_is_reported(self):
        import types

        from jobmine_build import run_refresh

        lines_list = []
        config = types.SimpleNamespace()

        with mock.patch('jobmine_build.log',
                        side_effect=lambda message, indent=0, level='': lines_list.append(message)), \
                mock.patch('jobmine_build.stats.rebuild', return_value={'skipped': False}), \
                mock.patch('jobmine_build.rootcause.rebuild'), \
                mock.patch('jobmine_build.tune.tune_cluster'), \
                mock.patch('jobmine_build.ai_review.run_review',
                           return_value={'skipped': 'disabled'}), \
                mock.patch('jobmine_build.persona.build_all'):
            refreshed = run_refresh('/tmp/unused', 'C', None, config)

        self.assertTrue(refreshed)
        done_line = [line for line in lines_list if 'done (' in line][0]

        for phase in ('stats', 'rootcause', 'tune', 'ai_review', 'persona'):
            self.assertIn(phase, done_line)

    def test_stats_guard_skip_stops_refresh(self):
        """A stats window-shrink skip must not be stamped as a refresh.

        run_refresh returns False when stats.rebuild hits the window shrink
        guard; the caller must then skip the refresh stamp, or every later
        build would see an unchanged-looking stamp while the derived views
        stay frozen (F9603).
        """

        import types

        from jobmine_build import run_refresh

        lines_list = []
        config = types.SimpleNamespace()

        with mock.patch('jobmine_build.log',
                        side_effect=lambda message, indent=0, level='': lines_list.append(message)), \
                mock.patch('jobmine_build.stats.rebuild', return_value={'skipped': True}), \
                mock.patch('jobmine_build.rootcause.rebuild') as rootcause_mock, \
                mock.patch('jobmine_build.tune.tune_cluster'), \
                mock.patch('jobmine_build.ai_review.run_review',
                           return_value={'skipped': 'disabled'}), \
                mock.patch('jobmine_build.persona.build_all'):
            refreshed = run_refresh('/tmp/unused', 'C', None, config)

        self.assertFalse(refreshed)

        # The later phases must not run: the rebuild is refused, so the
        # derived views must stay untouched instead of being half-refreshed.
        rootcause_mock.assert_not_called()


class RefreshHeartbeatTests(unittest.TestCase):
    """Refresh and report must keep the watchdog heartbeat fresh while they run.

    A 2-day build on IC1 took 136 minutes with the whole refresh phase beating
    once at its start: stats+rootcause+tune ran 77 minutes with no heartbeat,
    so the watchdog warned "no progress" from minute 56 and would have sent
    SIGKILL at its 111-minute stall line. Being killed there skips retention,
    which is the one phase a full disk most needs. Each sub-phase must beat
    before it starts so a genuinely slow phase is never mistaken for a stall.
    """

    def _run_refresh_with_beats(self):
        import types

        from jobmine_build import run_refresh

        beats_list = []
        config = types.SimpleNamespace()

        with mock.patch('jobmine_build.log'), \
                mock.patch('jobmine_build.storage.touch_progress',
                           side_effect=lambda root, cluster, phase: beats_list.append(phase)), \
                mock.patch('jobmine_build.stats.rebuild', return_value={'skipped': False}), \
                mock.patch('jobmine_build.rootcause.rebuild'), \
                mock.patch('jobmine_build.tune.tune_cluster'), \
                mock.patch('jobmine_build.ai_review.run_review',
                           return_value={'skipped': 'disabled'}), \
                mock.patch('jobmine_build.persona.build_all'):
            refreshed = run_refresh('/tmp/unused', 'C', None, config)

        return refreshed, beats_list

    def test_every_refresh_sub_phase_beats(self):
        refreshed, beats_list = self._run_refresh_with_beats()

        self.assertTrue(refreshed)

        # One beat per sub-phase: a phase that runs tens of minutes must
        # announce itself first, or the watchdog sees silence and kills.
        for phase in ('stats', 'rootcause', 'tune', 'ai_review', 'persona'):
            self.assertTrue(any(phase in beat for beat in beats_list),
                            f'no heartbeat mentions "{phase}": {beats_list}')

    def test_beats_bracket_each_phase_not_only_the_whole_refresh(self):
        _, beats_list = self._run_refresh_with_beats()

        # A single beat at refresh start (the old behaviour) is exactly what
        # let the watchdog misread a slow phase as a stall.
        self.assertGreaterEqual(len(beats_list), 5, beats_list)

    def test_stats_skip_still_beats_before_the_guarded_phase(self):
        """The skip path returns early; it must not skip the stats heartbeat.

        A refused rebuild can still take minutes (it reads the window first),
        so the beat has to precede stats.rebuild, not follow it.
        """

        import types

        from jobmine_build import run_refresh

        beats_list = []
        config = types.SimpleNamespace()

        with mock.patch('jobmine_build.storage.touch_progress',
                        side_effect=lambda root, cluster, phase: beats_list.append(phase)), \
                mock.patch('jobmine_build.stats.rebuild', return_value={'skipped': True}), \
                mock.patch('jobmine_build.rootcause.rebuild'), \
                mock.patch('jobmine_build.tune.tune_cluster'), \
                mock.patch('jobmine_build.ai_review.run_review',
                           return_value={'skipped': 'disabled'}), \
                mock.patch('jobmine_build.persona.build_all'):
            refreshed = run_refresh('/tmp/unused', 'C', None, config)

        self.assertFalse(refreshed)
        self.assertTrue(any('stats' in beat for beat in beats_list), beats_list)


class ReportHeartbeatTests(unittest.TestCase):
    """Report rendering took 18.7 minutes on IC1 with no heartbeat at all."""

    def test_each_cluster_beats_before_rendering(self):
        import types

        from jobmine_build import run_report

        beats_list = []
        args = types.SimpleNamespace()

        with mock.patch('jobmine_build.log'), \
                mock.patch('jobmine_build.core.profile_for', return_value=None), \
                mock.patch('jobmine_build.storage.touch_progress',
                           side_effect=lambda root, cluster, phase: beats_list.append(phase)), \
                mock.patch('jobmine_build.report.write_report', return_value='/tmp/r.html'):
            run_report('/tmp/unused', ['C1', 'C2'], args)

        self.assertGreaterEqual(len(beats_list), 2, beats_list)
        self.assertTrue(any('report' in beat for beat in beats_list), beats_list)


class StatusCrossHostTests(unittest.TestCase):
    """--status must not claim a build is running when the marker is remote.

    is_building trusts a marker whose hostname differs from this machine for
    up to 7 days because the PID cannot be inspected here. Printing a bare
    "running" then is a lie the operator cannot see through, so status has to
    say the marker is remote and the process is unverifiable locally.
    """

    def test_remote_marker_is_reported_as_unverifiable(self):
        # A real root directory keeps os.path.join honest; only the liveness
        # probe and the marker owner are faked.
        from jobmine_build import print_status

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'C', 'jobmine'), exist_ok=True)

            with open(os.path.join(root, 'C', 'jobmine', '.jobmine-progress'), 'w', encoding='utf-8') as handle:
                handle.write(f'{time.time():.0f} refresh\n')

            with mock.patch('jobmine_build.storage.is_building', return_value=True), \
                    mock.patch('jobmine_build.storage.building_marker_owner',
                               return_value=('some-other-host', 12345)), \
                    mock.patch('builtins.print') as printed:
                print_status(root, ['C'])

            output = ' '.join(str(call) for call in printed.call_args_list)

        self.assertIn('some-other-host', output,
                      'cross-host status must name the host running the build')
        self.assertIn('unverifiable', output.lower(),
                      'cross-host status must say liveness cannot be verified here')

    def test_local_marker_reports_plain_running(self):
        # Same host: no unverifiable caveat, the PID check was real.
        from jobmine_build import print_status

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'C', 'jobmine'), exist_ok=True)

            with open(os.path.join(root, 'C', 'jobmine', '.jobmine-progress'), 'w', encoding='utf-8') as handle:
                handle.write(f'{time.time():.0f} mine\n')

            with mock.patch('jobmine_build.storage.is_building', return_value=True), \
                    mock.patch('jobmine_build.storage.building_marker_owner',
                               return_value=(socket.gethostname(), os.getpid())), \
                    mock.patch('builtins.print') as printed:
                print_status(root, ['C'])

            output = ' '.join(str(call) for call in printed.call_args_list)

        self.assertNotIn('unverifiable', output.lower(), output)


class MetaTableSchemaTests(unittest.TestCase):
    """write_meta must create the global trace.db meta schema on a fresh
    store (the day-file layout means no earlier phase guarantees it), and
    read_meta must tolerate a table-less file instead of crashing."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.trace_path = os.path.join(self.temp_dir.name, 'lsf', 'C', 'jobmine', 'trace.db')

    def test_write_meta_creates_schema_on_fresh_store(self):
        from jobmine_build import write_meta

        self.assertFalse(os.path.exists(self.trace_path))

        os.makedirs(os.path.dirname(self.trace_path), exist_ok=True)
        write_meta(self.trace_path, {'snapshot_done_20261105': 'stamp-1'})

        connection = sqlite3.connect(self.trace_path)

        try:
            self.assertEqual(
                dict(connection.execute('SELECT key, value FROM meta')),
                {'snapshot_done_20261105': 'stamp-1'})
        finally:
            connection.close()

    def test_read_meta_tolerates_tableless_file(self):
        from jobmine_build import read_meta, write_meta

        # A table-less trace.db (e.g. left behind by an old crash): reading
        # must return {} instead of raising, and the next write must recover
        os.makedirs(os.path.dirname(self.trace_path), exist_ok=True)
        open(self.trace_path, 'w').close()

        self.assertEqual(read_meta(self.trace_path), {})

        write_meta(self.trace_path, {'snapshot_retry_date': '20261106'})

        self.assertEqual(read_meta(self.trace_path), {'snapshot_retry_date': '20261106'})

    def test_write_meta_tolerates_corrupt_store(self):
        # read_meta already treats a corrupt trace.db as empty; the write side
        # must do the same instead of aborting the whole build (a bad stamp
        # only costs a repeat pass, never committed data).
        from jobmine_build import write_meta

        os.makedirs(os.path.dirname(self.trace_path), exist_ok=True)

        with open(self.trace_path, 'wb') as handle:
            handle.write(b'not a sqlite database' * 100)

        self.assertFalse(write_meta(self.trace_path, {'snapshot_retry_date': '20261106'}))


class BuildCleanupOrderTests(unittest.TestCase):
    """Retention must run even when an earlier phase raises: it is the phase
    that reclaims the space a full disk needs."""

    def setUp(self):
        import types

        import jobmine_build as build_module

        self.build_module = build_module
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        self.args = types.SimpleNamespace(force=False, profile='', no_cleanup=False,
                                          date='')
        self.config = types.SimpleNamespace()

    def test_retention_runs_when_report_raises(self):
        build = self.build_module

        with mock.patch.object(build, 'log'), \
                mock.patch.object(build, 'run_snapshot'), \
                mock.patch.object(build, 'run_mine', return_value=(None, False, False)), \
                mock.patch.object(build, 'run_refresh', return_value=True), \
                mock.patch.object(build, 'run_report', side_effect=OSError('disk full')), \
                mock.patch.object(build, 'run_auto_cleanup', return_value=True) as cleanup:
            code = build.build_phases(self.root, ['C'], ['20261105'],
                                      self.args, self.config)

        self.assertTrue(cleanup.called, 'retention must run even after report fails')
        self.assertEqual(code, 1, 'a lost report phase must fail the build')

    def _run_build(self, cleanup_returns=True):
        build = self.build_module

        with mock.patch.object(build, 'log'), \
                mock.patch.object(build, 'run_snapshot'), \
                mock.patch.object(build, 'run_mine', return_value=(None, False, False)), \
                mock.patch.object(build, 'run_refresh', return_value=True), \
                mock.patch.object(build, 'run_report'), \
                mock.patch.object(build, 'run_auto_cleanup',
                                  return_value=cleanup_returns) as cleanup:
            build.build_phases(self.root, ['C'], ['20261105'], self.args, self.config)

        return cleanup

    def test_cleanup_skipped_when_not_due(self):
        """Frequent builds must not each pay the full retention scan."""
        from engine import storage

        storage.mark_cleanup_done(self.root, 'C')
        cleanup = self._run_build()

        self.assertFalse(cleanup.called, 'a fresh marker must skip the retention pass')

    def test_manual_cleanup_records_marker(self):
        """The -c cron run must satisfy the interval, or the next build rescans
        right after it."""
        from engine import storage

        build = self.build_module
        args = self.args

        with mock.patch.object(build, 'log'), \
                mock.patch.object(build, 'core') as core_mock:
            core_mock.acquire_mine_lock.return_value = mock.MagicMock()
            core_mock.resolve_clusters.return_value = ['C']
            core_mock.profile_for.return_value = None
            core_mock.cmd_cleanup.return_value = 0

            code = build.cleanup(self.root, args, self.config)

        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(storage.last_cleanup_marker(self.root, 'C')),
                        'a successful manual cleanup must record its run')
        self.assertFalse(storage.cleanup_due(self.root, 'C'), 'the next build must not rescan')

    def test_manual_cleanup_failure_does_not_record(self):
        from engine import storage

        build = self.build_module

        with mock.patch.object(build, 'log'), \
                mock.patch.object(build, 'core') as core_mock:
            core_mock.acquire_mine_lock.return_value = mock.MagicMock()
            core_mock.resolve_clusters.return_value = ['C']
            core_mock.profile_for.return_value = None
            core_mock.cmd_cleanup.return_value = 1

            code = build.cleanup(self.root, self.args, self.config)

        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(storage.last_cleanup_marker(self.root, 'C')))

    def test_cleanup_runs_when_due(self):
        import time

        from engine import storage
        from engine.defaults import CLEANUP_INTERVAL_HOURS

        storage.mark_cleanup_done(self.root, 'C')
        marker = storage.last_cleanup_marker(self.root, 'C')
        # Anchor on the constant build_phases actually passes, not on the
        # cleanup_due default: the two are independent literals, and reading
        # the default would make this test go red for a correct build if the
        # constant is ever retuned.
        stale = time.time() - (CLEANUP_INTERVAL_HOURS + 1) * 3600
        os.utime(marker, (stale, stale))

        cleanup = self._run_build()

        self.assertTrue(cleanup.called, 'an expired marker must trigger retention')

    def test_cleanup_failure_is_not_recorded_by_build(self):
        """A retention that raised must leave the marker absent so the next
        build retries; only run_auto_cleanup returning True records the run."""
        build = self.build_module

        with mock.patch.object(build, 'log'), \
                mock.patch.object(build.core, 'apply_retention',
                                  side_effect=RuntimeError('nfs read failed')):
            succeeded = build.run_auto_cleanup(self.root, ['C'], self.args, self.config)

        self.assertFalse(succeeded, 'an exception must surface as a failed retention')

    def test_cleanup_due_treats_unreadable_marker_as_due(self):
        from engine import storage

        # A dangling symlink exists but stat() fails, which is the real
        # unreadable case; mocking os.path.getmtime would patch a shared
        # global that every caller in the process resolves through.
        os.makedirs(os.path.dirname(storage.last_cleanup_marker(self.root, 'C')), exist_ok=True)
        os.symlink(os.path.join(self.root, 'gone'), storage.last_cleanup_marker(self.root, 'C'))

        with self.assertRaises(OSError):
            os.path.getmtime(storage.last_cleanup_marker(self.root, 'C'))

        self.assertTrue(storage.cleanup_due(self.root, 'C'),
                        'an unreadable marker must fail open and clean')

    def test_cleanup_marker_written_only_on_success(self):
        from engine import storage

        self._run_build(cleanup_returns=False)
        self.assertFalse(os.path.exists(storage.last_cleanup_marker(self.root, 'C')),
                         'a failed retention must not be remembered as done')

        self._run_build(cleanup_returns=True)
        self.assertTrue(os.path.exists(storage.last_cleanup_marker(self.root, 'C')),
                        'a successful retention must record its run')

    def test_no_cleanup_flag_still_opts_out(self):
        from engine import storage

        self.args.no_cleanup = True
        cleanup = self._run_build()

        self.assertFalse(cleanup.called)
        self.assertFalse(os.path.exists(storage.last_cleanup_marker(self.root, 'C')))

    def test_marker_drops_before_report(self):
        # write_report skips whenever a build is marked running, so the
        # rebuild marker must be down before the report phase starts.
        from engine import storage

        build = self.build_module
        seen = {}

        def probe_report(*_args, **_kwargs):
            seen['report'] = storage.is_building(self.root, 'C')

        with mock.patch.object(build, 'log'), \
                mock.patch.object(build, 'run_snapshot'), \
                mock.patch.object(build, 'run_mine', return_value=(None, False, False)), \
                mock.patch.object(build, 'run_refresh', return_value=True), \
                mock.patch.object(build, 'run_report', side_effect=probe_report), \
                mock.patch.object(build, 'run_auto_cleanup', return_value=True):
            build.build_phases(self.root, ['C'], ['20261105'], self.args, self.config)

        self.assertFalse(seen.get('report'), 'marker must be down before report')


class LockFallbackContractTests(unittest.TestCase):
    """不变量：acquire_mine_lock 返回 False（flock 不可用）时，build/cleanup
    必须降级继续跑，而不是把 False 当文件句柄用（AttributeError 崩溃）。"""

    def setUp(self):
        import types

        import jobmine_build as build_module
        from engine import jobmine_core

        self.build_module = build_module
        self.jobmine_core = jobmine_core

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        self.args = types.SimpleNamespace(force=False, profile='', no_cleanup=True, days=1)
        self.config = types.SimpleNamespace()

    def test_build_survives_lock_fallback_false(self):
        with mock.patch.object(self.build_module.core, 'acquire_mine_lock', return_value=False), \
                mock.patch.object(self.build_module, 'build_phases', return_value=0):
            code = self.build_module.build(self.root, ['C'], ['20261105'], self.args,
                                           self.config)

        self.assertEqual(code, 0, 'lock 降级(False)时必须照常构建，不能崩溃')

    def test_cleanup_survives_lock_fallback_false(self):
        with mock.patch.object(self.build_module.core, 'acquire_mine_lock', return_value=False), \
                mock.patch.object(self.build_module.core, 'resolve_clusters', return_value=[]), \
                mock.patch.object(self.build_module.core, 'cmd_cleanup', return_value=0):
            code = self.build_module.cleanup(self.root, self.args, self.config)

        self.assertEqual(code, 0, 'lock 降级(False)时 cleanup 必须照常执行')


if __name__ == '__main__':
    unittest.main()
