# -*- coding: utf-8 -*-
################################
# File Name   : test_db_date_range_coverage.py
# Author      : liyanqing.1987
# Created On  : 2026-11-21
# Description : F45630 — db efficiency / db wait-time / db commands 的 date_range
#               必须反映实际读到数据的日期，而不是请求窗口。否则窗口尾部缺
#               job/<date>.db（采样中断、当天首个作业尚未落库）时 collected_at
#               恒报今天，freshness 字段报不出中断。损坏的 job/<date>.db 必须和
#               兄弟命令一样进 unreadable_dates / read_failed。
################################

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

sys.path.insert(0, TESTS_DIR)
sys.path.insert(0, REPO_ROOT)

from support import make_install_tree  # noqa: E402
from test_db_efficiency import build_job_db, make_row  # noqa: E402

_install_root = tempfile.mkdtemp(prefix='lsfmon_date_range_')
INSTALL_DIR, _, DB_DIR = make_install_tree(_install_root)
_install_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from bin import bmonitor_cli  # noqa: E402
from common import common_api  # noqa: E402


class CoverageFixture(unittest.TestCase):
    """Temp job/ dir with a controllable date window."""

    def setUp(self):
        import shutil

        self.db_root = tempfile.mkdtemp(prefix='lsfmon_range_root_')
        self.job_dir = os.path.join(self.db_root, 'job')
        os.makedirs(self.job_dir)
        self.addCleanup(lambda: shutil.rmtree(self.db_root, ignore_errors=True))

        self._orig_resolve = bmonitor_cli._resolve_lsf_db_root
        self._orig_date_range = bmonitor_cli._date_range
        bmonitor_cli._resolve_lsf_db_root = lambda: (self.db_root, 'TEST')

        self._orig_env = dict(bmonitor_cli._OUTPUT_OPTIONS)

    def tearDown(self):
        bmonitor_cli._resolve_lsf_db_root = self._orig_resolve
        bmonitor_cli._date_range = self._orig_date_range
        bmonitor_cli._OUTPUT_OPTIONS.update(self._orig_env)

    def window(self, dates):
        bmonitor_cli._date_range = lambda _days: (0, 0, list(dates))

    def write_day(self, date_name, rows):
        build_job_db(os.path.join(self.job_dir, date_name + '.db'), rows)

    def run_cli(self, command, **kwargs):
        defaults = {'days': 3, 'user': '', 'project': '', 'queue': '', 'top': 10,
                    'max_jobs': 2000000, 'low_cpu': 0.5, 'low_mem': 0.5}
        defaults.update(kwargs)
        buffer = io.StringIO()

        with contextlib.redirect_stdout(buffer):
            try:
                command(argparse.Namespace(**defaults))
            except SystemExit:
                pass

        return json.loads(buffer.getvalue())


class DateRangeCoverageTests(CoverageFixture):
    """date_range 必须裁到实际有数据的日期，尾部缺数据时 collected_at 不得报今天。"""

    def test_commands_date_range_excludes_missing_tail_days(self):
        """窗口 20260101–20260103 只有第一天有 db → date_range 只能到 20260101。"""
        self.window(['20260101', '20260102', '20260103'])
        self.write_day('20260101', [make_row('1', command='make all', finished='2026-01-01 10:00:00')])

        payload = self.run_cli(bmonitor_cli.cmd_db_commands)

        self.assertEqual(payload['date_range'], ['20260101', '20260101'],
                         '尾部无数据的日期不得出现在 date_range 里')

        collected_at, _age, _stale = common_api.compute_freshness(payload, 'history')

        self.assertTrue(collected_at.startswith('2026-01-01'),
                        f'collected_at 必须落在最后一个有数据的日期，实际: {collected_at}')

    def test_commands_empty_window_has_empty_date_range(self):
        """窗口内一个 db 都没有 → date_range 为空，collected_at 必须为 null。"""
        self.window(['20260101', '20260102'])
        self.write_day('20251231', [make_row('1', command='make all')])

        payload = self.run_cli(bmonitor_cli.cmd_db_commands)

        self.assertEqual(payload['date_range'], [],
                         '没有任何数据日时 date_range 必须为空，不能回显请求窗口')
        self.assertEqual(common_api.compute_freshness(payload, 'history'),
                         (None, None, None),
                         '空数据窗口的 freshness 必须是未知，不能报今天')

    def test_wait_time_date_range_excludes_missing_tail_days(self):
        self.window(['20260101', '20260102', '20260103'])
        self.write_day('20260101', [make_row('1', submitted='Thu Jan 01 09:00:00',
                                             started='Thu Jan 01 10:00:00',
                                             finished='Thu Jan 01 11:00:00')])

        payload = self.run_cli(bmonitor_cli.cmd_db_wait_time)

        self.assertEqual(payload['date_range'], ['20260101', '20260101'])

    def test_efficiency_date_range_excludes_missing_tail_days(self):
        self.window(['20260101', '20260102', '20260103'])
        self.write_day('20260101', [make_row('1', cpu_time='3600', processors='1',
                                             started='Thu Jan 01 10:00:00',
                                             finished='Thu Jan 01 11:00:00',
                                             rusage_mem='1024', max_mem='512')])

        payload = self.run_cli(bmonitor_cli.cmd_db_efficiency)

        self.assertEqual(payload['date_range'], ['20260101', '20260101'])

    def test_wait_time_unreadable_day_is_reported(self):
        """窗口中间一天的 db 损坏 → read_failed + unreadable_dates，不能静默吞掉。"""
        self.window(['20260101', '20260102', '20260103'])
        self.write_day('20260101', [make_row('1', submitted='Thu Jan 01 09:00:00',
                                             started='Thu Jan 01 10:00:00',
                                             finished='Thu Jan 01 11:00:00')])
        self.write_day('20260103', [make_row('2', submitted='Sat Jan 03 09:00:00',
                                             started='Sat Jan 03 10:00:00',
                                             finished='Sat Jan 03 11:00:00')])

        corrupt = os.path.join(self.job_dir, '20260102.db')

        with open(corrupt, 'wb') as handle:
            handle.write(b'not a sqlite database')

        payload = self.run_cli(bmonitor_cli.cmd_db_wait_time)

        self.assertTrue(payload.get('read_failed'), '损坏的中间日必须被标记 read_failed')
        self.assertEqual(payload.get('unreadable_dates'), ['20260102'])


if __name__ == '__main__':
    unittest.main()
