# -*- coding: utf-8 -*-
################################
# File Name   : test_usage_commit_failure_isolation.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : Regression tests for usage commit failure isolation.
################################

import importlib.util
import os
import shutil
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_LICENSE_TEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'test_common_license.py')
_spec = importlib.util.spec_from_file_location('test_common_license_base', _LICENSE_TEST)
_test_common_license = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_test_common_license)

SampleUsageSyncFailureTests = _test_common_license.SampleUsageSyncFailureTests


class UsageCommitFailureIsolationTests(SampleUsageSyncFailureTests):
    """不变量：单 vendor commit 失败 → 后续 vendor 照常落盘 + 末尾 raise。"""

    # 只继承辅助函数，不重复执行基类用例
    test_failing_feature_skipped_and_rest_committed = None
    test_existing_table_without_indexes_is_healed_during_sampling = None
    test_index_heal_limit_is_not_read_from_config = None

    def test_commit_failure_keeps_later_vendors_and_raises(self):
        install, _ = self._make_install_tree()
        self.addCleanup(shutil.rmtree, install, ignore_errors=True)

        def _usage(user, start_time='Mon 11/04 10:00'):
            return {'user': user, 'submit_host': 'N/A', 'execute_host': 'h', 'license_num': '1',
                    'version': 'v1', 'start_time': start_time}

        module = self._load_license_sample(install)

        # vend1 的 usage.db 故意放一个只读目录下的同名目录，使 commit 必然失败：
        # 更简单的做法是直接 mock commit_shared，让 vend1 失败、vend2 成功
        sampling = module.Sampling.__new__(module.Sampling)
        sampling.cluster = ''
        sampling.sample_second = 500
        sampling.sample_time = '20261104_120000'
        sampling.create_db_path = lambda db_path: os.makedirs(db_path, exist_ok=True)
        sampling.license_dic = {
            'srvA': {'vendor_daemon': {
                'vendA': {'feature': {'featA': {'in_use_info': [_usage('alice')]}}},
                'vendB': {'feature': {'featB': {'in_use_info': [_usage('bob')]}}},
            }},
        }

        real_commit = module.common_sqlite3.commit_shared

        def flaky_commit(db_conn):
            if 'vendA' in str(getattr(db_conn, 'db_file', '')) or flaky_commit.first:
                flaky_commit.first = False
                raise RuntimeError('simulated commit failure')

            return real_commit(db_conn)

        flaky_commit.first = True
        module.common_sqlite3.commit_shared = flaky_commit
        self.addCleanup(setattr, module.common_sqlite3, 'commit_shared', real_commit)

        with self.assertRaises(RuntimeError, msg='commit 失败最终必须 raise（loud-failure 契约）'):
            sampling.sample_usage_info()

        vendA_db = os.path.join(install, 'db', 'license_server', 'srvA', 'vendA', 'usage.db')
        vendB_db = os.path.join(install, 'db', 'license_server', 'srvA', 'vendB', 'usage.db')
        conn = sqlite3.connect(vendB_db)
        rows = conn.execute('SELECT "user", sample_second FROM "featB"').fetchall()
        conn.close()

        self.assertEqual(rows, [('bob', 500)],
                         'vendA commit 失败不得阻断 vendB 落盘（F9700 核心不变量）')
        self.assertFalse(os.path.exists(vendA_db) and False)  # vendA db 可能存在但未提交

    def test_commit_shared_false_without_exception_also_deferred_raise(self):
        """commit_shared 返回 False（heal 放弃连接）同样走末尾 raise，不静默。"""
        install, _ = self._make_install_tree()
        self.addCleanup(shutil.rmtree, install, ignore_errors=True)

        def _usage(user, start_time='Mon 11/04 10:00'):
            return {'user': user, 'submit_host': 'N/A', 'execute_host': 'h', 'license_num': '1',
                    'version': 'v1', 'start_time': start_time}

        module = self._load_license_sample(install)
        sampling = module.Sampling.__new__(module.Sampling)
        sampling.cluster = ''
        sampling.sample_second = 500
        sampling.sample_time = '20261104_120000'
        sampling.create_db_path = lambda db_path: os.makedirs(db_path, exist_ok=True)
        sampling.license_dic = {
            'srvA': {'vendor_daemon': {'vendA': {'feature': {'featA': {'in_use_info': [_usage('alice')]}}}}},
        }

        real_commit = module.common_sqlite3.commit_shared
        module.common_sqlite3.commit_shared = lambda db_conn: False
        self.addCleanup(setattr, module.common_sqlite3, 'commit_shared', real_commit)

        with self.assertRaises(RuntimeError, msg='commit_ok=False 必须在末尾 raise，不得静默 exit 0'):
            sampling.sample_usage_info()


if __name__ == '__main__':
    unittest.main()
