# -*- coding: utf-8 -*-
################################
# File Name   : test_diagnose.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : End-to-end coverage of `jobmine_view diagnose` against a real
#               store.
################################

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import briefing, source, storage  # noqa: E402

DATE = '20261101'
FLOW_KEY = 'make sim_run'


class DiagnoseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(briefing.close_connections)
        self.root = self.temp_dir.name
        patcher = mock.patch.object(source, 'current_cluster', return_value='C')
        patcher.start()
        self.addCleanup(patcher.stop)
        self._build_store()

    def _build_store(self):
        flow_conn, trace_conn, case_conn = storage.open_store(self.root, 'C')
        day_conn = storage.open_trace_day(self.root, 'C', DATE)

        try:
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
                " is_dispatch) VALUES (?, ?, 'dv', 'project', 'C', 10, 2, 20.0, ?, ?,"
                " 'resolved', 1, 0)", (FLOW_KEY, 'make sim_run', DATE, DATE))
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, current_revision,"
                " is_dispatch) VALUES ('make sim_other', 'make sim_other', 'dv', 'project', 'C',"
                " 50, 5, 5.0, ?, ?, 'resolved', 1, 0)", (DATE, DATE))
            flow_conn.executemany(
                "INSERT INTO flow_variable (flow_key, revision, name, value, source_file,"
                " source_line, overridden_by) VALUES (?, 1, ?, ?, 'Makefile', 1, '')",
                [(FLOW_KEY, 'SEED', '1'), (FLOW_KEY, 'TOOL', 'xrun')])
            flow_conn.execute(
                "INSERT INTO config_file (hash, path, kind, parsed) VALUES ('h1', '/p/config.tcl',"
                " 'tcl', ?)",
                (json.dumps({'variables': {'MODE': 'fast', 'SEED': '0'}}),))
            flow_conn.execute(
                "INSERT INTO flow_config_ref (flow_key, revision, path, hash)"
                " VALUES (?, 1, '/p/config.tcl', 'h1')", (FLOW_KEY,))
            flow_conn.executemany(
                "INSERT INTO failure_recovery (flow_key, failure_signature, action_type,"
                " action_detail, attempts, successes, confidence, sample_jobs, updated)"
                " VALUES (?, 'exit=2', ?, ?, 3, 2, ?, '12345', '20261101')",
                [(FLOW_KEY, 'retry', 'rerun the job', 0.667),
                 (FLOW_KEY + ' @ tb_top', 'queue_change', 'move to long queue', 0.9),
                 ('make sim_other', 'other_action', 'ignore', 0.1)])
            flow_conn.execute(
                "INSERT INTO flow_session (flow_key, revision, session_name, jobs, parallel,"
                " groups, tests, updated) VALUES (?, 1, 'sess_a', 4, 2, '{\"RUN\": 4}',"
                " '[\"t1\"]', 'C:20261101')", (FLOW_KEY,))

            case_conn.executemany(
                "INSERT INTO failure_case (case_id, flow_key, cluster, group_name, case_name,"
                " signature, jobs, fails, fail_rate, first_seen, last_seen, sample_jobs,"
                " resource_profile, log_excerpt, outcome, artifact_path)"
                " VALUES (?, ?, 'C', 'grp', ?, 'exit=2', 10, 2, 20.0, ?, ?, '12345', '{}',"
                " 'ERROR bad thing', 'tool_error', '/p/log')",
                [('c1', FLOW_KEY, 'exact_case', DATE, DATE),
                 ('c2', FLOW_KEY + ' @ tb_top', 'scope_case', DATE, DATE),
                 ('c3', 'make sim_other', 'other_case', DATE, DATE)])
            case_conn.executemany(
                "INSERT INTO failure_case (case_id, flow_key, cluster, group_name, case_name,"
                " signature, jobs, fails, fail_rate, first_seen, last_seen, sample_jobs,"
                " resource_profile, log_excerpt, outcome, artifact_path)"
                " VALUES (?, 'make sim_other', 'C', 'grp', ?, 'exit=2', 10, 1, 10.0, ?, ?,"
                " '12345', '{}', 'ERROR bad thing', 'tool_error', '/p/log')",
                [(f'c_low_{idx}', f'low_case_{idx}', DATE, DATE) for idx in range(25)])

            day_conn.execute(
                "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
                " status, exit_code, term_signal, outcome, flow_key, flow_revision,"
                " submitted_time, started_time, finished_time, rusage_mem, max_mem, avg_mem,"
                " cpu_seconds, pending_seconds) VALUES ('12345', 'C', ?, 'alice', 'p', 'q',"
                " 'make sim_run SEED=2', '/w', 'EXIT', '2', '', 'tool_error', ?, 1,"
                " 'Mon Nov  3 10:00:00', 'Mon Nov  3 10:00:01', 'Mon Nov  3 10:05:00',"
                " '2000', '500', '400', 12.5, 3.0)", (DATE, FLOW_KEY))
            day_conn.execute(
                "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
                " status, exit_code, term_signal, outcome, flow_key, flow_revision,"
                " submitted_time, started_time, finished_time, rusage_mem, max_mem, avg_mem,"
                " cpu_seconds, pending_seconds) VALUES ('12346', 'C', ?, 'alice', 'p', 'q',"
                " 'make sim_run', '/w', 'DONE', '', '', 'tool_error', ?, 1,"
                " 'Mon Nov  3 11:00:00', 'Mon Nov  3 11:00:01', 'Mon Nov  3 11:01:00',"
                " '2000', '500', '400', 1.0, 0.0)", (DATE, FLOW_KEY))
            day_conn.executemany(
                "INSERT INTO job_param (job, param, value, source) VALUES ('12345', ?, ?, 'command')",
                [('SEED', '2'), ('MODE', 'turbo')])
            day_conn.execute(
                "INSERT INTO snapshot (job, kind, src_path, dst_path, size, mtime, taken_at,"
                " status) VALUES ('12345', 'output', '/src/sim.log', '/dst/sim.log', 1, '',"
                " '20261101', 'ok')")

            flow_conn.commit()
            case_conn.commit()
            day_conn.commit()
        finally:
            flow_conn.close()
            trace_conn.close()
            case_conn.close()
            day_conn.close()

    def diagnose(self, target):
        import jobmine_view

        args = jobmine_view.parse_args(['--db-root', self.root, '--json', 'diagnose', target])
        config = type('Config', (), {'profile': ''})()
        args = jobmine_view.base_namespace(args, config)
        root = jobmine_view.core.resolve_root(args, config)
        profile = jobmine_view.core.profile_for(root, 'C', args)
        output, error = io.StringIO(), io.StringIO()

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            return_code = jobmine_view.cmd_diagnose(args, profile, config, root)

        return return_code, json.loads(output.getvalue()), error.getvalue()

    def test_diagnose_job_payload(self):
        return_code, payload, _ = self.diagnose('12345')

        self.assertEqual(return_code, 0)
        self.assertEqual(len(payload), 1)
        item = payload[0]
        self.assertEqual(item['cluster'], 'C')
        self.assertEqual(item['job']['job'], '12345')
        self.assertEqual(item['job']['flow_key'], FLOW_KEY)
        self.assertEqual(item['job']['exit_code'], '2')
        self.assertNotIn('exit_code_unavailable', item['job'])
        self.assertNotIn('no_log', item['job'])

        params = {entry['param']: (entry['value'], entry['source'])
                  for entry in item['params']}
        self.assertEqual(params, {'SEED': ('2', 'command'),
                                  'TOOL': ('xrun', 'flow_default'),
                                  'MODE': ('turbo', 'command')})

        self.assertEqual(item['root_cause']['category'], 'make_recipe_failed')
        self.assertEqual(item['root_cause']['source'], 'l0')
        self.assertEqual(item['snapshots'], [{'kind': 'output', 'path': '/dst/sim.log',
                                              'status': 'ok'}])

    def test_diagnose_job_recovery(self):
        return_code, payload, _ = self.diagnose('12345')

        self.assertEqual(return_code, 0)
        recovery_list = payload[0]['recovery']
        # Scoped variants of the flow contribute their recovery actions too,
        # ranked by confidence; other flows stay out
        self.assertEqual([item['failure_signature'] for item in recovery_list],
                         ['exit=2', 'exit=2'])
        self.assertEqual(recovery_list[0]['action_type'], 'queue_change')
        self.assertEqual(recovery_list[0]['action_detail'], 'move to long queue')
        self.assertEqual(recovery_list[1]['action_type'], 'retry')

    def test_diagnose_job_recovery_absent_flow(self):
        # A job whose flow_key never failed has no recovery section entries
        flow_conn, _trace_conn, _case_conn = storage.open_store(self.root, 'C')

        try:
            flow_conn.execute('DELETE FROM failure_recovery')
            flow_conn.commit()
        finally:
            flow_conn.close()

        return_code, payload, _ = self.diagnose('12345')

        self.assertEqual(return_code, 0)
        self.assertEqual(payload[0]['recovery'], [])

    def test_diagnose_job_data_flags(self):
        return_code, payload, _ = self.diagnose('12346')

        self.assertEqual(return_code, 0)
        job = payload[0]['job']
        self.assertTrue(job['exit_code_unavailable'])
        self.assertTrue(job['no_log'])
        self.assertEqual(payload[0]['snapshots'], [])
        self.assertEqual(payload[0]['root_cause']['category'], 'unknown')

    def test_diagnose_flow_matches_exact_and_scope_suffix(self):
        return_code, payload, _ = self.diagnose(FLOW_KEY)

        self.assertEqual(return_code, 0)
        item = payload[0]
        self.assertEqual({case['case_name'] for case in item['failures']},
                         {'exact_case', 'scope_case'})
        self.assertEqual({action['action_type'] for action in item['recovery']},
                         {'retry', 'queue_change'})

    def test_diagnose_flow_resolves_a_bare_keyword(self):
        # "sim_run" is not a flow_key; it must resolve to "make sim_run" the
        # same way `show` does, instead of reading as an empty store.
        return_code, payload, _ = self.diagnose('sim_run')

        self.assertEqual(return_code, 0)
        item = payload[0]
        self.assertEqual(item['flow_keys'], [FLOW_KEY])
        self.assertEqual({case['case_name'] for case in item['failures']},
                         {'exact_case', 'scope_case'})
        self.assertEqual({action['action_type'] for action in item['recovery']},
                         {'retry', 'queue_change'})

    def test_diagnose_flow_unknown_keyword_reads_as_empty(self):
        return_code, payload, _ = self.diagnose('no_such_flow_anywhere')

        self.assertEqual(return_code, 0)
        self.assertEqual(payload[0]['failures'], [])
        self.assertEqual(payload[0]['recovery'], [])

    def test_diagnose_flow_merges_and_ranks_across_keys(self):
        # "make" resolves to several flow keys; the merged list must be the
        # global top 20 by fails, not the first key's first 20 rows.
        return_code, payload, _ = self.diagnose('make')

        self.assertEqual(return_code, 0)
        item = payload[0]
        self.assertIn('make sim_other', item['flow_keys'])
        self.assertLessEqual(len(item['failures']), 20)
        self.assertLessEqual(len(item['recovery']), 20)
        # every fails=2 case must rank above any fails=1 case, whichever
        # flow_key it belongs to
        self.assertEqual({case['case_name'] for case in item['failures'][:3]},
                         {'other_case', 'exact_case', 'scope_case'})
        fails_list = [case['fails'] for case in item['failures']]
        self.assertEqual(fails_list, sorted(fails_list, reverse=True))

    def test_diagnose_flow_keeps_dormant_requested_key(self):
        # A dormant flow must report its own history, not silently resolve to
        # an active sibling that shares its prefix.
        flow_conn, _, case_conn = storage.open_store(self.root, 'C')
        flow_conn.execute(
            "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
            " fail_rate, first_seen, last_seen, resolution_status, current_revision, status,"
            " is_dispatch) VALUES ('cmd:foo', 'foo', 'dv', 'project', 'C', 10, 1, 0.0, ?, ?,"
            " 'resolved', 1, 'dormant', 0)", (DATE, DATE))
        flow_conn.execute(
            "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
            " fail_rate, first_seen, last_seen, resolution_status, current_revision, status,"
            " is_dispatch) VALUES ('cmd:foobar', 'foobar', 'dv', 'project', 'C', 5, 1, 0.0, ?, ?,"
            " 'resolved', 1, 'active', 0)", (DATE, DATE))
        case_conn.execute(
            "INSERT INTO failure_case (case_id, flow_key, cluster, group_name, case_name,"
            " signature, jobs, fails, fail_rate, first_seen, last_seen, sample_jobs,"
            " resource_profile, log_excerpt, outcome, artifact_path)"
            " VALUES ('dormant_case', 'cmd:foo', 'C', 'grp', 'dormant_case', 'exit=2', 10, 7,"
            " 70.0, ?, ?, '1', '{}', 'ERROR', 'tool_error', '/p/log')", (DATE, DATE))
        flow_conn.commit()
        case_conn.commit()
        flow_conn.close()
        case_conn.close()
        briefing.close_connections()

        return_code, payload, _ = self.diagnose('cmd:foo')

        self.assertEqual(return_code, 0)
        self.assertIn('cmd:foo', payload[0]['flow_keys'])
        self.assertIn('dormant_case', {case['case_name'] for case in payload[0]['failures']})

    def test_diagnose_flow_sorts_around_null_confidence(self):
        # confidence is a nullable REAL column; a NULL row must not crash the
        # merged-list ranking.
        flow_conn, _, _ = storage.open_store(self.root, 'C')
        flow_conn.execute(
            "INSERT INTO failure_recovery (flow_key, failure_signature, action_type,"
            " action_detail, attempts, successes, confidence, sample_jobs, updated)"
            " VALUES (?, 'exit=3', 'retry', 'rerun', 1, 0, NULL, '1', '20261101')",
            (FLOW_KEY,))
        flow_conn.commit()
        flow_conn.close()
        briefing.close_connections()

        return_code, payload, _ = self.diagnose(FLOW_KEY)

        self.assertEqual(return_code, 0)
        self.assertIn('exit=3', {action['failure_signature'] for action in payload[0]['recovery']})

    def test_unknown_job_warns_without_raising(self):
        return_code, payload, error = self.diagnose('99999')

        self.assertEqual(return_code, 0)
        self.assertEqual(payload, [])
        self.assertIn('not found in the knowledge store', error)


if __name__ == '__main__':
    unittest.main()
