# -*- coding: utf-8 -*-
################################
# File Name   : test_run_panel.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : RUN panel: partial rerun must keep other hosts' results and
#               rebuild them; the LOG detail view only opens regular files.
################################

import os
import shutil
import tempfile
import unittest

from support import make_install_tree

os.environ.setdefault('LSFMONITOR_INSTALL_PATH',
                      os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtWidgets import QApplication, QTableWidget  # noqa: E402

from gui import run_panel  # noqa: E402


class ResultRetentionTests(unittest.TestCase):
    def test_partial_rerun_keeps_other_hosts_results(self):
        results = {'h1': {'status': 'OK'}, 'h2': {'status': 'FAIL'}}

        kept = run_panel.reset_results(results, {'h1'})

        self.assertEqual(kept, {'h2': {'status': 'FAIL'}})


class FilterRebuildTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.panel = run_panel.RunPanel.__new__(run_panel.RunPanel)
        self.panel.host_table = QTableWidget(0, 6)
        self.panel.lsf_host_info = {}
        self.panel.result_dict = {'h1': {'status': 'FAIL', 'output': 'boom'}}
        self.panel.apply_select = lambda: None

    def test_rebuild_restores_previous_results(self):
        self.panel._populate_host_table(['h1'])

        # Blank cells with a non-empty result_dict made Select hide every row
        self.assertEqual(self.panel.host_table.item(0, 4).text(), 'FAIL')
        self.assertEqual(self.panel.host_table.item(0, 5).text(), 'boom')


class RunLogReadTests(unittest.TestCase):
    """Only regular files may be opened for the LOG detail view; the log path
    comes from the multi-user writable run_log.db."""

    def test_regular_file_is_read(self):
        with tempfile.NamedTemporaryFile('w', suffix='.log', delete=False,
                                          encoding='utf-8') as handle:
            handle.write('hello log')

            path = handle.name

        self.addCleanup(os.unlink, path)
        self.assertEqual(run_panel.read_log_text(path), 'hello log')

    def test_device_file_returns_none(self):
        # /dev/zero would hang the GUI forever if opened for reading
        self.assertIsNone(run_panel.read_log_text('/dev/zero'))

    def test_fifo_returns_none(self):
        fifo_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, fifo_dir, True)
        fifo = os.path.join(fifo_dir, 'fifo')
        os.mkfifo(fifo)
        self.assertIsNone(run_panel.read_log_text(fifo))

    def test_read_is_capped(self):
        with tempfile.NamedTemporaryFile('w', suffix='.log', delete=False,
                                          encoding='utf-8') as handle:
            handle.write('x' * 100)

            path = handle.name

        self.addCleanup(os.unlink, path)
        self.assertEqual(run_panel.read_log_text(path, max_bytes=10), 'x' * 10)


class RunTimeoutDefaultTests(unittest.TestCase):
    """F40: RUN timeout 0/negative falls back to the configured default."""

    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}
        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        from gui import run_panel

        cls.run_panel = run_panel

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def test_zero_falls_back_to_default(self):
        self.assertEqual(self.run_panel.parse_run_timeout('0', 20), 20)

    def test_negative_falls_back_to_default(self):
        self.assertEqual(self.run_panel.parse_run_timeout('-5', 20), 20)

    def test_garbage_falls_back_to_default(self):
        self.assertEqual(self.run_panel.parse_run_timeout('abc', 20), 20)

    def test_positive_value_kept(self):
        self.assertEqual(self.run_panel.parse_run_timeout('30', 20), 30)


class CleanupWaitBudgetTests(unittest.TestCase):
    """F10155: cleanup must wait at least one per-host timeout, not a fixed 5s,
    otherwise a live QThread is destroyed on window close → Qt qFatal abort."""

    class _FakeThread:
        def __init__(self, timeout):
            self.timeout = timeout
            self.waited_ms = None
            self.wait_returns = True

        def stop(self):
            pass

        def wait(self, ms):
            self.waited_ms = ms
            return self.wait_returns

        def terminate(self):
            pass

    def _panel_with(self, thread):
        from gui import run_panel

        panel = run_panel.RunPanel.__new__(run_panel.RunPanel)
        panel.run_thread = thread
        return panel

    def test_wait_covers_per_host_timeout(self):
        # 20s per-host timeout → wait 必须 >= 20000ms（而非固定 5000）
        thread = self._FakeThread(timeout=20)
        self._panel_with(thread).cleanup()

        self.assertGreaterEqual(thread.waited_ms, 22000)

    def test_wait_has_floor_for_tiny_timeout(self):
        # 极小超时也要保底 5s
        thread = self._FakeThread(timeout=1)
        self._panel_with(thread).cleanup()

        self.assertGreaterEqual(thread.waited_ms, 5000)

    def test_wait_is_capped_for_huge_timeout(self):
        # 用户把 Timeout 填到 3600 时，关窗不能同步阻塞近一小时
        thread = self._FakeThread(timeout=3600)
        self._panel_with(thread).cleanup()

        self.assertLessEqual(thread.waited_ms, 30000, '关窗等待必须有上限')

    def test_timed_out_wait_terminates_thread(self):
        # wait 返回 False（线程仍未结束）时必须 terminate，避免销毁运行中线程 abort
        thread = self._FakeThread(timeout=20)
        thread.wait_returns = False
        terminated = []
        thread.terminate = lambda: terminated.append(True)

        self._panel_with(thread).cleanup()

        self.assertEqual(terminated, [True], 'wait 超时后必须 terminate')

    def test_missing_thread_is_noop(self):
        panel = self._panel_with(None)
        panel.cleanup()


if __name__ == '__main__':
    unittest.main()
