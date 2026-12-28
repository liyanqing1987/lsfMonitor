# -*- coding: utf-8 -*-
################################
# File Name   : test_db_jobs_user_side_db.py
# Author      : liyanqing.1987
# Created On  : 2026-11-18
# Description : cmd_db_jobs reads filtered history from the user/<date>.db
#               side tables (per-user partition written by `bsample -u`) and
#               only falls back to scanning job/<date>.db when that partition
#               cannot answer. Every fallback must produce the same rows as
#               the scan, so these tests pin both the fast path and each
#               fallback trigger.
################################

import argparse
import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

sys.path.insert(0, TESTS_DIR)
sys.path.insert(0, REPO_ROOT)

from support import make_install_tree  # noqa: E402

_install_root = tempfile.mkdtemp(prefix='lsfmon_user_side_')
INSTALL_DIR, _, _DB_DIR = make_install_tree(_install_root)
sys.path.insert(0, INSTALL_DIR)
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from bin import bmonitor_cli  # noqa: E402

# Columns bsample writes into each user_<name> table
USER_TABLE_COLUMNS = ('job', 'status', 'queue', 'project', 'rusage_mem', 'max_mem')


def _cleanup_install_root():
    shutil.rmtree(_install_root, ignore_errors=True)


import atexit  # noqa: E402

atexit.register(_cleanup_install_root)


def build_job_db(path, rows):
    """Create job/<date>.db. rows: (job, user, queue, status[, started_on])."""
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE job (job TEXT PRIMARY KEY, user TEXT, queue TEXT, status TEXT, '
                 'started_on TEXT)')
    conn.executemany(
        'INSERT INTO job (job, user, queue, status, started_on) VALUES (?, ?, ?, ?, ?)',
        [tuple(row) + ('cmp01',) * (5 - len(row)) for row in rows])
    conn.commit()
    conn.close()


def build_user_db(path, per_user_rows):
    """Create user/<date>.db. per_user_rows: {user: [(job, status, queue, project)]}."""
    conn = sqlite3.connect(path)

    for user, rows in per_user_rows.items():
        table = 'user_' + user
        conn.execute(f'CREATE TABLE "{table}" (job TEXT PRIMARY KEY, status TEXT, queue TEXT, '
                     'project TEXT, rusage_mem TEXT, max_mem TEXT)')
        conn.executemany(f'INSERT INTO "{table}" VALUES (?, ?, ?, ?, ?, ?)',
                         [(job, status, queue, project, '1024.0', '512.0')
                          for (job, status, queue, project) in rows])

    conn.commit()
    conn.close()


class UserSideDbTests(unittest.TestCase):
    """Drive cmd_db_jobs against a temp cluster root holding job/ and user/."""

    def setUp(self):
        self.db_root = tempfile.mkdtemp(prefix='lsfmon_side_')
        self.addCleanup(lambda: shutil.rmtree(self.db_root, ignore_errors=True))
        os.makedirs(os.path.join(self.db_root, 'job'))
        os.makedirs(os.path.join(self.db_root, 'user'))
        self._orig_resolve = bmonitor_cli._resolve_lsf_db_root
        bmonitor_cli._resolve_lsf_db_root = lambda: (self.db_root, 'TEST')
        self.addCleanup(self._restore_resolve)

    def _restore_resolve(self):
        bmonitor_cli._resolve_lsf_db_root = self._orig_resolve

    def _make_day(self, date, job_rows, per_user_rows=None, user_db_mtime=None):
        """Write one day's job db and (optionally) its user side db."""
        job_path = os.path.join(self.db_root, 'job', date + '.db')
        build_job_db(job_path, job_rows)

        if per_user_rows is not None:
            user_path = os.path.join(self.db_root, 'user', date + '.db')
            build_user_db(user_path, per_user_rows)

            if user_db_mtime is not None:
                os.utime(user_path, (user_db_mtime, user_db_mtime))

        return job_path

    def _run(self, **kwargs):
        defaults = {'date': None, 'days': 1, 'user': '', 'queue': '', 'status': None,
                    'exit_code': None, 'limit': 0, 'project': '', 'host': ''}
        defaults.update(kwargs)
        buffer = io.StringIO()
        orig_truncation = dict(bmonitor_cli._OUTPUT_TRUNCATION)
        bmonitor_cli._OUTPUT_TRUNCATION['source_truncated'] = False

        try:
            with contextlib.redirect_stdout(buffer):
                bmonitor_cli.cmd_db_jobs(argparse.Namespace(**defaults))
        finally:
            bmonitor_cli._OUTPUT_TRUNCATION.update(orig_truncation)

        return json.loads(buffer.getvalue())

    def _jobs(self, **kwargs):
        return [row['job'] for row in self._run(**kwargs)['jobs']]

    def _jobs_proving_side_path(self, **kwargs):
        """Same as _jobs, but assert the side path actually ran.

        Without this the "fast path equals scan" tests would still pass if the
        side path silently fell back — they would just be comparing the scan to
        itself. Both helpers it depends on are recorded.
        """
        calls = []
        orig_query = bmonitor_cli._query_user_db_ids
        orig_fetch = bmonitor_cli._fetch_jobs_by_ids

        def record_query(*args, **kw):
            calls.append('query')

            return orig_query(*args, **kw)

        def record_fetch(*args, **kw):
            calls.append('fetch')

            return orig_fetch(*args, **kw)

        bmonitor_cli._query_user_db_ids = record_query
        bmonitor_cli._fetch_jobs_by_ids = record_fetch

        try:
            result = self._jobs(**kwargs)
        finally:
            bmonitor_cli._query_user_db_ids = orig_query
            bmonitor_cli._fetch_jobs_by_ids = orig_fetch

        self.assertIn('query', calls, 'side db id lookup never ran')
        self.assertIn('fetch', calls, 'side path never fetched rows by id')

        return result

    def _force_scan(self, **kwargs):
        """Same query with the side path disabled — the fallback result."""
        orig = bmonitor_cli._user_db_is_fresh
        bmonitor_cli._user_db_is_fresh = lambda *a, **k: False

        try:
            return self._jobs(**kwargs)
        finally:
            bmonitor_cli._user_db_is_fresh = orig

    # --- the fast path must agree with the scan -------------------------

    def test_user_filter_matches_scan(self):
        # The side path answers from user_<name>; it must return exactly what
        # a job-table scan would, in the same newest-first order.
        rows = [(str(i), 'alice' if i % 2 else 'bob', 'q1', 'DONE') for i in range(1, 41)]
        per_user = {'alice': [(str(i), 'DONE', 'q1', 'p') for i in range(1, 41, 2)],
                    'bob': [(str(i), 'DONE', 'q1', 'p') for i in range(2, 41, 2)]}
        self._make_day('20260101', rows, per_user)

        self.assertEqual(self._jobs_proving_side_path(date='20260101', user='alice'),
                         self._force_scan(date='20260101', user='alice'))
        self.assertEqual(self._jobs_proving_side_path(date='20260101', user='bob'),
                         self._force_scan(date='20260101', user='bob'))

    def test_queue_filter_matches_scan(self):
        rows = [(str(i), 'alice', 'q1' if i <= 20 else 'q2', 'DONE') for i in range(1, 41)]
        per_user = {'alice': [(str(i), 'DONE', 'q1' if i <= 20 else 'q2', 'p')
                              for i in range(1, 41)]}
        self._make_day('20260101', rows, per_user)

        self.assertEqual(self._jobs_proving_side_path(date='20260101', queue='q1'),
                         self._force_scan(date='20260101', queue='q1'))

    def test_status_filter_matches_scan(self):
        rows = [(str(i), 'alice', 'q1', 'EXIT' if i % 3 == 0 else 'DONE') for i in range(1, 31)]
        per_user = {'alice': [(str(i), 'EXIT' if i % 3 == 0 else 'DONE', 'q1', 'p')
                              for i in range(1, 31)]}
        self._make_day('20260101', rows, per_user)

        self.assertEqual(self._jobs_proving_side_path(date='20260101', status='EXIT'),
                         self._force_scan(date='20260101', status='EXIT'))

    def test_side_path_respects_limit_newest_first(self):
        # --limit keeps the newest rows; both paths must agree on which ones
        rows = [(str(i), 'alice', 'q1', 'DONE') for i in range(1, 51)]
        per_user = {'alice': [(str(i), 'DONE', 'q1', 'p') for i in range(1, 51)]}
        self._make_day('20260101', rows, per_user)

        self.assertEqual(self._jobs_proving_side_path(date='20260101', user='alice', limit=5),
                         ['50', '49', '48', '47', '46'])

    # --- every fallback trigger ----------------------------------------

    def test_missing_user_db_falls_back(self):
        # Clusters without `bsample -u` have no user/ tree at all
        rows = [(str(i), 'alice', 'q1', 'DONE') for i in range(1, 11)]
        self._make_day('20260101', rows, per_user_rows=None)

        self.assertEqual(len(self._jobs(date='20260101', user='alice')), 10)

    def test_today_always_falls_back(self):
        # bsample -u runs 4x/day, so today's side db trails the job db
        today = '20260101'
        rows = [(str(i), 'alice', 'q1', 'DONE') for i in range(1, 11)]
        per_user = {'alice': [(str(i), 'DONE', 'q1', 'p') for i in range(1, 6)]}
        self._make_day(today, rows, per_user)

        import datetime as real_datetime

        orig_datetime = bmonitor_cli.datetime

        class _FrozenDatetime(real_datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime.datetime.strptime(today, '%Y%m%d')

        class _FrozenModule:
            datetime = _FrozenDatetime

        bmonitor_cli.datetime = _FrozenModule

        try:
            # Today's side db only has 5 of the 10 jobs; the scan must win
            self.assertEqual(len(self._jobs(date=today, user='alice')), 10)
        finally:
            bmonitor_cli.datetime = orig_datetime

    def test_stale_user_db_falls_back(self):
        # user/<date>.db older than job/<date>.db means -u is behind
        rows = [(str(i), 'alice', 'q1', 'DONE') for i in range(1, 11)]
        per_user = {'alice': [(str(i), 'DONE', 'q1', 'p') for i in range(1, 6)]}
        job_path = self._make_day('20260101', rows, per_user, user_db_mtime=1000.0)
        os.utime(job_path, (5000.0, 5000.0))

        self.assertEqual(len(self._jobs(date='20260101', user='alice')), 10)

    def test_empty_side_result_is_confirmed_against_job_db(self):
        # The side db says "no match"; when it is short of the job db the
        # empty answer must not be trusted, and the scan result wins.
        rows = [(str(i), 'alice', 'q1', 'DONE') for i in range(1, 11)]
        per_user = {'bob': [('99', 'DONE', 'q1', 'p')]}
        self._make_day('20260101', rows, per_user)

        self.assertEqual(len(self._jobs(date='20260101', user='alice')), 10)

    def test_host_filter_never_uses_side_db(self):
        # started_on is not in the user side table: the side path must not be
        # attempted, so the query stays on the job table. Both a matching and a
        # non-matching substring must reflect started_on, which the side db
        # could not have answered.
        rows = [(str(i), 'alice', 'q1', 'DONE') for i in range(1, 6)]
        per_user = {'alice': [(str(i), 'DONE', 'q1', 'p') for i in range(1, 6)]}
        self._make_day('20260101', rows, per_user)

        self.assertEqual(len(self._jobs(date='20260101', user='alice', host='cmp01')), 5)
        self.assertEqual(len(self._jobs(date='20260101', user='alice', host='nomatch')), 0)


if __name__ == '__main__':
    unittest.main()
