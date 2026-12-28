# -*- coding: utf-8 -*-
################################
# File Name   : test_host_role_remine.py
# Author      : liyanqing.1987
# Created On  : 2026-11-22
# Description : host_role 累积表重挖幂等红→绿测试。
#               根因：update_host_roles 只挡"同一天重挖"（last_seen == 当日），
#               --force 重挖更早日期时守卫不命中，该日计数被再加一遍且
#               last_seen 回退，--force --days N 一次累计值约翻倍且不可
#               重建（无 per-day 明细）。止血：重挖更早日期时跳过累加——
#               宁可少记一次，不可重复计数。
################################

import os
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import mine  # noqa: E402


def make_trace_db(base):
    """Return a trace connection with the host_role table and one seeded row."""

    path = os.path.join(base, 'trace.db')
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE host_role (host TEXT PRIMARY KEY, submits INTEGER,'
                 ' execs INTEGER, role TEXT, last_seen TEXT)')
    conn.execute("INSERT INTO host_role VALUES ('hostA', 100, 50, 'compute', '20261122')")
    conn.commit()

    return conn


def fake_profile():
    """host_role_patterns 为空的 profile（角色判定走 execs>0 的默认分支）。"""

    return types.SimpleNamespace(host_role_patterns={})


class HostRoleRemineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.conn = make_trace_db(self.temp_dir.name)

        commit_patcher = mock.patch.object(mine.storage, 'commit_with_retry')
        commit_patcher.start()
        self.addCleanup(commit_patcher.stop)

    def tearDown(self):
        self.conn.close()

    def _row(self):
        return self.conn.execute("SELECT submits, execs, last_seen FROM host_role"
                                 " WHERE host = 'hostA'").fetchone()

    def test_same_day_remine_is_skipped(self):
        # 同一天重挖（每天多次 build 的场景）：守卫已覆盖，计数不变
        mine.update_host_roles(self.conn, {'hostA': 30}, {'hostA': 5}, fake_profile(), '20261122')

        self.assertEqual(self._row()[:2], (100, 50))

    def test_earlier_date_remine_does_not_double_count(self):
        # --force 重挖更早日期：不得重复累加，也不得把 last_seen 回退到更早
        mine.update_host_roles(self.conn, {'hostA': 20}, {'hostA': 2}, fake_profile(), '20261121')

        self.assertEqual(self._row(), (100, 50, '20261122'))

    def test_newer_date_mines_normally(self):
        # 正常向前进度（第二天挖新一天）：照常累加
        mine.update_host_roles(self.conn, {'hostA': 10}, {'hostA': 1}, fake_profile(), '20261123')

        self.assertEqual(self._row()[:2], (110, 51))
        self.assertEqual(self._row()[2], '20261123')

    def test_new_host_on_earlier_date_is_recorded(self):
        # 跳过累加只作用于已有行；新主机没有"回退"问题，正常入库
        mine.update_host_roles(self.conn, {'hostB': 7}, {}, fake_profile(), '20261121')

        row_b = self.conn.execute("SELECT submits, execs, role, last_seen FROM host_role"
                                  " WHERE host = 'hostB'").fetchone()

        self.assertEqual(row_b, (7, 0, 'login', '20261121'))


if __name__ == '__main__':
    unittest.main()
