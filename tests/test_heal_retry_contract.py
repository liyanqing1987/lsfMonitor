# -*- coding: utf-8 -*-
################################
# File Name   : test_heal_retry_contract.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : Regression tests for the heal-retry success return-value
#               contract.
################################

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import common_sqlite3
from common import common as common_module


class HealRetryContractTests(unittest.TestCase):
    """不变量：heal 重试成功后写函数返回 True。"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_file = os.path.join(self.temp_dir.name, 'heal_retry.db')

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_heal_retry_success_returns_true(self):
        # 真实损坏的 db：header 损坏使初次 execute 抛 corruption 错误，
        # mock _heal_malformed_db 返回一个干净连接模拟"heal 成功且重试成功"
        with open(self.db_file, 'wb') as handle:
            handle.write(b'not a sqlite database' * 10)

        import sqlite3

        healed_conn = sqlite3.connect(':memory:')
        healed_conn.execute('CREATE TABLE t (id INTEGER)')

        with mock.patch.object(common_module, 'bprint'), \
             mock.patch.object(common_sqlite3, '_heal_malformed_db',
                               return_value=('passed', healed_conn)):
            result = common_sqlite3.create_sql_table(
                self.db_file, '', 't', '(id INTEGER)', commit=True)

        self.assertTrue(result,
                        'heal 重试成功且已 commit 后写函数必须返回 True（F9702 核心不变量）')

    def test_heal_retry_success_with_commit_false_returns_false(self):
        """commit=False 时重试写在 healed_conn 上、随即被 close 回滚——必须返回 False。"""
        import sqlite3

        with open(self.db_file, 'wb') as handle:
            handle.write(b'not a sqlite database' * 10)

        healed_conn = sqlite3.connect(':memory:')
        healed_conn.execute('CREATE TABLE t (id INTEGER)')

        with mock.patch.object(common_module, 'bprint'), \
             mock.patch.object(common_sqlite3, '_heal_malformed_db',
                               return_value=('passed', healed_conn)):
            result = common_sqlite3.create_sql_table(
                self.db_file, '', 't', '(id INTEGER)', commit=False)

        self.assertFalse(result,
                         'commit=False 的 heal 重试会随 healed_conn.close() 回滚，必须返回 False（red team 击穿场景）')


if __name__ == '__main__':
    unittest.main()
