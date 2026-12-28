# -*- coding: utf-8 -*-
################################
# File Name   : test_lsf_panel_refresh.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : LSF panel cache refresh: an empty dict must refetch even when
#               it carries a just-updated timestamp.
################################

import importlib.util
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

from support import make_install_tree, repo_path


class LsfFreshInfoTests(unittest.TestCase):
    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}

        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        from PyQt5.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

        # Load under a private module name so the shared gui.lsf_panel and the
        # config module it binds stay untouched for later test modules
        previous_config = sys.modules.get('config_lsf')
        spec = importlib.util.spec_from_file_location(
            '_lsf_panel_under_test', repo_path('gui', 'lsf_panel.py'))
        lsf_panel = importlib.util.module_from_spec(spec)
        sys.modules['_lsf_panel_under_test'] = lsf_panel

        try:
            spec.loader.exec_module(lsf_panel)
        finally:
            if previous_config is None:
                sys.modules.pop('config_lsf', None)
            else:
                sys.modules['config_lsf'] = previous_config

        cls.lsf_panel = lsf_panel

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        sys.modules.pop('_lsf_panel_under_test', None)
        cls.temp_dir.cleanup()

    def _make_stub(self, bhosts_dic, update_second=None):
        calls = []

        if update_second is None:
            update_second = int(time.time())

        class _FetchStub:
            def __init__(self):
                self.bhosts_dic = bhosts_dic
                self.lsf_info_dic = {'bhosts': {'fetch': lambda: calls.append(1) or {'HOST_NAME': ['h1']},
                                                'attr': 'bhosts_dic',
                                                'update_second': update_second}}

        return _FetchStub(), calls

    def _call_fresh(self, stub):
        class _NoopMessage:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                pass

            def terminate(self):
                pass

            def wait(self, *args):
                pass

        with mock.patch.object(self.lsf_panel, 'ShowMessage', _NoopMessage):
            self.lsf_panel.LsfPanel.fresh_lsf_info(stub, 'bhosts')

    def test_never_fetched_cache_is_fetched(self):
        stub, calls = self._make_stub({}, update_second=0)

        self._call_fresh(stub)

        self.assertEqual(len(calls), 1)
        self.assertEqual(stub.bhosts_dic, {'HOST_NAME': ['h1']})

    def test_empty_result_after_fetch_keeps_cache(self):
        """取过且确实为空（如集群无 host group）不应每次重跑命令。"""
        stub, calls = self._make_stub({})

        self._call_fresh(stub)

        self.assertEqual(calls, [])

    def _failing_stub(self, cached, update_second):
        calls = []

        class _Stub:
            def __init__(self):
                self.bhosts_dic = dict(cached)
                self.lsf_info_dic = {'bhosts': {'fetch': lambda: calls.append(1) or {'_fetch_failed': True},
                                                'attr': 'bhosts_dic',
                                                'update_second': update_second}}

        return _Stub(), calls

    def test_fetch_failure_marker_keeps_previous_data(self):
        """fetch 自报失败时保留上一次的好数据，且不推进时间戳（下次刷新即重试）。"""
        update_second = int(time.time()) - self.lsf_panel.LSF_INFO_CACHE_SECOND - 1
        stub, calls = self._failing_stub({'HOST_NAME': ['cached-host']}, update_second)

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._noop_message()):
            self.lsf_panel.LsfPanel.fresh_lsf_info(stub, 'bhosts')

        self.assertEqual(stub.bhosts_dic, {'HOST_NAME': ['cached-host']})
        self.assertEqual(len(calls), 1)
        self.assertEqual(stub.lsf_info_dic['bhosts']['update_second'], update_second)

    def test_cold_start_failure_is_retried_next_refresh(self):
        """从未成功过（update_second == 0）时失败不得推进时间戳，否则 30s 内不再重试。"""
        stub, calls = self._failing_stub({}, 0)

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._noop_message()):
            self.lsf_panel.LsfPanel.fresh_lsf_info(stub, 'bhosts')
            self.lsf_panel.LsfPanel.fresh_lsf_info(stub, 'bhosts')

        self.assertEqual(stub.bhosts_dic, {})
        self.assertEqual(len(calls), 2, 'a never-successful fetch must be retried immediately')

    def _noop_message(self):
        class _NoopMessage:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                pass

            def terminate(self):
                pass

            def wait(self, *args):
                pass

        return _NoopMessage

    def test_fresh_nonempty_cache_is_not_refetched(self):
        stub, calls = self._make_stub({'HOST_NAME': ['cached']})

        self._call_fresh(stub)

        self.assertEqual(calls, [])
        self.assertEqual(stub.bhosts_dic, {'HOST_NAME': ['cached']})

    def _make_lazy_stub(self):
        mod = self.lsf_panel
        from gui.panel_base import PanelBase

        class _Stub(PanelBase):
            _make_lazy_builder = mod.LsfPanel._make_lazy_builder

            def __init__(self):
                super().__init__(None)
                self.calls = []

                for name in ('gen_job_tab', 'gen_jobs_tab', 'gen_hosts_tab',
                             'gen_load_tab', 'gen_users_tab', 'gen_queues_tab',
                             'gen_utilization_tab'):
                    setattr(self, name, lambda n=name: self.calls.append(n))

                self.specified_job = 0
                self.specified_user = ''
                self.specified_host = ''
                self.specified_tab = ''

        stub = _Stub()
        mod.LsfPanel.init_ui(stub)

        return mod, stub

    def test_construction_builds_no_tab(self):
        _mod, stub = self._make_lazy_stub()

        self.assertEqual(stub.calls, [])

    def test_switching_builds_only_that_tab(self):
        mod, stub = self._make_lazy_stub()

        mod.LsfPanel.switch_tab(stub, mod.TAB_JOBS)

        self.assertEqual(stub.calls, ['gen_jobs_tab'])

    def test_switching_to_current_tab_still_builds(self):
        """JOB 是 index 0 的当前页，切到它不会发 currentChanged，仍必须构建。"""
        mod, stub = self._make_lazy_stub()

        mod.LsfPanel.switch_tab(stub, mod.TAB_JOB)

        self.assertEqual(stub.calls, ['gen_job_tab'])


if __name__ == '__main__':
    unittest.main()
