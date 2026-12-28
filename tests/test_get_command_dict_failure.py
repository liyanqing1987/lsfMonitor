# -*- coding: utf-8 -*-
################################
# File Name   : test_get_command_dict_failure.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : get_command_dict must loudly report a failed LSF command
#               instead of silently returning {} (F4002).
################################

import os
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

sys.path.insert(0, TESTS_DIR)
sys.path.insert(0, REPO_ROOT)

from support import make_install_tree  # noqa: E402

_install_root = tempfile.mkdtemp(prefix='lsfmon_cmd_dict_fail_')
INSTALL_DIR, FAKE_BIN, _ = make_install_tree(_install_root)
sys.path.insert(0, INSTALL_DIR)
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from common import common_lsf  # noqa: E402


class GetCommandDictFailureTests(unittest.TestCase):
    def test_failed_command_prints_error(self):
        # A command that exits non-zero with stderr must raise the Error
        # print; before the fix it returned {} silently
        printed = []
        original_bprint = common_lsf.common.bprint

        def capture_bprint(message, **kwargs):
            printed.append((str(kwargs.get('level', '')), str(message)))

        common_lsf.common.bprint = capture_bprint

        try:
            result = common_lsf.get_command_dict('ls 1>/dev/null 2>&1; exit 3')
        finally:
            common_lsf.common.bprint = original_bprint

        self.assertEqual(result, {})
        errors = [message for level, message in printed if level == 'Error']
        self.assertTrue(any('exit' in message or 'return code' in message for message in errors),
                        'expected an Error print for the failed command, got: %s' % printed)

    def test_successful_command_returns_table(self):
        result = common_lsf.get_command_dict('echo "A B" && echo "1 2"')

        self.assertEqual(result, {'A': ['1'], 'B': ['2']})


if __name__ == '__main__':
    unittest.main()
