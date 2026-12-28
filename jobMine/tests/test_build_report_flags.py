# -*- coding: utf-8 -*-
################################
# File Name   : test_build_report_flags.py
# Author      : liyanqing.1987
# Created On  : 2026-11-29
# Description : jobmine_build 的 report 开关契约：
#               ① --no-report 跳过末尾 report 渲染，其余阶段照常
#               ② -r/--report_only 只渲染 report，不跑 snapshot/mine/refresh/
#                  episodes 任何阶段（实测端到端行为）
#               ③ --report_only 的短路在 build() 之前（不进入构建流水线）
#               ④ 已按需求移除 --no-report
#               ⑤ --help 不得因帮助文本里的 %s 崩溃（argparse %-格式化）
################################

import ast
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
JOBMINE_ROOT = os.path.dirname(TESTS_DIR)
REPO_ROOT = os.path.dirname(JOBMINE_ROOT)
BUILD_PATH = os.path.join(JOBMINE_ROOT, 'bin', 'jobmine_build.py')
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import storage  # noqa: E402
import jobmine_build  # noqa: E402


class BuildReportFlagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(BUILD_PATH, encoding='utf-8') as handle:
            cls.source = handle.read()

        cls.tree = ast.parse(cls.source)

    def _fn_body(self, name):
        fn = next(n for n in ast.walk(self.tree)
                  if isinstance(n, ast.FunctionDef) and n.name == name)

        return ast.get_source_segment(self.source, fn)

    def test_report_flag_names(self):
        parser_src = self._fn_body('parse_args')

        self.assertIn("'--report_only'", parser_src, 'parse_args 必须定义 --report_only')
        self.assertNotIn("'--no-report'", parser_src, '--no-report 已按需求移除')
        self.assertIn("'-r'", parser_src, '必须提供短参数 -r')

    def test_main_short_circuits_before_build(self):
        main_src = self._fn_body('main')

        self.assertIn('args.report_only', main_src, 'main 必须处理 --report_only')
        self.assertLess(main_src.index('args.report_only'),
                        main_src.index('return build('),
                        '--report_only 短路必须排在 build() 之前，否则会跑完整流水线')

    def test_help_does_not_crash_on_percent(self):
        # 回归：帮助文本含 %s 会让 argparse 的 %-格式化抛 TypeError
        result = subprocess.run([sys.executable, BUILD_PATH, '--help'],
                                capture_output=True, text=True, timeout=60)

        self.assertEqual(result.returncode, 0,
                         f'--help 不得崩溃（stderr: {result.stderr[-500:]}）')
        self.assertIn('--report_only', result.stdout)
        self.assertIn('-r', result.stdout)


class ReportOnlyEndToEndTests(unittest.TestCase):
    """真跑 --report-only：只出 report，不碰构建阶段。"""

    def test_report_only_skips_all_build_stages(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        storage.open_store(tmp, 'IC1_CLUSTER')

        env = dict(os.environ)
        env['LSFMONITOR_INSTALL_PATH'] = REPO_ROOT
        result = subprocess.run(
            [sys.executable, BUILD_PATH, '--report_only', '--db-root', tmp],
            capture_output=True, text=True, timeout=300, env=env)

        self.assertEqual(result.returncode, 0,
                         f'-r/--report_only 必须成功（stderr: {result.stderr[-400:]}）')

        for phase in ('>>> Snapshot', '>>> Mine', '>>> Rebuild episodes', '>>> Refresh'):
            self.assertNotIn(phase, result.stdout,
                             f'-r 不得执行 {phase}')

        self.assertIn('>>> Render report', result.stdout, '必须执行 report 渲染')
        report_path = os.path.join(storage.store_dir(tmp, 'IC1_CLUSTER'), 'report.html')
        self.assertTrue(os.path.isfile(report_path), 'report.html 必须生成')


class ReportOnlySkipContractTests(unittest.TestCase):
    """写入被跳过（构建进行中/空 store）时 -r 必须非 0，不得静默假成功。"""

    def setUp(self):
        # --db-root 指向临时目录，避免 main() 把 progress 写进仓库 db/。
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, ignore_errors=True))

    def test_skipped_write_returns_error(self):
        # write_report 返回 None（如 is_building 时跳过）→ main -r 必须退出 1
        with mock.patch('jobmine_build.core.resolve_clusters', return_value=['C']), \
                mock.patch('jobmine_build.report.write_report', return_value=None), \
                mock.patch('jobmine_build.log'):
            rc = jobmine_build.main(['--report_only', '--db-root', self.tmp])

        self.assertEqual(rc, 1, '-r 在 report 被跳过时必须退出非 0（否则 cron 误判成功）')

    def test_written_report_returns_zero(self):
        with mock.patch('jobmine_build.core.resolve_clusters', return_value=['C']), \
                mock.patch('jobmine_build.report.write_report', return_value='/tmp/r.html'), \
                mock.patch('jobmine_build.log'):
            rc = jobmine_build.main(['--report_only', '--db-root', self.tmp])

        self.assertEqual(rc, 0, '-r 正常写入时必须退出 0')


class ReportOnlyErrorTests(unittest.TestCase):
    """--report_only 写失败（如生产库属主是构建账号）必须是清晰错误，不是 traceback。"""

    def test_write_permission_error_is_clean_failure(self):
        import shutil

        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        storage.open_store(tmp, 'IC1_CLUSTER')
        # 把 store 的 report.html 换成只读根目录下的不可写路径：直接让 jobmine 目录不可写
        store_dir = storage.store_dir(tmp, 'IC1_CLUSTER')
        os.chmod(store_dir, 0o500)  # r-x：不能创建/覆盖文件
        self.addCleanup(os.chmod, store_dir, 0o700)

        env = dict(os.environ)
        env['LSFMONITOR_INSTALL_PATH'] = REPO_ROOT
        result = subprocess.run(
            [sys.executable, BUILD_PATH, '-r', '--db-root', tmp],
            capture_output=True, text=True, timeout=300, env=env)

        self.assertEqual(result.returncode, 1,
                         '写失败的 -r 必须退出 1')
        self.assertNotIn('Traceback', result.stderr,
                         '写失败不得抛 traceback（必须是清晰错误）')


if __name__ == '__main__':
    unittest.main()
