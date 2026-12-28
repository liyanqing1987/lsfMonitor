# -*- coding: utf-8 -*-
################################
# File Name   : test_db_jobs_rowid_window.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : cmd_db_jobs uses a rowid window on the unfiltered path (full
#               scan took 6.3s vs 0.17s on a 562k-row day db over NFS)
################################

import argparse
import atexit
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

sys.path.insert(0, TESTS_DIR)
sys.path.insert(0, REPO_ROOT)

from support import make_install_tree  # noqa: E402

_install_root = tempfile.mkdtemp(prefix='lsfmon_rowid_window_')
INSTALL_DIR, _, DB_DIR = make_install_tree(_install_root)
_env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')


def _cleanup_install_root():
    import shutil

    shutil.rmtree(_install_root, ignore_errors=True)

    if _env_backup is None:
        os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
    else:
        os.environ['LSFMONITOR_INSTALL_PATH'] = _env_backup


atexit.register(_cleanup_install_root)
sys.path.insert(0, INSTALL_DIR)
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from bin import bmonitor_cli  # noqa: E402


def build_day_db(path, rows):
    """Create a job/<date>.db with the columns cmd_db_jobs selects."""
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE job (job TEXT PRIMARY KEY, status TEXT, user TEXT, queue TEXT)')
    conn.executemany('INSERT INTO job (job, status, user, queue) VALUES (?, ?, ?, ?)', rows)
    conn.commit()
    conn.close()


class CmdDbJobsWindowTests(unittest.TestCase):
    """Drive cmd_db_jobs end-to-end against a temp job/ dir."""

    def setUp(self):
        self.job_dir = tempfile.mkdtemp(prefix='lsfmon_jobdbs_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.job_dir, ignore_errors=True))
        self._orig_resolve = bmonitor_cli._resolve_lsf_db_root
        bmonitor_cli._resolve_lsf_db_root = lambda: (self.job_dir, 'TEST')

    def tearDown(self):
        bmonitor_cli._resolve_lsf_db_root = self._orig_resolve

    def _make_day(self, date, count, user='u', status='DONE'):
        os.makedirs(os.path.join(self.job_dir, 'job'), exist_ok=True)
        rows = [(str(i), status, user, 'q') for i in range(1, count + 1)]
        path = os.path.join(self.job_dir, 'job', date + '.db')
        build_day_db(path, rows)

    def _run(self, envelope=False, capture_sql=False, date_list=None, **kwargs):
        defaults = {'date': None, 'days': 1, 'user': '', 'queue': '', 'status': None,
                    'exit_code': None, 'limit': 0}
        defaults.update(kwargs)
        args = argparse.Namespace(**defaults)
        buffer = io.StringIO()
        captured = []
        orig_envelope = bmonitor_cli._OUTPUT_OPTIONS['envelope']
        orig_truncation = dict(bmonitor_cli._OUTPUT_TRUNCATION)
        orig_date_range = bmonitor_cli._date_range

        def recording_connect(db_file):
            conn = orig_connect_read(db_file)

            # Capture the SQL of the job-table read itself, not the helper that
            # happens to issue it: the window path was changed to run the
            # SELECT directly so a read failure can be told apart from an
            # empty day, and pinning get_sql_table_data would couple this test
            # to that implementation detail.
            if conn:
                conn.set_trace_callback(
                    lambda sql: captured.append(sql) if "FROM 'job'" in sql else None)

            return conn

        orig_connect_read = bmonitor_cli._connect_read

        bmonitor_cli._OUTPUT_OPTIONS['envelope'] = envelope
        bmonitor_cli._OUTPUT_TRUNCATION['source_truncated'] = False
        bmonitor_cli._OUTPUT_TRUNCATION['downsample'] = None

        if date_list is not None:
            bmonitor_cli._date_range = lambda _days: (0, 0, list(date_list))

        patches = []

        if capture_sql:
            patches.append(mock.patch.object(bmonitor_cli, '_connect_read',
                                             side_effect=recording_connect))

        try:
            with contextlib.ExitStack() as stack:
                for item in patches:
                    stack.enter_context(item)

                with contextlib.redirect_stdout(buffer):
                    try:
                        bmonitor_cli.cmd_db_jobs(args)
                    except SystemExit:
                        pass
        finally:
            bmonitor_cli._OUTPUT_OPTIONS['envelope'] = orig_envelope
            bmonitor_cli._OUTPUT_TRUNCATION.update(orig_truncation)
            bmonitor_cli._date_range = orig_date_range

        payload = json.loads(buffer.getvalue())

        if capture_sql:
            return (payload, captured)

        return payload

    def test_unfiltered_returns_newest_rows_first(self):
        # 200 rows in one day; limit 10 must yield the 10 NEWEST, descending.
        # Dropping the Python-side reverse() makes this fail (rows come back
        # ascending from the rowid window).
        self._make_day('20260101', 200)
        payload = self._run(date='20260101', limit=5)

        self.assertEqual(payload['count'], 5)
        self.assertEqual([row['job'] for row in payload['jobs']],
                         ['200', '199', '198', '197', '196'])

    def test_unfiltered_caps_at_default_window(self):
        self._make_day('20260101', 6000)
        payload = self._run(date='20260101')

        # Default safety cap is 5000/day
        self.assertEqual(payload['count'], 5000)
        self.assertEqual(payload['jobs'][0]['job'], '6000')
        self.assertEqual(payload['jobs'][-1]['job'], '1001')

    def test_cap_marks_source_truncated(self):
        # The cap must be declared, not silently applied: with envelope on, a
        # day over 5000 rows must set source_truncated. Dropping the
        # _mark_source_truncated() call in the per-date cap branch fails here.
        self._make_day('20260101', 6000)
        payload = self._run(date='20260101', envelope=True)

        self.assertTrue(payload['source_truncated'])
        self.assertEqual(payload['data']['count'], 5000)

    def test_unfiltered_uses_rowid_window_not_order_by(self):
        # Pins the performance fix itself: the unfiltered path must issue a
        # rowid range (primary-key seek, 0.17s) and must NOT fall back to
        # ORDER BY ... LIMIT (full scan + sort, 6.3s on a 562k-row day db).
        self._make_day('20260101', 10)
        (_payload, captured) = self._run(date='20260101', capture_sql=True)

        self.assertEqual(len(captured), 1)
        self.assertIn('rowid >', captured[0])
        # Narrow on purpose: a bare "ORDER BY" ban would also block the
        # cheap "ORDER BY rowid ASC" form; only the full-scan DESC/LIMIT
        # regression must be rejected here.
        self.assertNotIn('ORDER BY rowid DESC LIMIT', captured[0])

    def test_filtered_path_never_issues_order_by_desc(self):
        # The filtered branch used to issue "ORDER BY rowid DESC LIMIT N", a
        # backwards B-tree walk measured at 338s for a 0.19%-selective filter
        # on an 840k-row day db over NFS. Both replacements scan forward, so
        # no statement executed by cmd_db_jobs may contain that clause. With
        # no user/ side db present every day takes the ASC+deque fallback.
        self._make_day('20260101', 10)
        issued = []
        orig_connect = bmonitor_cli._connect_read

        class RecordingConn:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, *args):
                issued.append(sql)

                return self._conn.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(self._conn, name)

        bmonitor_cli._connect_read = lambda path: (RecordingConn(conn) if (conn := orig_connect(path)) else conn)
        self.addCleanup(lambda: setattr(bmonitor_cli, '_connect_read', orig_connect))

        self._run(date='20260101', status='DONE')

        self.assertTrue(issued, 'cmd_db_jobs issued no statements at all')

        for sql in issued:
            self.assertNotIn('ORDER BY rowid DESC', sql)

    def test_small_day_returns_all_rows(self):
        self._make_day('20260102', 7)
        payload = self._run(date='20260102')

        self.assertEqual(payload['count'], 7)
        self.assertEqual(payload['jobs'][0]['job'], '7')
        self.assertEqual(payload['jobs'][-1]['job'], '1')

    def test_filtered_path_still_newest_first(self):
        # The filtered branch keeps the original ORDER BY SQL; guard that the
        # window change did not silently alter it
        self._make_day('20260103', 100, status='EXIT')
        payload = self._run(date='20260103', status='EXIT', limit=3)

        self.assertEqual(payload['count'], 3)
        self.assertEqual([row['job'] for row in payload['jobs']], ['100', '99', '98'])

    def test_multi_day_merges_newest_day_first(self):
        # Pin the date list instead of reading the wall clock twice: the test
        # would otherwise fail if it straddled local midnight (date.today()
        # here vs datetime.now() inside _date_range).
        older_name = '20260103'
        newer_name = '20260104'
        self._make_day(older_name, 5)
        self._make_day(newer_name, 5)
        payload = self._run(days=2, limit=6, date_list=[older_name, newer_name])

        # Cross-day: newest day first, each day internally newest-first
        self.assertEqual([row['finished_date'] for row in payload['jobs']],
                         [newer_name] * 5 + [older_name])
        self.assertEqual(payload['jobs'][0]['job'], '5')

    def test_empty_day_returns_nothing(self):
        self._make_day('20260106', 0)
        payload = self._run(date='20260106')

        self.assertEqual(payload['count'], 0)


if __name__ == '__main__':
    unittest.main()
