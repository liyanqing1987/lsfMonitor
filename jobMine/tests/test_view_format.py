# -*- coding: utf-8 -*-
################################
# File Name   : test_view_format.py
# Author      : liyanqing.1987
# Created On  : 2026-11-03
# Description : Tests for the jobmine_view list text format.
################################

import os
import sys
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import jobmine_core  # noqa: E402


class FlowLineFormatTests(unittest.TestCase):
    def make_item(self, **overrides):
        item = {
            'cluster': 'DEMO_CLUSTER',
            'flow_key': 'cmd:vm_remote_job2',
            'stage': 'dv',
            'jobs': 293999,
            'score': 293999,
            'entries': [{'entry_type': 'cmd', 'entry_path': ''}],
        }
        item.update(overrides)

        return item

    def test_flow_key_is_first_and_fields_are_labelled(self):
        line = jobmine_core.format_flow_line(self.make_item())

        self.assertTrue(line.strip().startswith('flow_key=cmd:vm_remote_job2'))
        self.assertIn('stage=dv', line)
        self.assertIn('job_num=293999', line)
        self.assertIn('entry_type=cmd', line)
        self.assertIn('entry_path=-', line)
        self.assertNotIn('score=', line)

    def test_keyword_adds_score(self):
        line = jobmine_core.format_flow_line(self.make_item(score=294999), show_score=True)

        self.assertIn('score=294999', line)

    def test_multi_cluster_adds_cluster(self):
        line = jobmine_core.format_flow_line(self.make_item(), show_cluster=True)

        self.assertIn('cluster=DEMO_CLUSTER', line)

    def test_missing_entry_and_stage(self):
        line = jobmine_core.format_flow_line(self.make_item(entries=[], stage=''))

        self.assertIn('stage=-', line)
        self.assertIn('entry_type=-', line)
        self.assertIn('entry_path=-', line)

    def test_make_entry_is_labelled(self):
        item = self.make_item(entries=[{'entry_type': 'make',
                                        'entry_path': '/proj/Makefile'}])
        line = jobmine_core.format_flow_line(item)

        self.assertIn('entry_type=make', line)
        self.assertIn('entry_path=/proj/Makefile', line)


class DeadCliBranchTests(unittest.TestCase):
    """Unreachable CLI rebuild branches must stay removed."""

    def _function_node(self, name):
        import ast

        path = os.path.join(JOBMINE_ROOT, 'engine', 'jobmine_core.py')

        with open(path, encoding='utf-8') as handle:
            tree = ast.parse(handle.read())

        return next(node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == name)

    def test_persona_build_branch_removed(self):
        import ast

        node = self._function_node('cmd_persona')
        attributes = [item.attr for item in ast.walk(node) if isinstance(item, ast.Attribute)]
        self.assertNotIn('build', attributes)

    def test_episodes_rebuild_branch_removed(self):
        import ast

        node = self._function_node('cmd_episodes')
        attributes = [item.attr for item in ast.walk(node) if isinstance(item, ast.Attribute)]
        constants = [item.value for item in ast.walk(node)
                     if isinstance(item, ast.Constant) and isinstance(item.value, str)]
        self.assertNotIn('rebuild', attributes)
        self.assertNotIn('rebuild', constants)


if __name__ == '__main__':
    unittest.main()
