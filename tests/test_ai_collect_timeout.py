# -*- coding: utf-8 -*-
################################
# File Name   : test_ai_collect_timeout.py
# Author      : liyanqing.1987
# Created On  : 2026-11-07
# Description : AI report collectors must run scheduler commands with a
#               timeout; AI SDK clients must be built with a read timeout.
################################

import ast
import sys
import unittest
from unittest import mock

from common import common_ai


class CollectTimeoutTests(unittest.TestCase):
    def test_every_run_command_call_passes_timeout(self):
        tree = ast.parse(open(common_ai.__file__, encoding='utf-8').read())
        missing = []

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            func = node.func

            if (isinstance(func, ast.Attribute) and func.attr == 'run_command'
                    and isinstance(func.value, ast.Name) and func.value.id == 'common'):
                if not any(keyword.arg == 'timeout' for keyword in node.keywords):
                    missing.append(node.lineno)

        self.assertEqual(missing, [], 'run_command calls without timeout: %s' % missing)

    def test_render_command_output_default_timeout(self):
        calls = {}

        def fake_run_command(command, timeout=None, **_kwargs):
            calls[command] = timeout
            return (0, b'ok', b'')

        with mock.patch.object(common_ai.common, 'run_command', fake_run_command):
            common_ai._render_command_output('bjobs -u all -w')

        self.assertEqual(calls['bjobs -u all -w'], common_ai.COMMAND_TIMEOUT)

    def test_render_command_output_explicit_none_still_passes_through(self):
        calls = {}

        def fake_run_command(command, timeout=None, **_kwargs):
            calls[command] = timeout
            return (0, b'ok', b'')

        with mock.patch.object(common_ai.common, 'run_command', fake_run_command):
            common_ai._render_command_output('bjobs -u all -w', timeout=5)

        self.assertEqual(calls['bjobs -u all -w'], 5)


class AiClientTimeoutTests(unittest.TestCase):
    def test_anthropic_client_gets_timeout(self):
        common_ai.AiChatThread._anthropic_client_cache.clear()
        fake_client = mock.Mock()
        fake_module = mock.MagicMock()
        fake_module.Anthropic.return_value = fake_client

        with mock.patch.dict(sys.modules, {'anthropic': fake_module}):
            thread = mock.Mock(spec_set=['api_base_url', 'api_key'])
            thread.api_base_url = 'http://example/v1'
            thread.api_key = 'k'
            result = common_ai.AiChatThread._get_anthropic_client(thread)

        self.assertIs(result, fake_client)
        self.assertEqual(fake_module.Anthropic.call_args.kwargs.get('timeout'), 120.0)

    def test_openai_client_gets_timeout(self):
        common_ai.AiChatThread._openai_client_cache.clear()
        fake_client = mock.Mock()
        fake_module = mock.MagicMock()
        fake_module.OpenAI.return_value = fake_client

        with mock.patch.dict(sys.modules, {'openai': fake_module}):
            thread = mock.Mock(spec_set=['api_base_url', 'api_key', 'debug'])
            thread.api_base_url = 'http://example/v1'
            thread.api_key = 'k'
            thread.debug = False
            result = common_ai.AiChatThread._get_openai_client(thread)

        self.assertIs(result, fake_client)
        self.assertEqual(fake_module.OpenAI.call_args.kwargs.get('timeout'), 120.0)


if __name__ == '__main__':
    unittest.main()
