# -*- coding: utf-8 -*-
################################
# File Name   : test_common_ai_safety.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : execute_command safety checks: dangerous-command confirmation,
#               hard-blocked ssh/scp/sftp, timeout passing, output truncation
#               and non-zero exit reporting.
################################

import unittest
from unittest import mock

from common import common_ai

DANGEROUS = ['bkill']


class SafetyTokenTests(unittest.TestCase):
    def test_quotes_do_not_hide_command(self):
        self.assertIn('bkill', common_ai._safety_check_tokens("bki''ll 123"))

    def test_shell_separators_do_not_hide_command(self):
        self.assertIn('bkill', common_ai._safety_check_tokens('bkill 1; echo'))

    def test_wrapper_shell_does_not_hide_command(self):
        self.assertIn('bkill', common_ai._safety_check_tokens("sh -c 'bkill 1'"))

    def test_xargs_does_not_hide_command(self):
        self.assertIn('bkill', common_ai._safety_check_tokens('echo x | xargs bkill'))

    def test_variable_assignment_does_not_hide_command(self):
        for command in ('X=bkill; $X 123', 'a=rm; $a -rf /tmp/x', 'B=bkill;${B} 123'):
            self.assertIn('bkill' if 'bkill' in command else 'rm',
                          common_ai._safety_check_tokens(command))


class ExecuteCommandTests(unittest.TestCase):
    def setUp(self):
        self.confirm_calls = []

        def confirm(command):
            self.confirm_calls.append(command)
            return self.confirm_result

        self.confirm_result = False
        self.confirm_callback = confirm

    def test_obfuscated_bkill_requires_confirmation(self):
        for command in ("bki''ll 123", 'bkill 1; echo', "sh -c 'bkill 1'",
                        'echo x | xargs bkill'):
            with self.subTest(command=command):
                self.confirm_calls.clear()

                with mock.patch.object(common_ai.common, 'run_command') as run_command:
                    result = common_ai.execute_command(
                        command, DANGEROUS, self.confirm_callback)

                self.assertEqual(self.confirm_calls, [command])
                self.assertIn('rejected', result)
                run_command.assert_not_called()

    def test_rejected_returns_rejected_marker(self):
        with mock.patch.object(common_ai.common, 'run_command') as run_command:
            result = common_ai.execute_command(
                'bkill 123', DANGEROUS, self.confirm_callback)

        self.assertIn('User rejected execution of command', result)
        self.assertIn('bkill 123', result)
        run_command.assert_not_called()

    def test_ssh_scp_sftp_are_hard_blocked(self):
        for command in ('ssh n01 ls', '/usr/bin/scp a b', 'sftp host'):
            with self.subTest(command=command):
                with mock.patch.object(common_ai.common, 'run_command') as run_command:
                    result = common_ai.execute_command(
                        command, DANGEROUS, self.confirm_callback)

                self.assertIn('not allowed via run_command', result)
                self.assertEqual(self.confirm_calls, [])
                run_command.assert_not_called()

    def test_confirmed_command_runs_once_with_timeout(self):
        self.confirm_result = True

        with mock.patch.object(
                common_ai.common, 'run_command',
                return_value=(0, b'ok', b'')) as run_command:
            result = common_ai.execute_command(
                'bkill 123', DANGEROUS, self.confirm_callback)

        self.assertEqual(self.confirm_calls, ['bkill 123'])
        run_command.assert_called_once_with('bkill 123', timeout=common_ai.COMMAND_TIMEOUT)
        self.assertEqual(result, 'ok')

    def test_empty_command_is_rejected(self):
        with mock.patch.object(common_ai.common, 'run_command') as run_command:
            result = common_ai.execute_command('   ', DANGEROUS, self.confirm_callback)

        self.assertEqual(result, 'Error: empty command.')
        run_command.assert_not_called()

    def test_long_output_is_truncated(self):
        payload = b'x' * (common_ai.MAX_OUTPUT_LENGTH + 100)

        with mock.patch.object(
                common_ai.common, 'run_command', return_value=(0, payload, b'')):
            result = common_ai.execute_command('ls', DANGEROUS, self.confirm_callback)

        self.assertTrue(result.startswith('x' * common_ai.MAX_OUTPUT_LENGTH))
        self.assertIn('truncated', result)
        self.assertIn(f'total {len(payload)} chars', result)
        self.assertGreater(len(result), common_ai.MAX_OUTPUT_LENGTH)

    def test_nonzero_return_code_reports_stdout_and_stderr(self):
        with mock.patch.object(
                common_ai.common, 'run_command',
                return_value=(2, b'some out', b'some err')):
            result = common_ai.execute_command('false', DANGEROUS, self.confirm_callback)

        self.assertIn('Command exited with code 2.', result)
        self.assertIn('Stdout:\nsome out', result)
        self.assertIn('Stderr:\nsome err', result)


if __name__ == '__main__':
    unittest.main()
