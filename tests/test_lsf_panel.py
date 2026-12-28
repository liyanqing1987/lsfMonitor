# -*- coding: utf-8 -*-
################################
# File Name   : test_lsf_panel.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : LSF panel startup runtime dir, drill-down filters, array
#               history alias, HOSTS MaxMem filter semantics and the QUEUES
#               detail command.
################################

import atexit
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from support import make_install_tree

_TEMP_ROOT = tempfile.mkdtemp()
atexit.register(shutil.rmtree, _TEMP_ROOT, True)
_INSTALL_DIR, _, _ = make_install_tree(_TEMP_ROOT)
_OLD_INSTALL_ENV = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = _INSTALL_DIR
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from gui import lsf_panel  # noqa: E402

# Leave the process-wide env as we found it and drop the temp config modules,
# so other test modules (e.g. the GUI smoke test) load their own install tree.
if _OLD_INSTALL_ENV is None:
    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
else:
    os.environ['LSFMONITOR_INSTALL_PATH'] = _OLD_INSTALL_ENV

for _module_name in [name for name in sys.modules if name == 'config' or name.startswith('config.')]:
    sys.modules.pop(_module_name, None)


class RuntimeDirTests(unittest.TestCase):
    def test_squatted_runtime_dir_falls_back_instead_of_raising(self):
        target = Path('/tmp') / 'runtime-squatted-test'

        with mock.patch.object(Path, 'mkdir', side_effect=PermissionError):
            runtime_dir = lsf_panel._prepare_runtime_dir(target)

        self.assertTrue(runtime_dir.is_dir())
        self.assertNotEqual(runtime_dir, target)

    def test_regular_file_in_place_of_the_dir_falls_back(self):
        target = Path('/tmp') / 'runtime-squatted-file-test'

        # exist_ok only tolerates an existing directory, not a file
        with mock.patch.object(Path, 'mkdir', side_effect=FileExistsError):
            runtime_dir = lsf_panel._prepare_runtime_dir(target)

        self.assertTrue(runtime_dir.is_dir())
        self.assertNotEqual(runtime_dir, target)


class DrilldownTests(unittest.TestCase):
    def test_drilldown_resets_every_filter_including_group(self):
        panel = lsf_panel.LsfPanel.__new__(lsf_panel.LsfPanel)
        panel.jobs_tab = object()
        panel.main_tab = mock.Mock()
        panel.jobs_tab_user_line = mock.Mock()

        for name in ('_ensure_inner_tab_built', 'set_jobs_tab_status_combo',
                     'set_jobs_tab_queue_combo', 'set_jobs_tab_group_combo',
                     'set_jobs_tab_host_line', 'gen_jobs_tab_table'):
            setattr(panel, name, mock.Mock())

        panel.prepare_jobs_drilldown(status_list=['PEND'], queue_list=['q'])

        # A stale Group selection used to intersect the drill-down result away
        panel.set_jobs_tab_group_combo.assert_called_once_with()
        panel.set_jobs_tab_status_combo.assert_called_once_with(checked_status_list=['PEND'])
        panel.set_jobs_tab_queue_combo.assert_called_once_with(checked_queue_list=['q'])


class HistoryAliasTests(unittest.TestCase):
    def test_base_id_aliases_to_its_first_element(self):
        job_dic = {'123[1]': {'status': 'DONE'}, '123[2]': {'status': 'DONE'}}

        lsf_panel.alias_history_base_id(job_dic, '123')

        self.assertIs(job_dic['123'], job_dic['123[1]'])

    def test_wrong_index_is_not_aliased(self):
        job_dic = {'123[1]': {'status': 'DONE'}, '123[2]': {'status': 'DONE'}}

        lsf_panel.alias_history_base_id(job_dic, '123[5]')

        self.assertNotIn('123[5]', job_dic)


class UtilizationIntervalCacheTests(unittest.TestCase):
    def test_merge_keeps_disjoint_ranges(self):
        merged = lsf_panel._merge_intervals([], 100, 200)
        merged = lsf_panel._merge_intervals(merged, 400, 500)

        self.assertEqual(merged, [(100, 200), (400, 500)])

    def test_merge_joins_overlap(self):
        merged = lsf_panel._merge_intervals([(100, 300)], 200, 400)

        self.assertEqual(merged, [(100, 400)])

    def test_merge_joins_adjacent_ranges(self):
        merged = lsf_panel._merge_intervals([(100, 200)], 200, 300)

        self.assertEqual(merged, [(100, 300)])

    def test_gap_between_queries_is_not_a_hit(self):
        # January then March leaves a hole for February
        merged = lsf_panel._merge_intervals([], 1000, 2000)
        merged = lsf_panel._merge_intervals(merged, 4000, 5000)

        self.assertFalse(lsf_panel._interval_covers(merged, 2500, 3500))

    def test_loaded_ranges_are_hits(self):
        merged = lsf_panel._merge_intervals([], 1000, 2000)
        merged = lsf_panel._merge_intervals(merged, 4000, 5000)

        self.assertTrue(lsf_panel._interval_covers(merged, 1200, 1800))
        self.assertTrue(lsf_panel._interval_covers(merged, 4200, 4800))

    def test_overlapping_request_is_a_hit_after_merge(self):
        merged = lsf_panel._merge_intervals([], 1000, 2000)
        merged = lsf_panel._merge_intervals(merged, 1500, 3000)

        self.assertTrue(lsf_panel._interval_covers(merged, 1800, 2500))

    def test_empty_cache_covers_nothing(self):
        self.assertFalse(lsf_panel._interval_covers([], 0, 10))

    def test_cached_summary_drops_queues_without_samples(self):
        january = int(time.mktime(time.strptime('20260101_120000', '%Y%m%d_%H%M%S')))
        cached = {
            'q1': {'is_deleted': False,
                   'slot': {'20260101_120000': 50.0},
                   'cpu': {'20260101_120000': 40.0},
                   'mem': {'20260101_120000': 30.0}},
            'q2': {'is_deleted': False,
                   'slot': {'20260301_120000': 80.0},
                   'cpu': {'20260301_120000': 70.0},
                   'mem': {'20260301_120000': 60.0}},
        }

        result = lsf_panel._summarize_cached_utilization(cached, january - 3600, january + 3600, True)

        self.assertEqual(set(result), {'q1'})
        self.assertEqual(result['q1']['slot'], 50.0)

    def test_cached_summary_keeps_both_loaded_ranges(self):
        january = int(time.mktime(time.strptime('20260101_120000', '%Y%m%d_%H%M%S')))
        march = int(time.mktime(time.strptime('20260301_120000', '%Y%m%d_%H%M%S')))
        cached = {
            'q1': {'is_deleted': False,
                   'slot': {'20260101_120000': 50.0},
                   'cpu': {'20260101_120000': 40.0},
                   'mem': {'20260101_120000': 30.0}},
            'q2': {'is_deleted': False,
                   'slot': {'20260301_120000': 80.0},
                   'cpu': {'20260301_120000': 70.0},
                   'mem': {'20260301_120000': 60.0}},
        }

        result = lsf_panel._summarize_cached_utilization(cached, january - 3600, march + 3600, True)

        self.assertEqual(set(result), {'q1', 'q2'})
        self.assertEqual(result['q2']['slot'], 80.0)

    def test_cached_summary_of_empty_window_is_empty(self):
        cached = {
            'q1': {'is_deleted': False,
                   'slot': {'20260101_120000': 50.0},
                   'cpu': {'20260101_120000': 40.0},
                   'mem': {'20260101_120000': 30.0}},
        }

        result = lsf_panel._summarize_cached_utilization(cached, 0, 1, True)

        self.assertEqual(result, {})


class UtilizationNoSampleConsistencyTests(unittest.TestCase):
    """冷路径与缓存命中路径对"窗口内无样本队列"必须给出相同语义：
    都省略该队列，而不是冷路径显示 0.0（假空闲）、热路径整条省略。"""

    def test_cold_path_omits_queues_without_samples(self):
        all_time_based_util = {
            'q1': {'slot': {'20260101_120000': 50.0},
                   'cpu': {'20260101_120000': 40.0},
                   'mem': {'20260101_120000': 30.0}},
            'q2': {'slot': {}, 'cpu': {}, 'mem': {}},
        }
        all_queue_avg = {'q1': {'is_deleted': False}, 'q2': {'is_deleted': False}}

        cold, _full = lsf_panel._summarize_cold_utilization(all_time_based_util, all_queue_avg)

        self.assertEqual(set(cold), {'q1'}, '冷路径不得把窗口内无样本的队列显示成 0.0')
        self.assertEqual(cold['q1']['slot'], 50.0)

    def test_cold_path_matches_cached_path_semantics(self):
        january = int(time.mktime(time.strptime('20260101_120000', '%Y%m%d_%H%M%S')))
        all_time_based_util = {
            'q1': {'slot': {'20260101_120000': 50.0}, 'cpu': {'20260101_120000': 40.0},
                   'mem': {'20260101_120000': 30.0}},
            'q2': {'slot': {}, 'cpu': {}, 'mem': {}},
        }
        all_queue_avg = {'q1': {'is_deleted': False}, 'q2': {'is_deleted': False}}

        cold, full = lsf_panel._summarize_cold_utilization(all_time_based_util, all_queue_avg)
        warm = lsf_panel._summarize_cached_utilization(full, january - 3600, january + 3600, True)

        self.assertEqual(cold, warm, '同一查询冷/热两条路径必须给出相同语义')


class MaxMemFilterTests(unittest.TestCase):
    """The '-' MaxMem option means maxmem == 0."""

    def test_dash_matches_zero(self):
        self.assertTrue(lsf_panel.maxmem_filter_match('-', 0))

    def test_dash_does_not_match_nonzero(self):
        self.assertFalse(lsf_panel.maxmem_filter_match('-', 8))

    def test_numeric_value_matches(self):
        self.assertTrue(lsf_panel.maxmem_filter_match('8G', 8))
        self.assertFalse(lsf_panel.maxmem_filter_match('8G', 16))


class QueuesDetailCommandTests(unittest.TestCase):
    """The synthetic ALL entry must not reach "bqueues -l"."""

    def test_all_only_returns_none(self):
        self.assertIsNone(lsf_panel.queues_detail_command(['ALL']))

    def test_empty_selection_returns_none(self):
        self.assertIsNone(lsf_panel.queues_detail_command([]))

    def test_real_queues_are_kept(self):
        self.assertEqual(lsf_panel.queues_detail_command(['ALL', 'normal']),
                         'bqueues -l normal')
        self.assertEqual(lsf_panel.queues_detail_command(['normal', 'long']),
                         'bqueues -l normal long')


class LogSortedRowClickTests(unittest.TestCase):
    """F39: after a header sort, clicking a row must show THAT row's record."""

    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}
        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        from PyQt5.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.temp_dir_2 = None

        from gui import run_panel

        cls.run_panel = run_panel

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def _make_table(self, entries):
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QTableWidget, QTableWidgetItem

        table = QTableWidget(0, 5)

        for row, entry in enumerate(entries):
            table.insertRow(row)

            for col, text in enumerate((f"{entry['date']} {entry['time']}", entry['user'],
                                        entry['login_user'], entry['command'], '-')):
                cell = QTableWidgetItem(text)
                cell.setData(Qt.UserRole, entry)
                table.setItem(row, col, cell)

        return table

    def test_sorted_click_shows_the_clicked_record(self):
        from PyQt5.QtWidgets import QTextEdit

        # Insertion order (b first); sorting by column 0 puts a on top
        entries = [
            {'date': '2026-11-10', 'time': '09:00', 'user': 'b', 'login_user': 'b',
             'command': 'cmd-b', 'log': ''},
            {'date': '2026-11-10', 'time': '08:00', 'user': 'a', 'login_user': 'a',
             'command': 'cmd-a', 'log': ''},
        ]

        table = self._make_table(entries)
        table.sortItems(0)

        detail = QTextEdit()
        fake = types.SimpleNamespace(log_dic_list=list(entries), log_detail_text=detail)

        self.run_panel.RunPanel._on_log_row_clicked(fake, table.item(0, 0))

        self.assertIn('cmd-a', detail.toPlainText())


class ArrayJobHistoryQueryTests(unittest.TestCase):
    """F29: history lookups must use element ids for array jobs."""

    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}
        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        from gui import lsf_panel

        cls.lsf_panel = lsf_panel

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def test_indexed_input_queries_element_id(self):
        condition = self.lsf_panel.history_where_condition('123[5]')

        self.assertEqual(condition, 'WHERE job="123[5]"')

    def test_base_input_matches_own_row_and_elements(self):
        condition = self.lsf_panel.history_where_condition('123')

        self.assertEqual(condition, 'WHERE job="123" OR job LIKE "123[%"')

    def test_membership(self):
        matches = self.lsf_panel.history_job_matches

        self.assertTrue(matches('123[5]', '123[5]'))
        self.assertFalse(matches('123[5]', '123[4]'))
        self.assertFalse(matches('123[5]', '123'))
        self.assertTrue(matches('123', '123'))
        self.assertTrue(matches('123', '123[3]'))
        self.assertFalse(matches('123', '1234'))
        self.assertFalse(matches('123', '1230[2]'))


if __name__ == '__main__':
    unittest.main()
