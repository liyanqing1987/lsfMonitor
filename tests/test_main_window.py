# -*- coding: utf-8 -*-
################################
# File Name   : test_main_window.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : bmonitor --jobid must accept the array element ids the JOB page
#               supports.
################################

import argparse
import atexit
import os
import shutil
import sys
import tempfile
import unittest

from support import make_install_tree

_TEMP_ROOT = tempfile.mkdtemp()
atexit.register(shutil.rmtree, _TEMP_ROOT, True)
_INSTALL_DIR, _, _ = make_install_tree(_TEMP_ROOT)
_OLD_INSTALL_ENV = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = _INSTALL_DIR
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from gui.main_window import jobid_arg  # noqa: E402

# Leave the process-wide env as we found it and drop the temp config modules,
# so other test modules (e.g. the GUI smoke test) load their own install tree.
if _OLD_INSTALL_ENV is None:
    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
else:
    os.environ['LSFMONITOR_INSTALL_PATH'] = _OLD_INSTALL_ENV

for _module_name in [name for name in sys.modules if name == 'config' or name.startswith('config.')]:
    sys.modules.pop(_module_name, None)


class JobidArgTests(unittest.TestCase):
    def test_array_element_is_accepted(self):
        self.assertEqual(jobid_arg('123[5]'), '123[5]')

    def test_base_id_is_accepted(self):
        self.assertEqual(jobid_arg(' 123 '), '123')

    def test_garbage_is_rejected(self):
        with self.assertRaises(argparse.ArgumentTypeError):
            jobid_arg('1; rm -rf /')


if __name__ == '__main__':
    unittest.main()
