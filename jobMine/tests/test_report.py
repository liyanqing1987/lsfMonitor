# -*- coding: utf-8 -*-
################################
# File Name   : test_report.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : Report table rendering keeps the last string column and still
#               draws bars for numeric ones.
################################

import os
import sys
import tempfile
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import profile, report, storage  # noqa: E402


class ReportTests(unittest.TestCase):
    def test_last_string_column_is_kept(self):
        rendered = report.table(['日期', '作业数', '缺口'], [['20261020', '123', '-5']])
        self.assertIn('-5</td>', rendered)

    def test_numeric_last_column_still_renders_bar(self):
        rendered = report.table(['日期', '作业数'], [['20261020', 123]])
        self.assertIn('class="bar"', rendered)
        self.assertIn('123', rendered)


if __name__ == '__main__':
    unittest.main()


class QueuePairTests(unittest.TestCase):
    def test_null_cells_render_as_dash(self):
        self.assertEqual(report.queue_pair(None, None), '-/-')
        self.assertEqual(report.queue_pair(1024.0, None), '1024.0/-')
        self.assertEqual(report.queue_pair(1.0, 2.0), '1.0/2.0')


class OutcomeSpreadTests(unittest.TestCase):
    def test_incomplete_is_not_listed_as_failure(self):
        self.assertEqual(report.outcome_spread([('incomplete', 800), ('tool_error', 3)]), '命令错 3')

    def test_infra_outcomes_are_labelled(self):
        self.assertEqual(report.outcome_spread([('infra_oom', 5), ('success', 900)]), '内存不足 5')


class HotspotFlowAggregationTests(unittest.TestCase):
    def test_one_row_per_flow_ranked_by_failed_jobs(self):
        rows = [('flow_a', 'g1', 'c1', 'sig1', 400, 30),
                ('flow_b', 'g2', 'c2', 'sig2', 40, 40),
                ('flow_a', 'g3', 'c3', 'sig3', 90, 28)]
        rows.sort(key=lambda row: row[5], reverse=True)

        # flow_a totals 58 fails across two cases, so it must rank first even
        # though flow_b owns the single largest case.
        self.assertEqual(report.aggregate_hotspot_rows(rows), [('flow_a', 58), ('flow_b', 40)])


class HotspotRenderTests(unittest.TestCase):
    """End to end: one flow with several failure_case rows must render as one
    hotspot row, and incomplete jobs must not appear as a failure cause."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='jobmine_hotspot_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.root, ignore_errors=True))
        flow_conn, global_conn, case_conn = storage.open_store(self.root, 'C')
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_outcome (flow_key, outcome, jobs) VALUES (?, ?, ?)',
            [('cmd:sim', 'incomplete', 800), ('cmd:sim', 'tool_error', 3),
             ('cmd:sim', 'success', 900)])
        flow_conn.executemany(
            'INSERT OR REPLACE INTO flow_day (flow_key, date, jobs, users, fails)'
            ' VALUES (?, ?, ?, ?, ?)',
            [('cmd:sim', '20261220', 900, 3, 100), ('cmd:sim', '20261221', 100, 1, 25)])
        flow_conn.execute(
            'INSERT OR REPLACE INTO flow (flow_key, entry_command, jobs, fail_rate)'
            ' VALUES (?, ?, ?, ?)',
            ('cmd:sim', 'sim run', 7, 99.0))
        case_conn.executemany(
            'INSERT OR REPLACE INTO failure_case'
            ' (case_id, flow_key, cluster, group_name, case_name, signature, jobs, fails)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            [('id1', 'cmd:sim', 'C', 'g1', 'c1', 'sig1', 400, 120),
             ('id2', 'cmd:sim', 'C', 'g2', 'c2', 'sig2', 300, 90)])
        flow_conn.commit()
        case_conn.commit()
        flow_conn.close()
        global_conn.close()
        case_conn.close()

    def _hotspot_text(self):
        html = report.render(self.root, 'C', profile.Profile.load())
        start = html.index('失败热点')

        return html[start:html.index('</table>', start)]

    def test_one_hotspot_row_per_flow(self):
        text = self._hotspot_text()

        self.assertEqual(text.count('cmd:sim'), 1, '同一 flow 的多个 case 必须聚合成一行')
        # 125/1000 from flow_day. flow.jobs/fail_rate only cover the 30-day
        # stats window, so using them (7 / 99.0) would misreport this flow.
        self.assertIn('1000', text, '作业数取 flow_day 全量口径')
        self.assertIn('12.5', text, '失败率分子分母必须同源（flow_day）')

    def test_incomplete_not_rendered_as_failure(self):
        self.assertNotIn('未结束', self._hotspot_text())
        # Shares are of the flow's failed jobs; with tool_error the only failed
        # outcome it holds the whole 100%.
        self.assertIn('命令错(100%)', self._hotspot_text())

    def test_flow_absent_from_flow_day_keeps_zero_denominator_safe(self):
        _flow_conn, _global_conn, case_conn = storage.open_store(self.root, 'C')
        case_conn.execute(
            'INSERT OR REPLACE INTO failure_case'
            ' (case_id, flow_key, cluster, group_name, case_name, signature, jobs, fails)'
            " VALUES ('id3', 'cmd:gone', 'C', 'g', 'c', 's', 5, 5)")
        case_conn.commit()
        _flow_conn.close()
        _global_conn.close()
        case_conn.close()
        start = self._hotspot_text()

        self.assertIn('cmd:gone', start)
        self.assertIn('0.0', start, 'flow_day 无记录时失败率不得除零崩溃')
