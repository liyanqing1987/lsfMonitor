# -*- coding: utf-8 -*-
################################
# File Name   : test_stats_partial_corrupt_day.py
# Author      : liyanqing.1987
# Created On  : 2026-11-25
# Description : A day that raises mid-iteration (half-copied file) must not
#               contribute its already-yielded partial rows: "skipped" must
#               mean zero rows of that day participate in the rebuild.
################################

import contextlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import profile, stats, storage  # noqa: E402


def write_day(root, date, rows_list):
    """Create one healthy trace day database holding ``rows_list``."""

    day_conn = storage.open_trace_day(root, 'C', date)
    day_conn.executemany(
        "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
        " exit_code, rusage_mem, max_mem, cpu_seconds, started_time, finished_time,"
        " outcome) VALUES (?, 'C', ?, 'u', 'p', 'q', ?, '/x', '', '1000', '500', '10',"
        " 'Mon Oct 25 10:00:00', 'Mon Oct 25 10:01:00', 'success')",
        [(job, date, command) for job, command in rows_list])
    day_conn.commit()
    day_conn.close()


class PartialCorruptDayTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name

    def test_partial_day_rows_are_dropped(self):
        # Day 1 healthy with 3 rows; day 2 yields 2 rows then raises.
        write_day(self.root, '20261024',
                  [(f'j{index}', 'make all') for index in range(3)])
        write_day(self.root, '20261025',
                  [(f'k{index}', 'make all') for index in range(3)])

        real_iter = storage.iter_day_rows

        def half_broken_iter(root, cluster, dates_list, query, parameters=(), label='jobmine',
                             skipped_dates=None):
            if '20261025' in dates_list:
                # Emit the first two rows, then fail mid-iteration exactly like
                # a half-copied sqlite file — and swallow the error the same way
                # the real iter_day_rows does (record the date in
                # skipped_dates, never re-raise): callers cannot rely on the
                # exception, only on skipped_dates.
                emitted = []

                for row in real_iter(root, cluster, ['20261025'], query, parameters,
                                     label=label, skipped_dates=None):
                    emitted.append(row)

                    if len(emitted) == 2:
                        break

                if skipped_dates is not None:
                    skipped_dates.add('20261025')

                yield from emitted

            yield from real_iter(root, cluster, dates_list, query, parameters,
                                 label=label, skipped_dates=skipped_dates)

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            with unittest.mock.patch.object(storage, 'iter_day_rows', half_broken_iter):
                result = stats.rebuild(self.root, 'C', profile.Profile.load(),
                                       window_days=30, end_date='20261025')

        self.assertEqual(result['end'], '20261025')

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            # The healthy day lands in full; the partial day contributes zero
            # rows anywhere — "skipped" means the day is fully excluded.
            day_rows = {row[0]: row[1] for row in flow_conn.execute(
                'SELECT date, SUM(jobs) FROM flow_day GROUP BY date')}
            queue_jobs = sum(row[0] for row in flow_conn.execute(
                'SELECT jobs FROM queue_stat'))
        finally:
            flow_conn.close()

        self.assertEqual(day_rows.get('20261024'), 3)
        self.assertNotIn('20261025', day_rows,
                         '半截损坏天的残行必须被整体丢弃，不得混入 flow_day')
        self.assertEqual(queue_jobs, 3,
                         'queue/runtime 口径也必须是"该天零行参与"')


if __name__ == '__main__':
    unittest.main()
