# -*- coding: utf-8 -*-
################################
# File Name   : test_sampler_failure_exit_code.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : A sampling function whose LSF command fails must re-raise so
#               the child process exits non-zero and the parent's
#               sampler_failures count triggers sys.exit(1) (F4003).
################################

import os
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

sys.path.insert(0, TESTS_DIR)
sys.path.insert(0, REPO_ROOT)

from support import make_install_tree  # noqa: E402

_install_root = tempfile.mkdtemp(prefix='lsfmon_sampler_exit_')
INSTALL_DIR, FAKE_BIN, DB_DIR = make_install_tree(_install_root)
sys.path.insert(0, INSTALL_DIR)
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from bin import bsample  # noqa: E402


class SamplerFailureExitCodeTests(unittest.TestCase):
    def _make_sampler(self):
        sampler = bsample.Sampling.__new__(bsample.Sampling)

        return sampler

    def test_failed_lsf_command_raises_out_of_sample_host_info(self):
        # bhosts prints nothing and exits non-zero: the parser returns {}
        # (after its Error print) and the sampler body then raises KeyError,
        # which must propagate out of the sampling function (not be swallowed
        # into a Warning + return) so the child process exits non-zero
        sampler = self._make_sampler()
        sampler.db_path = DB_DIR
        sampler.host_db_path = DB_DIR
        sampler.sample_second = 1800000000
        sampler.sample_time = '2026-11-16 00:00:00'

        broken_bhosts = os.path.join(FAKE_BIN, 'bhosts')

        with open(broken_bhosts, 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\nexit 1\n')

        os.chmod(broken_bhosts, 0o755)
        env = dict(os.environ)
        env['PATH'] = FAKE_BIN + os.pathsep + env.get('PATH', '')

        old_path = os.environ.get('PATH')
        os.environ['PATH'] = env['PATH']

        try:
            with self.assertRaises(Exception):
                sampler.sample_host_info()
        finally:
            os.environ['PATH'] = old_path or ''

    def test_sampler_child_process_exits_nonzero_on_failure(self):
        # End-to-end: run the real entry point with a broken bhosts; the
        # bsample run must exit non-zero so crontab notices
        env = dict(os.environ)
        env['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR
        env['PATH'] = FAKE_BIN + os.pathsep + env.get('PATH', '')

        broken_bhosts = os.path.join(FAKE_BIN, 'bhosts')

        with open(broken_bhosts, 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\nexit 1\n')

        os.chmod(broken_bhosts, 0o755)

        result = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, 'bin', 'bsample.py'), '-H'],
            env=env, capture_output=True, text=True, timeout=300)

        self.assertNotEqual(result.returncode, 0,
                            'bsample -H with a failing bhosts must exit non-zero, '
                            'got 0; stderr tail: %s' % result.stderr[-400:])


class CleanupFailureExitCodeTests(unittest.TestCase):
    """F20834: a cleanup child process that exits non-zero must make `bsample -c`
    exit non-zero, so crontab can tell cleanup succeeded from silently failing."""

    def test_cleanup_db_counts_nonzero_child_exit(self):
        import ast

        source = open(os.path.join(REPO_ROOT, 'bin', 'bsample.py'), encoding='utf-8').read()
        tree = ast.parse(source)
        cleanup_fn = next((n for n in ast.walk(tree)
                           if isinstance(n, ast.FunctionDef) and n.name == 'cleanup_db'), None)

        self.assertIsNotNone(cleanup_fn, 'cleanup_db 必须存在')

        body = ast.get_source_segment(source, cleanup_fn)

        self.assertIn('cleanup_failures', body, 'cleanup_db 必须统计子进程失败')
        self.assertIn('p.exitcode not in (0, None)', body,
                      '必须区分非零退出码（不能只看 is_alive）')
        self.assertIn('return cleanup_failures', body,
                      'cleanup_db 必须把失败计数返回给 sampling()')
        # 检查真实调用节点而非注释文本
        cleanup_node = cleanup_fn
        exit_calls = [n for n in ast.walk(cleanup_node)
                      if isinstance(n, ast.Call)
                      and isinstance(n.func, ast.Attribute)
                      and n.func.attr == 'exit']

        self.assertFalse(exit_calls,
                         'cleanup_db 不能在采样前 sys.exit，否则 -c 组合会丢整轮采样')

    def test_sampling_exits_after_cleanup_failure(self):
        # sampling() 必须在采样跑完之后才因清理失败退出
        import ast

        source = open(os.path.join(REPO_ROOT, 'bin', 'bsample.py'), encoding='utf-8').read()
        tree = ast.parse(source)
        sampling_fn = next((n for n in ast.walk(tree)
                            if isinstance(n, ast.FunctionDef) and n.name == 'sampling'), None)

        self.assertIsNotNone(sampling_fn, 'sampling 必须存在')
        body = ast.get_source_segment(source, sampling_fn)

        self.assertIn('cleanup_failures = self.cleanup_db()', body)

        def _exit_linenos(node):
            return [n.lineno for n in ast.walk(node)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == 'exit']

        # 必须精确定位「cleanup 分支的 exit」与「采样循环的 end」再比先后，
        # 只比较所有 exit 的最大/最小行号是恒真的（任何 ≥2 处不同行 exit 都成立），
        # 无法发现把 cleanup 退出提前到采样之前的回归。
        loop_end = None

        for node in ast.walk(sampling_fn):
            if isinstance(node, ast.For) and isinstance(node.iter, ast.Name) \
                    and node.iter.id == 'process_list':
                loop_end = max(loop_end or 0, node.end_lineno)

        self.assertIsNotNone(loop_end, 'sampling 必须有 for p in process_list 的采样循环')

        cleanup_exits = []

        for node in ast.walk(sampling_fn):
            if isinstance(node, ast.If) and 'cleanup_failures' in ast.dump(node.test):
                cleanup_exits.extend(_exit_linenos(node))

        self.assertTrue(cleanup_exits, 'cleanup_failures 分支内必须有 sys.exit')
        self.assertGreater(min(cleanup_exits), loop_end,
                           '清理失败的退出必须位于采样循环完成之后，否则 -c 组合会丢整轮采样')


if __name__ == '__main__':
    unittest.main()
