# -*- coding: utf-8 -*-
################################
# File Name   : test_cleanup_child_exit_contract.py
# Author      : liyanqing.1987
# Created On  : 2026-11-28
# Description : 清理子进程的 per-db 失败必须经非零 exitcode 汇入父进程
#               cleanup_failures（loud-failure 契约：保留策略失效要让
#               cron 看到），父进程自身不得提前 sys.exit。
################################

import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

BSAMPLE_PATH = os.path.join(REPO_ROOT, 'bin', 'bsample.py')


def load_bsample(install_dir):
    if install_dir not in sys.path:
        sys.path.insert(0, install_dir)

    spec = importlib.util.spec_from_file_location('bsample_exit_under_test', BSAMPLE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class CleanupChildExitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.install_dir = os.path.join(cls.temp_dir.name, 'install')
        config_dir = os.path.join(cls.install_dir, 'config')
        os.makedirs(config_dir)

        with open(os.path.join(config_dir, 'config_lsf.py'), 'w', encoding='utf-8') as handle:
            handle.write('db_path = ""\ncleanup_expire_days = {}\n')

        with open(os.path.join(config_dir, 'config_ai.py'), 'w', encoding='utf-8') as handle:
            handle.write('')

        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        cls.module = load_bsample(cls.install_dir)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

        if cls.env_backup is not None:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup
        else:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)

    def _child_exitcode(self, target_return):
        from multiprocessing import get_context

        ctx = get_context('fork')

        def target():
            return target_return

        p = ctx.Process(target=self.module._cleanup_child, args=(target, ()))
        p.start()
        p.join(timeout=10)

        return p.exitcode

    def test_child_exitcode_carries_failure_count(self):
        # 非零失败计数 → 子进程非零退出码（父进程 cleanup_failures 据此增加）
        self.assertEqual(self._child_exitcode(2), 2,
                         '非零失败计数必须变成子进程非零退出码')

    def test_child_exitcode_zero_when_clean(self):
        self.assertEqual(self._child_exitcode(0), 0, '干净（0 失败）退出码必须为 0')

    def test_child_none_return_exits_zero(self):
        # 旧式返回 None 的子函数不得误报失败
        self.assertEqual(self._child_exitcode(None), 0, 'None 返回不得变成非零退出码')

    def test_cleanup_subfunctions_report_missing_paths_as_clean(self):
        # 路径不存在是安静的成功（返回 0），不是失败
        sampler = self.module.Sampling.__new__(self.module.Sampling)
        sampler.db_path = os.path.join(self.temp_dir.name, 'no-such-db')
        sampler.job_data_db_path = os.path.join(self.temp_dir.name, 'no-such-jobdata')
        sampler.user_db_path = os.path.join(self.temp_dir.name, 'no-such-user')
        sampler.job_db_path = os.path.join(self.temp_dir.name, 'no-such-job')
        sampler.cleanup_expire_days = {}

        with mock.patch.object(self.module.common, 'bprint'):
            self.assertEqual(sampler._cleanup_single_db_files(), 0,
                             '不存在的 db 路径是安静成功，不得计为失败')
            self.assertEqual(sampler._cleanup_date_dir(sampler.user_db_path, 'user'), 0)

    def test_cleanup_db_spawns_counting_children(self):
        # cleanup_db 的四个子进程都经 _cleanup_child 携带退出码
        import ast

        source = open(BSAMPLE_PATH, encoding='utf-8').read()
        tree = ast.parse(source)
        cleanup_fn = next((n for n in ast.walk(tree)
                            if isinstance(n, ast.FunctionDef) and n.name == 'cleanup_db'), None)
        body = ast.get_source_segment(source, cleanup_fn)

        self.assertIn('_cleanup_child', body,
                     'cleanup_db 的子进程必须经 _cleanup_child 包装（退出码携带失败计数）')
        self.assertIn('p.exitcode not in (0, None)', body,
                      '父进程必须把子进程非零退出码计入 cleanup_failures')


if __name__ == '__main__':
    unittest.main()
