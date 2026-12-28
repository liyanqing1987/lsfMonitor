# -*- coding: utf-8 -*-
################################
# File Name   : test_job_user_writer_isolation.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : Regression tests for writer isolation in the shared scan (job
#               vs user).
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


class JobUserWriterIsolationTests(BsampleWriterTests):
    """不变量：job 写失败不阻断 user 写，异常最终仍抛出。"""

    # 只继承辅助结构，不重复执行基类用例
    test_sample_load_info = None
    test_sample_host_info = None
    test_sample_queue_info = None
    test_mapping_samplers_raise_when_lsf_returns_nothing = None
    test_sample_utilization_info_clamps_slot_and_handles_zero_mem = None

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

    def test_job_write_failure_still_runs_user_write_and_raises(self):
        self.sampler.job_db_path = os.path.join(self.work_dir, 'job')
        self.sampler.user_db_path = os.path.join(self.work_dir, 'user')
        os.makedirs(self.sampler.job_db_path)
        os.makedirs(self.sampler.user_db_path)

        with mock.patch.object(self.module.Sampling, '_write_job_dbs',
                               side_effect=RuntimeError('simulated job db failure')), \
             mock.patch.object(self.module.Sampling, 'scan_finished_jobs',
                               return_value=(self._date_bjobs_dic(1, 'alice'), 0, 1)), \
             mock.patch.object(self.module.common, 'bprint'):
            with self.assertRaises(RuntimeError,
                                   msg='job 写失败最终必须 re-raise（loud-failure 契约）'):
                self.sampler.sample_job_user_info()

        # user 写未被 mock：真实执行并落盘
        job_db_file = os.path.join(self.work_dir, 'job', '20261116.db')
        user_db_file = os.path.join(self.work_dir, 'user', '20261116.db')
        self.assertFalse(os.path.exists(job_db_file), 'job 写被 mock 失败，job db 不应存在')

        conn = sqlite3.connect(user_db_file)
        rows = conn.execute("SELECT job, status FROM 'user_alice'").fetchall()
        conn.close()
        self.assertEqual(rows, [('1', 'DONE')],
                         'job 写失败不得阻断 user 写（F9701 核心不变量）')


if __name__ == '__main__':
    unittest.main()
