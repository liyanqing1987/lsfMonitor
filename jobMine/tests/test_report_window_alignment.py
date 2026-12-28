# -*- coding: utf-8 -*-
################################
# File Name   : test_report_window_alignment.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : Report homepage failure ratios must use one window: the L0
#               total is clipped to stats_window_days, matching flow_outcome
#               (F4008). End-to-end through report.render().
################################

import datetime
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)

from jobMine.engine import report, storage  # noqa: E402


class ReportWindowAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='jobmine_window_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.root, ignore_errors=True))
        storage.ensure_schema(self.root, 'C', migrate=False)
        base = storage.store_dir(self.root, 'C')
        flow_conn, trace_conn, case_conn = storage.open_store(self.root, 'C')

        # 200 mined days x 100 jobs; window = 30 days
        base_date = datetime.date(2025, 6, 1)
        meta = {'stats_window_days': '30'}

        for i in range(200):
            date = (base_date + datetime.timedelta(days=i)).strftime('%Y%m%d')
            meta['jobs_' + date] = '100'

        meta['stats_start'] = (base_date + datetime.timedelta(days=169)).strftime('%Y%m%d')
        meta['stats_end'] = (base_date + datetime.timedelta(days=199)).strftime('%Y%m%d')

        storage.set_meta(trace_conn, {k: v for k, v in meta.items() if k != 'stats_window_days'})
        # stats_window_days lives in flow.db (written by stats.rebuild), NOT
        # in trace.db - writing it to the wrong store would mask the bug
        storage.set_meta(flow_conn, {'stats_window_days': '30'})
        trace_conn.close()
        flow_conn.close()
        case_conn.close()
        self.base = base

    def test_total_jobs_clipped_to_window(self):
        # flow_outcome only carries window rows, so render's L0 total must
        # cover the same 30 days (3000 jobs), not all 200 days (20000)
        html = report.render(self.root, 'C')

        self.assertIn('3,000', html.replace(',', ','))
        self.assertNotIn('20,000', html)

    def test_daily_average_uses_window_days(self):
        # The average must divide by the windowed day count (30), not the
        # whole mined history (200): 3000 / 30 = 100, not 3000 / 200 = 15
        html = report.render(self.root, 'C')

        average_row = html.split('每日作业均值</td>')[1].split('</tr>')[0]

        self.assertIn('100</td>', average_row)
        self.assertNotIn('>15</td>', average_row)

    def test_window_days_missing_falls_back_to_history(self):
        # Remove stats_window_days from flow.db (its real home): with no
        # recorded window the total keeps the old whole-history sum (100 x 200)
        flow_conn, trace_conn, case_conn = storage.open_store(self.root, 'C')
        flow_conn.execute("DELETE FROM meta WHERE key = 'stats_window_days'")
        flow_conn.commit()
        flow_conn.close()
        trace_conn.close()
        case_conn.close()

        html = report.render(self.root, 'C')

        self.assertIn('20,000', html)


class MethodPathNotTruncatedTests(unittest.TestCase):
    """B1: shared-methodology / shared-config tables must show the FULL path,
    not a tail slice that drops the leading directory (root cause)."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='jobmine_path_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.root, ignore_errors=True))
        storage.ensure_schema(self.root, 'C', migrate=False)
        flow_conn, trace_conn, case_conn = storage.open_store(self.root, 'C')
        # Must exceed 70 chars so the old [-70:] tail slice would drop the head.
        long_path = ('/ic/data/fic/mazizhao.ic/N3/WORK/MAC_customize/TR/1_eva/9_pd/'
                     'release/pd/blk/version_2026/common.mk')
        flow_conn.execute(
            "INSERT INTO methodology_file (path, lines, scope, shared_by_flows, real_path,"
            " is_current) VALUES (?, ?, ?, ?, ?, 1)",
            (long_path, 185, 'personal', 8, '/real/target/common.mk'))
        flow_conn.commit()
        flow_conn.close()
        trace_conn.close()
        case_conn.close()

    def test_full_path_present(self):
        html = report.render(self.root, 'C')
        # The leading directory must appear; the old [-70:] slice dropped it
        # (the tail alone shows ".../blk/version_2026/common.mk").
        full_path = ('/ic/data/fic/mazizhao.ic/N3/WORK/MAC_customize/TR/1_eva/9_pd/'
                     'release/pd/blk/version_2026/common.mk')

        self.assertIn(full_path, html)


if __name__ == '__main__':
    unittest.main()
