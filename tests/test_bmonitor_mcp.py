# -*- coding: utf-8 -*-
################################
# File Name   : test_bmonitor_mcp.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Tests for the hand-written MCP server (bin/bmonitor_mcp.py).
################################

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

from support import cli_env, make_install_tree, repo_path

MCP_PATH = repo_path('bin', 'bmonitor_mcp.py')


def load_mcp_module():
    """Load bin/bmonitor_mcp.py without importing the whole package."""

    spec = importlib.util.spec_from_file_location('bmonitor_mcp', MCP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class McpProtocolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp = load_mcp_module()

    def test_initialize(self):
        response = self.mcp.handle_request({
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
            'params': {'protocolVersion': '2024-11-05'}})

        self.assertEqual(response['id'], 1)
        self.assertEqual(response['result']['protocolVersion'], '2024-11-05')
        self.assertEqual(response['result']['serverInfo']['name'], 'bmonitor')
        self.assertIn('tools', response['result']['capabilities'])

    def test_notifications_have_no_response(self):
        self.assertIsNone(self.mcp.handle_request(
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'}))

    def test_tools_list_is_complete_and_unique(self):
        response = self.mcp.handle_request(
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        tools = response['result']['tools']
        names = [tool['name'] for tool in tools]

        self.assertEqual(len(names), len(set(names)))
        self.assertGreaterEqual(len(tools), 30)
        self.assertIn('job_diagnose', names)
        self.assertIn('db_license_util', names)

        for tool in tools:
            self.assertEqual(tool['inputSchema']['type'], 'object')
            self.assertFalse(tool['inputSchema']['additionalProperties'])

            properties = tool['inputSchema']['properties']

            for generic in ('summary', 'cursor', 'fields', 'page_size', 'budget_bytes'):
                self.assertIn(generic, properties, msg=f'{tool["name"]} missing {generic}')

    def test_db_cluster_util_days_default_matches_cli(self):
        """schema 的默认值必须与 CLI 一致（CLI --days 默认 7）。"""
        response = self.mcp.handle_request(
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        tools = {tool['name']: tool for tool in response['result']['tools']}
        days = tools['db_cluster_util']['inputSchema']['properties']['days']

        self.assertEqual(days['default'], 7)

    def test_license_usage_schema_has_feature(self):
        public = self.mcp._public_tool(self.mcp.TOOL_MAP['license_usage'])

        self.assertIn('feature', public['inputSchema']['properties'])

    def test_run_tool_page_size_and_budget_override(self):
        from unittest import mock

        tool = self.mcp.TOOL_MAP['jobs']
        fake = mock.Mock()
        fake.returncode = 0
        fake.stdout = '{"ok": true}'
        fake.stderr = ''

        with mock.patch.object(self.mcp.subprocess, 'run', return_value=fake) as run:
            self.mcp.run_tool(tool, {'page_size': 50, 'budget_bytes': 10000, 'status': 'RUN'})

        command = run.call_args[0][0]
        self.assertEqual(command[command.index('--page-size') + 1], '50')
        self.assertEqual(command[command.index('--budget-bytes') + 1], '10000')

    def test_run_tool_rejects_invalid_page_size_and_budget(self):
        tool = self.mcp.TOOL_MAP['jobs']

        for arguments in ({'page_size': -1}, {'page_size': 5001},
                          {'budget_bytes': 500}, {'budget_bytes': 1000001}):
            (text, is_error) = self.mcp.run_tool(tool, dict(arguments))

            self.assertTrue(is_error)
            self.assertIn('must be', text)

    def test_null_page_size_uses_tool_default_not_zero(self):
        # A client sending {"page_size": null} means "use the default"; a bare
        # `or 0` used to turn that into "no paging" and skip --page-size.
        from unittest import mock

        tool = self.mcp.TOOL_MAP['jobs']
        fake = mock.Mock()
        fake.returncode = 0
        fake.stdout = '{"ok": true}'
        fake.stderr = ''

        with mock.patch.object(self.mcp.subprocess, 'run', return_value=fake) as run:
            self.mcp.run_tool(tool, {'page_size': None, 'status': 'RUN'})

        command = run.call_args[0][0]
        self.assertIn('--page-size', command, 'null 必须回退到工具默认而不是关闭分页')
        self.assertEqual(command[command.index('--page-size') + 1],
                         str(self.mcp.DEFAULT_PAGE_SIZE))

    def test_explicit_zero_page_size_still_disables_paging(self):
        from unittest import mock

        tool = self.mcp.TOOL_MAP['jobs']
        fake = mock.Mock()
        fake.returncode = 0
        fake.stdout = '{"ok": true}'
        fake.stderr = ''

        with mock.patch.object(self.mcp.subprocess, 'run', return_value=fake) as run:
            self.mcp.run_tool(tool, {'page_size': 0, 'status': 'RUN'})

        command = run.call_args[0][0]
        self.assertNotIn('--page-size', command, '显式 0 仍必须表示不分页')

    def test_null_summary_keeps_tool_default_summary(self):
        # job_output defaults to a head/tail summary; summary=null must not
        # flip it to full text (bool(None) is False).
        from unittest import mock

        tool = self.mcp.TOOL_MAP['job_output']
        fake = mock.Mock()
        fake.returncode = 0
        fake.stdout = '{"ok": true}'
        fake.stderr = ''

        with mock.patch.object(self.mcp.subprocess, 'run', return_value=fake) as run:
            self.mcp.run_tool(tool, {'jobid': '123', 'summary': None})

        command = run.call_args[0][0]
        self.assertIn('--summary', command, 'summary=null 必须回退到工具默认（摘要模式）')

    def test_unknown_method(self):
        response = self.mcp.handle_request(
            {'jsonrpc': '2.0', 'id': 3, 'method': 'no/such'})

        self.assertEqual(response['error']['code'], -32601)

    def test_unknown_notification_gets_no_response(self):
        response = self.mcp.handle_request(
            {'jsonrpc': '2.0', 'method': 'no/such'})

        self.assertIsNone(response)

    def test_non_object_params_is_invalid_params(self):
        response = self.mcp.handle_request(
            {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/list', 'params': []})

        self.assertEqual(response['error']['code'], -32602)

    def test_unknown_tool(self):
        response = self.mcp.handle_request({
            'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {'name': 'nope', 'arguments': {}}})

        self.assertEqual(response['error']['code'], -32602)

    def test_required_arguments_in_schema(self):
        tool = self.mcp.TOOL_MAP['job_diagnose']
        public = self.mcp._public_tool(tool)

        self.assertEqual(set(public['inputSchema']['required']), {'jobid', 'issue'})
        self.assertEqual(public['inputSchema']['properties']['issue']['enum'],
                         ['pend', 'slow', 'fail'])


class BuildArgvTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp = load_mcp_module()

    def build(self, tool_name, arguments):
        tool = self.mcp.TOOL_MAP[tool_name]

        return self.mcp._build_argv(tool, arguments, 200, 60000, False)

    def test_valid_job_diagnose(self):
        (argv, error) = self.build('job_diagnose', {'jobid': '202', 'issue': 'pend'})

        self.assertEqual(error, '')
        self.assertEqual(argv[:3], ['job', '202', '--diagnose'])
        self.assertIn('--envelope', argv)
        self.assertIn('--compact', argv)
        self.assertIn('--budget-bytes', argv)

    def test_invalid_jobid(self):
        (argv, error) = self.build('job_detail', {'jobid': '1; rm -rf /'})

        self.assertIsNone(argv)
        self.assertIn('Invalid jobid', error)

    def test_unknown_argument(self):
        (argv, error) = self.build('jobs', {'nope': 1})

        self.assertIsNone(argv)
        self.assertIn('Unknown argument', error)

    def test_unknown_argument_suggests_contract_and_tool_params(self):
        # The suggestion list must cover the generic contract options too:
        # every tool accepts them, so a typo of "summary" must not be told
        # that the tool takes no arguments at all.
        (argv, error) = self.build('cluster_info', {'summar': True})

        self.assertIsNone(argv)

        for name in ('summary', 'cursor', 'fields', 'page_size', 'budget_bytes'):
            self.assertIn(name, error, msg=f'contract option "{name}" missing from suggestion')

        self.assertNotIn('(none)', error)

        # Tool-specific params still appear alongside the contract options
        (argv, error) = self.build('db_host_jobs', {'hosst': 'cmp01'})

        self.assertIsNone(argv)
        self.assertIn('host', error)
        self.assertIn('days', error)

    def test_required_argument_missing(self):
        (argv, error) = self.build('job_diagnose', {'jobid': '202'})

        self.assertIsNone(argv)
        self.assertIn('Missing required argument', error)

    def test_enum_validation(self):
        (argv, error) = self.build('job_diagnose', {'jobid': '202', 'issue': 'explode'})

        self.assertIsNone(argv)
        self.assertIn('must be one of', error)

    def test_integer_bounds(self):
        (argv, error) = self.build('pending_reasons', {'top': 0})

        self.assertIsNone(argv)
        self.assertIn('must be >= 1', error)

    def test_boolean_flag(self):
        (argv, error) = self.build('db_host_util', {'host': 'cmp01', 'daily': True})

        self.assertEqual(error, '')
        self.assertIn('--daily', argv)

    def test_boolean_string_spellings(self):
        # lenient clients send booleans as strings; bool('false') is True
        self.assertFalse(self.mcp._to_bool('false'))
        self.assertFalse(self.mcp._to_bool('0'))
        self.assertTrue(self.mcp._to_bool('true'))
        self.assertFalse(self.mcp._to_bool(False))
        self.assertTrue(self.mcp._to_bool(True))

    def test_boolean_string_false_does_not_set_the_flag(self):
        (argv, error) = self.build('db_host_util', {'host': 'cmp01', 'daily': 'false'})

        self.assertEqual(error, '')
        self.assertNotIn('--daily', argv)

    def test_no_page_size_for_pending_reasons(self):
        tool = self.mcp.TOOL_MAP['pending_reasons']
        (argv, _error) = self.mcp._build_argv(tool, {'top': 5}, 0, 60000, False)

        self.assertNotIn('--page-size', argv)

    def test_string_value_starting_with_dash_is_rejected(self):
        # A leading dash would be eaten by argparse as a new option instead of
        # a value, surfacing a confusing CLI error instead of a tool error
        (argv, error) = self.build('jobs', {'user': '--sort'})

        self.assertIsNone(argv)
        self.assertIn('must not start with', error)

    def test_license_string_params_are_validated(self):
        (argv, error) = self.build('license', {'feature': 'bad feature!'})

        self.assertIsNone(argv)
        self.assertIn('Invalid feature', error)

    def test_cursor_argument_passes_through(self):
        (argv, error) = self.build('db_jobs', {'cursor': 'eyJvIjoyMDB9'})

        self.assertEqual(error, '')
        self.assertIn('--cursor', argv)
        self.assertEqual(argv[argv.index('--cursor') + 1], 'eyJvIjoyMDB9')

    def test_invalid_cursor_is_rejected(self):
        (argv, error) = self.build('db_jobs', {'cursor': 'bad cursor!!'})

        self.assertIsNone(argv)
        self.assertIn('Invalid cursor', error)

    def test_none_optional_argument_is_skipped(self):
        (argv, error) = self.build('jobs', {'user': None})

        self.assertEqual(error, '')
        self.assertNotIn('--user', argv)

    def test_none_required_argument_is_rejected(self):
        (argv, error) = self.build('job_detail', {'jobid': None})

        self.assertIsNone(argv)
        self.assertIn('Missing required argument', error)

    def test_none_budget_uses_tool_default(self):
        from unittest import mock

        tool = self.mcp.TOOL_MAP['jobs']
        fake = mock.Mock()
        fake.returncode = 0
        fake.stdout = '{"ok": true}'
        fake.stderr = ''

        with mock.patch.object(self.mcp.subprocess, 'run', return_value=fake) as run:
            self.mcp.run_tool(tool, {'budget_bytes': None})

        command = run.call_args[0][0]
        self.assertEqual(command[command.index('--budget-bytes') + 1], '60000')

    def test_none_cursor_is_ignored(self):
        # JSON null must not become the literal string "None": that passes the
        # cursor regex and the CLI then silently degrades to page 1
        (argv, error) = self.build('db_jobs', {'cursor': None})

        self.assertEqual(error, '')
        self.assertNotIn('--cursor', argv)

    def test_none_fields_is_ignored(self):
        (argv, error) = self.build('db_jobs', {'fields': None})

        self.assertEqual(error, '')
        self.assertNotIn('--fields', argv)

    def test_fields_argument_passes_through(self):
        (argv, error) = self.build('db_jobs', {'fields': 'job_id,status'})

        self.assertEqual(error, '')
        self.assertIn('--fields', argv)
        self.assertEqual(argv[argv.index('--fields') + 1], 'job_id,status')

    def test_invalid_fields_is_rejected(self):
        (argv, error) = self.build('db_jobs', {'fields': 'job_id status'})

        self.assertIsNone(argv)
        self.assertIn('Invalid fields', error)


def _cli_leaf_commands():
    """Parse bmonitor_cli.py's main() for leaf subcommands and their flags.

    Reads the argparse wiring from source so a new CLI command or flag shows
    up here without maintaining a second hard-coded list. Returns
    {command: {'flags': set(), 'positional': set()}} where db subcommands are
    keyed 'db:<name>'.
    """

    import ast

    tree = ast.parse(open(repo_path('bin', 'bmonitor_cli.py'), encoding='utf-8').read())
    main_fn = next(node for node in tree.body
                   if isinstance(node, ast.FunctionDef) and node.name == 'main')

    def literal(node):
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None

    parser_vars = {}
    commands = {}

    def command_key(func, call):
        if not (isinstance(func, ast.Attribute) and func.attr == 'add_parser'
                and isinstance(func.value, ast.Name) and call.args):
            return None

        name = literal(call.args[0])

        if name is None:
            return None

        if func.value.id == 'db_subparsers':
            return 'db:' + name

        if func.value.id == 'subparsers':
            return name

        return None

    # Pass 1: map parser variable names to command keys
    for node in ast.walk(main_fn):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue

        target = node.targets[0]
        call = node.value

        if not (isinstance(target, ast.Name) and isinstance(call, ast.Call)):
            continue

        key = command_key(call.func, call)

        if key is None:
            continue

        parser_vars[target.id] = key
        commands[key] = {'flags': set(), 'positional': set()}

    # Command parsers registered without a variable (queues, cluster-info, ...)
    # still count as leaf commands; record them with no arguments
    for node in ast.walk(main_fn):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue

        key = command_key(node.func, node)

        if key is not None and key not in commands:
            commands[key] = {'flags': set(), 'positional': set()}

    # Pass 2: attach arguments to the owning parser
    for node in ast.walk(main_fn):
        func = getattr(node, 'func', None)

        if not (isinstance(func, ast.Attribute) and func.attr == 'add_argument'):
            continue

        if not (isinstance(func.value, ast.Name) and func.value.id in parser_vars):
            continue

        flags = [arg.value for arg in node.args
                 if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]

        if not flags:
            continue

        entry = commands[parser_vars[func.value.id]]

        if flags[0].startswith('--'):
            entry['flags'].add(flags[0][2:].replace('-', '_'))
        elif not flags[0].startswith('-'):
            entry['positional'].add(flags[0])

    return commands


class McpCliAlignmentTest(unittest.TestCase):
    """Guard the 1:1 mapping between MCP tools and bmonitor_cli subcommands."""

    @classmethod
    def setUpClass(cls):
        cls.mcp = load_mcp_module()
        cls.cli = _cli_leaf_commands()

    @staticmethod
    def _tool_command(tool):
        command = tool['command']
        names = {param['name'] for param in tool.get('params', [])}

        if command[0] == 'db':
            return 'db:' + command[1]

        # `job` is split into job_detail / job_diagnose; only the diagnose tool
        # maps to the CLI's job-diagnose registry entry
        if command[0] == 'job' and 'issue' in names:
            return 'job'

        return command[0]

    def test_every_cli_command_has_a_tool(self):
        covered = {self._tool_command(tool) for tool in self.mcp.TOOLS}

        # 'db' is only a group node, never invoked on its own
        missing = set(self.cli) - covered - {'db'}

        self.assertEqual(missing, set(), msg=f'CLI commands without an MCP tool: {sorted(missing)}')

    def test_every_tool_maps_to_a_cli_command(self):
        unknown = {self._tool_command(tool) for tool in self.mcp.TOOLS} - set(self.cli)

        self.assertEqual(unknown, set(), msg=f'MCP tools without a CLI command: {sorted(unknown)}')

    def test_tool_flags_exist_in_cli(self):
        for tool in self.mcp.TOOLS:
            command = self._tool_command(tool)
            positional = [p for p in tool.get('params', []) if p.get('positional')]

            for param in tool.get('params', []):
                if not param.get('flag'):
                    continue

                # The MCP name is the CLI flag without the leading dashes
                name = param['flag'][2:].replace('-', '_')

                self.assertIn(name, self.cli[command]['flags'],
                              msg=f'{tool["name"]}: "--{name}" is not an argument of CLI "{command}"')

            # Positional values are passed by order, so the argv text does not
            # depend on the name; the names must still agree so callers see one
            # convention across MCP and CLI.
            self.assertEqual({param['name'] for param in positional},
                             self.cli[command]['positional'],
                             msg=f'{tool["name"]}: positional names differ from CLI "{command}"')

    def test_cli_flags_are_exposed_by_tool(self):
        # The other direction: a CLI flag the MCP never surfaces is a silent
        # capability gap (db_jobs --host and db_efficiency --low-cpu were both
        # missing). `job_detail` legitimately omits --diagnose because the
        # dedicated job_diagnose tool owns that flag.
        intentional = {('job_detail', 'diagnose')}
        gaps = {}

        for tool in self.mcp.TOOLS:
            command = self._tool_command(tool)
            exposed = {p['flag'][2:].replace('-', '_')
                       for p in tool.get('params', []) if p.get('flag')}
            missing = {name for name in self.cli[command]['flags'] - exposed
                       if (tool['name'], name) not in intentional}

            if missing:
                gaps[tool['name']] = sorted(missing)

        # Report every gap at once; failing on the first one hides the rest
        self.assertEqual(gaps, {}, msg=f'CLI flags not exposed: {gaps}')


class McpProtocolGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp = load_mcp_module()

    def test_non_string_method_returns_invalid_request(self):
        response = self.mcp.handle_request({'jsonrpc': '2.0', 'id': 1, 'method': 123})

        self.assertEqual(response['error']['code'], -32600)

    def test_non_string_method_notification_is_silent(self):
        response = self.mcp.handle_request({'jsonrpc': '2.0', 'method': 123})

        self.assertIsNone(response)


class McpEndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = cls.temp_dir.name
        (cls.install_dir, cls.fake_bin, _db_dir) = make_install_tree(cls.root)

        bin_dir = os.path.join(cls.install_dir, 'bin')
        os.makedirs(bin_dir, exist_ok=True)

        for name in ('bmonitor_cli.py', 'bmonitor_mcp.py'):
            os.symlink(repo_path('bin', name), os.path.join(bin_dir, name))

        cls.env = cli_env(cls.install_dir, cls.fake_bin)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_session(self, messages):
        process = subprocess.run(
            [sys.executable, MCP_PATH],
            input='\n'.join(json.dumps(message) for message in messages) + '\n',
            capture_output=True, text=True, encoding='utf-8',
            env=self.env, timeout=120)

        self.assertEqual(process.returncode, 0, msg=process.stderr[:800])

        return [json.loads(line) for line in process.stdout.splitlines() if line.strip()]

    def test_initialize_list_and_call(self):
        responses = self.run_session([
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
             'params': {'protocolVersion': '2024-11-05', 'capabilities': {},
                        'clientInfo': {'name': 'test', 'version': '1'}}},
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
             'params': {'name': 'jobs', 'arguments': {'status': 'RUN'}}},
        ])

        # The notification produces no response, so four messages -> three replies
        self.assertEqual([item.get('id') for item in responses], [1, 2, 3])
        self.assertGreaterEqual(len(responses[1]['result']['tools']), 30)

        content = responses[2]['result']['content'][0]['text']
        envelope = json.loads(content)
        self.assertTrue(envelope['ok'])
        self.assertEqual(envelope['schema_version'], '1.0')
        self.assertEqual(envelope['data'][0]['status'], 'RUN')

    def test_invalid_argument_is_tool_error(self):
        responses = self.run_session([
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
             'params': {'name': 'job_diagnose',
                        'arguments': {'jobid': '202', 'issue': 'explode'}}},
        ])

        result = responses[0]['result']
        self.assertTrue(result['isError'])
        self.assertIn('must be one of', result['content'][0]['text'])

    def test_cursor_pagination_through_tools(self):
        first = self.run_session([
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
             'params': {'name': 'jobs', 'arguments': {'page_size': 1}}},
        ])[0]
        envelope = json.loads(first['result']['content'][0]['text'])

        self.assertEqual(envelope['returned'], 1)
        self.assertEqual(envelope['total'], 2)
        self.assertIsNotNone(envelope['next_cursor'])

        second = self.run_session([
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
             'params': {'name': 'jobs',
                        'arguments': {'page_size': 1, 'cursor': envelope['next_cursor']}}},
        ])[0]
        page2 = json.loads(second['result']['content'][0]['text'])

        self.assertEqual(page2['data'][0]['job_id'], 102)

    def test_stdout_is_pure_json_rpc(self):
        responses = self.run_session([
            {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
        ])

        self.assertEqual(responses[0]['result'], {})

    def test_non_object_json_line_returns_invalid_request(self):
        # "42" is valid JSON but not an object: the server must answer with
        # -32600 and keep serving the queued requests instead of dying.
        process = subprocess.run(
            [sys.executable, MCP_PATH],
            input='42\n' + json.dumps(
                {'jsonrpc': '2.0', 'id': 2, 'method': 'ping', 'params': {}}) + '\n',
            capture_output=True, text=True, encoding='utf-8',
            env=self.env, timeout=120)

        self.assertEqual(process.returncode, 0, msg=process.stderr[:800])

        responses = [json.loads(line) for line in process.stdout.splitlines() if line.strip()]
        self.assertEqual(responses[0]['error']['code'], -32600)
        self.assertEqual(responses[-1]['id'], 2)


if __name__ == '__main__':
    unittest.main()
