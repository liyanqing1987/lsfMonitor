# -*- coding: utf-8 -*-
################################
# File Name   : test_write_failure_not_silent.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : A write failure must not be silent: the writer has to consume
#               the False return value of the write helper and raise.
################################

import importlib.util
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_BASE_TEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'test_bsample_writers.py')
_spec = importlib.util.spec_from_file_location('test_bsample_writers_base', _BASE_TEST)
_test_bsample_writers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_test_bsample_writers)

BsampleWriterTests = _test_bsample_writers.BsampleWriterTests


class WriteFailureNotSilentTests(BsampleWriterTests):
    """不变量：写函数返回 False 时 job/user writer 必须 raise。"""

    # 只继承辅助结构，不重复执行基类用例
    test_sample_load_info = None
    test_sample_host_info = None
    test_sample_queue_info = None
    test_mapping_samplers_raise_when_lsf_returns_nothing = None
    test_sample_utilization_info_clamps_slot_and_handles_zero_mem = None

    def setUp(self):
        super().setUp()
        self.sampler.job_db_path = os.path.join(self.work_dir, 'job')
        self.sampler.user_db_path = os.path.join(self.work_dir, 'user')
        os.makedirs(self.sampler.job_db_path)
        os.makedirs(self.sampler.user_db_path)

    @staticmethod
    def _date_bjobs_dic(job_id, user):
        return {
            '20261116': {
                str(job_id): {
                    'job_name': 'jn', 'job_description': '', 'user': user,
                    'project': 'p', 'status': 'DONE', 'interactive_mode': '',
                    'queue': 'q', 'command': 'cmd', 'submitted_from': 'h',
                    'submitted_time': 'Mon Nov 16 10:00:00', 'cwd': '/tmp',
                    'processors_requested': '1', 'requested_resources': '',
                    'span_hosts': '', 'rusage_mem': '', 'specified_hosts': '',
                    'started_on': '', 'started_time': '', 'finished_time': '',
                    'exit_code': '', 'term_signal': '', 'cpu_time': '',
                    'idle_factor': '', 'mem': '', 'swap': '', 'run_limit': [],
                    'pids': [], 'max_mem': '', 'avg_mem': '',
                    'pending_reasons': [], 'job_info': '',
                },
            },
        }

    def _precreate_job_table(self):
        conn = sqlite3.connect(os.path.join(self.sampler.job_db_path, '20261116.db'))
        conn.execute("CREATE TABLE 'job' (job TEXT PRIMARY KEY)")
        conn.commit()
        conn.close()

    def test_job_insert_failure_raises(self):
        with mock.patch.object(self.module.common_sqlite3, 'insert_into_sql_table',
                               return_value=False), \
             mock.patch.object(self.module.common, 'bprint'):
            with self.assertRaises(RuntimeError,
                                   msg='insert 返回 False 时 job writer 必须 raise（F9504）'):
                self.sampler._write_job_dbs(self._date_bjobs_dic(1, 'alice'))

    def test_job_create_table_failure_raises(self):
        self._precreate_job_table()

        with mock.patch.object(self.module.common_sqlite3, 'create_sql_table',
                               return_value=False), \
             mock.patch.object(self.module.common, 'bprint'):
            with self.assertRaises(RuntimeError,
                                   msg='create_sql_table 返回 False 时 job writer 必须 raise（F9504）'):
                self.sampler._write_job_dbs(self._date_bjobs_dic(1, 'alice'))

    def test_user_insert_failure_raises(self):
        with mock.patch.object(self.module.common_sqlite3, 'insert_into_sql_table',
                               return_value=False), \
             mock.patch.object(self.module.common, 'bprint'):
            with self.assertRaises(RuntimeError,
                                   msg='insert 返回 False 时 user writer 必须 raise（F9504）'):
                self.sampler._write_user_dbs(self._date_bjobs_dic(1, 'alice'))

    def test_user_create_table_failure_raises(self):
        with mock.patch.object(self.module.common_sqlite3, 'create_sql_table',
                               return_value=False), \
             mock.patch.object(self.module.common, 'bprint'):
            with self.assertRaises(RuntimeError,
                                   msg='create_sql_table 返回 False 时 user writer 必须 raise（F9504）'):
                self.sampler._write_user_dbs(self._date_bjobs_dic(1, 'alice'))


# 基类只借辅助结构，从模块命名空间移除以免被 discover 二次收集
del BsampleWriterTests


if __name__ == '__main__':
    unittest.main()
