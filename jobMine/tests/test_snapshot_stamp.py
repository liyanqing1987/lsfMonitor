# -*- coding: utf-8 -*-
################################
# File Name   : test_snapshot_stamp.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : run_snapshot must only mark a day done after a complete
#               capture.
################################

import collections
import contextlib
import datetime
import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import snapshot, storage  # noqa: E402


def load_build_module():
    """Import bin/jobmine_build.py without relying on sys.path ordering."""

    spec = importlib.util.spec_from_file_location(
        'jobmine_build_snapshot', os.path.join(JOBMINE_ROOT, 'bin', 'jobmine_build.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class SnapshotStampTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        self.cluster = 'C'
        self.build = load_build_module()
        fixed_today = datetime.date.today()

        class FixedDate(datetime.date):
            @classmethod
            def today(cls):
                return fixed_today

        fake_datetime = types.SimpleNamespace(date=FixedDate, datetime=datetime.datetime,
                                              timedelta=datetime.timedelta)
        patcher = mock.patch.object(self.build, 'datetime', fake_datetime)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.today = fixed_today.strftime('%Y%m%d')
        # Yesterday stays inside the retry window: only the done marker can
        # make a later run skip it.
        self.date = (fixed_today - datetime.timedelta(days=1)).strftime('%Y%m%d')
        self.trace_path = os.path.join(storage.store_dir(self.root, self.cluster), 'trace.db')
        self.profile = types.SimpleNamespace(snapshot_retry_days=3)
        job_dir = os.path.join(self.root, self.cluster, 'job')
        os.makedirs(job_dir, exist_ok=True)
        open(os.path.join(job_dir, f'{self.date}.db'), 'w').close()
        patcher = mock.patch.object(self.build.core, 'profile_for', return_value=self.profile)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_snapshot(self):
        args = types.SimpleNamespace()
        output, error = io.StringIO(), io.StringIO()

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            self.build.run_snapshot(self.root, [self.cluster], [self.date], args)

        return output.getvalue()

    def meta(self):
        return self.build.read_meta(self.trace_path)

    def done_key(self):
        return f'snapshot_done_{self.date}'

    def test_timeout_then_ok_then_skipped(self):
        counters = [collections.Counter(timeout=1), collections.Counter(ok=1),
                    collections.Counter(ok=1)]
        stamp = self.build.snapshot_stamp(self.root, self.cluster, self.date, self.profile)

        with mock.patch.object(self.build.snapshot, 'snapshot_cluster',
                               side_effect=counters) as snapshot_mock:
            self.run_snapshot()
            # An incomplete capture must be retried: no done marker.
            self.assertNotIn(self.done_key(), self.meta())

            self.run_snapshot()
            self.assertEqual(self.meta().get(self.done_key()), stamp)
            self.assertEqual(snapshot_mock.call_count, 2)

            # snapshot_day_done also requires the artifact directory on disk:
            # with the marker but no directory, the day must be retried.
            self.run_snapshot()
            self.assertEqual(snapshot_mock.call_count, 3)

            os.makedirs(os.path.join(storage.store_dir(self.root, self.cluster),
                                     'snapshot', self.date), exist_ok=True)
            self.run_snapshot()

        self.assertEqual(snapshot_mock.call_count, 3)

    def test_error_group_does_not_mark_done(self):
        with mock.patch.object(self.build.snapshot, 'snapshot_cluster',
                               return_value=collections.Counter(error=1)):
            self.run_snapshot()

        self.assertNotIn(self.done_key(), self.meta())

    def test_unreadable_cwd_still_marks_done(self):
        # An unreadable cwd is a static cause, not a transient fault: the day
        # got its data elsewhere, so it must be marked done or every later run
        # re-walks the whole day for nothing.
        with mock.patch.object(self.build.snapshot, 'snapshot_cluster',
                               return_value=collections.Counter(too_big=1, ok=2)):
            self.run_snapshot()

        self.assertIn(self.done_key(), self.meta())

    def test_stats_print_in_fixed_order(self):
        ordered = collections.Counter()
        ordered.update({'timeout': 2, 'ok': 5, 'find_reused': 1, 'already': 3})

        self.assertEqual(self.build.format_stats(ordered),
                         {'already': 3, 'ok': 5, 'find_reused': 1, 'timeout': 2})

    def test_unknown_stats_key_appended_alphabetically(self):
        stats = collections.Counter(zzz=1, ok=2, aaa=3)

        self.assertEqual(list(self.build.format_stats(stats)), ['ok', 'aaa', 'zzz'])

    def test_incomplete_day_still_prints_counters(self):
        stats = collections.Counter(timeout=4, ok=7)

        with mock.patch.object(self.build.snapshot, 'snapshot_cluster', return_value=stats):
            output = self.run_snapshot()

        self.assertIn("'ok': 7", output)
        self.assertIn('incomplete (timeout=4)', output)
        self.assertNotIn(self.done_key(), self.meta())

    def test_clean_run_marks_done(self):
        stamp = self.build.snapshot_stamp(self.root, self.cluster, self.date, self.profile)

        with mock.patch.object(self.build.snapshot, 'snapshot_cluster',
                               return_value=collections.Counter(ok=2)) as snapshot_mock:
            self.run_snapshot()

        self.assertEqual(snapshot_mock.call_count, 1)
        self.assertEqual(self.meta().get(self.done_key()), stamp)

    def test_scan_budget_change_invalidates_the_day_stamp(self):
        # The walk budget decides the recorded found list: raising it is the
        # documented way to recover a cwd a bounded walk gave up on. Both the
        # day stamp and the find stamp must follow the key, or the retry reads
        # the same truncated cache and reports find_reused instead.
        db_path = os.path.join(self.root, self.cluster, 'job', f'{self.date}.db')

        def with_budget(value):
            # A real Profile reads both stamps from manual_data and walks from
            # the attribute; the fixture has to carry the same key in both.
            return types.SimpleNamespace(
                data={'snapshot_scan_max_entries': value, 'snapshot_retry_days': 3},
                snapshot_scan_max_entries=value, snapshot_retry_days=3)

        profile_low = with_budget(20000)
        profile_high = with_budget(500000)
        stamp_before = self.build.snapshot_stamp(self.root, self.cluster,
                                                 self.date, profile_low)
        find_before = snapshot.find_stamp(db_path, profile_low)
        stamp_after = self.build.snapshot_stamp(self.root, self.cluster,
                                                self.date, profile_high)
        find_after = snapshot.find_stamp(db_path, profile_high)

        self.assertNotEqual(stamp_before, stamp_after,
                            '调大扫描预算必须让该日重新可见，否则 done 标记永远跳过它')
        self.assertNotEqual(find_before, find_after,
                            '调大扫描预算必须让持久化的截断 found 列表失效')


if __name__ == '__main__':
    unittest.main()
