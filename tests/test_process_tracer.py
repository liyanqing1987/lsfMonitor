# -*- coding: utf-8 -*-
################################
# File Name   : test_process_tracer.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : process_tracer must not block the GUI thread while opening
#               xterm/strace.
################################

import importlib.util
import os
import unittest
from unittest import mock

from support import repo_path


def load_module():
    path = repo_path('tools', 'process_tracer.py')
    spec = importlib.util.spec_from_file_location('process_tracer_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class _FakeItem():
    def column(self):
        return 1

    def text(self):
        return '12345'


class _FakeTable():
    def currentRow(self):
        return 0

    def item(self, _row, _column):
        return _FakeItem()


class _FakeProcess():
    def poll(self):
        return None


class TraceClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        os.environ['LSFMONITOR_INSTALL_PATH'] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cls.module = load_module()

    @classmethod
    def tearDownClass(cls):
        if cls.env_backup is None:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
        else:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup

    def test_click_spawns_detached_process_without_waiting(self):
        tracer = self.module.ProcessTracer.__new__(self.module.ProcessTracer)
        tracer.main_table = _FakeTable()
        tracer.job = False
        tracer.trace_processes = []
        calls = []

        with mock.patch.object(self.module.subprocess, 'Popen',
                               side_effect=lambda *args, **kwargs: calls.append((args, kwargs)) or _FakeProcess()):
            tracer.main_tab_check_click(_FakeItem())

        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][1].get('start_new_session'))
        self.assertEqual(len(tracer.trace_processes), 1)
