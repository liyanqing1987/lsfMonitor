# -*- coding: utf-8 -*-
################################
# File Name   : test_mine.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : Mining: log excerpt fallbacks, snapshot cleanup, submit-origin
#               classification, variable expansion, and the failure signature
#               refinement.
################################

import collections
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import briefing, deconstruct, mine, profile, snapshot, storage  # noqa: E402


class MineBuildFixTests(unittest.TestCase):
    """Regression tests for the 2026-11-06 build round fixes."""

    def _trace_day(self, base):
        trace_path = os.path.join(base, 'trace', '20261105.db')

        return trace_path, storage.connect(trace_path, storage.TRACE_DAY_SCHEMA)

    def test_read_log_excerpt_falls_back_to_cwd_log(self):
        with tempfile.TemporaryDirectory() as base:
            trace_path, connection = self._trace_day(base)

            try:
                log_path = os.path.join(base, 'snippet.log')

                with open(log_path, 'w', encoding='utf-8') as handle:
                    handle.write('start\nUVM_ERROR: boom\n')

                connection.execute(
                    "INSERT INTO snapshot (job, kind, src_path, dst_path, size,"
                    " mtime, taken_at, status) VALUES ('1', 'cwd_log:sim.log',"
                    " '/gone/sim.log', ?, 4, '', '2026-11-06T00:00:00', 'ok')", (log_path,))
                storage.commit_with_retry(connection)

                # The LSF output/error kinds have no ok capture here, so the
                # cwd_log snippet must be the excerpt source.
                self.assertEqual(mine.read_log_excerpt(connection, ['1']),
                                 'UVM_ERROR: boom')
            finally:
                connection.close()

    def test_read_log_excerpt_prefers_error_kind(self):
        with tempfile.TemporaryDirectory() as base:
            trace_path, connection = self._trace_day(base)

            try:
                error_path = os.path.join(base, 'error.log')
                cwd_path = os.path.join(base, 'cwd.log')

                for path, text in ((error_path, 'Error: from error file\n'),
                                   (cwd_path, 'Error: from cwd log\n')):
                    with open(path, 'w', encoding='utf-8') as handle:
                        handle.write(text)

                connection.executemany(
                    "INSERT INTO snapshot (job, kind, src_path, dst_path, size,"
                    " mtime, taken_at, status) VALUES (?, ?, ?, ?, 4, '',"
                    " '2026-11-06T00:00:00', 'ok')",
                    [('1', 'output', '/gone/o', cwd_path),
                     ('1', 'error', '/gone/e', error_path)])
                storage.commit_with_retry(connection)

                self.assertEqual(mine.read_log_excerpt(connection, ['1']),
                                 'Error: from error file')
            finally:
                connection.close()

    def test_snapshot_log_skipped_writes_no_row(self):
        with tempfile.TemporaryDirectory() as base:
            snapshot_dir = os.path.join(base, 'snapshot')
            os.makedirs(snapshot_dir)
            trace_path, connection = self._trace_day(base)
            stats_dict = collections.Counter()

            try:
                snapshot.snapshot_log(connection, '1', 'output', '/gone/log',
                                     snapshot_dir, profile.Profile.load(), stats_dict,
                                     {}, existing_map={})

                self.assertEqual(stats_dict['skipped'], 1)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM snapshot')
                                .fetchone()[0], 0)
            finally:
                connection.close()

    def test_cleanup_deletes_legacy_skipped_rows(self):
        with tempfile.TemporaryDirectory() as base:
            trace_path, connection = self._trace_day(base)

            try:
                connection.execute(
                    "INSERT INTO snapshot (job, kind, src_path, dst_path, size,"
                    " mtime, taken_at, status) VALUES ('1', 'output', '/gone',"
                    " '/gone', NULL, '', '2026-10-01T00:00:00', 'skipped')")
                storage.commit_with_retry(connection)
            finally:
                connection.close()

            storage.cleanup_snapshot_rows(trace_path, '20261105')
            connection = storage.connect_ro(trace_path)

            try:
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM snapshot WHERE status = 'skipped'").fetchone()[0], 0)
            finally:
                connection.close()

    def test_collect_date_classifies_first_day_origins(self):
        loaded = profile.Profile.load()
        records_list = [
            {'job': '1', 'job_name': 'j1', 'user': 'alice', 'project': 'p',
             'status': 'DONE', 'queue': 'q', 'command': 'true', 'cwd': '',
             'exit_code': '0', 'submit_host': 'login-host', 'exec_host': None},
            {'job': '2', 'job_name': 'j2', 'user': 'alice', 'project': 'p',
             'status': 'DONE', 'queue': 'q', 'command': 'true', 'cwd': '',
             'exit_code': '0', 'submit_host': 'compute-host', 'exec_host': 'compute-host'},
        ]
        stats_dict = collections.Counter()

        rows_list, _, _, _, _ = mine.collect_date(iter(records_list), loaded,
                                                  'C', '20261105', stats_dict)

        origins_dict = {row['job']: row['submit_origin'] for row in rows_list}

        # No learned host roles (first day): the day's own exec-host set decides
        self.assertEqual(origins_dict['1'], 'login')
        self.assertEqual(origins_dict['2'], 'compute')
        self.assertEqual(dict(stats_dict['origin_jobs']), {'login': 1, 'compute': 1})

    def test_expand_value_uses_flow_variables(self):
        lookup_dict = {'VIPLIBDIR': '/tools/vip', 'vcs_version': '2023.12'}

        self.assertEqual(mine.expand_value('${VIPLIBDIR}/64bit', lookup_dict),
                         '/tools/vip/64bit')
        self.assertEqual(mine.expand_value('$(vcs_version)', lookup_dict), '2023.12')

        # Unknown references stay verbatim
        self.assertEqual(mine.expand_value('${UNKNOWN}/x', lookup_dict), '${UNKNOWN}/x')

        # Nested references resolve within the bounded passes
        nested_dict = {'A': '${B}', 'B': 'end'}
        self.assertEqual(mine.expand_value('x=${A}', nested_dict), 'x=end')

    def test_expand_value_stops_on_cycle(self):
        cycle_dict = {'A': '${B}', 'B': '${A}'}

        self.assertIn(mine.expand_value('${A}', cycle_dict), ('${A}', '${B}'))

    def test_flow_key_history_table_is_gone(self):
        with tempfile.TemporaryDirectory() as base:
            flow_path = os.path.join(base, 'flow.db')
            connection = storage.connect(flow_path, storage.FLOW_SCHEMA)

            try:
                tables_set = {row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'")}
                self.assertNotIn('flow_key_history', tables_set)
            finally:
                connection.close()


class SignatureRefineTests(unittest.TestCase):
    """2026-11-07 signature refinement: signal decode, wrapper class, weak lines."""

    def test_failure_signature_decodes_signal_exit(self):
        # Shell convention: exit >= 128 means killed by signal (143 = SIGTERM)
        self.assertEqual(mine.failure_signature({'exit_code': '143', 'term_signal': ''}),
                         'exit=143 term=- sig=15')
        self.assertEqual(mine.failure_signature({'exit_code': '2', 'term_signal': ''}),
                         'exit=2 term=-')
        self.assertEqual(mine.failure_signature({'exit_code': '', 'term_signal': ''}),
                         'exit=- term=-')

    def test_first_error_line_appends_after_weak_line(self):
        with tempfile.TemporaryDirectory() as base:
            weak_path = os.path.join(base, 'weak.log')

            with open(weak_path, 'w', encoding='utf-8') as handle:
                handle.write('file: /path/BusErrorUnit.v\n'
                             "xrun: *E,SNGLBNDL: cannot find the bundle\n")

            self.assertEqual(mine.first_error_line(weak_path),
                             'file: /path/BusErrorUnit.v'
                             " xrun: *E,SNGLBNDL: cannot find the bundle")

            plain_path = os.path.join(base, 'plain.log')

            with open(plain_path, 'w', encoding='utf-8') as handle:
                handle.write('start\nUVM_ERROR: boom\n')

            self.assertEqual(mine.first_error_line(plain_path), 'UVM_ERROR: boom')

    def test_first_error_line_skips_benign_warning_and_keeps_real_error(self):
        with tempfile.TemporaryDirectory() as base:
            noisy = os.path.join(base, 'noisy.log')

            with open(noisy, 'w', encoding='utf-8') as handle:
                handle.write('POST_SESSION - WARNING - Issue while generating TAT report '
                             'b"VSIF processing error: failed to parse value\n')
                handle.write('Error-[TFAFTC] Argument error in task/func call\n')

            self.assertEqual(mine.first_error_line(noisy),
                             'Error-[TFAFTC] Argument error in task/func call')

            only_warning = os.path.join(base, 'warning.log')

            with open(only_warning, 'w', encoding='utf-8') as handle:
                handle.write('POST_SESSION - WARNING - Issue while generating TAT report '
                             'b"VSIF processing error: failed to parse value\n')

            self.assertEqual(mine.first_error_line(only_warning), '')

    def test_write_cases_refines_wrapper_signature(self):
        loaded = profile.Profile.load()

        with tempfile.TemporaryDirectory() as root:
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', '20261106')
            snippet_path = os.path.join(root, 'snip.log')

            with open(snippet_path, 'w', encoding='utf-8') as handle:
                handle.write('RUN ERROR: TimeoutException command timed out\n')

            try:
                day_conn.execute(
                    "INSERT INTO snapshot (job, kind, src_path, dst_path, size,"
                    " mtime, taken_at, status) VALUES ('1', 'cwd_log:sim.log',"
                    " '/gone/sim.log', ?, 50, '', '2026-11-06T00:00:00', 'ok')",
                    (snippet_path,))
                storage.commit_with_retry(day_conn)

                cases_dict = {
                    ('cmd:vm_remote_job2', 'grp', 'case'): {
                        'jobs': 3, 'fails': 2, 'sample_jobs': ['1'],
                        'mem_list': [1024.0],
                        'signatures': collections.Counter({'exit=1 term=-': 2}),
                        'outcomes': collections.Counter({'tool_error': 2}),
                    },
                    ('make run', 'grp', 'case'): {
                        'jobs': 3, 'fails': 2, 'sample_jobs': ['1'],
                        'mem_list': [1024.0],
                        'signatures': collections.Counter({'exit=2 term=-': 2}),
                        'outcomes': collections.Counter({'tool_error': 2}),
                    },
                }
                mine.write_cases(case_conn, day_conn, 'C', '20261106',
                                 cases_dict, None, loaded)

                signatures_dict = dict(case_conn.execute(
                    'SELECT flow_key, signature FROM failure_case'))
            finally:
                day_conn.close()
                flow_conn.close()
                trace_conn.close()
                case_conn.close()

            # The wrapper flow's exit signature is refined with the log class
            self.assertEqual(signatures_dict['cmd:vm_remote_job2'],
                             'exit=1 term=- vm:timeout')

            # A non-wrapper flow keeps the plain exit signature
            self.assertEqual(signatures_dict['make run'], 'exit=2 term=-')

    def test_failure_signature_skips_non_signal_high_codes(self):
        # 255 = -1 and 247 are the command's own codes, not 128+signal
        self.assertEqual(mine.failure_signature({'exit_code': '255', 'term_signal': ''}),
                         'exit=255 term=-')
        self.assertEqual(mine.failure_signature({'exit_code': '247', 'term_signal': ''}),
                         'exit=247 term=-')

    def test_find_artifact_path_prefers_lsf_error_file_over_cwd_log(self):
        snapshot_map = {'1': [('error', '/l/e.log'), ('output', '/l/o.log'), ('cwd_log:x', '/l/cwd.log')]}
        self.assertEqual(mine.find_artifact_path(None, ['1'], snapshot_map=snapshot_map), '/l/e.log')

    def test_cleanup_never_expires_flow_rows_by_last_seen(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')

            try:
                flow_conn.execute("INSERT INTO flow (flow_key, first_seen, last_seen)"
                                  " VALUES ('old', '20260101', '20260101')")
                storage.commit_with_retry(flow_conn)
                storage.cleanup(storage.cleanup_targets(root, 'C'), {'flow': 30})
                rows = flow_conn.execute('SELECT COUNT(*) FROM flow').fetchone()[0]
            finally:
                flow_conn.close()
                trace_conn.close()
                case_conn.close()

        self.assertEqual(rows, 1)

    def test_first_error_line_keeps_next_line_on_long_echo(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'long.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('file: /path/' + 'x' * 300 + 'Error.v\n'
                             "xrun: *E,SNGLBNDL: cannot find the bundle\n")

            excerpt = mine.first_error_line(path)

            # The long echo is capped so the diagnostic line survives
            self.assertIn('*E,SNGLBNDL', excerpt)
            self.assertLessEqual(len(excerpt), 300)

    def test_wrapper_log_class_defaults_to_test_fail(self):
        self.assertEqual(mine.wrapper_log_class('file: /a.v module worklib.b: c'),
                         'vm:test_fail')
        self.assertEqual(mine.wrapper_log_class('RUN ERROR: Timeout expired'), 'vm:timeout')
        self.assertEqual(mine.wrapper_log_class('vm_runner: *E,VMRFEXEC: failed'),
                         'vm:exec_fail')

    def test_mining_profile_hash_includes_wrapper_flow_patterns(self):
        # A hand-edited wrapper_flow_patterns must invalidate the mine stamp,
        # otherwise already-mined dates never re-mine with the new signature
        # refinement.
        base = type('P', (), {'manual_data': {'wrapper_flow_patterns': ['a']},
                              'data': {}})()
        changed = type('P', (), {'manual_data': {'wrapper_flow_patterns': ['a', 'b']},
                                 'data': {}})()

        self.assertNotEqual(mine.profile_hash_for_mining(base),
                            mine.profile_hash_for_mining(changed))

    def test_mining_profile_hash_includes_module_tool_alias(self):
        base = type('P', (), {'manual_data': {'module_tool_alias': {'xcelium': ['xrun']}},
                              'data': {}})()
        changed = type('P', (), {'manual_data': {'module_tool_alias': {'xcelium': ['xmsim']}},
                                 'data': {}})()

        self.assertNotEqual(mine.profile_hash_for_mining(base),
                            mine.profile_hash_for_mining(changed))

    def test_first_error_line_skips_blank_after_weak_line(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'blank.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('file: /path/BusErrorUnit.v\n'
                             '\n'
                             "xrun: *E,SNGLBNDL: cannot find the bundle\n")

            # A blank line between the weak echo and the diagnostic must not
            # drop the diagnostic.
            self.assertIn('*E,SNGLBNDL', mine.first_error_line(path))

    def test_first_error_line_truncation_is_exact_300(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'exact.log')
            weak_line = 'file: /p/' + 'a' * 186 + 'Error'          # 200 字符
            diagnostic = 'b' * 100

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write(f'{weak_line}\n{diagnostic}\n')

            excerpt = mine.first_error_line(path)

            # 200 echo + 1 space + 99 diagnostic = 300，诊断行末字符不丢
            self.assertEqual(len(excerpt), 300)
            self.assertTrue(excerpt.endswith('b' * 99), excerpt[-10:])

    def test_render_text_keeps_sessions_in_returned_text(self):
        # render_text is a pure string builder: session lines must land in
        # the returned text, never printed straight to stdout.
        briefing_dict = {
            'cluster': 'C', 'flow': 'flowA', 'flow_key': 'flowA', 'scope': 'personal',
            'stage': 'dv', 'jobs': 10, 'users': 1, 'fail_rate': 5.0,
            'revision': 1, 'current_revision': 1, 'revision_count': 1,
            'stale_days': 0, 'stats_window': 30, 'recent_jobs': 0,
            'recent_fail_rate': 0.0, 'recent_days': 0,
            'first_seen': '20261106', 'last_seen': '20261106',
            'resolution_status': 'resolved', 'dispatch_wrapper': '', 'flow_name': '',
            'projects': [], 'pending': None, 'dormant': None, 'skeleton': None,
            'failure_modes': [], 'failure_groups': [], 'recovery': [],
            'resource_stats': [], 'queue_stats': [],
            'active_users': [], 'recent_episodes': [], 'recommendations': [],
            'sample_jobs': [], 'log_excerpt': '', 'artifact_path': '',
            'scope_rule': '', 'key_fields': [],
            'revision_first_seen': '20261106', 'revision_last_seen': '20261106',
            'cum_jobs': 10, 'cum_users': 1, 'cum_days': 1,
            'entry_command': 'make run', 'entry_path': '/x/Makefile',
            'entry_target': 'run', 'entry_type': 'make',
            'param_domains': [], 'params_top': [], 'queues': [], 'tools': [],
            'stages': [], 'methodology_files': [], 'failure_cases': [],
            'actions': [], 'episodes': [], 'resources': [], 'flow_users': [],
            'env_vars': [], 'configs': [], 'exit_codes': [], 'recent_changes': [],
            'recovery_actions': [], 'steps': [], 'step_edges': [], 'variables': [],
            'conditions': [], 'tool_versions': [], 'envs': [], 'templates': [],
            'sessions': [{'session': 'nightly_reg', 'jobs': 8, 'parallel': 4,
                          'groups': {'reg': 'smoke'}}],
        }

        stdout_capture = io.StringIO()

        with mock.patch('sys.stdout', stdout_capture):
            rendered = briefing.render_text(briefing_dict, 'C')

        self.assertIn('session: nightly_reg', rendered)
        self.assertEqual(stdout_capture.getvalue(), '')


class OrphanFlowTests(unittest.TestCase):
    """A profile change re-mines every day under new flow keys; the old keys
    must not linger in the flow table, or every report counts them twice."""

    def _store(self, root):
        flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
        self.addCleanup(flow_conn.close)
        self.addCleanup(trace_conn.close)
        self.addCleanup(case_conn.close)

        return flow_conn

    def _flow_row(self, flow_conn, flow_key):
        flow_conn.execute(
            "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
            " fail_rate, first_seen, last_seen, step_chain_hash, resolution_status,"
            " cum_jobs, cum_days, cum_users, last_active, status, is_dispatch)"
            " VALUES (?, 'cmd', 'dv', 'personal', 'C', 10, 1, 0.0, '20261201',"
            " '20261201', '', 'resolved', 10, 1, 1, '20261201', 'active', 0)",
            (flow_key,))
        flow_conn.execute(
            'INSERT INTO flow_param (flow_key, param, value, count) VALUES (?, ?, ?, ?)',
            (flow_key, 'p', 'v', 1))

    def test_key_without_daily_evidence_is_dropped(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:vcs_run_pre_layout.bash')
            self._flow_row(flow_conn, 'script:vcs_run_pre_layout.bash')
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('script:vcs_run_pre_layout.bash', '20261201', 10, 1, 0)")
            storage.commit_with_retry(flow_conn)

            removed = storage.drop_orphan_flows(flow_conn)

            self.assertEqual(removed, 1)
            self.assertEqual(
                [row[0] for row in flow_conn.execute('SELECT flow_key FROM flow')],
                ['script:vcs_run_pre_layout.bash'])
            self.assertEqual(
                [row[0] for row in flow_conn.execute('SELECT flow_key FROM flow_param')],
                ['script:vcs_run_pre_layout.bash'])

    def test_key_with_daily_evidence_is_kept(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'script:run.sh')
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('script:run.sh', '20261201', 10, 1, 0)")
            storage.commit_with_retry(flow_conn)

            self.assertEqual(storage.drop_orphan_flows(flow_conn), 0)
            self.assertEqual(
                [row[0] for row in flow_conn.execute('SELECT flow_key FROM flow')],
                ['script:run.sh'])

    def test_resource_table_is_left_to_stats(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:gone.bash')
            flow_conn.execute(
                "INSERT INTO flow_resource (flow_key, queue, jobs, avg_mem_mb, peak_mem_mb)"
                " VALUES ('cmd:gone.bash', 'q', 1, 100, 200)")
            storage.commit_with_retry(flow_conn)

            storage.drop_orphan_flows(flow_conn)

            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow_resource').fetchone()[0], 1)

    def test_mine_path_drops_the_stale_resource_rows(self):
        # mine.write_flows does not rebuild flow_resource afterwards, so it
        # must not leave the dropped key's resource rows behind.
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:gone.bash')
            flow_conn.execute(
                "INSERT INTO flow_resource (flow_key, queue, jobs, avg_mem_mb, peak_mem_mb)"
                " VALUES ('cmd:gone.bash', 'q', 1, 100, 200)")
            storage.commit_with_retry(flow_conn)

            storage.drop_orphan_flows(flow_conn, drop_resource=True)

            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow_resource').fetchone()[0], 0)

    def test_scope_split_leaves_no_orphan_behind(self):
        # A scope rule turns "cmd:jg_proof" into "cmd:jg_proof @ core". The old
        # key keeps being refreshed (last_active) but never gets a flow_day row
        # for that day, so older history must not let it survive as a duplicate
        # flow that reports every job twice.
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:jg_proof')
            self._flow_row(flow_conn, 'cmd:jg_proof @ core')
            flow_conn.execute("UPDATE flow SET last_active = '20261224' WHERE flow_key LIKE 'cmd:jg_proof%'")
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('cmd:jg_proof', '20261220', 5, 1, 0)")
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('cmd:jg_proof @ core', '20261224', 10, 1, 0)")
            storage.commit_with_retry(flow_conn)

            self.assertEqual(storage.drop_orphan_flows(flow_conn), 1)

            keys_list = [row[0] for row in flow_conn.execute('SELECT flow_key FROM flow')]
            self.assertEqual(keys_list, ['cmd:jg_proof @ core'])
            # The removed key's history goes with it.
            self.assertEqual(
                flow_conn.execute(
                    "SELECT COUNT(*) FROM flow_day WHERE flow_key = 'cmd:jg_proof'").fetchone()[0], 0)

    def test_episode_and_recovery_evidence_survives(self):
        # episode_job and failure_recovery are L0 evidence, not flow derived
        # state: dropping a stale key must not erase the job's episode
        # membership or the recovery actions learned from it.
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:gone.bash')
            flow_conn.execute(
                "INSERT INTO episode (episode_id, user, project, cwd, date, jobs)"
                " VALUES ('e1', 'u', 'p', '/w', '20261201', 1)")
            flow_conn.execute(
                "INSERT INTO episode_job (episode_id, job, seq, date, flow_key)"
                " VALUES ('e1', '1', 1, '20261201', 'cmd:gone.bash')")
            flow_conn.execute(
                "INSERT INTO failure_recovery (flow_key, failure_signature, action_type,"
                " action_detail, attempts, successes, confidence, sample_jobs, updated)"
                " VALUES ('cmd:gone.bash', 'sig', 'retry', 'act', 1, 1, 0.5, '1', '20261201')")
            storage.commit_with_retry(flow_conn)

            storage.drop_orphan_flows(flow_conn)

            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM episode_job').fetchone()[0], 1)
            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM failure_recovery').fetchone()[0], 1)

    def test_same_chain_make_flows_under_different_scopes_both_archived(self):
        """Two make flows with identical steps but different scopes are two flows.

        The old make-chain dedup silently dropped every second key, leaving it
        out of flow and flow_pending while its flow_day rows kept accumulating.
        """
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            date = '20261120'
            entries = {}

            for flow_key in ('make sim_run @ work_aq', 'make ncrun_l @ tb_chn'):
                entries[flow_key] = {
                    'entry_command': 'make ' + flow_key.split(' @ ')[0][5:],
                    'jobs': 30, 'users': collections.Counter({'alice': 20, 'bob': 10}),
                    'exit': collections.Counter({'<empty>': 30}),
                    'params': collections.defaultdict(collections.Counter),
                    'cwds': collections.Counter({'/w': 30}),
                    'mem_list': [1000.0], 'first_seen': date, 'last_seen': date,
                    'outcomes': collections.Counter({'success': 30}),
                }

            stats = collections.Counter()
            mine.write_flows(flow_conn, 'C', date, entries, profile.Profile.load(), {}, stats)

            keys_list = sorted(row[0] for row in flow_conn.execute(
                "SELECT flow_key FROM flow WHERE flow_key LIKE 'make %'"))
            self.assertEqual(keys_list, ['make ncrun_l @ tb_chn', 'make sim_run @ work_aq'])

    def test_empty_steps_do_not_overwrite_previous_steps(self):
        """An empty deconstruction must not create a revision that erases the
        step chain the previous revision already has (unreadable session)."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            base = os.path.join(root, 'work')
            os.makedirs(base)

            with open(os.path.join(base, 'run.sh'), 'w', encoding='utf-8') as handle:
                handle.write('xrun -f a.f\n')

            entry = {
                'entry_command': 'bash run.sh', 'jobs': 30,
                'users': collections.Counter({'alice': 20, 'bob': 10}),
                'exit': collections.Counter({'<empty>': 30}),
                'params': collections.defaultdict(collections.Counter),
                'cwds': collections.Counter({base: 30}),
                'mem_list': [1000.0], 'first_seen': '20261120', 'last_seen': '20261120',
                'outcomes': collections.Counter({'success': 30}),
            }
            record = {'job': '1', 'command': 'bash run.sh', 'cwd': base, 'user': 'alice'}
            stats = collections.Counter()
            loaded = profile.Profile.load()

            mine.write_flows(flow_conn, 'C', '20261120', {'script:run.sh': entry},
                             loaded, {'script:run.sh': {'cwd_ok': True, 'record': record}}, stats)

            steps_before = flow_conn.execute(
                "SELECT COUNT(*) FROM flow_step WHERE flow_key = 'script:run.sh'").fetchone()[0]
            self.assertGreater(steps_before, 0)

            # Next day: representative yields an empty step chain
            empty_dict = deconstruct.deconstruct(record, loaded)
            empty_dict['steps'] = []
            entry['last_seen'] = '20261121'

            with mock.patch.object(mine.deconstruct, 'deconstruct', return_value=empty_dict):
                mine.write_flows(flow_conn, 'C', '20261121', {'script:run.sh': entry},
                                 loaded, {'script:run.sh': {'cwd_ok': True, 'record': record}},
                                 stats)

            revisions = flow_conn.execute(
                "SELECT COUNT(*) FROM flow_revision WHERE flow_key = 'script:run.sh'").fetchone()[0]
            steps_after = flow_conn.execute(
                "SELECT COUNT(*) FROM flow_step WHERE flow_key = 'script:run.sh'").fetchone()[0]

            self.assertEqual(revisions, 1)
            self.assertEqual(steps_after, steps_before)

    def test_degraded_revision_keeps_scope_status_and_stored_hash(self):
        """A degraded day must not erase scope/resolution_status, must count
        the degradation, and must attribute jobs to the stored revision hash."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            base = os.path.join(root, 'work')
            os.makedirs(base)

            with open(os.path.join(base, 'run.sh'), 'w', encoding='utf-8') as handle:
                handle.write('xrun -f a.f\n')

            entry = {
                'entry_command': 'bash run.sh', 'jobs': 30,
                'users': collections.Counter({'alice': 20, 'bob': 10}),
                'exit': collections.Counter({'<empty>': 30}),
                'params': collections.defaultdict(collections.Counter),
                'cwds': collections.Counter({base: 30}),
                'mem_list': [1000.0], 'first_seen': '20261120', 'last_seen': '20261120',
                'outcomes': collections.Counter({'success': 30}),
            }
            record = {'job': '1', 'command': 'bash run.sh', 'cwd': base, 'user': 'alice'}
            stats = collections.Counter()
            loaded = profile.Profile.load()

            mine.write_flows(flow_conn, 'C', '20261120', {'script:run.sh': entry},
                             loaded, {'script:run.sh': {'cwd_ok': True, 'record': record}}, stats)
            stored_hash = flow_conn.execute(
                "SELECT structure_hash FROM flow_revision WHERE flow_key = 'script:run.sh'"
                ' AND revision = 1').fetchone()[0]

            empty_dict = deconstruct.deconstruct(record, loaded)
            empty_dict['steps'] = []
            entry['last_seen'] = '20261121'

            with mock.patch.object(mine.deconstruct, 'deconstruct', return_value=empty_dict):
                _, attribution_dict = mine.write_flows(
                    flow_conn, 'C', '20261121', {'script:run.sh': entry},
                    loaded, {'script:run.sh': {'cwd_ok': True, 'record': record}}, stats)

            row = flow_conn.execute(
                "SELECT scope, resolution_status FROM flow WHERE flow_key = 'script:run.sh'"
            ).fetchone()
            revision, attributed_hash, _stage = attribution_dict['script:run.sh']

            self.assertEqual(row[0], 'project')
            self.assertEqual(stats['degraded_revisions'], 1)
            self.assertEqual(revision, 1)
            self.assertEqual(attributed_hash, stored_hash)

    def test_auto_layer_change_is_not_a_profile_change(self):
        """tune writes _auto.updated daily; it must not label revisions
        profile_change — the mining-profile hash must exclude the auto layer."""
        base_data = {'wrapper_flow_patterns': ['a']}
        base = type('P', (), {'manual_data': dict(base_data), 'data': dict(base_data)})()

        # Same manual rules; only the auto layer differs (what tune writes).
        changed_data = dict(base_data, _auto={'updated': '20990101', 'applied': []})
        changed = type('P', (), {'manual_data': dict(base_data), 'data': changed_data})()

        self.assertEqual(mine.profile_hash_for_mining(base),
                         mine.profile_hash_for_mining(changed))

    def test_env_only_change_is_labelled_env_change(self):
        """A tool-version/env upgrade with the same structure is env_change."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            base_dir = os.path.join(root, 'work')
            os.makedirs(base_dir)

            with open(os.path.join(base_dir, 'run.sh'), 'w', encoding='utf-8') as handle:
                handle.write('xrun -f a.f\n')

            def _entry(day):
                return {
                    'entry_command': 'bash run.sh', 'jobs': 30,
                    'users': collections.Counter({'alice': 20, 'bob': 10}),
                    'exit': collections.Counter({'<empty>': 30}),
                    'params': collections.defaultdict(collections.Counter),
                    'cwds': collections.Counter({base_dir: 30}),
                    'mem_list': [1000.0], 'first_seen': day, 'last_seen': day,
                    'outcomes': collections.Counter({'success': 30}),
                }

            loaded = profile.Profile.load()
            record = {'job': '1', 'command': 'bash run.sh', 'cwd': base_dir, 'user': 'alice'}
            stats = collections.Counter()
            mine.write_flows(flow_conn, 'C', '20261120', {'script:run.sh': _entry('20261120')},
                             loaded, {'script:run.sh': {'cwd_ok': True, 'record': record}}, stats)

            decomposed = deconstruct.deconstruct(record, loaded)
            decomposed['tool_versions'] = [{'tool': 'xrun', 'version': '25.06', 'source': 'module'}]

            with mock.patch.object(mine.deconstruct, 'deconstruct', return_value=decomposed):
                mine.write_flows(flow_conn, 'C', '20261121', {'script:run.sh': _entry('20261121')},
                                 loaded, {'script:run.sh': {'cwd_ok': True, 'record': record}},
                                 stats)

            origins = [row[0] for row in flow_conn.execute(
                "SELECT change_origin FROM flow_revision WHERE flow_key = 'script:run.sh'"
                ' ORDER BY revision')]

            self.assertEqual(origins, ['initial', 'env_change'])

    def test_skipped_day_flow_is_not_dropped_as_orphan(self):
        # A corrupt day's flow_day rows are deleted on purpose. A flow whose
        # last_active sits on that day is not an orphan: the only evidence day
        # could not be read. Deleting it would drop its whole revision history
        # irreversibly (F10219). The skip guard is per-day: a genuine orphan
        # on a different day must still be dropped (F21202).
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:only_on_skipped_day')
            self._flow_row(flow_conn, 'cmd:real_orphan')
            flow_conn.execute(
                "UPDATE flow SET last_active = '20261225' WHERE flow_key = 'cmd:only_on_skipped_day'")
            flow_conn.execute(
                "UPDATE flow SET last_active = '20261220' WHERE flow_key = 'cmd:real_orphan'")
            storage.commit_with_retry(flow_conn)

            self.assertEqual(storage.drop_orphan_flows(flow_conn, skip_dates={'20261225'}), 1)
            self.assertEqual(
                [row[0] for row in flow_conn.execute('SELECT flow_key FROM flow')],
                ['cmd:only_on_skipped_day'])

            # Without the skip guard the same row is a genuine orphan.
            self.assertEqual(storage.drop_orphan_flows(flow_conn), 1)

    def test_mine_path_keeps_flow_whose_only_day_is_skipped(self):
        # The mine path rewrites flow_day for the days it mined. A flow whose
        # only evidence day is a corrupt (skipped) day must survive that path
        # too: stats.rebuild protects it via skip_dates, mine must as well
        # (F10226). The skip set is only complete after the per-day loop, so
        # the sweep must not run with a partial set.
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:only_on_skipped_day')
            self._flow_row(flow_conn, 'cmd:real_orphan')
            flow_conn.execute(
                "UPDATE flow SET last_active = '20261225' WHERE flow_key = 'cmd:only_on_skipped_day'")
            flow_conn.execute(
                "UPDATE flow SET last_active = '20261220' WHERE flow_key = 'cmd:real_orphan'")
            storage.commit_with_retry(flow_conn)

            entry = {
                'entry_command': 'make run', 'jobs': 30,
                'users': collections.Counter({'alice': 20, 'bob': 10}),
                'exit': collections.Counter({'<empty>': 30}),
                'params': collections.defaultdict(collections.Counter),
                'cwds': collections.Counter({'/w': 30}),
                'mem_list': [1000.0], 'first_seen': '20261226', 'last_seen': '20261226',
                'outcomes': collections.Counter({'success': 30}),
            }
            stats = collections.Counter()

            mine.write_flows(flow_conn, 'C', '20261226', {'make run': entry},
                             profile.Profile.load(), {}, stats,
                             skip_dates={'20261225'})

            keys_list = sorted(row[0] for row in flow_conn.execute('SELECT flow_key FROM flow'))

            self.assertIn('cmd:only_on_skipped_day', keys_list)
            self.assertNotIn('cmd:real_orphan', keys_list)

    def test_skipped_dates_survive_into_the_next_build(self):
        # The skip set is per-build in memory. A corrupt day outside the next
        # build's mining window would come back with an empty set and the sweep
        # would drop the flow for good; meta keeps it across builds (F10226).
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'cmd:only_on_skipped_day')
            flow_conn.execute(
                "UPDATE flow SET last_active = '20261225' WHERE flow_key = 'cmd:only_on_skipped_day'")
            storage.commit_with_retry(flow_conn)

            storage.remember_skipped_dates(flow_conn, {'20261225'}, window=['20261225'])
            storage.commit_with_retry(flow_conn)

            # A fresh build passes no in-memory skip set at all.
            self.assertEqual(storage.drop_orphan_flows(flow_conn, drop_resource=True), 0)
            self.assertEqual(
                [row[0] for row in flow_conn.execute('SELECT flow_key FROM flow')],
                ['cmd:only_on_skipped_day'])

            # A later build whose window no longer reaches the bad day must not
            # clear it: the day is still unreadable.
            storage.remember_skipped_dates(flow_conn, set(), window=['20261226'])
            storage.commit_with_retry(flow_conn)
            self.assertEqual(storage.read_skipped_dates(flow_conn), {'20261225'})

            # Once the day is inside a window and reads fine, protection lifts.
            storage.remember_skipped_dates(flow_conn, set(), window=['20261225'])
            storage.commit_with_retry(flow_conn)
            self.assertEqual(storage.drop_orphan_flows(flow_conn), 1)

    def test_stale_pending_key_is_removed(self):
        """A pending key whose day evidence vanished (new classification rules)
        must not linger in the observation area."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            flow_conn.execute(
                "INSERT INTO flow_pending (flow_key, first_seen, last_seen, days, jobs,"
                " users, fail_rate, entry_command)"
                " VALUES ('make )', '20261225', '20261225', 1, 17, 1, 0.0, 'make -j8')")
            storage.commit_with_retry(flow_conn)

            stats = collections.Counter()
            mine.write_flows(flow_conn, 'C', '20261225', {}, profile.Profile.load(), {}, stats)

            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow_pending').fetchone()[0], 0)
            self.assertEqual(stats['stale_pending'], 1)

    def test_stale_pending_key_on_skipped_day_is_kept(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            flow_conn.execute(
                "INSERT INTO flow_pending (flow_key, first_seen, last_seen, days, jobs,"
                " users, fail_rate, entry_command)"
                " VALUES ('make )', '20261225', '20261225', 1, 17, 1, 0.0, 'make -j8')")
            storage.commit_with_retry(flow_conn)

            stats = collections.Counter()
            mine.write_flows(flow_conn, 'C', '20261226', {}, profile.Profile.load(), {}, stats,
                             skip_dates={'20261225'})

            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow_pending').fetchone()[0], 1)

    def test_demoted_flow_is_not_re_promoted_by_structural_fast_path(self):
        """A flow that no longer clears the admission bar is purged and sent
        back to pending; the structural fast path must not immediately
        re-archive it (which would wipe its revision history)."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            base = os.path.join(root, 'work')
            os.makedirs(base)

            with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
                handle.write('all:\n\ttrue\n')

            # An already-archived flow with 15 jobs on 2 days: fails the new
            # threshold (users>=2 & jobs>=20) yet has readable structure.
            self._flow_row(flow_conn, 'make run')
            flow_conn.execute(
                "UPDATE flow SET jobs = 15, users = 2, cum_jobs = 15, cum_days = 2,"
                " cum_users = 2, last_active = '20261225' WHERE flow_key = 'make run'")
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('make run', '20261224', 8, 2, 0)")
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('make run', '20261225', 7, 2, 0)")
            flow_conn.execute(
                "INSERT INTO flow_day_user (flow_key, date, user)"
                " VALUES ('make run', '20261224', 'alice'), ('make run', '20261224', 'bob'),"
                " ('make run', '20261225', 'alice'), ('make run', '20261225', 'bob')")
            storage.commit_with_retry(flow_conn)

            entry = {
                'entry_command': 'make run', 'jobs': 7,
                'users': collections.Counter({'alice': 4, 'bob': 3}),
                'exit': collections.Counter({'<empty>': 7}),
                'params': collections.defaultdict(collections.Counter),
                'cwds': collections.Counter({base: 7}),
                'mem_list': [1000.0], 'first_seen': '20261225', 'last_seen': '20261225',
                'outcomes': collections.Counter({'success': 7}),
            }
            record = {'job': '1', 'command': 'make run', 'cwd': base, 'user': 'alice'}
            stats = collections.Counter()

            mine.write_flows(flow_conn, 'C', '20261225', {'make run': entry},
                             profile.Profile.load(),
                             {'make run': {'cwd_ok': True, 'record': record}}, stats)

            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow WHERE flow_key = ?',
                                  ('make run',)).fetchone()[0], 0)
            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow_pending WHERE flow_key = ?',
                                  ('make run',)).fetchone()[0], 1)
            self.assertEqual(stats['demoted_flows'], 1)

    def test_demoted_flow_stays_pending_on_the_next_build(self):
        """The demotion must survive more than one build: the next build sees
        no `flow` row, so a guard keyed on that row alone lets the structural
        fast path archive the same flow again (F21258)."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            base = os.path.join(root, 'work')
            os.makedirs(base)

            with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
                handle.write('run:\n\ttrue\n')

            self._flow_row(flow_conn, 'make run')
            flow_conn.execute(
                "UPDATE flow SET jobs = 15, users = 2, cum_jobs = 15, cum_days = 2,"
                " cum_users = 2, last_active = '20261225' WHERE flow_key = 'make run'")
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('make run', '20261224', 8, 2, 0)")
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('make run', '20261225', 7, 2, 0)")
            flow_conn.execute(
                "INSERT INTO flow_day_user (flow_key, date, user)"
                " VALUES ('make run', '20261224', 'alice'), ('make run', '20261224', 'bob'),"
                " ('make run', '20261225', 'alice'), ('make run', '20261225', 'bob')")
            storage.commit_with_retry(flow_conn)

            entry = {
                'entry_command': 'make run', 'jobs': 1,
                'users': collections.Counter({'alice': 1}),
                'exit': collections.Counter({'<empty>': 1}),
                'params': collections.defaultdict(collections.Counter),
                'cwds': collections.Counter({base: 1}),
                'mem_list': [1000.0], 'first_seen': '20261226', 'last_seen': '20261226',
                'outcomes': collections.Counter({'success': 1}),
            }
            record = {'job': '1', 'command': 'make run', 'cwd': base, 'user': 'alice'}
            representatives = {'make run': {'cwd_ok': True, 'record': record}}

            for day in ('20261225', '20261226'):
                stats = collections.Counter()
                mine.write_flows(flow_conn, 'C', day, {'make run': dict(entry)},
                                 profile.Profile.load(), representatives, stats)

                self.assertEqual(
                    flow_conn.execute('SELECT COUNT(*) FROM flow WHERE flow_key = ?',
                                      ('make run',)).fetchone()[0], 0, day)
                self.assertEqual(stats['structural_promotions'], 0, day)

    def test_structural_fast_path_still_promotes_a_young_flow(self):
        """The demotion memory must not disable the structural fast path: a
        never-archived flow with readable structure is still promoted before it
        has enough jobs/days (F21258 regression guard)."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            base = os.path.join(root, 'work')
            os.makedirs(base)

            with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
                handle.write('run:\n\ttrue\n')

            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('make run', '20261224', 7, 2, 0)")
            flow_conn.execute(
                "INSERT INTO flow_day (flow_key, date, jobs, users, fails)"
                " VALUES ('make run', '20261225', 8, 2, 0)")
            flow_conn.execute(
                "INSERT INTO flow_day_user (flow_key, date, user)"
                " VALUES ('make run', '20261224', 'alice'), ('make run', '20261224', 'bob'),"
                " ('make run', '20261225', 'alice'), ('make run', '20261225', 'bob')")
            storage.commit_with_retry(flow_conn)

            entry = {
                'entry_command': 'make run', 'jobs': 8,
                'users': collections.Counter({'alice': 4, 'bob': 4}),
                'exit': collections.Counter({'<empty>': 8}),
                'params': collections.defaultdict(collections.Counter),
                'cwds': collections.Counter({base: 8}),
                'mem_list': [1000.0], 'first_seen': '20261225', 'last_seen': '20261225',
                'outcomes': collections.Counter({'success': 8}),
            }
            record = {'job': '1', 'command': 'make run', 'cwd': base, 'user': 'alice'}
            stats = collections.Counter()
            mine.write_flows(flow_conn, 'C', '20261225', {'make run': entry},
                             profile.Profile.load(),
                             {'make run': {'cwd_ok': True, 'record': record}}, stats)

            self.assertEqual(stats['structural_promotions'], 1)
            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow WHERE flow_key = ?',
                                  ('make run',)).fetchone()[0], 1)

    def test_purge_flow_keys_keeps_revision_history(self):
        """Demotion sends a flow back to pending, so its revision history must
        survive: it cannot be rebuilt from the preserved flow_day evidence
        (F21259)."""
        with tempfile.TemporaryDirectory() as root:
            flow_conn = self._store(root)
            self._flow_row(flow_conn, 'make run')
            flow_conn.execute(
                "INSERT INTO flow_revision (flow_key, revision, first_seen, last_seen)"
                " VALUES ('make run', 1, '20261225', '20261225')")
            storage.commit_with_retry(flow_conn)

            storage.purge_flow_keys(flow_conn, ['make run'], drop_resource=True)

            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow_revision').fetchone()[0], 1)
            self.assertEqual(
                flow_conn.execute('SELECT COUNT(*) FROM flow_param').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
