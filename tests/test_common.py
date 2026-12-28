# -*- coding: utf-8 -*-
################################
# File Name   : test_common.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Shared helper tests: command timeout, streaming, Popen
#               failure isolation, safe expression evaluation.
################################

import io
import os
import tempfile
import time
import unittest
from unittest import mock

from common import common


class CommandTests(unittest.TestCase):
    def test_child_env_forces_c_locale(self):
        env = self.mcp_env = common._child_env()

        self.assertEqual(env['LC_ALL'], 'C')
        self.assertIsNot(env, os.environ)

    def test_run_command_stream_forces_c_locale(self):
        fake = mock.Mock()
        fake.stdout = io.BytesIO(b'x\n')
        fake.wait.return_value = 0

        with mock.patch('subprocess.Popen', return_value=fake) as popen:
            list(common.run_command_stream('echo x'))

        self.assertEqual(popen.call_args.kwargs['env']['LC_ALL'], 'C')

    def test_timeout_is_bounded(self):
        started = time.time()
        (code, _stdout, stderr) = common.run_command('sleep 5; echo done', timeout=0.2)
        elapsed = time.time() - started

        self.assertEqual(code, 1)
        self.assertIn(b'timed out', stderr)
        self.assertLess(elapsed, 3.0)

    def test_stream_keeps_blank_and_trailing_lines(self):
        with tempfile.NamedTemporaryFile('w', delete=False, encoding='utf-8') as handle:
            handle.write('a\n\nb\n')
            name = handle.name

        try:
            self.assertEqual(list(common.run_command_stream(f'cat {name}')), ['a', '', 'b', ''])
        finally:
            os.unlink(name)

    def test_stream_without_trailing_newline(self):
        with tempfile.NamedTemporaryFile('w', delete=False, encoding='utf-8') as handle:
            handle.write('a\nb')
            name = handle.name

        try:
            self.assertEqual(list(common.run_command_stream(f'cat {name}')), ['a', 'b'])
        finally:
            os.unlink(name)

    def test_stream_splits_on_lf_only(self):
        # Bare '\r' must stay inside the line, matching decode(...).split('\n')
        payload = b'a\r\nb\rc\n'

        with tempfile.NamedTemporaryFile('wb', delete=False) as handle:
            handle.write(payload)
            name = handle.name

        try:
            self.assertEqual(list(common.run_command_stream(f'cat {name}')),
                             payload.decode('utf-8', 'replace').split('\n'))
        finally:
            os.unlink(name)

    def test_stream_replaces_invalid_utf8(self):
        # Must match decode_output(): invalid bytes become U+FFFD, not dropped
        with tempfile.NamedTemporaryFile('wb', delete=False) as handle:
            handle.write(b'job\xffname\n')
            name = handle.name

        try:
            self.assertEqual(list(common.run_command_stream(f'cat {name}')), ['job�name', ''])
        finally:
            os.unlink(name)

    def test_safe_eval(self):
        self.assertTrue(common.safe_eval_expr("'pd' in groups", {'groups': ['pd']}))
        self.assertEqual(common.safe_eval_expr('len(x) + 1', {'x': [1, 2]}), 3)

        with self.assertRaises(common.SafeEvalError):
            common.safe_eval_expr('__import__("os")', {})


class PopenFailureTests(unittest.TestCase):
    """A Popen OSError must never escape to a Qt slot or a generator caller."""

    def test_run_command_popen_oserror_returns_error_tuple(self):
        with mock.patch('subprocess.Popen', side_effect=OSError(11, 'Resource temporarily unavailable')):
            (code, stdout, stderr) = common.run_command('bhosts')

        self.assertEqual(code, 1)
        self.assertEqual(stdout, b'')
        self.assertIn(b'Failed to start command', stderr)

    def test_run_command_stream_popen_oserror_calls_on_exit(self):
        codes = []

        with mock.patch('subprocess.Popen', side_effect=OSError(11, 'Resource temporarily unavailable')):
            lines = list(common.run_command_stream('bjobs -u all -UF', on_exit=codes.append))

        self.assertEqual(lines, [], 'Popen 失败时流应为空而不是抛异常')
        self.assertEqual(codes, [1], 'on_exit 必须收到失败码 1')
