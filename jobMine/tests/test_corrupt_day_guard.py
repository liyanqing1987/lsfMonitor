# -*- coding: utf-8 -*-
################################
# File Name   : test_corrupt_day_guard.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : A corrupt per-day database must skip that day, never abort
#               the build, the cleanup pass, or a job lookup.
################################

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_PATH = os.path.dirname(JOBMINE_ROOT)
sys.path.insert(0, INSTALL_PATH)
sys.path.insert(0, JOBMINE_ROOT)

from engine import mine, scope_eval, storage  # noqa: E402


def build_store(base):
    """Create a store root with one healthy day and one corrupt day.

    The healthy day exists both as an upstream sampling database (job/) and
    as a mined trace day (jobmine/trace/); the corrupt day exists in both
    places with non-SQLite content.
    """

    root = base
    trace_dir = os.path.join(root, 'C', 'jobmine', 'trace')
    job_dir = os.path.join(root, 'C', 'job')
    os.makedirs(trace_dir, exist_ok=True)
    os.makedirs(job_dir, exist_ok=True)

    upstream_day = os.path.join(job_dir, '20261116.db')
    connection = sqlite3.connect(upstream_day)
    connection.execute('CREATE TABLE job (job TEXT, user TEXT, cwd TEXT, project TEXT,'
                       ' command TEXT, date TEXT)')
    connection.execute("INSERT INTO job VALUES ('42', 'u1', '/ic/proj/a/x', 'a',"
                       " 'make all', '20261116')")
    connection.commit()
    connection.close()

    good_day = os.path.join(trace_dir, '20261116.db')
    connection = sqlite3.connect(good_day)
    connection.execute('CREATE TABLE job (job TEXT, user TEXT, cwd TEXT, project TEXT,'
                       ' command TEXT, date TEXT)')
    connection.execute("INSERT INTO job VALUES ('42', 'u1', '/ic/proj/a/x', 'a',"
                       " 'make all', '20261116')")
    connection.commit()
    connection.close()

    with open(os.path.join(trace_dir, '20261117.db'), 'wb') as handle:
        handle.write(b'this is not a sqlite database\n' * 8)

    with open(os.path.join(job_dir, '20261117.db'), 'wb') as handle:
        handle.write(b'this is not a sqlite database\n' * 8)

    return root


class ScopeRecordsCorruptDayTests(unittest.TestCase):
    """mine.scope_records must skip a corrupt sampling day (F4301)."""

    def test_corrupt_upstream_day_is_skipped(self):
        with tempfile.TemporaryDirectory() as base:
            root = build_store(base)
            records = list(mine.scope_records(root, 'C', ['20261117', '20261116'], None))

            self.assertEqual(records, [('u1', '/ic/proj/a/x', 'a')])

    def test_corrupt_trace_day_is_skipped(self):
        with tempfile.TemporaryDirectory() as base:
            root = build_store(base)
            records = list(mine.scope_records(root, 'C', ['20261117', '20261116'],
                                               read_l0=lambda record: record))

            self.assertEqual(records, [('u1', '/ic/proj/a/x', 'a')])


class IterRecordsCorruptDayTests(unittest.TestCase):
    """scope_eval.iter_records must skip a corrupt sampling day (F4301)."""

    def test_corrupt_upstream_day_is_skipped(self):
        with tempfile.TemporaryDirectory() as base:
            root = build_store(base)
            items = list(scope_eval.iter_records(root, 'C', ['20261117', '20261116'], 100))

            self.assertEqual(len(items), 1)
            self.assertEqual(items[0][0], '20261116')
            self.assertEqual(items[0][1]['user'], 'u1')


class CleanupCorruptDayTests(unittest.TestCase):
    """storage.cleanup must keep going past a corrupt retained day (F4302)."""

    def test_cleanup_survives_corrupt_retained_day(self):
        with tempfile.TemporaryDirectory() as base:
            root = build_store(base)
            targets = storage.cleanup_targets(root, 'C')
            # Keep the healthy day inside the retention window so the corrupt
            # day is visited by the per-day snapshot/param pass.
            summary = storage.cleanup(targets, {'job': 30, 'snapshot': 30,
                                                'flow': 0, 'case': 0})

            # The corrupt day is skipped with a warning; the healthy day's
            # snapshot-row cleanup still runs, so the pass returns a summary.
            self.assertIsInstance(summary, dict)
            self.assertIn('snapshot_rows', summary)

    def test_cleanup_survives_unopenable_retained_db(self):
        # A retained db that exists but cannot be opened (permissions, NFS
        # stale) must not abort the whole cleanup: the connect itself is
        # outside the row-retention try otherwise, and every later phase —
        # expired day files, reclaim — is skipped (F10227).
        with tempfile.TemporaryDirectory() as base:
            root = build_store(base)
            store = os.path.join(root, 'C', 'jobmine')
            connection = storage.connect(os.path.join(store, 'flow.db'), storage.FLOW_SCHEMA)
            connection.close()
            targets = storage.cleanup_targets(root, 'C')

            with mock.patch.object(storage, 'connect_rw',
                                   side_effect=sqlite3.OperationalError('unable to open')):
                summary = storage.cleanup(targets, {'job': 30, 'snapshot': 30,
                                                    'flow': 30, 'case': 30, 'pending': 30})

            # The unopenable db is reported, and the day-file pass still ran.
            self.assertIsInstance(summary, dict)
            self.assertIn('job_days', summary)


class FindJobDateCorruptDayTests(unittest.TestCase):
    """storage.find_job_date must read a corrupt day as 'not here' (F4303)."""

    def test_corrupt_newer_day_does_not_block_older_job(self):
        with tempfile.TemporaryDirectory() as base:
            root = build_store(base)

            self.assertEqual(storage.find_job_date(root, 'C', '42'), '20261116')

    def test_unknown_job_returns_empty(self):
        with tempfile.TemporaryDirectory() as base:
            root = build_store(base)

            self.assertEqual(storage.find_job_date(root, 'C', 'missing'), '')


if __name__ == '__main__':
    unittest.main()
