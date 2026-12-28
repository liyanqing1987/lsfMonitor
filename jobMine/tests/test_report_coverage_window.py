# -*- coding: utf-8 -*-
################################
# File Name   : test_report_coverage_window.py
# Author      : liyanqing.1987
# Created On  : 2026-12-06
# Description : The root-cause coverage card must use a same-window denominator.
################################

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from engine import profile, report, storage  # noqa: E402


class CoverageWindowTests(unittest.TestCase):
    """已归因失败 / 失败作业 divided a 7-day case.db numerator by a 30-day
    flow_outcome denominator, understating coverage roughly 4x. The denominator
    now comes from flow_day over the root-cause window, so a failure inside the
    window counts and one outside it does not."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='jobmine_covwin_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.root, ignore_errors=True))

        flow_conn, global_conn, case_conn = storage.open_store(self.root, 'C')
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_day (flow_key, date, jobs, users, fails) VALUES (?, ?, ?, ?, ?)',
            [('cmd:sim', '20261201', 100, 3, 12),
             ('cmd:sim', '20261220', 100, 3, 90)])
        case_conn.execute(
            "INSERT OR REPLACE INTO root_cause (cluster, flow_key, category, jobs, evidence,"
            " sample_jobs, window_start, window_end, updated)"
            " VALUES ('C', 'cmd:sim', 'oom', 12, 'exit=137', '', '20261201', '20261201', '20261201')")
        flow_conn.commit()
        case_conn.commit()
        flow_conn.close()
        global_conn.close()
        case_conn.close()

    def _coverage_text(self):
        html = report.render(self.root, 'C', profile.Profile.load())
        marker = '已归因失败'

        return html[html.index(marker):html.index(marker) + 200]

    def test_coverage_uses_same_window_denominator(self):
        text = self._coverage_text()

        # 12 fails inside the window, 90 outside: coverage must be 12/12 = 100%,
        # not 12/(12+90) which is what the old cross-window denominator gave.
        self.assertIn('100.0%', text)
        self.assertIn('同窗口', text)

    def test_pct_handles_zero_denominator(self):
        self.assertNotIn('nan', report.pct(3, 0).lower())


if __name__ == '__main__':
    unittest.main()
