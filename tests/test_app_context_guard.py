# -*- coding: utf-8 -*-
################################
# File Name   : test_app_context_guard.py
# Author      : liyanqing.1987
# Created On  : 2026-11-28
# Description : fresh_lsf_info 的取数异常在 QTimer 槽内冒泡会让 PyQt5 qFatal
#               整个 GUI；get_lsf_host_info 必须吞掉刷新异常并保留缓存数据。
################################
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gui.app_context import AppContext


class AppContextGuardTests(unittest.TestCase):
    def test_refresh_exception_returns_cached_info(self):
        """fresh_lsf_info 抛异常时（QTimer 槽内），get_lsf_host_info 不得让异常
        冒泡到 Qt 事件循环（PyQt5 未处理槽异常 = qFatal 整个 GUI）。"""

        context = AppContext('/tmp/install')

        def raise_fetch(key):
            raise RuntimeError(f'bhosts fetch failed: {key}')

        lsf_panel = mock.MagicMock()
        lsf_panel.fresh_lsf_info = raise_fetch
        lsf_panel.bhosts_dic = {'HOST_NAME': ['hostA'], 'STATUS': ['ok']}
        lsf_panel.host_queue_dic = {'hostA': ['q1']}
        lsf_panel.host_group_dic = {'hostA': ['g1']}
        context.lsf_panel = lsf_panel

        # 修复前：异常冒泡（GUI qFatal）；修复后：吞掉并返回缓存数据
        info = context.get_lsf_host_info()

        self.assertEqual(info, {'hostA': {'status': 'ok', 'queue': 'q1', 'group': 'g1'}},
                         '刷新失败必须保留缓存数据返回，而不是崩溃')


if __name__ == '__main__':
    unittest.main()
