# -*- coding: utf-8 -*-
################################
# File Name   : test_run_executor.py
# Author      : liyanqing.1987
# Created On  : 2026-11-03
# Description : RUN executor tests: host classification and output decoding.
################################

import unittest
from unittest.mock import patch

from gui import run_executor


class SshCommandTests(unittest.TestCase):
    def test_command_is_shlex_quoted(self):
        command = run_executor._ssh_command('n01', 'echo "a b"', 'ssh -q')
        self.assertEqual(command, "ssh -q n01 'echo \"a b\"'")


class LooksUnreachableTests(unittest.TestCase):
    def test_ssh_connect_failure_is_unreachable(self):
        for message in (
                'ssh: connect to host n01 port 22: Connection refused',
                'ssh: Could not resolve hostname n01: Name or service not known',
                'ssh: connect to host n01 port 22: Connection timed out',
                'Permission denied (publickey).'):
            self.assertTrue(run_executor._looks_unreachable(255, message))

    def test_remote_command_exit_255_is_not_unreachable(self):
        # A remote command legitimately exiting 255 must stay FAIL, not UNREACH
        self.assertFalse(run_executor._looks_unreachable(255, 'tool failed: exit 255'))
        self.assertFalse(run_executor._looks_unreachable(255, ''))

    def test_non_255_status_is_not_unreachable(self):
        self.assertFalse(run_executor._looks_unreachable(
            0, 'ssh: connect to host n01 port 22: Connection refused'))
        self.assertFalse(run_executor._looks_unreachable(1, 'Connection refused'))


class OutputDecodingTests(unittest.TestCase):
    def test_non_utf8_output_is_not_reported_as_failure(self):
        # A single non-UTF-8 byte (GBK log / binary output) must not turn a
        # successful remote command into FAIL nor discard the output (F3037).
        with patch.object(run_executor, '_ssh_command',
                          return_value="/usr/bin/printf 'ok \\377 done\\n'"):
            result = run_executor._run_on_host('n01', 'ignored', 10, 'ssh -q')

        self.assertEqual(result['status'], 'OK')
        self.assertEqual(result['exit_code'], 0)
        self.assertTrue(result['output'].startswith('ok '))
        self.assertIn('done', result['output'])


if __name__ == '__main__':
    unittest.main()
