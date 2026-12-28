# -*- coding: utf-8 -*-
################################
# File Name   : test_gui_output_decode.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : GUI slots must not raise UnicodeDecodeError on non-UTF-8 bytes
#               from a long-running output stream.
################################

import ast
import os
import tempfile
import unittest

from support import make_install_tree

_TEMP_ROOT = tempfile.mkdtemp()
_INSTALL_DIR, _, _ = make_install_tree(_TEMP_ROOT)
_OLD_ENV = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = _INSTALL_DIR
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from common import common_lsf  # noqa: E402

if _OLD_ENV is None:
    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
else:
    os.environ['LSFMONITOR_INSTALL_PATH'] = _OLD_ENV


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI_FILES = ['gui/lsf_panel.py', 'gui/license_panel.py']


class DecodeOutputContractTests(unittest.TestCase):
    def test_decode_output_tolerates_invalid_bytes(self):
        # 契约：decode_output 遇非法字节必须替换而不是抛异常
        self.assertEqual(common_lsf.decode_output(b'ok\xff\xfe'), 'ok��')

    def test_strict_str_decode_still_raises(self):
        # 对照：修复前使用的写法确实会抛，证明测试能区分两种写法
        with self.assertRaises(UnicodeDecodeError):
            str(b'ok\xff\xfe', 'utf-8')


class NoStrictDecodeInGuiTests(unittest.TestCase):
    """静态扫描：GUI panel 里不允许再出现严格 utf-8 解码常驻输出。"""

    def test_no_strict_utf8_decode_of_command_output(self):
        offenders = []

        for rel_path in GUI_FILES:
            with open(os.path.join(REPO_ROOT, rel_path), encoding='utf-8') as handle:
                tree = ast.parse(handle.read(), filename=rel_path)

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue

                # 形态一：str(stdout, 'utf-8') / str(stderr, 'utf-8')
                if (isinstance(node.func, ast.Name) and node.func.id == 'str'
                        and len(node.args) >= 2
                        and isinstance(node.args[0], ast.Name)
                        and node.args[0].id in ('stdout', 'stderr')
                        and isinstance(node.args[1], ast.Constant)
                        and node.args[1].value == 'utf-8'):
                    offenders.append(f'{rel_path}:{node.lineno}: str({node.args[0].id}, "utf-8")')

                # 形态二：stdout.decode('utf-8') / stderr.decode('utf-8')
                if (isinstance(node.func, ast.Attribute) and node.func.attr == 'decode'
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ('stdout', 'stderr')
                        and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == 'utf-8'):
                    errors_kw = [k for k in node.keywords if k.arg == 'errors']
                    strict_second_arg = len(node.args) < 2

                    if errors_kw or strict_second_arg:
                        offenders.append(f'{rel_path}:{node.lineno}: {node.func.value.id}.decode("utf-8")')

        self.assertEqual(offenders, [], '严格 utf-8 解码仍存在于 GUI 槽函数中：\n' + '\n'.join(offenders))


if __name__ == '__main__':
    unittest.main()
