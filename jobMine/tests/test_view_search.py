# -*- coding: utf-8 -*-
################################
# File Name   : test_view_search.py
# Author      : liyanqing.1987
# Created On  : 2026-11-03
# Description : Tests for jobmine_view list keyword matching (exact first,
#               fuzzy fallback).
################################

import argparse
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import briefing, jobmine_core, source  # noqa: E402


class ListSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = self.temp_dir.name
        self.cluster = 'DEMO_CLUSTER'
        flow_dir = os.path.join(self.root, self.cluster, 'jobmine')
        os.makedirs(flow_dir)
        db_file = os.path.join(flow_dir, 'flow.db')
        connection = sqlite3.connect(db_file)
        connection.execute(
            'CREATE TABLE flow (flow_key TEXT PRIMARY KEY, entry_command TEXT, stage TEXT,'
            ' scope TEXT, jobs INTEGER, users INTEGER, fail_rate REAL,'
            ' resolution_status TEXT, status TEXT)')
        connection.execute(
            'CREATE TABLE flow_entry (flow_key TEXT, cwd TEXT, entry_type TEXT,'
            ' entry_path TEXT, entry_target TEXT, jobs INTEGER)')
        connection.execute(
            'CREATE TABLE flow_pending (flow_key TEXT PRIMARY KEY, first_seen TEXT,'
            ' last_seen TEXT, days INTEGER, jobs INTEGER, users INTEGER, fail_rate REAL,'
            ' entry_command TEXT)')
        connection.executemany(
            'INSERT INTO flow_pending VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            [('script:one_off.sh', '20261106', '20261106', 1, 1, 1, 0.0, 'sh one_off.sh'),
             ('make rare_flow', '20261106', '20261106', 1, 3, 1, 33.0, 'make rare_flow')])
        connection.execute(
            'CREATE TABLE flow_resource_stat (flow_key TEXT, queue TEXT, samples INTEGER,'
            ' mem_p50 REAL, mem_p95 REAL, runtime_p95 REAL)')
        connection.executemany(
            'INSERT INTO flow VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [('make ncrun', 'make ncrun SEED=1', 'dv', 'project', 100, 3, 1.0, 'resolved', 'active'),
             ('make ncrun_l @ tb_chn', 'make ncrun_l', 'dv', 'project', 0, 0, 0.0, 'resolved', 'active'),
             ('make other', 'make other', 'dv', 'project', 50, 1, 0.0, 'resolved', 'active')])
        connection.execute(
            "INSERT INTO flow_entry VALUES ('make ncrun', '/p/run', 'make',"
            " '/p/run/Makefile', 'ncrun', 100)")
        connection.commit()
        connection.close()

    def test_pending_flows_are_opt_in_and_skip_one_off(self):
        self.assertNotIn('rare_flow', self.run_list(''))
        text = self.run_list('', include_pending=True)
        self.assertIn('make rare_flow', text)
        self.assertIn('pending=Y', text)
        # A single-job, single-user flow is noise and stays out
        self.assertNotIn('one_off.sh', text)

    def tearDown(self):
        briefing.close_connections()
        self.temp_dir.cleanup()

    def run_list(self, keyword, include_pending=False):
        args = argparse.Namespace(db_root=self.root, cluster=self.cluster, stage='',
                                  keyword=keyword, project='', user='', cwd='',
                                  limit=50, json=False, include_pending=include_pending)
        output = io.StringIO()

        with mock.patch.object(source, 'current_cluster', return_value=self.cluster), \
             contextlib.redirect_stdout(output):
            jobmine_core.cmd_resolve(args, None, None)

        return output.getvalue()

    def test_exact_match_ranks_first_and_keeps_fuzzy(self):
        text = self.run_list('make ncrun')

        # Exact wins on score, but substring hits stay visible: a broader
        # keyword must not return fewer flows than a narrower one.
        lines_list = [line for line in text.splitlines() if 'flow_key=' in line]
        self.assertEqual(len(lines_list), 2)
        self.assertIn('flow_key=make ncrun ', lines_list[0])
        self.assertIn('flow_key=make ncrun_l', lines_list[1])
        self.assertNotIn('make other', text)

    def test_prefix_fallback(self):
        # No standalone "make ncrun_l": prefix match its scoped variants,
        # which are folded into one parent row with a variant count.
        text = self.run_list('make ncrun_l')

        self.assertIn('flow_key=make ncrun_l', text)
        self.assertIn('variants=1', text)
        self.assertNotIn('flow_key=make ncrun ', text)

    def test_substring_fallback(self):
        text = self.run_list('ncrun_l')

        self.assertIn('flow_key=make ncrun_l', text)
        self.assertIn('variants=1', text)
        self.assertNotIn('flow_key=make ncrun ', text)

    def test_typo_never_matches(self):
        # "1" must never match "l", even as a last resort
        text = self.run_list('make ncrun_1')

        self.assertIn('No matching flows.', text)
        self.assertNotIn('make ncrun_l', text)

    def test_find_flows_prefix(self):
        # `show` uses find_flows; it must apply the same exact/prefix/substring tiers
        from unittest import mock

        with mock.patch.object(briefing.storage, 'is_building', return_value=False), \
             mock.patch.object(briefing.storage, 'ensure_schema'):
            rows_list = briefing.find_flows(self.root, self.cluster, 'make ncrun_l')

        self.assertEqual([row[0] for row in rows_list], ['make ncrun_l @ tb_chn'])

    def test_cmd_prefix_tier_keeps_entry_command_matches(self):
        # A stored "cmd:x" key must not hide the higher-traffic flow whose
        # entry_command also starts with the keyword.
        connection = sqlite3.connect(os.path.join(self.root, self.cluster, 'jobmine', 'flow.db'))
        connection.executemany(
            'INSERT INTO flow VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [('cmd:simv', 'simv -sv tb.sv', 'dv', 'project', 3, 1, 0.0, 'resolved', 'active'),
             ('make simv_regress', 'simv -f tb.f', 'dv', 'project', 800, 4, 1.0, 'resolved',
              'active')])
        connection.commit()
        connection.close()

        with mock.patch.object(briefing.storage, 'is_building', return_value=False), \
             mock.patch.object(briefing.storage, 'ensure_schema'):
            rows_list = briefing.find_flows(self.root, self.cluster, 'simv')

        self.assertEqual([row[0] for row in rows_list], ['make simv_regress', 'cmd:simv'])

    def test_find_flows_empty_keyword_returns_every_flow(self):
        connection = sqlite3.connect(os.path.join(self.root, self.cluster, 'jobmine', 'flow.db'))
        connection.execute(
            "INSERT INTO flow VALUES ('cmd:tool', 'tool', 'dv', 'project', 1, 1, 0.0,"
            " 'resolved', 'active')")
        connection.commit()
        connection.close()

        with mock.patch.object(briefing.storage, 'is_building', return_value=False), \
             mock.patch.object(briefing.storage, 'ensure_schema'):
            rows_list = briefing.find_flows(self.root, self.cluster, '')

        self.assertIn('make other', [row[0] for row in rows_list])

    def test_find_flows_typo_rejected(self):
        from unittest import mock

        with mock.patch.object(briefing.storage, 'is_building', return_value=False), \
             mock.patch.object(briefing.storage, 'ensure_schema'):
            rows_list = briefing.find_flows(self.root, self.cluster, 'make ncrun_1')

        self.assertEqual(rows_list, [])


if __name__ == '__main__':
    unittest.main()
