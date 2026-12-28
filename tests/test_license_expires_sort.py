# -*- coding: utf-8 -*-
################################
# File Name   : test_license_expires_sort.py
# Author      : liyanqing.1987
# Created On  : 2026-11-22
# Description : license-expires 排序红→绿测试。
#               根因：result.sort(key=lambda x: x.get('expires', '')) 按
#               "%d-%b-%Y" 字符串字典序排序，跨年份时 01-Oct-2026 会排在
#               01-Jan-2027 之后（'O' > 'J'），最早到期的项被排到后面，
#               用户查"哪个 license 快到期"会漏续约。修复后按解析出的
#               epoch 升序，不可解析值（permanent/N/A）排最后。
################################

import importlib.util
import os
import tempfile
import unittest

from support import make_install_tree

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_bmonitor_cli():
    """Load bmonitor_cli against a generated install tree (needs config files).

    The env override must be restored by the caller (the module-level cache
    in common_ai would otherwise pin the temp tree for the whole session).
    """

    temp_dir = tempfile.TemporaryDirectory()
    (install_dir, _fake_bin, _db_dir) = make_install_tree(temp_dir.name)
    orig_env = os.environ.get('LSFMONITOR_INSTALL_PATH')
    os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir

    spec = importlib.util.spec_from_file_location('bmonitor_cli_under_test', os.path.join(REPO_ROOT, 'bin', 'bmonitor_cli.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    if orig_env is None:
        os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
    else:
        os.environ['LSFMONITOR_INSTALL_PATH'] = orig_env

    return temp_dir, module


class LicenseExpiresSortKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (cls.temp_dir, cls.bmonitor_cli) = load_bmonitor_cli()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def test_sort_key_orders_by_parsed_date(self):
        sort_key = self.bmonitor_cli._license_expire_sort_key

        self.assertLess(sort_key({'expires': '14-may-2020'}), sort_key({'expires': '13-jun-2020'}))
        self.assertLess(sort_key({'expires': '13-jun-2020'}), sort_key({'expires': '01-aug-2026'}))
        self.assertLess(sort_key({'expires': '01-aug-2026'}), sort_key({'expires': '01-oct-2026'}))
        self.assertLess(sort_key({'expires': '01-oct-2026'}), sort_key({'expires': '01-jan-2027'}))

    def test_unparsable_values_sort_last(self):
        sort_key = self.bmonitor_cli._license_expire_sort_key

        self.assertIsNone(sort_key({'expires': 'permanent'}))
        self.assertIsNone(sort_key({'expires': ''}))
        self.assertIsNone(sort_key({}))

        # 不可解析值与可解析最小值比较时排在后面（None 由 inf 兜底）
        self.assertLess(sort_key({'expires': '14-may-2020'}),
                        sort_key({'expires': 'permanent'}) or float('inf'))

    def test_permanent_produces_no_warning(self):
        # permanent 是 lmstat 的合法取值，排序 key 不应每命中一条就打一行
        # Warning（生产库 1081 条 permanent 会刷 1081 行 stderr）
        import io
        from contextlib import redirect_stderr

        stderr_buffer = io.StringIO()

        with redirect_stderr(stderr_buffer):
            self.bmonitor_cli._license_expire_sort_key({'expires': 'permanent(no expiration date)'})
            self.bmonitor_cli._license_expire_sort_key({'expires': 'permanent'})

        self.assertEqual(stderr_buffer.getvalue(), '')

    def test_sort_lambda_puts_unparsable_last(self):
        # 完整排序入口：None 经 float('inf') 兜底排在全部日期之后
        items = [{'expires': '01-jan-2027'},
                 {'expires': 'permanent'},
                 {'expires': '14-may-2020'},
                 {'expires': '01-aug-2026'}]
        items.sort(key=lambda x: self.bmonitor_cli._license_expire_sort_key(x) or float('inf'))

        self.assertEqual([item['expires'] for item in items],
                         ['14-may-2020', '01-aug-2026', '01-jan-2027', 'permanent'])


if __name__ == '__main__':
    unittest.main()
