# -*- coding: utf-8 -*-
################################
# File Name   : test_db_efficiency.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : Tests for db jobs --project filtering and the db efficiency
#               CPU/memory metrics (ratio math, cap, threshold, empty input).
################################

import argparse
import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

sys.path.insert(0, TESTS_DIR)
sys.path.insert(0, REPO_ROOT)

from support import make_install_tree  # noqa: E402

_install_root = tempfile.mkdtemp(prefix='lsfmon_efficiency_')
INSTALL_DIR, _, DB_DIR = make_install_tree(_install_root)
_install_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from bin import bmonitor_cli  # noqa: E402

JOB_COLUMNS = ('job', 'job_name', 'job_description', 'user', 'project', 'status',
               'interactive_mode', 'queue', 'command', 'submitted_from',
               'submitted_time', 'cwd', 'processors_requested',
               'requested_resources', 'span_hosts', 'rusage_mem',
               'specified_hosts', 'started_on', 'started_time', 'finished_time',
               'exit_code', 'term_signal', 'cpu_time', 'idle_factor', 'mem',
               'swap', 'run_limit', 'pids', 'max_mem', 'avg_mem',
               'pending_reasons', 'job_info')


def build_job_db(path, rows):
    """Create a job/<date>.db carrying the full sampler schema.

    cmd_db_jobs selects *; db efficiency projects 11 columns. Both need the
    real column names in the real order, so the fixture mirrors bsample.
    """
    conn = sqlite3.connect(path)
    columns_sql = ', '.join('"' + name + '"' for name in JOB_COLUMNS)
    conn.execute(f'CREATE TABLE job ({columns_sql})')
    placeholders = ', '.join('?' for _ in JOB_COLUMNS)
    conn.executemany(f'INSERT INTO job VALUES ({placeholders})', rows)
    conn.commit()
    conn.close()


def make_row(job, user='u', project='proj', queue='q', status='DONE',
             cpu_time='', processors='1', submitted='', started='', finished='',
             rusage_mem='', max_mem='', host='', command=''):
    """Fill the wide schema, overriding only the fields a test cares about."""
    values = dict.fromkeys(JOB_COLUMNS, '')
    values.update({
        'job': job, 'user': user, 'project': project, 'queue': queue,
        'status': status, 'cpu_time': cpu_time, 'command': command,
        'processors_requested': processors, 'submitted_time': submitted,
        'started_time': started, 'finished_time': finished,
        'rusage_mem': rusage_mem, 'max_mem': max_mem, 'started_on': host,
    })

    return tuple(values[name] for name in JOB_COLUMNS)


class EfficiencyFixture(unittest.TestCase):
    """Shared temp job/ dir and stdout capture."""

    def setUp(self):
        self.db_root = tempfile.mkdtemp(prefix='lsfmon_eff_root_')
        self.job_dir = os.path.join(self.db_root, 'job')
        os.makedirs(self.job_dir)
        self.addCleanup(lambda: __import__('shutil').rmtree(self.db_root, ignore_errors=True))
        self._orig_resolve = bmonitor_cli._resolve_lsf_db_root
        bmonitor_cli._resolve_lsf_db_root = lambda: (self.db_root, 'TEST')
        self._orig_date_range = bmonitor_cli._date_range
        bmonitor_cli._date_range = lambda _days: (0, 0, ['20260101'])
        self._orig_env = dict(bmonitor_cli._OUTPUT_OPTIONS)

    def tearDown(self):
        bmonitor_cli._resolve_lsf_db_root = self._orig_resolve
        bmonitor_cli._date_range = self._orig_date_range
        bmonitor_cli._OUTPUT_OPTIONS.update(self._orig_env)

    def write_day(self, rows, date_name='20260101'):
        build_job_db(os.path.join(self.job_dir, date_name + '.db'), rows)

    def run_cli(self, command, **kwargs):
        """Invoke a cmd_ function and return the parsed JSON payload."""
        defaults = {'days': 1, 'user': '', 'project': ''}
        defaults.update(kwargs)
        args = argparse.Namespace(**defaults)
        buffer = io.StringIO()

        with contextlib.redirect_stdout(buffer):
            try:
                command(args)
            except SystemExit:
                pass

        return json.loads(buffer.getvalue())


class DbJobsProjectFilterTests(EfficiencyFixture):
    """--project must filter at the SQL layer and match exactly."""

    def _run_jobs(self, **kwargs):
        defaults = {'date': None, 'days': 1, 'user': '', 'queue': '', 'status': '',
                    'project': '', 'exit_code': None, 'limit': 0}
        defaults.update(kwargs)
        args = argparse.Namespace(**defaults)
        buffer = io.StringIO()

        with contextlib.redirect_stdout(buffer):
            try:
                bmonitor_cli.cmd_db_jobs(args)
            except SystemExit:
                pass

        return json.loads(buffer.getvalue())

    def setUp(self):
        super().setUp()
        self.write_day([
            make_row('1', project='alpha'),
            make_row('2', project='alpha'),
            make_row('3', project='beta'),
            make_row('4', project='alphabet'),
        ])

    def test_project_filters_exactly(self):
        payload = self._run_jobs(project='alpha')
        self.assertEqual(payload['count'], 2, '精确匹配：alpha 不应匹配到 alphabet')

        for job in payload['jobs']:
            self.assertEqual(job['project'], 'alpha')

    def test_empty_project_returns_all(self):
        payload = self._run_jobs(project='')
        self.assertEqual(payload['count'], 4, '空 --project 不应过滤')

    def test_project_combines_with_other_filters(self):
        self.write_day([make_row('9', user='alice', project='alpha', queue='qa'),
                        make_row('10', user='bob', project='alpha', queue='qa')],
                       date_name='20260102')
        bmonitor_cli._date_range = lambda _days: (0, 0, ['20260102'])
        payload = self._run_jobs(project='alpha', user='alice')
        self.assertEqual(payload['count'], 1)
        self.assertEqual(payload['jobs'][0]['job'], '9')


class DbJobsHostFilterTests(EfficiencyFixture):
    """--host filters on started_on with substring semantics."""

    def _run_jobs(self, **kwargs):
        defaults = {'date': None, 'days': 1, 'user': '', 'queue': '', 'status': '',
                    'project': '', 'host': '', 'exit_code': None, 'limit': 0}
        defaults.update(kwargs)
        args = argparse.Namespace(**defaults)
        buffer = io.StringIO()

        with contextlib.redirect_stdout(buffer):
            try:
                bmonitor_cli.cmd_db_jobs(args)
            except SystemExit:
                pass

        return json.loads(buffer.getvalue())

    def setUp(self):
        super().setUp()
        self.write_day([
            make_row('1', host='n019-028-004'),
            make_row('2', host='n019-076-001'),
            make_row('3', host='n076-144-013'),
        ])

    def test_host_substring_match(self):
        payload = self._run_jobs(host='n019')
        self.assertEqual(payload['count'], 2)

        for job in payload['jobs']:
            self.assertIn('n019', job['started_on'])

    def test_host_exact_prefix_isolated(self):
        payload = self._run_jobs(host='n076')
        self.assertEqual(payload['count'], 1)
        self.assertEqual(payload['jobs'][0]['started_on'], 'n076-144-013')

    def test_empty_host_returns_all(self):
        self.assertEqual(self._run_jobs(host='')['count'], 3)


class WaitTimeMetricTests(EfficiencyFixture):
    """Queue wait time = started - submitted, negative samples dropped."""

    def run_wait(self, **kwargs):
        defaults = {'days': 1, 'user': '', 'project': '', 'queue': '',
                    'top': 10, 'max_jobs': 50000}
        defaults.update(kwargs)
        args = argparse.Namespace(**defaults)
        buffer = io.StringIO()

        with contextlib.redirect_stdout(buffer):
            try:
                bmonitor_cli.cmd_db_wait_time(args)
            except SystemExit:
                pass

        return json.loads(buffer.getvalue())

    def test_wait_seconds_math(self):
        # submitted 10:00:00, started 10:01:40 -> 100 seconds
        self.write_day([make_row('1', submitted='Mon Jan 01 10:00:00',
                                 started='Mon Jan 01 10:01:40')])
        result = self.run_wait()
        self.assertEqual(result['jobs_analyzed'], 1)
        self.assertEqual(result['summary']['p50'], 100.0)
        self.assertEqual(result['slowest'][0]['wait_sec'], 100.0)

    def test_negative_wait_dropped(self):
        """started before submitted means the year inference disagreed."""
        self.write_day([make_row('1', submitted='Tue Jan 02 10:00:00',
                                 started='Mon Jan 01 10:00:00')])
        result = self.run_wait()
        self.assertEqual(result['jobs_analyzed'], 0)
        self.assertIsNone(result['summary']['p50'])

    def test_zero_wait_kept(self):
        """A job that started the same second waited 0s, not "no data"."""
        self.write_day([make_row('1', submitted='Mon Jan 01 10:00:00',
                                 started='Mon Jan 01 10:00:00')])
        result = self.run_wait()
        self.assertEqual(result['jobs_analyzed'], 1)
        self.assertEqual(result['summary']['p50'], 0.0)

    def test_empty_time_fields_dropped(self):
        self.write_day([make_row('1')])
        self.assertEqual(self.run_wait()['jobs_analyzed'], 0)

    def test_by_queue_groups_and_sorts(self):
        self.write_day([
            make_row('1', queue='fast', submitted='Mon Jan 01 10:00:00',
                     started='Mon Jan 01 10:00:01'),
            make_row('2', queue='slow', submitted='Mon Jan 01 10:00:00',
                     started='Mon Jan 01 12:00:00'),
        ])
        result = self.run_wait()
        queues = [item['queue'] for item in result['by_queue']]
        self.assertEqual(queues[0], 'slow', '按 p90 降序，慢队列在前')
        self.assertEqual(result['summary']['jobs_waited_over_1h'], 1)

    def test_queue_filter(self):
        self.write_day([make_row('1', queue='qa', submitted='Mon Jan 01 10:00:00',
                                 started='Mon Jan 01 10:01:40'),
                        make_row('2', queue='qb', submitted='Mon Jan 01 10:00:00',
                                 started='Mon Jan 01 10:01:40')])
        self.assertEqual(self.run_wait(queue='qa')['jobs_analyzed'], 1)


class CommandAggregationTests(EfficiencyFixture):
    """db commands groups by normalized launch command."""

    def run_commands(self, **kwargs):
        defaults = {'days': 1, 'user': '', 'project': '', 'queue': '',
                    'top': 20, 'max_jobs': 50000}
        defaults.update(kwargs)
        args = argparse.Namespace(**defaults)
        buffer = io.StringIO()

        with contextlib.redirect_stdout(buffer):
            try:
                bmonitor_cli.cmd_db_commands(args)
            except SystemExit:
                pass

        return json.loads(buffer.getvalue())

    def test_command_key_normalization(self):
        self.assertEqual(bmonitor_cli._command_key('/usr/bin/make ncrun_l TOP=x'), 'make ncrun_l')
        self.assertEqual(bmonitor_cli._command_key('make sim_run'), 'make sim_run')
        self.assertEqual(bmonitor_cli._command_key('/opt/x/vm_remote_job2 -host h'),
                         'vm_remote_job2')
        self.assertEqual(bmonitor_cli._command_key(''), '')

    def test_groups_same_entry_together(self):
        # same make target with different variables must collapse into one row
        self.write_day([
            make_row('1', command='make ncrun_l TOP=a'),
            make_row('2', command='make ncrun_l TOP=b'),
            make_row('3', command='make sim_run'),
        ])
        result = self.run_commands()
        counts = {item['command']: item['jobs'] for item in result['commands']}
        self.assertEqual(counts['make ncrun_l'], 2)
        self.assertEqual(counts['make sim_run'], 1)
        self.assertEqual(result['distinct_commands'], 2)

    def test_fail_rate_and_exits(self):
        self.write_day([
            make_row('1', command='make ncrun_l', status='EXIT'),
            make_row('2', command='make ncrun_l', status='DONE'),
        ])
        entry = self.run_commands()['commands'][0]
        self.assertEqual(entry['exit_jobs'], 1)
        self.assertEqual(entry['fail_rate'], 0.5)

    def test_avg_slots_is_per_job_not_slot_seconds(self):
        """avg_slots divides by job count; dividing by wall time was a bug."""
        self.write_day([
            make_row('1', command='xrun', processors='4',
                     started='Mon Jan 01 10:00:00', finished='Mon Jan 01 10:10:00'),
            make_row('2', command='xrun', processors='8',
                     started='Mon Jan 01 10:00:00', finished='Mon Jan 01 10:10:00'),
        ])
        entry = self.run_commands()['commands'][0]
        self.assertEqual(entry['avg_slots'], 6.0, '(4+8)/2 = 6，不是 槽位秒/作业数')

    def test_empty_command_skipped(self):
        self.write_day([make_row('1'), make_row('2', command='xrun')])
        result = self.run_commands()
        self.assertEqual(result['jobs_analyzed'], 1)
        self.assertEqual(result['commands'][0]['command'], 'xrun')

    def test_queue_filter(self):
        self.write_day([make_row('1', command='xrun', queue='qa'),
                        make_row('2', command='yrun', queue='qb')])
        result = self.run_commands(queue='qa')
        self.assertEqual(result['jobs_analyzed'], 1)
        self.assertEqual(result['commands'][0]['command'], 'xrun',
                         'queue=qa 必须只选中 qa 里的 xrun，不能错配到 qb 的 yrun')

    def test_mem_ratio_uses_same_job_subset(self):
        """F20838: 未申请 rusage[mem] 的作业峰值不得进入分子，否则比值被放大。

        两个申请 1000MB/各用 900MB 的作业 + 一个未申请(rusage 空)但峰值 500MB
        的作业：正确 mem_used_ratio = (900+900)/2000 = 0.9，而非 (900+900+500)/2000。
        """
        self.write_day([
            make_row('1', command='xrun', rusage_mem='1000', max_mem='900'),
            make_row('2', command='xrun', rusage_mem='1000', max_mem='900'),
            make_row('3', command='xrun', rusage_mem='', max_mem='500'),
        ])

        entry = self.run_commands()['commands'][0]

        self.assertAlmostEqual(entry['mem_used_ratio'], 0.9, places=4,
                               msg='分子分母必须用同一作业子集，未申请作业的峰值不能进分子')


class EfficiencyMetricTests(EfficiencyFixture):
    """cpu_efficiency and mem_used_ratio math, capping and thresholds."""

    @staticmethod
    def _args(**kwargs):
        defaults = {'days': 1, 'user': '', 'project': '', 'top': 10,
                    'max_jobs': 50000, 'low_cpu': 0.5, 'low_mem': 0.5}
        defaults.update(kwargs)

        return argparse.Namespace(**defaults)

    def run_efficiency(self, **kwargs):
        args = self._args(**kwargs)
        buffer = io.StringIO()

        with contextlib.redirect_stdout(buffer):
            try:
                bmonitor_cli.cmd_db_efficiency(args)
            except SystemExit:
                pass

        return json.loads(buffer.getvalue())

    def test_cpu_efficiency_math(self):
        # 100s CPU over 1 slot and a 200s wall clock = 0.5
        self.write_day([make_row('1', cpu_time='100', processors='1',
                                 started='Mon Jan 01 10:00:00',
                                 finished='Mon Jan 01 10:03:20')])
        result = self.run_efficiency()
        job = result['cpu_efficiency']['lowest'][0]
        self.assertAlmostEqual(job['cpu_efficiency'], 0.5, places=4)
        self.assertEqual(job['wall_sec'], 200.0)

    def test_memory_ratio_math(self):
        # peak 200MB against a 1000MB request = 0.2
        self.write_day([make_row('1', rusage_mem='1000', max_mem='200')])
        result = self.run_efficiency()
        job = result['memory_overcommit']['most_overcommitted'][0]
        self.assertAlmostEqual(job['mem_used_ratio'], 0.2, places=4)

    def test_ratios_cap_at_one(self):
        # Multi-threaded job: CPU time far exceeds slots x wall clock
        self.write_day([
            make_row('1', cpu_time='4000', processors='1',
                     started='Mon Jan 01 10:00:00', finished='Mon Jan 01 10:01:40'),
            make_row('2', rusage_mem='100', max_mem='500'),
        ])
        result = self.run_efficiency()
        cpu_summary = result['cpu_efficiency']['summary']
        mem_summary = result['memory_overcommit']['summary']
        self.assertEqual(cpu_summary['max'], 1.0, '效率 >1 必须截断到 1.0，否则 p90/max 失真')
        self.assertEqual(cpu_summary['above_cap_jobs'], 1)
        self.assertEqual(mem_summary['max'], 1.0)
        self.assertEqual(mem_summary['above_cap_jobs'], 1)

    def test_row_without_inputs_is_skipped(self):
        # cpu_time empty -> no cpu efficiency; rusage_mem empty -> no memory ratio
        self.write_day([make_row('1'), make_row('2', cpu_time='10', processors='1',
                                                started='Mon Jan 01 10:00:00',
                                                finished='Mon Jan 01 10:01:40')])
        result = self.run_efficiency()
        self.assertEqual(result['jobs_analyzed'], 1,
                         '两个指标都算不出的作业应被跳过，而不是记为 0')

    def test_negative_duration_dropped(self):
        # finish before start means the year inference disagreed; drop it
        self.write_day([make_row('1', cpu_time='10', processors='1',
                                 started='Tue Jan 02 10:00:00',
                                 finished='Mon Jan 01 10:00:00')])
        result = self.run_efficiency()
        self.assertIsNone(result['cpu_efficiency']['summary']['p50'],
                          '负时长必须丢弃，不能算出负数效率')

    def test_threshold_changes_low_count(self):
        self.write_day([
            make_row('1', cpu_time='10', processors='1', started='Mon Jan 01 10:00:00',
                     finished='Mon Jan 01 10:01:40'),   # 0.1
            make_row('2', cpu_time='90', processors='1', started='Mon Jan 01 10:00:00',
                     finished='Mon Jan 01 10:01:40'),   # 0.9
        ])
        low = self.run_efficiency(low_cpu=0.5)['cpu_efficiency']['summary']
        high = self.run_efficiency(low_cpu=0.95)['cpu_efficiency']['summary']
        self.assertEqual(low['below_threshold_jobs'], 1)
        self.assertEqual(high['below_threshold_jobs'], 2)
        self.assertEqual(high['threshold'], 0.95)
        self.assertNotIn('below_95pct_jobs', high, '字段名必须固定，不能随阈值改名')

    def test_empty_day_returns_nulls(self):
        result = self.run_efficiency()
        self.assertEqual(result['jobs_analyzed'], 0)
        self.assertIsNone(result['cpu_efficiency']['summary']['p50'])
        self.assertEqual(result['cpu_efficiency']['lowest'], [])

    def test_truncated_flag_when_cap_hit(self):
        self.write_day([make_row(str(i), cpu_time='10', processors='1',
                                 started='Mon Jan 01 10:00:00',
                                 finished='Mon Jan 01 10:01:40') for i in range(1, 6)])
        result = self.run_efficiency(max_jobs=2)
        self.assertTrue(result['truncated'], '命中上限必须标记 truncated，不能静默少算')
        self.assertEqual(result['jobs_analyzed'], 2)

    def test_default_cap_does_not_truncate_normal_day(self):
        """默认上限必须高于真实日作业量，否则统计落在物理顺序前 N 行而非样本。

        50000 的旧默认在一个 25 万行的日库上让排队时长 p50 从 40s 失真为 2s。
        """
        self.write_day([make_row(str(i), cpu_time='10', processors='1',
                                 started='Mon Jan 01 10:00:00',
                                 finished='Mon Jan 01 10:01:40') for i in range(1, 101)])
        result = self.run_efficiency()
        self.assertFalse(result['truncated'], '默认上限不应在正常规模的日子上触发')
        self.assertEqual(result['jobs_analyzed'], 100)

    def test_argument_default_is_a_safety_valve(self):
        """--max-jobs 默认值必须是安全阀（百万级），不能是被当样本上限的小值。"""
        # 直接检查三个命令注册的 default，避免跑完整 parser 构造
        src = open(bmonitor_cli.__file__, encoding='utf-8').read()
        captured = [int(m.group(1)) for m in
                    re.finditer(r"add_argument\('--max-jobs'[^)]*default=(\d+)", src, re.S)]

        self.assertEqual(len(captured), 3, '应有三处 --max-jobs 定义')

        for value in captured:
            self.assertGreaterEqual(value, 1000000,
                                    f'--max-jobs 默认 {value} 太小：截断会取物理顺序前 N 行，统计失真')

    def _capture_select_sql(self, **kwargs):
        """Run the command and return the SELECT issued against the job table.

        sqlite3.Connection is an immutable C type, so the SQL is captured by
        wrapping _connect_read and recording cursor.execute calls instead.
        """
        captured = []
        orig_connect_read = bmonitor_cli._connect_read

        class RecordingCursor:
            def __init__(self, cursor):
                self._cursor = cursor
                self.description = cursor.description

            def execute(self, sql, *args):
                captured.append(sql)

                return self._cursor.execute(sql, *args)

            def fetchall(self):
                return self._cursor.fetchall()

            def close(self):
                return self._cursor.close()

        class RecordingConnection:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, *args):
                captured.append(sql)

                return RecordingCursor(self._conn.execute(sql, *args))

            def cursor(self):
                return self._conn.cursor()

            def close(self):
                return self._conn.close()

        bmonitor_cli._connect_read = lambda path: (
            RecordingConnection(orig_connect_read(path)) if orig_connect_read(path) else '')

        try:
            self.run_efficiency(**kwargs)
        finally:
            bmonitor_cli._connect_read = orig_connect_read

        return [sql for sql in captured if "FROM 'job'" in sql]

    def test_unfiltered_sql_uses_rowid_seek(self):
        """Unfiltered path must not use ORDER BY rowid DESC (full scan).

        Measured 13.7s vs 0.42s on a 1GB day db; the test pins the shape so a
        future edit cannot silently reintroduce the slow plan.
        """
        self.write_day([make_row('1', cpu_time='10', processors='1',
                                 started='Mon Jan 01 10:00:00',
                                 finished='Mon Jan 01 10:01:40')])
        selects = self._capture_select_sql()
        self.assertTrue(selects)
        self.assertIn('rowid >', selects[-1])
        self.assertNotIn('ORDER BY rowid DESC', selects[-1])

    def test_filtered_sql_has_no_order_by(self):
        """Filtered path has no project/user index, so ORDER BY costs 61s."""
        self.write_day([make_row('1', project='p', cpu_time='10', processors='1',
                                 started='Mon Jan 01 10:00:00',
                                 finished='Mon Jan 01 10:01:40')])
        selects = self._capture_select_sql(project='p')
        self.assertTrue(selects)
        self.assertNotIn('ORDER BY', selects[-1],
                         '带过滤时不能加 ORDER BY：job 表无 project 索引，会退化成全表排序')

    def test_project_filter_applied(self):
        self.write_day([
            make_row('1', project='alpha', cpu_time='10', processors='1',
                     started='Mon Jan 01 10:00:00', finished='Mon Jan 01 10:01:40'),
            make_row('2', project='beta', cpu_time='10', processors='1',
                     started='Mon Jan 01 10:00:00', finished='Mon Jan 01 10:01:40'),
        ])
        result = self.run_efficiency(project='alpha')
        self.assertEqual(result['jobs_analyzed'], 1)
        self.assertEqual(result['filters']['project'], 'alpha')


if __name__ == '__main__':
    unittest.main()
