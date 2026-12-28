# -*- coding: utf-8 -*-
################################
# File Name   : test_common_ai_report.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : Report rendering: directory anchors cover h3 sub-items; job
#               snapshots include CWD; report-dir fallback policy and writes
#               never follow symlinks.
################################

import os
import sqlite3
import stat
import tempfile
import types
import unittest
from unittest import mock

from common import common_ai, common_lsf


class ReportNavTests(unittest.TestCase):
    def test_h3_subsections_are_linked(self):
        content = ('<h2 id="sec-status">集群现状</h2>'
                   '<h3 id="sec-hosts">主机状态</h3>'
                   '<h3 id="sec-queues">队列负载</h3>'
                   '<h3 id="sec-jobs">作业与用户分析</h3>')

        html = common_ai.wrap_html_report(content, heading='集群分析报告')

        for anchor in ('sec-hosts', 'sec-queues', 'sec-jobs'):
            self.assertIn(f'href="#{anchor}"', html)


class JobSnapshotTests(unittest.TestCase):
    def test_snapshot_includes_cwd(self):
        text = common_ai._job_snapshot_text(
            {'jobid': '12345', 'status': 'EXIT', 'cwd': '/tmp/work',
             'command': 'make run'})

        self.assertIn('CWD: /tmp/work', text)


class FinishedJobHistoryTests(unittest.TestCase):
    NEW_COLUMNS = ['job', 'job_name', 'user', 'status', 'queue', 'started_time',
                   'finished_time', 'max_mem', 'avg_mem', 'rusage_mem', 'exit_code',
                   'command', 'cwd', 'processors_requested', 'started_on',
                   'term_signal', 'cpu_time', 'idle_factor']
    NEW_VALUES = ['55555', 'sim', 'alice', 'EXIT', 'normal', 't1', 't2', '1G',
                  '0.5G', '1G', '137', 'make', '/tmp/w', '16', 'h1 4',
                  'TERM_EXTERNAL_SIGNAL', '1620', '0.02']
    OLD_COLUMNS = NEW_COLUMNS[:12]
    OLD_VALUES = NEW_VALUES[:12]

    def _make_db(self, columns, values):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        os.makedirs(os.path.join(temp_dir.name, 'job'))
        db_file = os.path.join(temp_dir.name, 'job', '20260101.db')
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE job ({})'.format(','.join(columns)))
        conn.execute('INSERT INTO job VALUES ({})'.format(','.join('?' for _ in values)), values)
        conn.commit()
        conn.close()

        return temp_dir.name

    def test_new_schema_fields_are_returned(self):
        db_path = self._make_db(self.NEW_COLUMNS, self.NEW_VALUES)

        detail = common_ai._query_finished_job_detail(db_path, '55555')

        self.assertEqual(detail['processors_requested'], '16')
        self.assertEqual(detail['term_signal'], 'TERM_EXTERNAL_SIGNAL')
        self.assertEqual(detail['cwd'], '/tmp/w')

    def test_old_schema_without_new_columns_still_returns_record(self):
        db_path = self._make_db(self.OLD_COLUMNS, self.OLD_VALUES)

        detail = common_ai._query_finished_job_detail(db_path, '55555')

        self.assertEqual(detail['status'], 'EXIT')
        self.assertEqual(detail['processors_requested'], '')


class QueueSnapshotFormatTests(unittest.TestCase):
    """The queue snapshot must use the wide lsload format."""

    def test_collect_uses_wide_lsload(self):
        recorded = {}
        names = ('get_bqueues_info', 'get_queue_host_info', 'get_bhosts_info', 'get_lsload_info')
        backup = {name: getattr(common_lsf, name) for name in names}
        backup_aggregate = common_ai._aggregate_pending_reasons
        backup_render = common_ai._render_command_output

        try:
            common_lsf.get_bqueues_info = lambda *args, **kwargs: {}
            common_lsf.get_queue_host_info = lambda *args, **kwargs: {}
            common_lsf.get_bhosts_info = lambda *args, **kwargs: {}
            common_lsf.get_lsload_info = (lambda **kwargs:
                                          recorded.setdefault('command', kwargs.get('command', 'lsload -l')) or {})
            common_ai._aggregate_pending_reasons = lambda *args, **kwargs: []
            common_ai._render_command_output = lambda *args, **kwargs: ''

            common_ai._collect_queue_data('normal')
        finally:
            for name, value in backup.items():
                setattr(common_lsf, name, value)

            common_ai._aggregate_pending_reasons = backup_aggregate
            common_ai._render_command_output = backup_render

        self.assertEqual(recorded.get('command'), 'lsload -l')


class ReportDirPrivateTests(unittest.TestCase):
    """Reports live in a 0o700 <owner>/ dir; a chmod failure must not push to /tmp."""

    def _patched(self, root):
        return mock.patch('common.common_config.load_config_required',
                          return_value=types.SimpleNamespace(db_path=root)), \
               mock.patch('common.common_db_path.resolve_db_path', return_value=root)

    def test_returns_owner_private_dir(self):
        owner = common_ai._report_owner_name()
        self.assertTrue(owner)

        with tempfile.TemporaryDirectory() as root:
            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch:
                result = common_ai.resolve_report_dir('cluster')

            expected = os.path.join(root, 'ai_report', owner, 'cluster')
            self.assertEqual(os.path.realpath(result), os.path.realpath(expected))
            self.assertEqual(stat.S_IMODE(os.stat(expected).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(expected)).st_mode), 0o700)

    def test_shared_parent_ai_report_restored_to_1777(self):
        """A 0755 ai_report/ left by cp -r / umask must be healed, or non-owner
        users cannot create their own <owner>/ and silently fall back to /tmp."""
        owner = common_ai._report_owner_name()
        self.assertTrue(owner)

        with tempfile.TemporaryDirectory() as root:
            ai_report = os.path.join(root, 'ai_report')
            os.makedirs(ai_report)
            os.chmod(ai_report, 0o755)

            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch:
                result = common_ai.resolve_report_dir('cluster')

            expected = os.path.join(ai_report, owner, 'cluster')
            self.assertEqual(os.path.realpath(result), os.path.realpath(expected))
            self.assertEqual(stat.S_IMODE(os.stat(ai_report).st_mode), 0o1777)

    def test_chmod_failure_keeps_private_dir(self):
        owner = common_ai._report_owner_name()

        with tempfile.TemporaryDirectory() as root:
            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch, \
                 mock.patch('os.chmod', side_effect=PermissionError('not the owner')):
                result = common_ai.resolve_report_dir('cluster')

            expected = os.path.join(root, 'ai_report', owner, 'cluster')
            self.assertEqual(os.path.realpath(result), os.path.realpath(expected))

    def test_symlinked_owner_dir_is_refused(self):
        """A 1777 ai_report/ lets another user pre-create <owner> as a symlink."""
        owner = common_ai._report_owner_name()

        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as victim:
            os.makedirs(os.path.join(root, 'ai_report'))
            os.symlink(victim, os.path.join(root, 'ai_report', owner))

            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch:
                result = common_ai.resolve_report_dir('cluster')

            # Refused the symlinked owner dir, fell back to a private /tmp dir
            self.assertFalse(result.startswith(root))


class ClusterIsolatedReportDirTests(unittest.TestCase):
    """F21063: reports carry data from one cluster's sampled DBs; on
    multi-cluster installs the report dir must be split per cluster so a
    cluster-B report is never listed under cluster A."""

    def _patched(self, root):
        return mock.patch('common.common_config.load_config_required',
                          return_value=types.SimpleNamespace(db_path=root)), \
               mock.patch('common.common_db_path.resolve_db_path', return_value=root)

    def test_cluster_segment_in_path_and_healed_1777(self):
        owner = common_ai._report_owner_name()

        with tempfile.TemporaryDirectory() as root:
            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch:
                result = common_ai.resolve_report_dir('cluster', cluster='IC1')

            expected = os.path.join(root, 'ai_report', 'IC1', owner, 'cluster')
            self.assertEqual(os.path.realpath(result), os.path.realpath(expected))
            # F21090: ai_report/ itself must also be 1777, otherwise another
            # user cannot create <ai_report>/<other-cluster> at all
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, 'ai_report')).st_mode), 0o1777)
            # The shared <cluster> level is healed to 1777 like ai_report/
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, 'ai_report', 'IC1')).st_mode), 0o1777)
            # The owner level stays private
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, 'ai_report', 'IC1', owner)).st_mode), 0o700)

    def test_foreign_owned_shared_level_is_still_used(self):
        """F21091 recheck: a 1777 shared level is always created by whichever
        user runs first, so its owner is a normal account, not a trust signal.
        Rejecting foreign-owned shared levels would push every other user to
        /tmp and cancel F21090. Only <owner> (the private leaf) is uid-gated."""
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'ai_report', 'IC1'))

            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch:
                result = common_ai.resolve_report_dir('cluster', cluster='IC1')

            self.assertTrue(result.startswith(root))
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, 'ai_report')).st_mode), 0o1777)

    def test_foreign_owned_owner_dir_is_refused(self):
        """F21091: the private <owner> leaf must be owned by us; a foreign
        real dir there is refused (reports would land in another's tree)."""
        owner = common_ai._report_owner_name()

        with tempfile.TemporaryDirectory() as root:
            owner_dir = os.path.join(root, 'ai_report', 'IC1', owner)
            os.makedirs(owner_dir)
            fake_info = os.lstat(root)
            other_uid = fake_info.st_uid + 4242

            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch, \
                 mock.patch('os.lstat', side_effect=lambda path: types.SimpleNamespace(
                     st_mode=os.lstat(path).st_mode,
                     st_uid=(other_uid if path.endswith(owner) else os.lstat(path).st_uid))):
                result = common_ai.resolve_report_dir('cluster', cluster='IC1')

            self.assertFalse(result.startswith(root))

    def test_empty_cluster_keeps_legacy_layout(self):
        owner = common_ai._report_owner_name()

        with tempfile.TemporaryDirectory() as root:
            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch:
                result = common_ai.resolve_report_dir('cluster', cluster='')

            expected = os.path.join(root, 'ai_report', owner, 'cluster')
            self.assertEqual(os.path.realpath(result), os.path.realpath(expected))

    def test_symlinked_cluster_dir_is_refused(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as victim:
            os.makedirs(os.path.join(root, 'ai_report'))
            os.symlink(victim, os.path.join(root, 'ai_report', 'BAD'))

            config_patch, db_patch = self._patched(root)

            with config_patch, db_patch:
                result = common_ai.resolve_report_dir('cluster', cluster='BAD')

            self.assertFalse(result.startswith(root))


class SafeReportWriteTests(unittest.TestCase):
    """Report writes must refuse to follow a symlink planted at the target."""

    def test_writes_content_owner_only(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'report.html')

            common_ai.write_report_file(path, '<html>ok</html>')

            with open(path, encoding='utf-8') as handle:
                self.assertEqual(handle.read(), '<html>ok</html>')

            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_symlink_target_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            victim = os.path.join(root, 'victim.txt')

            with open(victim, 'w', encoding='utf-8') as handle:
                handle.write('precious')

            path = os.path.join(root, 'planted.html')
            os.symlink(victim, path)

            with self.assertRaises(OSError):
                common_ai.write_report_file(path, '<html>evil</html>')

            with open(victim, encoding='utf-8') as handle:
                self.assertEqual(handle.read(), 'precious')


class JobHistoryDefaultLimitTests(unittest.TestCase):
    """F490: limit<=0 gets a default cap and both cap modes add a truncation note."""

    def _make_db(self, root, rows):
        job_dir = os.path.join(root, 'job')
        os.makedirs(job_dir, exist_ok=True)
        db_file = os.path.join(job_dir, '20260101.db')
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE job (job TEXT, job_name TEXT, user TEXT, status TEXT, queue TEXT,'
                     ' started_time TEXT, finished_time TEXT, max_mem TEXT, avg_mem TEXT,'
                     ' rusage_mem TEXT, exit_code TEXT, command TEXT)')

        for i in range(rows):
            conn.execute('INSERT INTO job VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                         (str(i), 'n', 'u', 'DONE', 'q', 't', 't', '1', '1', '1', '0', 'cmd'))

        conn.commit()
        conn.close()

    def test_default_limit_caps_rows(self):
        with tempfile.TemporaryDirectory() as root:
            self._make_db(root, 2500)

            output = common_ai.execute_job_history_query(root, date='20260101', limit=0)

            self.assertIn('Found 2000 job(s)', output)
            self.assertIn('truncated', output)

    def test_explicit_limit_adds_truncation_note(self):
        with tempfile.TemporaryDirectory() as root:
            self._make_db(root, 5)

            output = common_ai.execute_job_history_query(root, date='20260101', limit=2)

            self.assertIn('Found 2 job(s)', output)
            self.assertIn('row limit 2', output)

    def test_small_result_has_no_note(self):
        with tempfile.TemporaryDirectory() as root:
            self._make_db(root, 3)

            output = common_ai.execute_job_history_query(root, date='20260101', limit=10)

            self.assertIn('Found 3 job(s)', output)
            self.assertNotIn('row limit', output)


class JobHistoryLimitCapTests(unittest.TestCase):
    """F1076: a huge limit must not bypass the OOM guard."""

    def test_huge_limit_is_capped(self):
        with tempfile.TemporaryDirectory() as root:
            job_dir = os.path.join(root, 'job')
            os.makedirs(job_dir)
            db_file = os.path.join(job_dir, '20260101.db')
            conn = sqlite3.connect(db_file)
            conn.execute('CREATE TABLE job (job TEXT, job_name TEXT, user TEXT, status TEXT,'
                         ' queue TEXT, started_time TEXT, finished_time TEXT, max_mem TEXT,'
                         ' avg_mem TEXT, rusage_mem TEXT, exit_code TEXT, command TEXT)')

            for i in range(2500):
                conn.execute('INSERT INTO job VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                             (str(i), 'n', 'u', 'DONE', 'q', 't', 't', '1', '1', '1', '0', 'cmd'))

            conn.commit()
            conn.close()

            output = common_ai.execute_job_history_query(root, date='20260101', limit=500000)

            # The 2000-row cap applies, never the model's raw 500000
            self.assertIn('Found 2000 job(s)', output)
            self.assertIn('row limit 2000', output)


class UserDashboardCollectFailureTests(unittest.TestCase):
    """F9714: a failed bjobs must not render as 'running normally'."""

    def base_metrics(self, **overrides):
        metrics = {'user': 'alice', 'total_jobs': 0, 'status_counts': {},
                   'collect_ok': True, 'long_run_jobs': [], 'run_jobs': [],
                   'pend_jobs': [], 'exit_jobs': []}
        metrics.update(overrides)

        return metrics

    def test_collect_failure_is_warn_not_ok(self):
        html = common_ai.render_user_dashboard(self.base_metrics(collect_ok=False))

        self.assertIn('采集失败', html)
        self.assertNotIn('用户作业运行正常', html)

    def test_empty_but_successful_stays_ok(self):
        html = common_ai.render_user_dashboard(self.base_metrics())

        self.assertIn('用户作业运行正常', html)


if __name__ == '__main__':
    unittest.main()


class JobDashboardEmptyStatusTests(unittest.TestCase):
    def test_empty_status_renders_warn_banner(self):
        metrics = {'jobid': '999999', 'status': '', 'queue': '', 'user': '', 'exec_host': ''}

        html = common_ai.render_job_dashboard(metrics)

        self.assertIn('banner warn', html)
        self.assertNotIn('banner ok', html)
        self.assertNotIn('状态：', html)

    def test_unknown_status_still_renders_ok_banner(self):
        metrics = {'jobid': '999999', 'status': 'WEIRD', 'queue': '', 'user': '', 'exec_host': ''}

        html = common_ai.render_job_dashboard(metrics)

        self.assertIn('banner ok', html)


class ExtractFinalTextTests(unittest.TestCase):
    """F20830: only text produced AFTER the last tool result is the conclusion.
    Exhausting max_loops mid-tool-call must not surface an earlier narration."""

    def test_text_after_last_tool_result_wins(self):
        messages = [
            {'role': 'assistant', 'content': '我来查询一下…'},
            {'role': 'tool', 'content': 'data'},
            {'role': 'assistant', 'content': '<h2>分析汇总</h2><p>结论</p>'},
        ]

        self.assertIn('分析汇总', common_ai.extract_final_text(messages))

    def test_exhausted_loop_returns_empty_not_narration(self):
        # 循环在仍调用工具时耗尽：最后一条是工具结果，中间只有旁白
        messages = [
            {'role': 'assistant', 'content': '我来查询一下…'},
            {'role': 'user', 'content': '[Tool result from bmonitor_cli]:\n data'},
        ]

        self.assertEqual(common_ai.extract_final_text(messages), '',
                         '耗尽 max_loops 时不能把中间旁白当作最终结论')

    def test_no_assistant_returns_empty(self):
        self.assertEqual(common_ai.extract_final_text([{'role': 'user', 'content': 'q'}]), '')
