# -*- coding: utf-8 -*-
################################
# File Name   : test_common_sqlite3_write_contract.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : Regression tests for the write-path failure return-value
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


class WritePathReturnContractTests(unittest.TestCase):
    """不变量：写函数失败返回 False，成功返回 True。"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_file = os.path.join(self.temp_dir.name, 'test.db')
        common_sqlite3.create_sql_table(
            self.db_file, '', 'sample', '(id INTEGER PRIMARY KEY, name TEXT)')

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_insert_failure_returns_false(self):
        with mock.patch.object(common_module, 'bprint'):
            # 调用方传共享连接 + 非损坏错误（如磁盘满/锁定），heal 分支不触发
            conn = common_sqlite3.connect_rw(self.db_file)
            # 用非法 SQL 触发写失败（sqlite3.OperationalError）
            result = common_sqlite3.insert_into_sql_table(
                self.db_file, conn, 'no_such_table', '(1, "a")', commit=False)
            conn.close()

        self.assertFalse(result, 'INSERT 失败必须返回 False 而非 None')

    def test_insert_success_returns_true(self):
        result = common_sqlite3.insert_into_sql_table(
            self.db_file, '', 'sample', '(1, "alice")')

        self.assertTrue(result)

    def test_create_table_success_returns_true(self):
        result = common_sqlite3.create_sql_table(
            self.db_file, '', 'another', '(id INTEGER PRIMARY KEY)')

        self.assertTrue(result)

    def test_update_failure_returns_false(self):
        with mock.patch.object(common_module, 'bprint'):
            result = common_sqlite3.update_sql_table_data(
                self.db_file, '', 'no_such_table',
                'SET name="x"', 'WHERE id=1')

        self.assertFalse(result, 'UPDATE 失败必须返回 False 而非 None')

    def test_update_success_returns_true(self):
        common_sqlite3.insert_into_sql_table(self.db_file, '', 'sample', '(1, "alice")')
        result = common_sqlite3.update_sql_table_data(
            self.db_file, '', 'sample', 'SET name="carol"', 'WHERE id=1')

        self.assertTrue(result)


if __name__ == '__main__':
    unittest.main()
