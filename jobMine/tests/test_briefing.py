# -*- coding: utf-8 -*-
################################
# File Name   : test_briefing.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : Briefing must show only the current revision's sessions and
#               survive a missing revision count.
################################

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import briefing, storage  # noqa: E402


class BriefingRevisionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(briefing.close_connections)

    def _write_flow_db(self, root, current_revision):
        base = storage.store_dir(root, 'C')
        os.makedirs(base, exist_ok=True)
        connection = sqlite3.connect(os.path.join(base, 'flow.db'))
        connection.execute(
            'CREATE TABLE flow (flow_key TEXT, entry_command TEXT, stage TEXT, scope TEXT,'
            ' jobs INTEGER, users INTEGER, fail_rate REAL, first_seen TEXT, last_seen TEXT,'
            ' resolution_status TEXT, current_revision INTEGER, cum_jobs INTEGER, cum_users INTEGER)')
        connection.execute(
            "INSERT INTO flow VALUES ('cmd:x','x','dv','project',5,1,0,"
            "'20261101','20261105','resolved',?,5,1)", (current_revision,))
        connection.execute('CREATE TABLE flow_revision (flow_key TEXT, revision INTEGER,'
                           ' structure_hash TEXT, first_seen TEXT, last_seen TEXT,'
                           ' changed_steps TEXT, changed_vars TEXT, changed_configs TEXT,'
                           ' is_current INTEGER)')
        connection.execute("INSERT INTO flow_revision VALUES"
                           " ('cmd:x',1,'h1','20261101','20261102','','','',0)")
        connection.execute("INSERT INTO flow_revision VALUES"
                           " ('cmd:x',2,'h2','20261103','20261105','','','',1)")
        connection.execute('CREATE TABLE flow_session (flow_key TEXT, revision INTEGER,'
                           ' session_name TEXT, jobs INTEGER, parallel INTEGER,'
                           ' groups TEXT, tests TEXT, updated TEXT)')
        connection.execute("INSERT INTO flow_session VALUES"
                           " ('cmd:x',1,'OLD_SESSION',100,1,'{}','[]','')")
        connection.execute("INSERT INTO flow_session VALUES"
                           " ('cmd:x',2,'NEW_SESSION',1,1,'{}','[]','')")
        connection.commit()
        connection.close()

    def test_only_current_revision_sessions_are_shown(self):
        with tempfile.TemporaryDirectory() as root:
            self._write_flow_db(root, 2)

            result = briefing.collect_briefing(root, 'C', 'cmd:x')

            self.assertEqual([item['session'] for item in result['sessions']], ['NEW_SESSION'])

    def test_missing_revision_rows_do_not_crash(self):
        with tempfile.TemporaryDirectory() as root:
            self._write_flow_db(root, 1)
            real_read_rows = briefing.read_rows

            def fake_read_rows(db_path, query, parameters=()):
                if 'COUNT(*) FROM flow_revision' in query:
                    return []

                return real_read_rows(db_path, query, parameters)

            with mock.patch.object(briefing, 'read_rows', side_effect=fake_read_rows):
                result = briefing.collect_briefing(root, 'C', 'cmd:x')

            self.assertIsNotNone(result)
            self.assertEqual(result['flow_key'], 'cmd:x')
            self.assertEqual(result['revision_count'], 1)


class PathHeadKeptTests(unittest.TestCase):
    """A long path must keep its leading directories: the tail alone often
    names only a block or case and no longer says which directory it is."""

    def setUp(self):
        self.long_cwd = ('/ic/data/proj/orca2/users/someone/block_aaaaaaaaaa/'
                         'case_bbbbbbbbbb/run_cccccccccc')

    def test_head_path_keeps_the_leading_directories(self):
        shown = briefing.head_path(self.long_cwd)

        self.assertTrue(shown.startswith('/ic/data/proj/orca2'), shown)
        self.assertLessEqual(len(shown), 70)
        self.assertTrue(shown.endswith('...'))

        self.assertEqual(briefing.head_path('/short/path'), '/short/path')
        self.assertEqual(briefing.head_path(''), '')

    def test_render_uses_head_path_for_cwd_and_files(self):
        with tempfile.TemporaryDirectory() as root:
            storage.ensure_schema(root, 'C', migrate=False)
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
                " cum_jobs, cum_users, last_active, status)"
                " VALUES ('cmd:x','x','dv','project',5,1,0,'20261101','20261105',"
                "'resolved',1,5,1,'20261105','active')")
            flow_conn.execute(
                'INSERT INTO flow_entry (flow_key, cwd, entry_type, entry_path,'
                ' entry_target, jobs) VALUES (?,?,?,?,?,3)',
                ('cmd:x', self.long_cwd, 'cmd', '', ''))
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

            briefing.close_connections()
            briefing_dict = briefing.collect_briefing(root, 'C', 'cmd:x')

            self.assertTrue(briefing_dict.get('entries'))

            with mock.patch.object(briefing, 'head_path',
                                   wraps=briefing.head_path) as spy:
                text = briefing.render_text(briefing_dict, 'C')

            self.assertTrue(text.startswith('# 任务简报: cmd:x'))

            used_on = [call.args[0] for call in spy.call_args_list]

            self.assertIn(self.long_cwd, used_on)


class ToolVersionBriefingTests(unittest.TestCase):
    """The tool version block must carry the per-version job count, and must
    still render against a store written before the jobs column existed."""

    def _seed(self, root, with_jobs=True):
        storage.ensure_schema(root, 'C', migrate=False)
        flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
        flow_conn.execute(
            "INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
            " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
            " cum_jobs, cum_users, last_active, status)"
            " VALUES ('cmd:x','x','dv','project',5,1,0,'20261101','20261105',"
            "'resolved',1,5,1,'20261105','active')")

        if with_jobs:
            flow_conn.execute(
                'INSERT INTO flow_tool_version (flow_key, revision, tool, version,'
                ' source, jobs, last_seen) VALUES (?,?,?,?,?,?,?)',
                ('cmd:x', 1, 'xrun', '25.06', 'module', 7, '20261105'))
        else:
            flow_conn.execute(
                'INSERT INTO flow_tool_version (flow_key, revision, tool, version,'
                ' source) VALUES (?,?,?,?,?)',
                ('cmd:x', 1, 'xrun', '25.06', 'module'))

        flow_conn.commit()
        flow_conn.close()
        trace_conn.close()
        case_conn.close()

    def test_tool_versions_carry_the_job_count(self):
        with tempfile.TemporaryDirectory() as root:
            self._seed(root)
            briefing.close_connections()
            briefing_dict = briefing.collect_briefing(root, 'C', 'cmd:x')

        versions = briefing_dict['tool_versions']
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]['jobs'], 7)

    def test_failure_modes_merge_days_before_ranking(self):
        """A 1/1=100% single-day row must not outrank a multi-day hotspot."""
        with tempfile.TemporaryDirectory() as root:
            storage.ensure_schema(root, 'C', migrate=False)
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
                " cum_jobs, cum_users, last_active, status)"
                " VALUES ('cmd:x','x','dv','project',100,1,0,'20261101','20261105',"
                "'resolved',1,100,1,'20261105','active')")
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.execute(
                "INSERT INTO failure_case (case_id, flow_key, cluster, group_name, case_name,"
                " signature, jobs, fails, fail_rate, first_seen, last_seen, sample_jobs,"
                " resource_profile, log_excerpt, outcome, artifact_path)"
                " VALUES ('c1','cmd:x','C','grp','tiny','exit=2',1,1,100.0,"
                "'20261101','20261101','1','{}','','tool_error','')")
            case_conn.executemany(
                "INSERT INTO failure_case (case_id, flow_key, cluster, group_name, case_name,"
                " signature, jobs, fails, fail_rate, first_seen, last_seen, sample_jobs,"
                " resource_profile, log_excerpt, outcome, artifact_path)"
                " VALUES (?, 'cmd:x', 'C', 'grp', 'big', 'exit=2', 100, 30, 30.0,"
                " ?, ?, '1', '{}', 'Error boom', 'tool_error', '')",
                [('c2', '20261102', '20261102'), ('c3', '20261103', '20261103')])
            case_conn.commit()
            case_conn.close()

            briefing.close_connections()
            briefing_dict = briefing.collect_briefing(root, 'C', 'cmd:x')

        modes = briefing_dict['failure_modes']
        self.assertEqual(modes[0]['case'], 'big')
        self.assertEqual(modes[0]['fails'], 60)
        self.assertEqual(modes[0]['jobs'], 200)
        self.assertEqual(modes[-1]['case'], 'tiny')

    def test_param_domains_rank_by_usage_not_value_count(self):
        """A param with one value used 55000 times is more useful than a random
        SEED with 50 distinct values."""
        with tempfile.TemporaryDirectory() as root:
            storage.ensure_schema(root, 'C', migrate=False)
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
                " cum_jobs, cum_users, last_active, status)"
                " VALUES ('cmd:x','x','dv','project',60000,1,0,'20261101','20261105',"
                "'resolved',1,60000,1,'20261105','active')")
            flow_conn.executemany(
                'INSERT INTO flow_param (flow_key, param, value, count) VALUES (?,?,?,?)',
                [('cmd:x', 'UVM_TESTNAME', f't{i}', 1) for i in range(50)]
                + [('cmd:x', 'OVL_SEVERITY_DEFAULT', '0', 55000)])
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

            briefing.close_connections()
            briefing_dict = briefing.collect_briefing(root, 'C', 'cmd:x')

        params_list = briefing_dict['param_domains']
        self.assertEqual(params_list[0]['param'], 'OVL_SEVERITY_DEFAULT')
        self.assertEqual(params_list[0]['values'], 1)

    def test_revision_impact_reports_per_revision_fail_rate(self):
        with tempfile.TemporaryDirectory() as root:
            storage.ensure_schema(root, 'C', migrate=False)
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
                " cum_jobs, cum_users, last_active, status)"
                " VALUES ('cmd:x','x','dv','project',100,1,0,'20261101','20261105',"
                "'resolved',2,100,1,'20261105','active')")
            flow_conn.executemany(
                "INSERT INTO flow_revision (flow_key, revision, structure_hash, first_seen,"
                " last_seen, changed_steps, changed_vars, changed_configs, is_current)"
                " VALUES ('cmd:x', ?, ?, ?, ?, ?, 0, 0, ?)",
                [(1, 'h1', '20261101', '20261102', 0, 0),
                 (2, 'h2', '20261103', '20261105', 1, 1)])
            flow_conn.executemany(
                'INSERT INTO flow_day (flow_key, date, jobs, users, fails) VALUES (?,?,?,1,?)',
                [('cmd:x', '20261101', 10, 5), ('cmd:x', '20261102', 10, 5),
                 ('cmd:x', '20261103', 40, 2), ('cmd:x', '20261105', 40, 2)])
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

            briefing.close_connections()
            impact = briefing.revision_impact(root, 'C', 'cmd:x')

        self.assertEqual(impact[1], {'jobs': 20, 'fails': 10, 'fail_rate': 50.0})
        self.assertEqual(impact[2], {'jobs': 80, 'fails': 4, 'fail_rate': 5.0})

    def test_revision_impact_assigns_overlapping_days_once(self):
        """Overlapping revision windows must not double-count a day."""
        with tempfile.TemporaryDirectory() as root:
            storage.ensure_schema(root, 'C', migrate=False)
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
                " cum_jobs, cum_users, last_active, status)"
                " VALUES ('cmd:x','x','dv','project',100,1,0,'20261101','20261105',"
                "'resolved',2,100,1,'20261105','active')")
            flow_conn.executemany(
                "INSERT INTO flow_revision (flow_key, revision, structure_hash, first_seen,"
                " last_seen, changed_steps, changed_vars, changed_configs, is_current)"
                " VALUES ('cmd:x', ?, ?, ?, ?, ?, 0, 0, ?)",
                [(1, 'h1', '20261101', '20261105', 0, 0),
                 (2, 'h2', '20261103', '20261105', 1, 1)])
            flow_conn.executemany(
                'INSERT INTO flow_day (flow_key, date, jobs, users, fails) VALUES (?,?,?,1,?)',
                [('cmd:x', '20261101', 10, 5), ('cmd:x', '20261103', 40, 2)])
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

            briefing.close_connections()
            impact = briefing.revision_impact(root, 'C', 'cmd:x')

        self.assertEqual(impact[1]['jobs'], 10)
        self.assertEqual(impact[2]['jobs'], 40)
        self.assertEqual(impact[1]['jobs'] + impact[2]['jobs'], 50)

    def test_render_history_shows_change_origin(self):
        rows = [(1, 'h1', '20261101', '20261102', 0, 0, 0, 0, 'initial'),
                (2, 'h2', '20261103', '20261105', 1, 0, 0, 1, 'file_change')]
        rendered = briefing.render_history(rows, 'cmd:x')

        self.assertIn('[initial]', rendered)
        self.assertIn('[file_change]', rendered)

    def test_render_history_shows_impact_and_keeps_env_change(self):
        rows = [(1, 'h1', '20261101', '20261102', 0, 0, 0, 0, 'initial'),
                (2, 'h1', '20261103', '20261105', 0, 0, 0, 1, 'env_change')]
        impact = {1: {'jobs': 10, 'fails': 5, 'fail_rate': 50.0},
                  2: {'jobs': 40, 'fails': 0, 'fail_rate': 0.0}}
        rendered = briefing.render_history(rows, 'cmd:x', impact)

        self.assertIn('失败率 50.0% (5/10)', rendered)
        self.assertIn('失败率 0.0% (0/40)', rendered)
        self.assertIn('[env_change]', rendered)
        self.assertIn('revision 1', rendered)
        self.assertIn('revision 2', rendered)

    def test_revision_history_old_store_without_change_origin_column(self):
        with tempfile.TemporaryDirectory() as root:
            base = storage.store_dir(root, 'C')
            os.makedirs(base, exist_ok=True)
            connection = sqlite3.connect(os.path.join(base, 'flow.db'))
            connection.execute(
                'CREATE TABLE flow_revision (flow_key TEXT, revision INTEGER,'
                ' structure_hash TEXT, first_seen TEXT, last_seen TEXT,'
                ' changed_steps TEXT, changed_vars TEXT, changed_configs TEXT,'
                ' is_current INTEGER)')
            connection.execute(
                "INSERT INTO flow_revision VALUES"
                " ('cmd:x',1,'h1','20261101','20261105','0','0','0',1)")
            connection.commit()
            connection.close()
            briefing.close_connections()

            rows_list = briefing.revision_history(root, 'C', 'cmd:x')

        self.assertEqual(len(rows_list), 1)
        self.assertEqual(rows_list[0][8], '')

    def test_old_store_without_jobs_column_still_renders(self):
        # A store written before the jobs column existed: the version block
        # must not vanish behind "no such column: jobs".
        with tempfile.TemporaryDirectory() as root:
            self._seed(root, with_jobs=False)
            flow_db = os.path.join(storage.store_dir(root, 'C'), 'flow.db')
            connection = sqlite3.connect(flow_db)
            connection.execute('ALTER TABLE flow_tool_version DROP COLUMN jobs')
            connection.execute('ALTER TABLE flow_tool_version DROP COLUMN last_seen')
            connection.commit()
            connection.close()

            briefing.close_connections()
            briefing_dict = briefing.collect_briefing(root, 'C', 'cmd:x')

        versions = briefing_dict['tool_versions']
        self.assertEqual([item['tool'] for item in versions], ['xrun'])
        self.assertEqual(versions[0]['jobs'], 0)


if __name__ == '__main__':
    unittest.main()
