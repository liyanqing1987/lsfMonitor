# -*- coding: utf-8 -*-
################################
# File Name   : test_trace_slim.py
# Author      : liyanqing.1987
# Created On  : 2026-11-06
# Description : Trace slimming: sequence edges, giant-episode split, job_param
#               convergence, legacy column/index migration, and install-
#               template retention consistency.
################################

import argparse
import collections
import contextlib
import gzip
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import briefing, deconstruct, jobmine_core, mine, profile, storage  # noqa: E402


def make_store(base):
    """Create an empty knowledge store and return its root."""

    root = os.path.join(base, 'lsf')
    flow_conn, trace_conn, _ = storage.open_store(root, 'C')
    flow_conn.close()
    trace_conn.close()

    return root


def episode_items(count, outcome='success', command='make A=1 run'):
    """Build one episode's item list: jobs numbered 0..count-1."""

    return [{'job': str(index), 'submitted_time': '', 'flow_key': 'f',
             'outcome': outcome, 'queue': 'q', 'command': command}
            for index in range(count)]


class WriteEpisodeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = make_store(self.temp_dir.name)
        self.flow_conn, self.trace_conn, _ = storage.open_store(self.root, 'C')
        self.addCleanup(self.flow_conn.close)
        self.addCleanup(self.trace_conn.close)

    def test_sequence_edges_are_not_stored(self):
        items = episode_items(3)
        mine.write_episodes(self.flow_conn, 'C', '20261105',
                            {('u', 'p', '/w'): items})
        self.flow_conn.commit()

        relations = [row[0] for row in self.flow_conn.execute(
            'SELECT relation FROM episode_edge')]
        self.assertEqual(relations, [])
        self.assertEqual(self.flow_conn.execute(
            'SELECT COUNT(*) FROM episode_job').fetchone()[0], 3)

    def test_non_sequence_edges_are_stored(self):
        items = episode_items(3, outcome='fail')
        items[0]['command'] = 'make A=1 run'
        items[1]['command'] = 'make A=2 run'
        items[2]['command'] = 'make A=2 run'
        mine.write_episodes(self.flow_conn, 'C', '20261105',
                            {('u', 'p', '/w'): items})
        self.flow_conn.commit()

        relations = [row[0] for row in self.flow_conn.execute(
            'SELECT relation FROM episode_edge ORDER BY from_job')]
        self.assertEqual(relations, ['param_change', 'retry'])

    def test_collect_date_episode_edges_are_written(self):
        # The producer (collect_date) must hand write_episodes the same
        # outcome/queue/command fields the L0 rebuild path reads; without
        # them every pair defaults to success -> 'sequence' and no
        # non-sequence edge is ever written
        records = [
            {'job': '1', 'user': 'u', 'project': 'p', 'cwd': '/w', 'queue': 'q1',
             'command': 'make A=1 run', 'status': 'EXIT', 'exit_code': '2',
             'submitted_time': 'Mon Oct 26 10:00:00', 'job_name': 'case1'},
            {'job': '2', 'user': 'u', 'project': 'p', 'cwd': '/w', 'queue': 'q2',
             'command': 'make A=1 run', 'status': 'EXIT', 'exit_code': '2',
             'submitted_time': 'Mon Oct 26 10:05:00', 'job_name': 'case1'},
        ]
        profile_obj = profile.Profile.load()
        (*_rest, episodes_dict) = mine.collect_date(
            records, profile_obj, 'C', '20261105', collections.defaultdict(int))

        mine.write_episodes(self.flow_conn, 'C', '20261105', episodes_dict)
        self.flow_conn.commit()

        relations = [row[0] for row in self.flow_conn.execute(
            'SELECT relation FROM episode_edge ORDER BY relation')]
        self.assertEqual(relations, ['queue_change'])

    def test_collect_date_queue_matches_l0_rebuild(self):
        # The direct-write path must classify queue differences exactly like
        # the L0 rebuild path: L0 stores the raw queue value, so the episode
        # item must not normalize whitespace on its own
        records = [
            {'job': '1', 'user': 'u', 'project': 'p', 'cwd': '/w', 'queue': ' q1 ',
             'command': 'make A=1 run', 'status': 'EXIT', 'exit_code': '2',
             'submitted_time': 'Mon Oct 26 10:00:00', 'job_name': 'case1'},
            {'job': '2', 'user': 'u', 'project': 'p', 'cwd': '/w', 'queue': 'q1',
             'command': 'make A=1 run', 'status': 'EXIT', 'exit_code': '2',
             'submitted_time': 'Mon Oct 26 10:05:00', 'job_name': 'case1'},
        ]
        profile_obj = profile.Profile.load()
        (*_rest, episodes_dict) = mine.collect_date(
            records, profile_obj, 'C', '20261105', collections.defaultdict(int))

        mine.write_episodes(self.flow_conn, 'C', '20261105', episodes_dict)
        self.flow_conn.commit()

        relations = [row[0] for row in self.flow_conn.execute(
            'SELECT relation FROM episode_edge ORDER BY relation')]
        self.assertEqual(relations, ['queue_change'])

    def test_giant_episode_is_split_into_parts(self):
        items = episode_items(mine.EPISODE_MAX_JOBS * 2 + 5)

        # 每 5 个作业一个失败，制造分片内的 retry 边
        for item in items[::5]:
            item['outcome'] = 'fail'

        small = episode_items(3)

        for index, item in enumerate(small):
            item['job'] = f's{index}'

        mine.write_episodes(self.flow_conn, 'C', '20261105',
                            {('u', 'p', '/big'): items,
                             ('u', 'p', '/small'): small})
        self.flow_conn.commit()

        sizes = dict(self.flow_conn.execute(
            'SELECT episode_id, jobs FROM episode WHERE date = "20261105"'))
        big_ids = [episode_id for episode_id in sizes if '-p' in episode_id]

        self.assertEqual(len(big_ids), 3)
        self.assertEqual(sorted(sizes[episode_id] for episode_id in big_ids),
                         sorted([mine.EPISODE_MAX_JOBS, mine.EPISODE_MAX_JOBS, 5]))
        self.assertIn(3, sizes.values())
        self.assertEqual(len(sizes), 4)

        retry_count = self.flow_conn.execute(
            "SELECT COUNT(*) FROM episode_edge WHERE relation = 'retry'").fetchone()[0]
        self.assertGreater(retry_count, 0)

        # 边只落在同一分片内：from/to 两端不属于同一 episode 的边数为 0
        cross_count = self.flow_conn.execute(
            '''SELECT COUNT(*) FROM episode_edge e
                 JOIN episode_job jf ON jf.job = e.from_job
                 JOIN episode_job jt ON jt.job = e.to_job
                WHERE jf.episode_id != jt.episode_id''').fetchone()[0]
        self.assertEqual(cross_count, 0)


class SessionSummaryTests(unittest.TestCase):
    def _write_session(self, path, jobs=12):
        payload = {
            'flow': {'fqn': 'demo_session', 'number-of-jobs': jobs,
                     'max-runs-in-parallel': 8},
            'job-definitions': [
                {'fqn': 's___g___pre', 'cmd-type': 'PRE_GROUP', 'logical-name': '0'},
                {'fqn': 's___g___case_a', 'cmd-type': 'RUN', 'logical-name': '1'},
                {'fqn': 's___g___case_b', 'cmd-type': 'RUN', 'logical-name': '2'},
            ],
        }

        with gzip.open(path, 'wt', encoding='utf-8') as handle:
            json.dump(payload, handle)

    def test_session_summary_extracts_groups_and_tests(self):
        from engine import session_parse

        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, '1_flow.json.gz')
            self._write_session(path)

            summary = session_parse.parse_session_summary(path)

            self.assertEqual(summary['session_name'], 'demo_session')
            self.assertEqual(summary['jobs'], 12)
            self.assertEqual(summary['parallel'], 8)
            self.assertEqual(summary['groups'].get('RUN'), 2)
            self.assertEqual(len(summary['tests']), 2)


class FlowStepsLookupTests(unittest.TestCase):
    """`show steps` answers from the knowledge store only — no upstream rescan.

    Two distinct answers, both exit 0: the flow itself is unknown, or the flow
    is known but never got a step chain (tool-direct flows have none).
    """

    def _show_steps(self, flow, find_flows_rows):
        import jobmine_view
        from unittest import mock
        args = argparse.Namespace(flow=flow, json=True, db_root='/tmp/no_such_root',
                                  cluster='', section='steps', out='')
        error = io.StringIO()

        with mock.patch.object(jobmine_view, 'cluster_list', return_value=['C']), \
                mock.patch.object(jobmine_view.core, 'knowledge_steps', return_value=[]), \
                mock.patch.object(jobmine_view.briefing, 'find_flows',
                                  return_value=find_flows_rows), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(error):
            return_code = jobmine_view.cmd_show(args, None, types.SimpleNamespace(),
                                                '/tmp/no_such_root')

        return return_code, error.getvalue()

    def test_unknown_flow_reports_not_found(self):
        return_code, error = self._show_steps('NO_SUCH_FLOW', [])

        self.assertEqual(return_code, 0)
        self.assertIn('no flow matches', error)

    def test_known_flow_without_chain_reports_missing_chain(self):
        return_code, error = self._show_steps('cmd:xrun', [('cmd:xrun', 1, 1, 0.0, 'dv', 'project')])

        self.assertEqual(return_code, 0)
        self.assertIn('has no step chain', error)
        self.assertNotIn('no flow matches', error)

    def test_blank_keyword_is_rejected(self):
        # A blank keyword must be rejected before the lookup: find_flows('   ')
        # treats whitespace as a wildcard and returns real flows.
        for flow in ('', '   '):
            with self.subTest(flow=flow):
                return_code, error = self._show_steps(flow, [('cmd:xrun', 1, 1, 0.0, 'dv', 'project')])

                self.assertEqual(return_code, 0)
                self.assertIn('a flow keyword is required', error)
                self.assertNotIn('has no step chain', error)


class BriefingLegacyCompatTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(briefing.close_connections)

    def test_briefing_without_flow_session_table(self):
        # A store written before the session feature must not fail overview
        with tempfile.TemporaryDirectory() as base:
            root = make_store(base)
            flow_conn, _, _ = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status)"
                " VALUES ('make sim_run', 'make sim_run', 'dv', 'project', 'C', 10, 1, 0.0,"
                " '20261105', '20261106', 'resolved')")
            flow_conn.execute('DROP TABLE flow_session')
            flow_conn.commit()
            flow_conn.close()

            results_list = briefing.briefing(root, 'C', 'make sim_run', text_output=False)

            self.assertEqual(len(results_list), 1)
            self.assertEqual(results_list[0]['sessions'], [])


class BuildBudgetTests(unittest.TestCase):
    def _module(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'jobmine_build', os.path.join(JOBMINE_ROOT, 'bin', 'jobmine_build.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_budget_anchors_by_days(self):
        # Anchors are (1 day, 30 days) -> (180, 1440) minutes. The 3-hour
        # floor is what a first build actually needs: IC1 measured ~61 min for
        # 1 day and ~83 min for 2, so a 1-hour floor was one doubled job
        # volume away from killing a healthy build.
        #
        # The endpoints alone cannot pin this down: both are clamped by
        # BUDGET_MIN_MINUTES / BUDGET_MAX_MINUTES, so a rollback to the old
        # (2, 30) anchors would still satisfy them. Asserting the anchor tuple
        # and one interpolated point is what actually makes that regression
        # fail.
        module = self._module()
        self.assertEqual(module.BUDGET_ANCHOR_DAYS, (1.0, 30.0))
        self.assertEqual(module.BUDGET_ANCHOR_MINUTES, (180.0, 1440.0))
        self.assertEqual(round(module.build_budget_minutes(1)), 180)
        self.assertEqual(round(module.build_budget_minutes(30)), 1440)
        self.assertAlmostEqual(module.build_budget_minutes(2), 223.45, delta=1)
        self.assertAlmostEqual(module.build_budget_minutes(7), 440.69, delta=2)

    def test_timeout_follows_days_only(self):
        module = self._module()

        for days in (1, 2, 7, 30):
            self.assertAlmostEqual(
                module.build_timeout_seconds(days), module.build_budget_minutes(days) * 60)


class VendorStartupFileTests(unittest.TestCase):
    def test_vendor_startup_files_are_collected(self):
        # From vendor docs: Cadence sources <tool>_startup.tcl and
        # .cadence/<tool>/<tool>.tcl from the run directory; Synopsys sources
        # synopsys_sim.setup / .synopsys_dc.setup. These may have no suffix.
        with tempfile.TemporaryDirectory() as cwd:
            for name in ('innovus_startup.tcl', 'synopsys_sim.setup', 'notes.txt'):
                with open(os.path.join(cwd, name), 'w', encoding='utf-8') as handle:
                    handle.write('set x 1\n')

            os.makedirs(os.path.join(cwd, '.cadence', 'innovus'))

            with open(os.path.join(cwd, '.cadence', 'innovus', 'innovus.tcl'),
                      'w', encoding='utf-8') as handle:
                handle.write('source ./common.tcl\n')

            job_dict = {'job': '1', 'user': 'u', 'cwd': cwd, 'command': 'innovus -no_gui'}
            result = deconstruct.deconstruct(job_dict, profile.Profile.load())
            names = {os.path.basename(item['path']) for item in result['methodology_files']}

            self.assertIn('innovus_startup.tcl', names)
            self.assertIn('synopsys_sim.setup', names)
            self.assertIn('innovus.tcl', names)
            self.assertNotIn('notes.txt', names)


class CwdMethodologyTests(unittest.TestCase):
    def test_direct_tool_call_collects_cwd_tcl_configs(self):
        # Backend EDA jobs keep their methodology in tcl/sdc files next to the
        # run directory; a direct tool call never names them, so they used to
        # be archived with zero L2 content
        with tempfile.TemporaryDirectory() as cwd:
            tcl_path = os.path.join(cwd, 'set_timing_constraint_init.tcl')

            with open(tcl_path, 'w', encoding='utf-8') as handle:
                handle.write('set CLK_PERIOD 2.0\nsource ./common.tcl\n'
                             'set_clock -name clk -period $CLK_PERIOD\n')

            job_dict = {'job': '1', 'user': 'u', 'cwd': cwd,
                        'command': 'innv_shell -no_gui -files run.tcl'}

            result = deconstruct.deconstruct(job_dict, profile.Profile.load())

            paths = [item['path'] for item in result['methodology_files']]
            self.assertIn(tcl_path, paths)
            self.assertIn(tcl_path, result['configs'])
            self.assertEqual(result['configs'][tcl_path]['referenced_by'], 'cwd-scan')

    def test_cwd_scan_skips_unrelated_files(self):
        with tempfile.TemporaryDirectory() as cwd:
            with open(os.path.join(cwd, 'notes.txt'), 'w', encoding='utf-8') as handle:
                handle.write('hello')

            job_dict = {'job': '1', 'user': 'u', 'cwd': cwd, 'command': 'xrun -R run'}

            result = deconstruct.deconstruct(job_dict, profile.Profile.load())

            self.assertEqual(result['methodology_files'], [])


class MineProgressTests(unittest.TestCase):
    def test_collect_date_reports_progress_every_batch(self):
        seen = []
        original = mine.PROGRESS_EVERY
        mine.PROGRESS_EVERY = 2

        try:
            records = [{'job': str(i), 'user': 'u', 'project': 'p', 'cwd': '/w',
                        'queue': 'q', 'command': 'make run', 'status': 'DONE',
                        'exit_code': '0', 'submitted_time': '', 'job_name': 'c'}
                       for i in range(5)]
            mine.collect_date(records, profile.Profile.load(), 'C', '20261105',
                              collections.defaultdict(int), progress=seen.append)
        finally:
            mine.PROGRESS_EVERY = original

        self.assertEqual(seen, [2, 4])


class BuildingReadPolicyTests(unittest.TestCase):
    def test_briefing_reads_while_building_and_marks_stale(self):
        # A build only refreshes derived stats; refusing every overview for
        # 30+ minutes is worse than serving the previous completed snapshot
        args = argparse.Namespace(flow='x', json=True, db_root='/tmp/no_such_root',
                                  cluster='', revision=None, at='', include_dormant=False)
        output = io.StringIO()

        with mock.patch.object(storage, 'is_building', return_value=True), \
                mock.patch.object(jobmine_core, 'resolve_clusters', return_value=['C']), \
                mock.patch.object(briefing, 'briefing', return_value=[{'flow_key': 'x'}]), \
                contextlib.redirect_stdout(output):
            return_code = jobmine_core.cmd_briefing(args, None, types.SimpleNamespace())

        payload = json.loads(output.getvalue())
        self.assertEqual(return_code, 0)
        self.assertTrue(payload[0]['stale'])


class DiagnoseContractTests(unittest.TestCase):
    def test_rows_as_dicts_keeps_named_columns(self):
        import jobmine_view
        items_list = jobmine_view.rows_as_dicts(('a', 'b'), [(1, 2), (3, 4)])
        self.assertEqual(items_list, [{'a': 1, 'b': 2}, {'a': 3, 'b': 4}])

    def test_failure_columns_cover_artifact_and_samples(self):
        import jobmine_view
        self.assertIn('artifact_path', jobmine_view.FAILURE_COLUMNS)
        self.assertIn('sample_jobs', jobmine_view.FAILURE_COLUMNS)
        self.assertIn('sample_jobs', jobmine_view.RECOVERY_COLUMNS)


class KnowledgeStepsTests(unittest.TestCase):
    def test_stored_steps_are_returned_from_knowledge_store(self):
        with tempfile.TemporaryDirectory() as base:
            root = make_store(base)
            flow_conn, _, _ = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status)"
                " VALUES ('make sim_run', 'make sim_run', 'dv', 'project', 'C', 10, 1, 0.0,"
                " '', '', 'resolved')")
            flow_conn.execute(
                "INSERT INTO flow_step (flow_key, revision, seq, step, target, tool, args,"
                " source_file, source_line) VALUES ('make sim_run', 0, 0, 'pre_sim',"
                " 'pre_sim', '', '', 'Makefile', 1)")
            flow_conn.commit()
            flow_conn.close()

            items_list = jobmine_core.knowledge_steps(root, ['C'], 'make sim_run')

            self.assertEqual(len(items_list), 1)
            self.assertEqual(items_list[0]['source'], 'knowledge')
            self.assertEqual(items_list[0]['steps'][0]['step'], 'pre_sim')

    def test_no_stored_steps_returns_empty_for_fallback(self):
        with tempfile.TemporaryDirectory() as base:
            root = make_store(base)
            flow_conn, _, _ = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status)"
                " VALUES ('cmd:xrun', 'xrun', 'dv', 'project', 'C', 10, 1, 0.0,"
                " '', '', 'resolved')")
            flow_conn.commit()
            flow_conn.close()

            self.assertEqual(jobmine_core.knowledge_steps(root, ['C'], 'cmd:xrun'), [])


class DispatchFlagTests(unittest.TestCase):
    def test_configured_dispatch_wrappers_are_flagged(self):
        profile_obj = profile.Profile.load()
        self.assertTrue(mine.is_dispatch_flow_key('cmd:vm_remote_job2', profile_obj))
        self.assertTrue(mine.is_dispatch_flow_key('make ncrun_l @ tb_x', profile_obj))
        self.assertFalse(mine.is_dispatch_flow_key('cmd:xrun @ rv_core', profile_obj))


class JobDataFlagsTests(unittest.TestCase):
    def test_session_and_error_rows_do_not_count_as_logs(self):
        job = {'status': 'EXIT', 'outcome': 'tool_error'}

        self.assertTrue(jobmine_core.job_data_flags(
            job, [('session:flow.json.gz', '/tmp/s', 'ok')]).get('no_log'))
        self.assertTrue(jobmine_core.job_data_flags(
            job, [('output:run.log', '', 'error')]).get('no_log'))
        self.assertFalse(jobmine_core.job_data_flags(
            job, [('output:run.log', '/tmp/run.log', 'ok')]).get('no_log'))

    def test_done_without_exit_code_is_flagged(self):
        flags = jobmine_core.job_data_flags(
            {'status': 'DONE', 'exit_code': '', 'outcome': 'success'}, [])
        self.assertTrue(flags.get('exit_code_unavailable'))

    def test_failed_job_without_snapshot_is_flagged_no_log(self):
        flags = jobmine_core.job_data_flags(
            {'status': 'EXIT', 'exit_code': '2', 'outcome': 'tool_error'}, [])
        self.assertTrue(flags.get('no_log'))

    def test_normal_job_has_no_flags(self):
        flags = jobmine_core.job_data_flags(
            {'status': 'EXIT', 'exit_code': '2', 'outcome': 'tool_error'},
            [('error', '/tmp/x.log', 'ok')])
        self.assertEqual(flags, {})


class EpisodeLogicFingerprintTests(unittest.TestCase):
    def test_logic_fingerprint_is_stable_across_processes(self):
        # The stamp's logic prefix must not embed memory addresses (code object
        # reprs); otherwise it differs on every new build process and the
        # incremental episode rebuild can never skip an unchanged date
        script = (
            "import sys; sys.path.insert(0, %r);"
            "from engine import mine, aggregate;"
            "print(mine._code_fingerprint(mine.episode_action));"
            "print(mine._code_fingerprint(aggregate.extract_params))"
        ) % JOBMINE_ROOT
        outputs = []

        for _ in range(2):
            result = subprocess.run([sys.executable, '-c', script],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.append(result.stdout.strip())

        self.assertEqual(outputs[0], outputs[1])
        self.assertNotIn('0x', outputs[0])


class ConvergeJobParamTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = make_store(self.temp_dir.name)

        day_conn = storage.open_trace_day(self.root, 'C', '20261105')
        day_conn.close()
        self.day_path = storage.trace_day_path(self.root, 'C', '20261105')

    def _insert_params(self, rows_list):
        conn = sqlite3.connect(self.day_path)

        try:
            conn.executemany("INSERT INTO job_param (job, param, value, source)"
                             " VALUES (?, ?, ?, 'command')", rows_list)
            conn.commit()
        finally:
            conn.close()

    def test_constant_param_converges_and_meta_records_value(self):
        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD
        self._insert_params([('j%d' % index, 'TOOL', 'vcs') for index in range(threshold)]
                            + [('j%d' % index, 'SEED', str(index))
                               for index in range(threshold)])

        deleted = storage.converge_job_params(self.day_path)

        self.assertEqual(deleted, threshold)
        conn = sqlite3.connect(self.day_path)

        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_param WHERE param = 'TOOL'").fetchone()[0], 0)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_param WHERE param = 'SEED'").fetchone()[0], threshold)
            self.assertEqual(conn.execute(
                "SELECT value FROM meta WHERE key = 'job_param_converged'").fetchone()[0],
                '{"TOOL": "vcs"}')
        finally:
            conn.close()

    def test_constant_below_threshold_is_kept(self):
        rows_list = [('j%d' % index, 'TOOL', 'vcs')
                     for index in range(storage.JOB_PARAM_CONVERGE_THRESHOLD - 1)]
        self._insert_params(rows_list)

        deleted = storage.converge_job_params(self.day_path)

        self.assertEqual(deleted, 0)
        conn = sqlite3.connect(self.day_path)

        try:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM job_param').fetchone()[0],
                             len(rows_list))
        finally:
            conn.close()

    def test_converged_day_is_not_reindexed_on_next_run(self):
        """收敛删行后戳记必须与数据静止后的 MAX(rowid) 一致。

        戳记若在删除前写入，删行会让 MAX(rowid) 下降、戳记永久失配，
        每个 day db 冻结后都会白重建一次整索引。
        """

        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD

        # SEED first, TOOL last: the converged rows own the highest rowids, so
        # deleting them really lowers MAX(rowid) — the stamp must follow it.
        self._insert_params([('j%d' % index, 'SEED', str(index))
                             for index in range(threshold)]
                            + [('j%d' % index, 'TOOL', 'vcs')
                               for index in range(threshold)])

        storage.converge_job_params(self.day_path)

        def stamp_row():
            conn = sqlite3.connect(self.day_path)

            try:
                return (conn.execute('SELECT MAX(rowid) FROM job_param').fetchone()[0],
                        conn.execute('SELECT value FROM meta WHERE key = ?',
                                     (storage.JOB_PARAM_INDEX_STAMP_KEY,)).fetchone())

            finally:
                conn.close()

        current_rowid, stamped = stamp_row()
        self.assertEqual(stamped, (str(current_rowid),),
                         '戳记必须等于收敛删除后静置的 MAX(rowid)')

        statements = []
        real_connect = storage.connect_rw

        def traced_connect(path, timeout=120):
            connection = real_connect(path, timeout=timeout)
            connection.set_trace_callback(statements.append)

            return connection

        # Second run with nothing left to converge must reuse the index
        with mock.patch.object(storage, 'connect_rw', traced_connect):
            self.assertEqual(storage.converge_job_params(self.day_path), 0)

        rebuilt = [sql for sql in statements if 'DROP INDEX' in sql or 'CREATE INDEX' in sql]
        self.assertEqual(rebuilt, [], f'空收敛轮次不得重建覆盖索引，实际执行：{rebuilt}')

    def test_never_converged_day_is_not_reindexed_on_next_run(self):
        """当天没有可收敛参数时也必须落戳记，否则每轮 cleanup 都白重建。

        非收敛日（作业数少于 threshold 或参数值不唯一）在按天拆分的库里是
        常态；若只在「删过行」的分支写戳记，这些日子永远缺戳记，churn 从
        一次性退化成周期性。
        """

        self._insert_params([('j%d' % index, 'TOOL', 'vcs')
                             for index in range(storage.JOB_PARAM_CONVERGE_THRESHOLD - 1)])

        self.assertEqual(storage.converge_job_params(self.day_path), 0)

        statements = []
        real_connect = storage.connect_rw

        def traced_connect(path, timeout=120):
            connection = real_connect(path, timeout=timeout)
            connection.set_trace_callback(statements.append)

            return connection

        with mock.patch.object(storage, 'connect_rw', traced_connect):
            self.assertEqual(storage.converge_job_params(self.day_path), 0)

        rebuilt = [sql for sql in statements if 'DROP INDEX' in sql or 'CREATE INDEX' in sql]
        self.assertEqual(rebuilt, [], f'非收敛静置日不得重建覆盖索引，实际执行：{rebuilt}')


class WriteL0TallyTests(unittest.TestCase):
    """write_l0 records the convergence tally; converge_job_params trusts it.

    The invariant is that the tally equals what a full-table GROUP BY over the
    freshly written job_param would report. That keeps cleanup off the scan
    without changing which params converge.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = make_store(self.temp_dir.name)
        self.day_conn = storage.open_trace_day(self.root, 'C', '20261105')
        self.addCleanup(self.day_conn.close)
        self.day_path = storage.trace_day_path(self.root, 'C', '20261105')

    @staticmethod
    def _rows(count, command, date='20261105'):
        return [{'job': f'j{index}', 'cluster': 'C', 'date': date, 'command': command}
                for index in range(count)]

    def _six_params(self):
        from jobMine.engine.mine import write_l0
        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD
        rows_list = self._rows(threshold, 'make ncrun_l TOOL=vcs SEED=1')

        rows_list += [{'job': f'u{index}', 'cluster': 'C', 'date': '20261105',
                       'command': f'make ncrun_l SEED={index}'}
                      for index in range(threshold)]

        return write_l0, rows_list

    def test_tally_matches_full_table_group_by(self):
        write_l0, rows_list = self._six_params()
        write_l0(self.day_conn, rows_list)

        tally = json.loads(self.day_conn.execute(
            'SELECT value FROM meta WHERE key = ?',
            (storage.JOB_PARAM_TALLY_KEY,)).fetchone()[0])
        by_sql = {row[0]: row[2] for row in self.day_conn.execute(
            'SELECT param, COUNT(*), MIN(value) FROM job_param GROUP BY param'
            ' HAVING COUNT(*) >= ? AND COUNT(DISTINCT value) = 1',
            (storage.JOB_PARAM_CONVERGE_THRESHOLD,))}

        # TOOL is one value over >=threshold jobs; SEED varies, so neither the
        # tally nor the SQL may include it.
        self.assertEqual(tally, {'TOOL': 'vcs'})
        self.assertEqual(tally, by_sql)

    def test_converge_uses_tally_without_scanning(self):
        write_l0, rows_list = self._six_params()
        write_l0(self.day_conn, rows_list)
        self.day_conn.close()

        with mock.patch.object(storage, '_apply_tally', wraps=storage._apply_tally) as tally_call:
            deleted = storage.converge_job_params(self.day_path)

        # The tally path is what keeps cleanup off the full-table scan; a silent
        # fallback to the SQL GROUP BY would give the same row counts, so assert
        # the path itself was taken.
        self.assertEqual(tally_call.call_count, 1)
        self.assertEqual(deleted, storage.JOB_PARAM_CONVERGE_THRESHOLD)
        conn = sqlite3.connect(self.day_path)

        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_param WHERE param = 'TOOL'").fetchone()[0], 0)
            # SEED rows (one per job) must survive.
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_param WHERE param = 'SEED'").fetchone()[0],
                storage.JOB_PARAM_CONVERGE_THRESHOLD * 2)
        finally:
            conn.close()

    def test_tally_path_builds_covering_index(self):
        """The tally path must still settle the covering index it relies on.

        job_param's only index prefix is on job, so the per-param verification
        is a full scan unless (param, value) exists. Skipping the index build
        because the tally is present turns every cleanup into several scans.
        """
        write_l0, rows_list = self._six_params()
        write_l0(self.day_conn, rows_list)
        self.day_conn.close()

        storage.converge_job_params(self.day_path)

        conn = sqlite3.connect(self.day_path)

        try:
            index_names_set = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'job_param'")}
        finally:
            conn.close()

        self.assertIn(storage.JOB_PARAM_COVERING_INDEX, index_names_set)

    def test_rewrite_drops_params_whose_value_diverged(self):
        """A rewritten day must replace the old rows, not append to them.

        The first write leaves TOOL unused, so the second write has stale rows
        to clear. It gives TOOL two values, so the new tally excludes it and the
        day stays unconverged: row count and the recorded conclusion must both
        reflect the rewrite alone.
        """
        from jobMine.engine.mine import write_l0
        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD
        write_l0(self.day_conn, self._rows(threshold, 'make TOOL=vcs'))

        half = threshold // 2
        mixed = (self._rows(half, 'make TOOL=vcs')
                 + [{'job': f'x{index}', 'cluster': 'C', 'date': '20261105',
                     'command': 'make TOOL=verdi'} for index in range(half + 1)])
        write_l0(self.day_conn, mixed)
        tally = json.loads(self.day_conn.execute(
            'SELECT value FROM meta WHERE key = ?',
            (storage.JOB_PARAM_TALLY_KEY,)).fetchone()[0])
        self.day_conn.close()

        deleted = storage.converge_job_params(self.day_path)

        self.assertEqual(deleted, 0)
        # Two values over >=threshold jobs never converge.
        self.assertEqual(tally, {})
        conn = sqlite3.connect(self.day_path)

        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_param WHERE param = 'TOOL'").fetchone()[0],
                threshold + 1)
        finally:
            conn.close()

    def test_missing_tally_falls_back_to_scan(self):
        """Stores written before the tally existed still converge via SQL."""
        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD
        self.day_conn.executemany(
            "INSERT INTO job_param (job, param, value, source) VALUES (?, ?, ?, 'command')",
            [(f'j{index}', 'TOOL', 'vcs') for index in range(threshold)])
        self.day_conn.commit()
        self.day_conn.close()

        deleted = storage.converge_job_params(self.day_path)

        self.assertEqual(deleted, threshold)

    def _tally(self):
        conn = sqlite3.connect(self.day_path)

        try:
            row = conn.execute('SELECT value FROM meta WHERE key = ?',
                               (storage.JOB_PARAM_TALLY_KEY,)).fetchone()
        finally:
            conn.close()

        return json.loads(row[0]) if row else None

    def test_fallback_writes_tally_for_next_pass(self):
        """A pre-tally store must leave a tally behind so the next pass is fast.

        The fallback GROUP BY already computes exactly what a full-table tally
        would; persisting it is free and stops every later cleanup rescanning.
        """
        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD
        self.day_conn.executemany(
            "INSERT INTO job_param (job, param, value, source) VALUES (?, ?, ?, 'command')",
            [(f'j{index}', 'TOOL', 'vcs') for index in range(threshold)])
        self.day_conn.commit()
        self.day_conn.close()

        self.assertIsNone(self._tally())
        storage.converge_job_params(self.day_path)
        self.assertEqual(self._tally(), {'TOOL': 'vcs'})

    def test_fallback_empty_convergence_writes_empty_tally(self):
        """When nothing converges the fallback records {} so it is not a no-op."""
        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD
        self.day_conn.executemany(
            "INSERT INTO job_param (job, param, value, source) VALUES (?, ?, ?, 'command')",
            [(f'j{index}', 'SEED', str(index)) for index in range(threshold)])
        self.day_conn.commit()
        self.day_conn.close()

        self.assertEqual(storage.converge_job_params(self.day_path), 0)
        self.assertEqual(self._tally(), {})

    def test_second_pass_uses_tally_and_keeps_nonconstant(self):
        """After self-heal the next pass takes the fast path without over-deleting.

        This is the safety contract: persisting the tally must never let a later
        pass delete a param a full GROUP BY would keep.
        """
        threshold = storage.JOB_PARAM_CONVERGE_THRESHOLD
        self.day_conn.executemany(
            "INSERT INTO job_param (job, param, value, source) VALUES (?, ?, ?, 'command')",
            [(f'j{index}', 'TOOL', 'vcs') for index in range(threshold)])
        self.day_conn.executemany(
            "INSERT INTO job_param (job, param, value, source) VALUES (?, ?, ?, 'command')",
            [(f'j{index}', 'SEED', str(index)) for index in range(threshold)])
        self.day_conn.commit()
        self.day_conn.close()

        self.assertEqual(storage.converge_job_params(self.day_path), threshold)

        with mock.patch.object(storage, '_apply_tally', wraps=storage._apply_tally) as tally_call:
            self.assertEqual(storage.converge_job_params(self.day_path), 0)

        self.assertEqual(tally_call.call_count, 1)
        conn = sqlite3.connect(self.day_path)

        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_param WHERE param = 'TOOL'").fetchone()[0], 0)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_param WHERE param = 'SEED'").fetchone()[0], threshold)
        finally:
            conn.close()


class CleanupEpisodeEdgeExpiryTests(unittest.TestCase):
    """Expired episode edges must be dropped, not kept forever.

    episode_edge has no date column, so the only chance to remove an expired
    episode's edges is while its episode row is still visible. If the generic
    date-retention loop deletes the episode rows first, the edge lookup returns
    nothing and the edges leak.
    """

    def test_expired_episode_edges_are_removed(self):
        with tempfile.TemporaryDirectory() as base:
            root = make_store(base)
            flow_conn, trace_conn, _ = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO episode (episode_id, cluster, user, project, cwd, date, jobs)"
                " VALUES ('e_old', 'C', 'u', 'p', '/w', '20200101', 2)")
            flow_conn.execute(
                "INSERT INTO episode (episode_id, cluster, user, project, cwd, date, jobs)"
                " VALUES ('e_new', 'C', 'u', 'p', '/w', '29991231', 2)")
            flow_conn.executemany(
                'INSERT INTO episode_edge (episode_id, from_job, to_job, relation)'
                " VALUES (?, ?, ?, ?)", [('e_old', '1', '2', 'retry'),
                                          ('e_old', '2', '3', 'dependency'),
                                          ('e_new', '1', '2', 'retry')])
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()

            removed_dict = storage.cleanup(storage.cleanup_targets(root, 'C'),
                                           {'job': 0, 'snapshot': 30, 'episode': 30})

            self.assertEqual(removed_dict['episode'], 1)
            self.assertEqual(removed_dict['episode_edge'], 2)
            flow_conn, _, _ = storage.open_store(root, 'C')

            try:
                rows = [(row[0], row[1]) for row in flow_conn.execute(
                    'SELECT episode_id, relation FROM episode_edge ORDER BY episode_id')]
            finally:
                flow_conn.close()

            self.assertEqual(rows, [('e_new', 'retry')])


class CleanupSequenceEdgeTests(unittest.TestCase):
    def test_cleanup_removes_sequence_edges(self):
        with tempfile.TemporaryDirectory() as base:
            root = make_store(base)
            flow_conn, trace_conn, _ = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO episode (episode_id, cluster, user, project, cwd, date, jobs)"
                " VALUES ('e', 'C', 'u', 'p', '/w', '20261105', 2)")
            flow_conn.executemany(
                'INSERT INTO episode_edge (episode_id, from_job, to_job, relation)'
                " VALUES ('e', ?, ?, ?)", [('1', '2', 'sequence'), ('1', '2', 'retry'),
                                           ('1', '3', 'sequence')])
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()

            removed_dict = storage.cleanup(storage.cleanup_targets(root, 'C'),
                                           {'job': 0, 'snapshot': 30})

            self.assertEqual(removed_dict['sequence_edges'], 2)
            flow_conn, _, _ = storage.open_store(root, 'C')
            relations = [row[0] for row in flow_conn.execute(
                'SELECT relation FROM episode_edge')]
            flow_conn.close()
            self.assertEqual(relations, ['retry'])


class TraceMigrationTests(unittest.TestCase):
    LEGACY_JOB_SCHEMA = '''
    CREATE TABLE job (
        job TEXT PRIMARY KEY, cluster TEXT, date TEXT,
        job_name TEXT, job_description TEXT, user TEXT, project TEXT,
        status TEXT, queue TEXT, command TEXT, cwd TEXT,
        submitted_time TEXT, started_time TEXT, finished_time TEXT,
        exit_code TEXT, term_signal TEXT, rusage_mem TEXT, max_mem TEXT,
        avg_mem TEXT, cpu_time TEXT, run_limit TEXT, pending_reasons TEXT,
        exec_host TEXT, submit_host TEXT, output_file TEXT, error_file TEXT,
        cpu_seconds REAL, pending_seconds REAL, memory_modify TEXT, submit_origin TEXT,
        flow_key TEXT DEFAULT '', flow_revision INTEGER DEFAULT 0,
        structure_hash TEXT DEFAULT '', stage TEXT DEFAULT '', outcome TEXT DEFAULT ''
    );
    CREATE INDEX idx_job_date ON job(date);
    CREATE INDEX idx_job_flow ON job(flow_key);
    '''

    def test_legacy_column_and_indexes_are_dropped(self):
        with tempfile.TemporaryDirectory() as base:
            trace_dir = os.path.join(base, 'trace')
            os.makedirs(trace_dir)
            day_path = os.path.join(trace_dir, '20261105.db')
            conn = sqlite3.connect(day_path)
            conn.executescript(self.LEGACY_JOB_SCHEMA)
            conn.commit()
            conn.close()

            storage.connect(day_path, storage.TRACE_DAY_SCHEMA).close()

            conn = sqlite3.connect(day_path)

            try:
                columns = {row[1] for row in conn.execute('PRAGMA table_info(job)')}
                indexes = {row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                    " AND name LIKE 'idx_job%'")}
            finally:
                conn.close()

            self.assertNotIn('pending_reasons', columns)
            self.assertNotIn('idx_job_flow', indexes)
            self.assertNotIn('idx_job_date', indexes)
            self.assertIn('idx_job_flow_date', indexes)
            self.assertIn('idx_job_date_outcome', indexes)

    LEGACY_TRACE_SPLIT_SCHEMA = """
    CREATE TABLE job (
        job TEXT PRIMARY KEY, date TEXT, user TEXT, queue TEXT, command TEXT,
        exit_code TEXT, pending_reasons TEXT
    );
    CREATE TABLE job_param (job TEXT, key TEXT, value TEXT, PRIMARY KEY (job, key));
    CREATE TABLE origin_stat (date TEXT, origin TEXT, jobs INTEGER);
    CREATE TABLE snapshot (job TEXT, path TEXT, size INTEGER);
    CREATE TABLE host_role (host TEXT PRIMARY KEY, role TEXT);
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """

    def test_migrate_split_drops_legacy_columns_and_tolerates_missing_tables(self):
        # A trace.db written by an older release carries pending_reasons and
        # lacks snapshot_find; the split migration must copy the column
        # intersection instead of failing every build with OperationalError
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            store_dir = storage.store_dir(root, 'C')
            os.makedirs(store_dir, exist_ok=True)
            legacy_path = os.path.join(store_dir, 'trace.db')

            conn = sqlite3.connect(legacy_path)
            conn.executescript(self.LEGACY_TRACE_SPLIT_SCHEMA)
            conn.execute("INSERT INTO job VALUES"
                         " ('1', '20261105', 'u', 'q', 'make run', '2', 'PEND')")
            conn.execute("INSERT INTO origin_stat VALUES ('20261105', 'compute', 1)")
            conn.commit()
            conn.close()

            migrated = storage.migrate_trace_split(root, 'C')

            self.assertEqual(migrated, 1)
            day_path = storage.trace_day_path(root, 'C', '20261105')
            self.assertTrue(os.path.isfile(day_path))

            conn = sqlite3.connect(day_path)

            try:
                columns = {row[1] for row in conn.execute('PRAGMA table_info(job)')}
                job_rows = conn.execute('SELECT job FROM job').fetchall()
            finally:
                conn.close()

            self.assertNotIn('pending_reasons', columns)
            self.assertEqual(job_rows, [('1',)])

    def test_job_input_file_table_is_dropped(self):
        with tempfile.TemporaryDirectory() as root:
            base = storage.store_dir(root, 'C')
            os.makedirs(base, exist_ok=True)
            legacy_path = os.path.join(base, 'trace.db')
            connection = sqlite3.connect(legacy_path)
            connection.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)')
            connection.execute('CREATE TABLE job (date TEXT, job TEXT)')
            connection.execute("INSERT INTO job VALUES ('20261105', '1')")
            connection.execute('CREATE TABLE job_input_file (job TEXT, path TEXT)')
            connection.execute("INSERT INTO job_input_file VALUES ('1', '/x')")
            connection.commit()
            connection.close()

            storage.migrate_trace_split(root, 'C')

            connection = sqlite3.connect(legacy_path)
            tables = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            connection.close()

            self.assertNotIn('job_input_file', tables)
            self.assertNotIn('job', tables)
            self.assertTrue(os.path.isfile(storage.trace_day_path(root, 'C', '20261105')))


class InstallTemplateTests(unittest.TestCase):
    """The generated config.py is a product of engine/defaults.py, so the
    template values cannot drift from the ones the engine falls back to."""

    def _render(self):
        import importlib.util

        path = os.path.join(JOBMINE_ROOT, 'install.py')
        spec = importlib.util.spec_from_file_location('jobmine_install', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        return (module,
                module.Installation(clean_mode=False, force_mode=True))

    def test_rendered_template_matches_engine_defaults(self):
        (module, installation) = self._render()
        defaults = module.load_engine_defaults()

        with tempfile.TemporaryDirectory() as base:
            installation.config_file = os.path.join(base, 'config.py')
            installation.gen_config_file()

            scope = {}

            with open(installation.config_file, encoding='utf-8') as handle:
                exec(compile(handle.read(), 'config.py', 'exec'), scope)

        self.assertEqual(scope['cleanup_expire_days'], jobmine_core.DEFAULT_CLEANUP_DAYS)
        self.assertEqual(scope['ai_review'], defaults.AI_REVIEW)
        self.assertEqual(scope['db_path'], '')

    def test_retired_knobs_are_absent_from_template(self):
        (module, installation) = self._render()

        with tempfile.TemporaryDirectory() as base:
            installation.config_file = os.path.join(base, 'config.py')
            installation.gen_config_file()

            scope = {}

            with open(installation.config_file, encoding='utf-8') as handle:
                exec(compile(handle.read(), 'config.py', 'exec'), scope)

        for retired in ('dormant_days', 'dormant_keep_jobs', 'stats_window_days',
                        'revision_keep', 'content_keep', 'ai_review_dry_run',
                        'build_timeout_minutes'):
            self.assertNotIn(retired, scope, f'{retired} must not be a config knob')


class LegacyFlowMigrationTests(unittest.TestCase):
    """An old flow table (no is_dispatch) must be upgraded in place."""

    def test_old_flow_table_gains_dispatch_and_session_schema(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            flow_path = os.path.join(root, 'C', 'jobmine', 'flow.db')
            os.makedirs(os.path.dirname(flow_path))
            legacy_conn = sqlite3.connect(flow_path)

            try:
                legacy_conn.execute(
                    'CREATE TABLE flow (flow_key TEXT PRIMARY KEY, entry_command TEXT,'
                    ' stage TEXT, scope TEXT, clusters TEXT, jobs INTEGER, users INTEGER,'
                    ' fail_rate REAL, first_seen TEXT, last_seen TEXT, step_chain_hash TEXT,'
                    ' resolution_status TEXT, current_revision INTEGER DEFAULT 0)')
                legacy_conn.execute(
                    "INSERT INTO flow (flow_key, entry_command, jobs) VALUES ('make old',"
                    " 'make old', 5)")
                legacy_conn.commit()
            finally:
                legacy_conn.close()

            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')

            try:
                columns = {row[1] for row in flow_conn.execute('PRAGMA table_info(flow)')}
                self.assertIn('is_dispatch', columns)
                self.assertEqual(
                    flow_conn.execute("SELECT is_dispatch FROM flow WHERE flow_key = 'make old'")
                    .fetchone()[0], 0)
                flow_conn.execute(
                    "INSERT INTO flow_session (flow_key, revision, session_name, jobs)"
                    " VALUES ('make old', 0, 'legacy_session', 1)")
                flow_conn.commit()
                self.assertEqual(
                    flow_conn.execute('SELECT session_name FROM flow_session').fetchone()[0],
                    'legacy_session')
            finally:
                flow_conn.close()
                trace_conn.close()
                case_conn.close()


class WriteFlowsDispatchTests(unittest.TestCase):
    """write_flows flags dispatch wrappers; write_session_profiles attaches them."""

    def test_dispatch_flow_gets_session_row(self):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, 'lsf')
            date = '20261105'
            flow_key = 'cmd:vm_remote_job2'
            flow_conn, _, _ = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', date)

            try:
                entry = {
                    'entry_command': 'vm_remote_job2',
                    'jobs': 25,
                    'users': collections.Counter({'alice': 15, 'bob': 10}),
                    'exit': collections.Counter({'<empty>': 25}),
                    'params': collections.defaultdict(collections.Counter),
                    'cwds': collections.Counter({'/w': 25}),
                    'mem_list': [1000.0],
                    'first_seen': date,
                    'last_seen': date,
                    'outcomes': collections.Counter({'success': 25}),
                }
                stats = collections.Counter()
                mine.write_flows(flow_conn, 'C', date, {flow_key: entry},
                                 profile.Profile.load(), {}, stats)

                self.assertEqual(
                    flow_conn.execute('SELECT is_dispatch FROM flow WHERE flow_key = ?',
                                      (flow_key,)).fetchone(), (1,))

                session_path = os.path.join(base, '1_flow.json.gz')

                with gzip.open(session_path, 'wt', encoding='utf-8') as handle:
                    json.dump({'flow': {'fqn': 'sess_a', 'number-of-jobs': 3,
                                        'max-runs-in-parallel': 2},
                               'job-definitions': [{'cmd-type': 'RUN', 'fqn': 't1'}]}, handle)

                day_conn.execute("INSERT INTO job (job, flow_key) VALUES ('1', ?)", (flow_key,))
                day_conn.execute(
                    "INSERT INTO snapshot (job, kind, src_path, dst_path, status)"
                    " VALUES ('1', 'session:flow.json.gz', '', ?, 'ok')", (session_path,))
                day_conn.commit()

                written = mine.write_session_profiles(flow_conn, day_conn, 'C', date)

                self.assertEqual(written, 1)
                self.assertEqual(
                    flow_conn.execute('SELECT flow_key, revision, session_name, jobs'
                                      ' FROM flow_session WHERE flow_key = ?',
                                      (flow_key,)).fetchone(),
                    (flow_key, 0, 'sess_a', 3))
            finally:
                flow_conn.close()
                day_conn.close()


if __name__ == '__main__':
    unittest.main()
