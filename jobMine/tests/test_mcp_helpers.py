# -*- coding: utf-8 -*-
################################
# File Name   : test_mcp_helpers.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Unit tests for MCP pagination/redaction/local-first helpers (no
#               server run).
################################

import importlib.util
import os
import sys
import tempfile
import types
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.dirname(JOBMINE_ROOT))


def load_server_module():
    """Import the MCP server with a minimal stub of the optional mcp package."""

    class Server:
        def __init__(self, *args, **kwargs):
            pass

        def list_tools(self):
            return lambda function: function

        def call_tool(self):
            return lambda function: function

    class TextContent:
        def __init__(self, **kwargs):
            self.data = kwargs

    class Tool:
        def __init__(self, **kwargs):
            self.data = kwargs

    server_module = types.ModuleType('mcp.server')
    server_module.Server = Server
    stdio_module = types.ModuleType('mcp.server.stdio')
    stdio_module.stdio_server = lambda: None
    types_module = types.ModuleType('mcp.types')
    types_module.TextContent = TextContent
    types_module.Tool = Tool
    mcp_module = types.ModuleType('mcp')
    mcp_module.server = server_module
    mcp_module.types = types_module
    sys.modules['mcp'] = mcp_module
    sys.modules['mcp.server'] = server_module
    sys.modules['mcp.server.stdio'] = stdio_module
    sys.modules['mcp.types'] = types_module

    path = os.path.join(JOBMINE_ROOT, 'bin', 'jobmine_mcp.py')
    spec = importlib.util.spec_from_file_location('jobmine_mcp_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class McpHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_server_module()

    def test_page_args_bounds(self):
        self.assertEqual(self.module.page_args({}, 20, 200), (20, 0))
        self.assertEqual(self.module.page_args({'limit': 500, 'offset': 20}, 20, 200), (200, 20))
        self.assertEqual(self.module.page_args({'limit': 0, 'offset': -5}, 20, 200), (20, 0))

    def test_redact_fields(self):
        self.module.REDACT_FIELDS = {'api_key', 'token'}
        value = {'api_key': 'secret', 'nested': {'token': 'abc', 'name': 'ok'}}
        self.assertEqual(self.module.redact(value),
                         {'api_key': '***', 'nested': {'token': '***', 'name': 'ok'}})
        self.module.REDACT_FIELDS = set()

    def test_redact_walks_tuple_containers(self):
        # export_cards carries its row lists as tuples; a tuple of dicts must
        # still have its sensitive fields masked (F10212).
        self.module.REDACT_FIELDS = {'token'}

        try:
            self.assertEqual(
                self.module.redact(({'token': 'abc', 'name': 'ok'},)),
                (({'token': '***', 'name': 'ok'}),))
        finally:
            self.module.REDACT_FIELDS = set()

    def test_clusters_returns_current_cluster(self):
        original = self.module.STATE['cluster']
        original_error = self.module.STATE.get('cluster_error', '')

        try:
            self.module.STATE['cluster'] = 'A'
            self.module.STATE['cluster_error'] = ''
            self.assertEqual(self.module.clusters(), ['A'])
            self.module.STATE['cluster'] = '../../evil'

            with self.assertRaises(RuntimeError):
                self.module.clusters()

            self.module.STATE['cluster'] = ''
            self.module.STATE['cluster_error'] = 'not resolved'

            with self.assertRaisesRegex(RuntimeError, 'not resolved'):
                self.module.clusters()
        finally:
            self.module.STATE['cluster'] = original
            self.module.STATE['cluster_error'] = original_error

    def test_health_reports_missing_cluster(self):
        original = self.module.STATE['cluster']
        original_error = self.module.STATE.get('cluster_error', '')

        try:
            self.module.STATE['cluster'] = ''
            self.module.STATE['cluster_error'] = 'not resolved'

            payload = self.module.health({})
        finally:
            self.module.STATE['cluster'] = original
            self.module.STATE['cluster_error'] = original_error

        self.assertEqual(payload['error'], 'not resolved')
        self.assertEqual(payload['clusters'], [])

    def test_resolve_flow_uses_keyword_tier(self):
        storage = self.module.storage
        briefing = self.module.briefing

        with tempfile.TemporaryDirectory() as root:
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            flow_conn.executemany(
                'INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,'
                ' fail_rate, resolution_status, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                [('make ncrun', 'make ncrun SEED=1', 'dv', 'project', 100, 3, 1.0,
                  'resolved', 'active'),
                 ('make ncrun_l @ tb_chn', 'make ncrun_l', 'dv', 'project', 0, 0, 0.0,
                  'resolved', 'active')])
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

            original_root = self.module.STATE['db_root']
            original_cluster = self.module.STATE['cluster']

            try:
                self.module.STATE['db_root'] = root
                self.module.STATE['cluster'] = 'C'
                results = self.module.resolve_flows({'keyword': 'make ncrun', 'limit': 50})
            finally:
                self.module.STATE['db_root'] = original_root
                self.module.STATE['cluster'] = original_cluster
                briefing.close_connections()

            # Exact match ranks first; substring matches are no longer hidden.
            self.assertEqual([item['flow_key'] for item in results],
                             ['make ncrun', 'make ncrun_l'])


if __name__ == '__main__':
    unittest.main()
