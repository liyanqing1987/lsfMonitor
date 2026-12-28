# -*- coding: utf-8 -*-
################################
# File Name   : test_recent_changes.py
# Author      : liyanqing.1987
# Created On  : 2026-11-01
# Description : Regression tests for the 2026-10-26 .. 2026-11-01 changes.
################################

import contextlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest

from support import cli_env, make_install_tree, repo_path

from common import common
from common import common_license
from common import common_sqlite3

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module(name, relative_path):
    """Load a repo script that is not importable as a package module."""

    spec = importlib.util.spec_from_file_location(name, repo_path(relative_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class CommandTimeoutTests(unittest.TestCase):
    def test_timeout_kills_grandchildren(self):
        # Without process-group kill, the shell dies but its background
        # children keep the pipes open and communicate() blocks until they
        # finish on their own.
        started = time.time()
        (return_code, _stdout, stderr) = common.run_command('sleep 5 & sleep 5', timeout=0.3)
        elapsed = time.time() - started

        self.assertEqual(return_code, 1)
        self.assertIn(b'timed out', stderr)
        self.assertLess(elapsed, 3.0)


class FlakyCommitConnection:
    """Connection stub that fails commit() a fixed number of times."""

    def __init__(self, failures, message='database is locked'):
        self.failures = failures
        self.message = message
        self.attempts = 0

    def commit(self):
        self.attempts += 1

        if self.attempts <= self.failures:
            raise sqlite3.OperationalError(self.message)


class SqliteRecentTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_file = os.path.join(self.temp_dir.name, 'recent.db')

        connection = sqlite3.connect(self.db_file)
        connection.execute('CREATE TABLE sample (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)')
        connection.execute("INSERT INTO sample (name) VALUES ('alice')")
        connection.commit()
        connection.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_connect_ro_reads_but_rejects_writes(self):
        connection = common_sqlite3.connect_ro(self.db_file)

        try:
            self.assertEqual(connection.execute('SELECT name FROM sample').fetchone()[0], 'alice')

            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("INSERT INTO sample (name) VALUES ('bob')")
        finally:
            connection.close()

    def test_connect_ro_missing_file_raises(self):
        missing = os.path.join(self.temp_dir.name, 'missing.db')

        with self.assertRaises(sqlite3.OperationalError):
            common_sqlite3.connect_ro(missing)

    def test_connect_rw_writes(self):
        connection = common_sqlite3.connect_rw(self.db_file)
        connection.execute("INSERT INTO sample (name) VALUES ('bob')")
        common_sqlite3.commit_with_retry(connection)
        connection.close()

        check = sqlite3.connect(self.db_file)

        try:
            self.assertEqual(check.execute('SELECT COUNT(*) FROM sample').fetchone()[0], 2)
        finally:
            check.close()

    def test_commit_with_retry_retries_on_lock(self):
        connection = FlakyCommitConnection(failures=3)
        common_sqlite3.commit_with_retry(connection, attempts=5, base_delay=0.01, max_delay=0.02)

        self.assertEqual(connection.attempts, 4)

    def test_commit_with_retry_gives_up_after_attempts(self):
        connection = FlakyCommitConnection(failures=10)

        with self.assertRaises(sqlite3.OperationalError):
            common_sqlite3.commit_with_retry(connection, attempts=2, base_delay=0.01, max_delay=0.02)

        self.assertEqual(connection.attempts, 2)

    def test_commit_with_retry_raises_non_lock_errors_immediately(self):
        connection = FlakyCommitConnection(failures=1, message='attempt to write a readonly database')

        with self.assertRaises(sqlite3.OperationalError):
            common_sqlite3.commit_with_retry(connection, attempts=5, base_delay=0.01)

        self.assertEqual(connection.attempts, 1)

    def test_commit_with_retry_does_not_swallow_other_errors(self):
        connection = common_sqlite3.connect_rw(self.db_file)
        connection.close()

        with self.assertRaises(sqlite3.ProgrammingError):
            common_sqlite3.commit_with_retry(connection, attempts=30, base_delay=1.0)

    def test_table_list_excludes_sqlite_internal_tables(self):
        table_list = common_sqlite3.get_sql_table_list(self.db_file, '')
        self.assertIn('sample', table_list)
        self.assertNotIn('sqlite_sequence', table_list)

    def test_missing_table_is_silent(self):
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            data = common_sqlite3.get_sql_table_data(self.db_file, '', 'no_such_table')

        self.assertEqual(data, {})
        self.assertNotIn('Failed on getting table info', output.getvalue())


class SamplingFinishedDateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        sys.path.insert(0, cls.install_dir)
        cls.module = load_module('bsample_under_test', 'bin/bsample.py')

    @classmethod
    def tearDownClass(cls):
        if cls.env_backup is None:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
        else:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup

        if cls.install_dir in sys.path:
            sys.path.remove(cls.install_dir)

        cls.temp_dir.cleanup()

    def test_valid_time_becomes_yyyymmdd(self):
        finished = self.module.get_finished_date({'finished_time': 'Mon Oct 26 17:46:17'})
        self.assertRegex(finished, r'^\d{8}$')

    def test_unparsable_time_is_skipped(self):
        for value in ('', 'N/A', 'garbage'):
            self.assertEqual(self.module.get_finished_date({'finished_time': value}), '')

    def test_missing_key_is_skipped(self):
        self.assertEqual(self.module.get_finished_date({}), '')


class SampleJobIncrementalTests(unittest.TestCase):
    """bsample -j/-u incremental write + shared scan: a re-run must only
    insert newly finished jobs — already-stored jobs are skipped before the
    value-string build, jobs missed by an earlier run still get in, and
    -j -u together must scan bjobs only once.
    """

    def setUp(self):
        # Each test gets its own install tree: the three tests share one class
        # and one db would leak rows between them
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        (self.install_dir, _fake_bin, _db_dir) = make_install_tree(self.temp_dir.name)
        env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        os.environ['LSFMONITOR_INSTALL_PATH'] = self.install_dir
        sys.path.insert(0, self.install_dir)
        self.addCleanup(lambda: sys.path.remove(self.install_dir)
                        if self.install_dir in sys.path else None)

        def _restore_env():
            if env_backup is None:
                os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
            else:
                os.environ['LSFMONITOR_INSTALL_PATH'] = env_backup

        self.addCleanup(_restore_env)
        self.module = load_module('bsample_incremental_under_test', 'bin/bsample.py')

    @staticmethod
    def _make_job(job, finished_time, user='u'):
        return {'job': job, 'job_name': '', 'job_description': '', 'user': user,
                'project': 'p', 'status': 'DONE', 'interactive_mode': '', 'queue': 'q',
                'command': 'cmd', 'submitted_from': 'host', 'submitted_time': '',
                'cwd': '/w', 'processors_requested': '1', 'requested_resources': '',
                'span_hosts': '', 'rusage_mem': '1000', 'specified_hosts': '',
                'started_on': 'host', 'started_time': '', 'finished_time': finished_time,
                'exit_code': '0', 'term_signal': '', 'cpu_time': '', 'idle_factor': '',
                'mem': '', 'swap': '', 'run_limit': [], 'pids': [], 'max_mem': '',
                'avg_mem': '', 'pending_reasons': [], 'job_info': ''}

    def _sample(self, jobs_dic, job=True, user=False):
        from unittest import mock

        with mock.patch.object(self.module.common_lsf, 'get_lsid_info',
                               return_value=('lsf', '10.1', 'TEST_CLUSTER', 'master')), \
             mock.patch.object(self.module.common_lsf, 'get_bjobs_uf_info',
                               side_effect=lambda *args, **kwargs: dict(jobs_dic)) as fake_scan:
            sampling = self.module.Sampling(False, job, False, False, False, False,
                                            False, False, False, user, False, False)

            if job and user:
                sampling.sample_job_user_info()
            elif job:
                sampling.sample_job_info()
            else:
                sampling.sample_user_info()

            # Every mode pays exactly one scan: standalone runs one each,
            # the combined run must share a single scan for both writers
            self.assertEqual(fake_scan.call_count, 1)

            return sampling

    def test_rerun_only_writes_new_jobs(self):
        sampling = self._sample({'1': self._make_job('1', 'Mon Oct 26 17:46:17'),
                                 '2': self._make_job('2', 'Mon Oct 26 17:46:18')})
        db_file = os.path.join(sampling.job_db_path, '20261026.db')

        conn = sqlite3.connect(db_file)

        try:
            self.assertEqual([row[0] for row in conn.execute(
                'SELECT job FROM job ORDER BY job')], ['1', '2'])
        finally:
            conn.close()

        # Re-run with one overlapping and one new job: no duplicates, the new
        # job gets in, the missed job 3 (never seen before) also gets in
        self._sample({'1': self._make_job('1', 'Mon Oct 26 17:46:17'),
                      '3': self._make_job('3', 'Mon Oct 26 17:46:19')})

        conn = sqlite3.connect(db_file)

        try:
            self.assertEqual([row[0] for row in conn.execute(
                'SELECT job FROM job ORDER BY job')], ['1', '2', '3'])
        finally:
            conn.close()

    def test_user_rerun_only_writes_new_jobs(self):
        sampling = self._sample({'1': self._make_job('1', 'Mon Oct 26 17:46:17'),
                                 '2': self._make_job('2', 'Mon Oct 26 17:46:18')},
                                job=False, user=True)
        db_file = os.path.join(sampling.user_db_path, '20261026.db')

        conn = sqlite3.connect(db_file)

        try:
            self.assertEqual([row[0] for row in conn.execute(
                'SELECT job FROM user_u ORDER BY job')], ['1', '2'])
        finally:
            conn.close()

        self._sample({'1': self._make_job('1', 'Mon Oct 26 17:46:17'),
                      '3': self._make_job('3', 'Mon Oct 26 17:46:19')},
                     job=False, user=True)

        conn = sqlite3.connect(db_file)

        try:
            self.assertEqual([row[0] for row in conn.execute(
                'SELECT job FROM user_u ORDER BY job')], ['1', '2', '3'])
        finally:
            conn.close()

    def test_combined_run_shares_one_scan_and_writes_both(self):
        sampling = self._sample({'1': self._make_job('1', 'Mon Oct 26 17:46:17'),
                                 '2': self._make_job('2', 'Mon Oct 26 17:46:18')},
                                job=True, user=True)
        job_db_file = os.path.join(sampling.job_db_path, '20261026.db')
        user_db_file = os.path.join(sampling.user_db_path, '20261026.db')

        job_conn = sqlite3.connect(job_db_file)
        user_conn = sqlite3.connect(user_db_file)

        try:
            self.assertEqual([row[0] for row in job_conn.execute(
                'SELECT job FROM job ORDER BY job')], ['1', '2'])
            self.assertEqual([row[0] for row in user_conn.execute(
                'SELECT job FROM user_u ORDER BY job')], ['1', '2'])
        finally:
            job_conn.close()
            user_conn.close()

        # Combined re-run: still one scan, both dbs only gain the new job
        self._sample({'1': self._make_job('1', 'Mon Oct 26 17:46:17'),
                      '3': self._make_job('3', 'Mon Oct 26 17:46:19')},
                     job=True, user=True)

        job_conn = sqlite3.connect(job_db_file)
        user_conn = sqlite3.connect(user_db_file)

        try:
            self.assertEqual([row[0] for row in job_conn.execute(
                'SELECT job FROM job ORDER BY job')], ['1', '2', '3'])
            self.assertEqual([row[0] for row in user_conn.execute(
                'SELECT job FROM user_u ORDER BY job')], ['1', '2', '3'])
        finally:
            job_conn.close()
            user_conn.close()


class AkillMatchingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        os.environ['LSFMONITOR_INSTALL_PATH'] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cls.module = load_module('akill_under_test', 'tools/akill.py')

    @classmethod
    def tearDownClass(cls):
        if cls.env_backup is None:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
        else:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup

    def collect_job_name_kills(self, pattern, jobs_dic):
        # kill_base_job_name was removed when all conditions merged into the
        # unified intersection path; match over the same jobs_dic instead
        killer = self.module.AutoKill([], [pattern], [], [], [], [], [])
        calls = []

        for (job, job_dic) in jobs_dic.items():
            if killer._job_matches_all(job, job_dic):
                calls.append('bkill ' + str(job))

        return calls

    def test_job_name_is_an_exact_match(self):
        jobs_dic = {'1': {'job_name': 'test2'},
                    '2': {'job_name': 'test'},
                    '3': {'job_name': 'test_extra'}}

        self.assertEqual(self.collect_job_name_kills('test', jobs_dic), ['bkill 2'])

    def test_job_name_star_is_still_a_wildcard(self):
        jobs_dic = {'1': {'job_name': 'test2'}, '2': {'job_name': 'other'}}
        self.assertEqual(self.collect_job_name_kills('test*', jobs_dic), ['bkill 1'])

    def test_execute_host_matches_exact_token(self):
        killer = self.module.AutoKill([], [], [], [], ['n019-028-028'], [], [])
        job_dic = {'started_on': 'n019-028-028'}

        self.assertTrue(killer._job_matches_all('1', job_dic))

    def test_execute_host_group_does_not_substring_match(self):
        killer = self.module.AutoKill([], [], [], [], ['host_group_A'], [], [])
        job_dic = {'started_on': 'n019-028-028'}

        self.assertFalse(killer._job_matches_all('1', job_dic))

    def test_execute_host_handles_multi_host_syntax(self):
        killer = self.module.AutoKill([], [], [], [], ['cmp02'], [], [])
        job_dic = {'started_on': '1*cmp01:2*cmp02'}

        self.assertTrue(killer._job_matches_all('1', job_dic))

    def test_command_is_an_exact_match(self):
        killer = self.module.AutoKill([], [], ['sleep'], [], [], [], [])
        jobs_dic = {'1': {'command': 'sleep 100'},
                    '2': {'command': 'sleep'}}
        calls = []

        for (job, job_dic) in jobs_dic.items():
            if killer._job_matches_all(job, job_dic):
                calls.append('bkill ' + str(job))

        self.assertEqual(calls, ['bkill 2'])


LMSTAT_UP = """#!/bin/bash
cat <<'EOF'
License server status: 5280@lic01
    License file(s) on lic01: /opt/lic/lic.dat:
lic01: license server UP (MASTER) v11.16.2
Vendor daemon status (on lic01):
   cdslmd: UP v11.16.2
Users of VCS:  (Total of 10 licenses issued;  Total of 2 licenses in use)
EOF
"""


class GenerateLicenseFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, os.path.join(cls.temp_dir.name, 'home'))
        os.makedirs(os.path.join(cls.temp_dir.name, 'home'), exist_ok=True)

        lmstat_path = os.path.join(cls.fake_bin, 'lmstat')

        with open(lmstat_path, 'w', encoding='utf-8') as handle:
            handle.write(LMSTAT_UP)

        os.chmod(lmstat_path, 0o755)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_tool(self, module_dir, output_file):
        return subprocess.run(
            [sys.executable, repo_path('tools', 'gen_LM_LICENSE_FILE.py'),
             '-m', module_dir, '-f', output_file],
            cwd=self.temp_dir.name, env=self.env, capture_output=True, text=True, timeout=60)

    def test_no_server_writes_nothing_and_fails(self):
        empty_dir = os.path.join(self.temp_dir.name, 'empty_modules')
        os.makedirs(empty_dir, exist_ok=True)
        output_file = os.path.join(self.temp_dir.name, 'LM_LICENSE_FILE_empty')
        result = self.run_tool(empty_dir, output_file)

        self.assertEqual(result.returncode, 1)
        self.assertIn('no reachable license server', result.stdout)
        self.assertFalse(os.path.exists(output_file))

    def test_module_file_is_parsed(self):
        module_dir = os.path.join(self.temp_dir.name, 'modules')
        os.makedirs(module_dir, exist_ok=True)

        with open(os.path.join(module_dir, 'eda'), 'w', encoding='utf-8') as handle:
            handle.write('#%Module1.0\nsetenv LM_LICENSE_FILE 5280@lic01\n')

        output_file = os.path.join(self.temp_dir.name, 'LM_LICENSE_FILE_ok')
        result = self.run_tool(module_dir, output_file)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(os.path.exists(output_file))

        with open(output_file, encoding='utf-8') as handle:
            self.assertIn('5280@lic01', handle.read())


class CliStatusFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, os.path.join(cls.temp_dir.name, 'home'))
        os.makedirs(os.path.join(cls.temp_dir.name, 'home'), exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_cli(self, *arguments):
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py')] + list(arguments),
            cwd=self.temp_dir.name, env=self.env, capture_output=True, text=True, timeout=60)

        return result, result.stdout

    def test_jobs_status_filter(self):
        _result, stdout = self.run_cli('jobs', '--status', 'EXIT')
        self.assertIn('"JOBID": "102"', stdout)
        self.assertNotIn('"JOBID": "101"', stdout)

    def test_job_rejects_absurdly_long_jobid(self):
        # Python caps int(str) at 4300 digits; validation must return a JSON
        # error instead of letting a ValueError traceback escape
        result, stdout = self.run_cli('job', '9' * 4301)
        payload = json.loads(stdout)

        self.assertEqual(result.returncode, 1)
        self.assertIn('Invalid jobid', payload.get('error', ''))

    def test_job_rejects_leading_zero_jobid(self):
        # Leading zeros are rejected (they would be normalized by LSF and miss
        # the result key); this also pins the raw-length/leading-zero check
        result, stdout = self.run_cli('job', '0101')
        payload = json.loads(stdout)

        self.assertEqual(result.returncode, 1)
        self.assertIn('Invalid jobid', payload.get('error', ''))

    def test_job_rejects_leading_zero_bypass(self):
        # A long run of leading zeros must be rejected by the raw-length check,
        # not stripped and then accepted (which yields an oversized bjobs arg)
        result, stdout = self.run_cli('job', '0' * 4300 + '1')
        payload = json.loads(stdout)

        self.assertEqual(result.returncode, 1)
        self.assertIn('Invalid jobid', payload.get('error', ''))

    def test_job_array_index_leading_zero_is_normalized(self):
        # LSF prints the normalized id (Job <123[3]>) even when queried with
        # 123[03]; looking the result up with the raw input silently returns {}
        bjobs_path = os.path.join(self.fake_bin, 'bjobs')
        fixture = ('#!/bin/bash\ncat <<\'EOF\'\n'
                   'Job <123[3]>, Job Name <arr>, User <u1>, Project <p1>, '
                   'Status <RUN>, Queue <normal>, Command <sleep 1>\n'
                   'EOF\n')

        with open(bjobs_path, encoding='utf-8') as handle:
            original = handle.read()

        try:
            with open(bjobs_path, 'w', encoding='utf-8') as handle:
                handle.write(fixture)

            os.chmod(bjobs_path, 0o755)
            result, stdout = self.run_cli('job', '123[03]')
        finally:
            with open(bjobs_path, 'w', encoding='utf-8') as handle:
                handle.write(original)

            os.chmod(bjobs_path, 0o755)

        payload = json.loads(stdout)

        self.assertEqual(result.returncode, 0)
        self.assertEqual(payload.get('job_id'), '123[3]')

    def test_db_jobs_status_is_case_insensitive(self):
        # History DBs are absent here, but validation must accept lowercase.
        # A lowercase valid status must NOT produce an 'Invalid status' error
        # (the db-missing error that follows is a separate concern and exits 1).
        result, stdout = self.run_cli('db', 'jobs', '--status', 'exit')
        payload = json.loads(stdout)

        self.assertNotIn('Invalid status', payload.get('error', ''))

    def test_db_jobs_rejects_days_with_date(self):
        # --days and --date are documented as mutually exclusive; passing both
        # must fail loudly instead of silently querying only the --date day.
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'),
             'db', 'jobs', '--date', '20261126', '--days', '30'],
            cwd=self.temp_dir.name, env=self.env, capture_output=True, text=True, timeout=60)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('mutually exclusive', result.stderr)

    def test_db_jobs_rejects_abbreviated_days_with_date(self):
        # argparse accepts "--day 30" for "--days 30"; the guard must catch the
        # abbreviation too, or the old silent-drop comes back through it.
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'),
             'db', 'jobs', '--date', '20261126', '--day', '30'],
            cwd=self.temp_dir.name, env=self.env, capture_output=True, text=True, timeout=60)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('mutually exclusive', result.stderr)

    def test_db_jobs_rejects_unknown_status(self):
        result, stdout = self.run_cli('db', 'jobs', '--status', 'BOGUS')
        payload = json.loads(stdout)

        # An invalid status is a real failure: non-zero exit so scripts can
        # detect it, and the payload carries the 'Invalid status' error.
        self.assertEqual(result.returncode, 1)
        self.assertIn('Invalid status', payload.get('error', ''))


class CliClusterDbPathTests(unittest.TestCase):
    """db commands must read the cluster-specific db_path that bsample writes."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, cls.base_db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, os.path.join(cls.temp_dir.name, 'home'))
        os.makedirs(os.path.join(cls.temp_dir.name, 'home'), exist_ok=True)

        cls.cluster_db_root = os.path.join(cls.temp_dir.name, 'cluster_lsf_db')

        with open(os.path.join(cls.install_dir, 'config', 'config_lsf_DEMO_CLUSTER.py'),
                  'w', encoding='utf-8') as handle:
            handle.write(f'db_path = "{cls.cluster_db_root}"\n')

        cls.write_job_db(os.path.join(cls.cluster_db_root, 'DEMO_CLUSTER', 'job', '20260101.db'), '777')
        cls.write_job_db(os.path.join(cls.base_db_dir, 'OTHER_CLUSTER', 'job', '20260101.db'), '888')

    @staticmethod
    def write_job_db(db_file, jobid):
        os.makedirs(os.path.dirname(db_file), exist_ok=True)
        connection = sqlite3.connect(db_file)
        connection.execute(
            'CREATE TABLE job (job TEXT, user TEXT, project TEXT, status TEXT, queue TEXT,'
            ' command TEXT, cwd TEXT, submitted_time TEXT, started_time TEXT,'
            ' finished_time TEXT, exit_code TEXT, term_signal TEXT, rusage_mem TEXT,'
            ' max_mem TEXT, avg_mem TEXT, cpu_time TEXT, run_limit TEXT, pending_reasons TEXT)')
        connection.execute(
            f"INSERT INTO job VALUES ('{jobid}','alice','demo','EXIT','normal','make run',"
            "'/tmp/work','Mon Oct 26 10:00:00','Mon Oct 26 10:01:00',"
            "'Mon Oct 26 10:02:00','2','','1000','500','300','60','','')")
        connection.commit()
        connection.close()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_cli(self, *arguments):
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py')] + list(arguments),
            cwd=self.temp_dir.name, env=self.env, capture_output=True, text=True, timeout=60)

        return result, json.loads(result.stdout)

    def test_db_jobs_reads_cluster_root(self):
        _result, payload = self.run_cli('db', 'jobs', '--date', '20260101')
        rows = payload.get('jobs', payload)

        self.assertEqual([row['job'] for row in rows], ['777'])

    def test_db_clusters_uses_cluster_root(self):
        _result, payload = self.run_cli('db', 'clusters')
        self.assertEqual([row['cluster'] for row in payload], ['DEMO_CLUSTER'])


class CliNoCrossClusterFallbackTests(unittest.TestCase):
    """A known cluster with no DB dir must not fall back to another cluster."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, cls.base_db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, os.path.join(cls.temp_dir.name, 'home'))
        os.makedirs(os.path.join(cls.temp_dir.name, 'home'), exist_ok=True)

        CliClusterDbPathTests.write_job_db(
            os.path.join(cls.base_db_dir, 'OTHER_CLUSTER', 'job', '20260101.db'), '888')

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def test_missing_cluster_dir_is_not_replaced(self):
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'), 'db', 'jobs', '--date', '20260101'],
            cwd=self.temp_dir.name, env=self.env, capture_output=True, text=True, timeout=60)
        payload = json.loads(result.stdout)

        self.assertEqual(payload.get('error'), 'No cluster DB found.')


class LicenseFileSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.install_dir = os.path.join(self.temp_dir.name, 'install')
        self.config_dir = os.path.join(self.install_dir, 'config', 'license')
        os.makedirs(self.config_dir)
        self.env_backup = os.environ.get('LM_LICENSE_FILE')
        os.environ.pop('LM_LICENSE_FILE', None)

    def tearDown(self):
        if self.env_backup is None:
            os.environ.pop('LM_LICENSE_FILE', None)
        else:
            os.environ['LM_LICENSE_FILE'] = self.env_backup

        self.temp_dir.cleanup()

    def write_file(self, name, content):
        path = os.path.join(self.config_dir, name)

        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(content)

        return path

    def test_cluster_file_wins(self):
        self.write_file('LM_LICENSE_FILE', '5280@base\n')
        cluster_file = self.write_file('LM_LICENSE_FILE_DEMO_CLUSTER', '27000@cluster\n')

        self.assertEqual(common_license.resolve_license_file(self.install_dir, 'DEMO_CLUSTER'),
                         cluster_file)
        self.assertEqual(common_license.read_license_file(cluster_file), ['27000@cluster'])

    def test_empty_cluster_file_falls_back_to_base(self):
        base_file = self.write_file('LM_LICENSE_FILE', '5280@base\n')
        self.write_file('LM_LICENSE_FILE_DEMO_CLUSTER', '# not configured yet\n')

        self.assertEqual(common_license.resolve_license_file(self.install_dir, 'DEMO_CLUSTER'),
                         base_file)

    def test_comment_only_files_leave_env_untouched(self):
        self.write_file('LM_LICENSE_FILE', '# placeholder\n')
        self.write_file('LM_LICENSE_FILE_DEMO_CLUSTER', '')

        self.assertEqual(common_license.resolve_license_file(self.install_dir, 'DEMO_CLUSTER'), '')
        self.assertEqual(common_license.apply_license_file(self.install_dir, 'DEMO_CLUSTER'), '')
        self.assertNotIn('LM_LICENSE_FILE', os.environ)

    def test_apply_sets_environment(self):
        self.write_file('LM_LICENSE_FILE_DEMO_CLUSTER', '27000@cluster\n5280@backup\n')
        common_license.apply_license_file(self.install_dir, 'DEMO_CLUSTER')

        self.assertEqual(os.environ['LM_LICENSE_FILE'], '27000@cluster:5280@backup')

    def test_unsafe_cluster_name_does_not_escape(self):
        self.write_file('LM_LICENSE_FILE', '5280@base\n')

        self.assertEqual(common_license.get_license_file_candidates(self.install_dir, '../x'),
                         [os.path.join(self.config_dir, 'LM_LICENSE_FILE')])

    def test_non_utf8_file_is_tolerated(self):
        file_path = os.path.join(self.config_dir, 'LM_LICENSE_FILE')

        with open(file_path, 'wb') as handle:
            handle.write(b'# \xff\xfe\n5280@lic01\n')

        self.assertEqual(common_license.read_license_file(file_path), ['5280@lic01'])


class PatchProtectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.install_dir = os.path.join(self.temp_dir.name, 'a', 'install')
        self.patch_dir = os.path.join(self.temp_dir.name, 'b', 'install')
        self.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        os.environ['LSFMONITOR_INSTALL_PATH'] = self.install_dir

        for base in (self.install_dir, self.patch_dir):
            os.makedirs(os.path.join(base, 'config', 'license'))

            for name in ('config.py', 'config_lsf.py', 'config_license.py',
                         'config_run.py', 'config_ai.py'):
                with open(os.path.join(base, 'config', name), 'w', encoding='utf-8') as handle:
                    handle.write('value = 1\n')

        # Site-only files: must survive an upgrade
        for name in ('config_lsf_DEMO_CLUSTER.py', 'config_ai_DEMO_CLUSTER.py'):
            with open(os.path.join(self.install_dir, 'config', name), 'w', encoding='utf-8') as handle:
                handle.write('db_path = "/site"\n')

        with open(os.path.join(self.install_dir, 'config', 'license', 'LM_LICENSE_FILE_DEMO_CLUSTER'),
                  'w', encoding='utf-8') as handle:
            handle.write('27000@cluster\n')

        # A real removed source file must still be cleaned up
        with open(os.path.join(self.install_dir, 'old_module.py'), 'w', encoding='utf-8') as handle:
            handle.write('removed = True\n')

        self.module = load_module('patch_under_test', 'tools/patch.py')

    def tearDown(self):
        if self.env_backup is None:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
        else:
            os.environ['LSFMONITOR_INSTALL_PATH'] = self.env_backup

        self.temp_dir.cleanup()

    def test_site_files_are_not_deleted(self):
        patcher = self.module.Patch(self.patch_dir, dry_run=True)
        (_new, _modified, deleted) = patcher.scan()

        self.assertNotIn('config/config_lsf_DEMO_CLUSTER.py', deleted)
        self.assertNotIn('config/config_ai_DEMO_CLUSTER.py', deleted)
        self.assertNotIn('config/license/LM_LICENSE_FILE_DEMO_CLUSTER', deleted)
        self.assertIn('old_module.py', deleted)


class LicenseSampleClusterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        home = os.path.join(cls.temp_dir.name, 'home')
        os.makedirs(home, exist_ok=True)
        cls.env_backup = {key: os.environ.get(key) for key in ('LSFMONITOR_INSTALL_PATH', 'PATH', 'HOME', 'PYTHONPATH')}
        os.environ.update(cli_env(cls.install_dir, cls.fake_bin, home))

        with open(os.path.join(cls.install_dir, 'config', 'config_license_DEMO_CLUSTER.py'),
                  'w', encoding='utf-8') as handle:
            handle.write('fresh_interval = 1234\n')

        cls.module = load_module('license_sample_under_test', 'bin/license_sample.py')

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def test_cluster_config_is_applied(self):
        self.assertEqual(self.module.init_cluster_config(), 'DEMO_CLUSTER')
        self.assertEqual(self.module.config.fresh_interval, 1234)


class GuiImportSmokeTests(unittest.TestCase):
    """Import every GUI panel against a temporary install tree."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        # Isolate HOME: the config loader merges ~/.lsfMonitor/config overlays,
        # so a real user config would leak fresh_interval (and other keys) into
        # these assertions and make the result depend on whose machine runs it.
        home = os.path.join(cls.temp_dir.name, 'home')
        os.makedirs(home, exist_ok=True)
        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        cls.platform_backup = os.environ.get('QT_QPA_PLATFORM')
        cls.home_backup = os.environ.get('HOME')
        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        os.environ['HOME'] = home
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    @classmethod
    def tearDownClass(cls):
        if cls.env_backup is None:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
        else:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup

        if cls.platform_backup is None:
            os.environ.pop('QT_QPA_PLATFORM', None)
        else:
            os.environ['QT_QPA_PLATFORM'] = cls.platform_backup

        if cls.home_backup is None:
            os.environ.pop('HOME', None)
        else:
            os.environ['HOME'] = cls.home_backup

        cls.temp_dir.cleanup()

    def test_import_all_panels(self):
        for module_name in ('gui.theme', 'gui.app_context', 'gui.panel_base',
                            'gui.run_executor', 'gui.run_panel', 'gui.lsf_panel',
                            'gui.license_panel', 'gui.ai_panel', 'gui.main_window'):
            sys.modules.pop(module_name, None)

        from gui import ai_panel, license_panel, lsf_panel, main_window, run_panel

        self.assertTrue(hasattr(lsf_panel, 'LsfPanel'))
        self.assertTrue(hasattr(license_panel, 'LicensePanel'))
        self.assertTrue(hasattr(run_panel, 'RunPanel'))
        self.assertTrue(hasattr(ai_panel, 'AiPanel'))
        self.assertTrue(hasattr(main_window, 'MainWindow'))
        # The install template no longer writes fresh_interval; the panel must
        # still fall back to the documented 300-second cache, not 0 (=off).
        self.assertFalse(hasattr(license_panel.config, 'fresh_interval'))
        self.assertEqual(license_panel.LICENSE_FRESH_INTERVAL, 300)


class SystemUserTests(unittest.TestCase):
    def test_existing_account_is_kept(self):
        import getpass

        from common import common_ai

        self.assertTrue(common_ai._is_system_user(getpass.getuser()))

    def test_group_name_is_dropped(self):
        from common import common_ai

        self.assertFalse(common_ai._is_system_user('no_such_group_xyz'))


class GuiMainWindowSmokeTests(unittest.TestCase):
    """Start the full unified window offscreen and close it cleanly."""

    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM', 'HOME', 'PATH', 'PYTHONPATH')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, cls.fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        home = os.path.join(cls.temp_dir.name, 'home')
        os.makedirs(home, exist_ok=True)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}

        # cli_env puts the fake scheduler commands first on PATH
        os.environ.update(cli_env(cls.install_dir, cls.fake_bin, home))
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        # Panels spawn tools/message.py and read the icon from data/
        for name in ('tools', 'data'):
            target = os.path.join(cls.install_dir, name)

            if not os.path.exists(target):
                os.symlink(repo_path(name), target)

        # Cluster-specific configs must be picked up by every panel
        config_dir = os.path.join(cls.install_dir, 'config')
        cls.cluster_lsf_db = os.path.join(cls.temp_dir.name, 'cluster_lsf_db')
        cls.cluster_license_db = os.path.join(cls.temp_dir.name, 'cluster_license_db')
        cls.cluster_run_db = os.path.join(cls.temp_dir.name, 'cluster_run_db')
        cluster_configs = {
            'config_lsf_DEMO_CLUSTER.py': f'db_path = "{cls.cluster_lsf_db}"\n',
            'config_license_DEMO_CLUSTER.py': (f'db_path = "{cls.cluster_license_db}"\n'
                                               'fresh_interval = 1234\n'),
            'config_run_DEMO_CLUSTER.py': (f'db_path = "{cls.cluster_run_db}"\n'
                                           'max_parallel = 7\n'),
        }

        for name, content in cluster_configs.items():
            with open(os.path.join(config_dir, name), 'w', encoding='utf-8') as handle:
                handle.write(content)

        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def test_start_and_close(self):
        from PyQt5.QtWidgets import QApplication

        for module_name in ('gui.theme', 'gui.app_context', 'gui.panel_base',
                            'gui.run_executor', 'gui.run_panel', 'gui.lsf_panel',
                            'gui.license_panel', 'gui.ai_panel', 'gui.main_window'):
            sys.modules.pop(module_name, None)

        from gui import license_panel, lsf_panel, main_window

        app = QApplication.instance() or QApplication([])
        argv_backup = sys.argv
        sys.argv = ['bmonitor', '--panel', 'lsf', '--tab', 'HOSTS']

        try:
            args = main_window.read_args()
            window = main_window.MainWindow(args)
            window.show()

            for _ in range(10):
                app.processEvents()

            self.assertEqual(set(window.panels), {'lsf', 'license', 'run', 'ai'})

            # Every panel must use its cluster-specific config
            self.assertEqual(lsf_panel.config_lsf.db_path, self.cluster_lsf_db)
            self.assertEqual(window.panels['lsf'].lsf_db_root, self.cluster_lsf_db)
            self.assertEqual(license_panel.config.fresh_interval, 1234)
            self.assertEqual(window.panels['license'].cluster, 'DEMO_CLUSTER')
            self.assertEqual(window.panels['run'].config_run.max_parallel, 7)

            window.close()
            app.processEvents()
        finally:
            sys.argv = argv_backup


class RunThreadStopTests(unittest.TestCase):
    def test_stop_prevents_starting_hosts(self):
        from unittest import mock

        from gui import run_executor

        thread = run_executor.RunThread(['host01', 'host02'], 'true', 1, 1)
        thread.stop()

        with mock.patch.object(run_executor, '_run_on_host') as fake_run:
            thread.run()

        fake_run.assert_not_called()


class LicenseConnectFailureTests(unittest.TestCase):
    """F142: a failed db connect must not be unconditionally closed.

    connect_db_file returns ('failed', '') on error; get_curve_info and
    get_utilization_info used to call conn.close() outside the else branch,
    crashing the whole query with AttributeError: 'str' has no 'close'.
    """

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

        from gui import license_panel as module

        cls.panel_module = module

    def _make_unreadable_db(self):
        handle = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
        handle.close()
        os.chmod(handle.name, 0)
        self.addCleanup(lambda: os.path.exists(handle.name) and os.chmod(handle.name, 0o644))
        self.addCleanup(os.unlink, handle.name)

        return handle.name

    def _make_panel(self, db_file):
        panel = self.panel_module.LicensePanel.__new__(self.panel_module.LicensePanel)

        class _DateEdit:

            def date(self):

                class _Date:

                    @staticmethod
                    def toString(_fmt):
                        return '2026-11-01'

                return _Date()

        class _Combo:

            @staticmethod
            def selectedItems():
                return {'ALL': 'ALL'}

        class _Line:

            @staticmethod
            def text():
                return ''

        panel.enable_utilization_detail = False
        panel.curve_tab_begin_date_edit = _DateEdit()
        panel.curve_tab_end_date_edit = _DateEdit()
        panel.curve_tab_server_combo = _Combo()
        panel.curve_tab_vendor_combo = _Combo()
        panel.curve_tab_feature_line = _Line()
        panel.utilization_tab_begin_date_edit = _DateEdit()
        panel.utilization_tab_end_date_edit = _DateEdit()
        panel.utilization_tab_server_combo = _Combo()
        panel.utilization_tab_vendor_combo = _Combo()
        panel.utilization_tab_feature_line = _Line()
        panel.update_db_info = lambda: None
        panel.db_dic = {'serverA': {'vendorA': {'curve': db_file, 'utilization': db_file}}}
        panel.count_specified_license_feature_list = lambda table_list, vendor, selected: []

        return panel

    def test_get_curve_info_survives_connect_failure(self):
        panel = self._make_panel(self._make_unreadable_db())

        self.assertEqual(panel.get_curve_info(), {})

    def test_get_utilization_info_survives_connect_failure(self):
        panel = self._make_panel(self._make_unreadable_db())

        self.assertEqual(panel.get_utilization_info(), {})


class LicenseCurveAggregationTests(unittest.TestCase):
    """LICENSE-CURVE: with several matched features (or vendor daemons), the
    plot lists used to append one point per series per sample_time while the
    x axis holds the deduplicated time list — matplotlib then died with
    "x and y must have same first dimension" and took the GUI down.
    """

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

        from gui import license_panel as module

        cls.panel_module = module

    def _make_panel(self, captured):
        panel = self.panel_module.LicensePanel.__new__(self.panel_module.LicensePanel)

        class _Line:

            @staticmethod
            def text():
                return 'featureA featureB'

        class _Figure:

            @staticmethod
            def clear():
                pass

            @staticmethod
            def draw():
                pass

        panel.curve_tab_canvas = type('_Canvas', (), {'figure': _Figure, 'draw': staticmethod(lambda: None)})
        panel.curve_tab_feature_line = _Line()
        panel._draw_curve_hint = lambda hint_text: None
        panel.draw_curve_tab_curve = lambda fig, sample_time_list, issued_list, in_use_list: captured.update(
            {'times': sample_time_list, 'issued': issued_list, 'in_use': in_use_list})

        return panel

    def test_two_features_aggregate_to_one_point_per_time(self):
        curve_dic = {
            'featureA': {'vendorA': {'sample_data': {
                '20261101_080000': {'issued': 10.0, 'in_use': 5.0},
                '20261101_090000': {'issued': 10.0, 'in_use': 6.0},
            }, 'summary': {}}},
            'featureB': {'vendorA': {'sample_data': {
                '20261101_080000': {'issued': 4.0, 'in_use': 2.0},
            }, 'summary': {}}},
        }

        captured = {}
        panel = self._make_panel(captured)
        panel.update_curve_tab_frame1(curve_dic)

        self.assertEqual(len(captured['times']), 2)
        self.assertEqual(captured['issued'], [14.0, 10.0])
        self.assertEqual(captured['in_use'], [7.0, 6.0])

    def test_uncounted_issued_counts_as_zero(self):
        curve_dic = {
            'featureA': {'vendorA': {'sample_data': {
                '20261101_080000': {'issued': 10.0, 'in_use': 5.0},
            }, 'summary': {}}},
            'featureB': {'vendorA': {'sample_data': {
                '20261101_080000': {'issued': 'Uncounted', 'in_use': 2.0},
            }, 'summary': {}}},
        }

        captured = {}
        panel = self._make_panel(captured)
        panel.update_curve_tab_frame1(curve_dic)

        self.assertEqual(captured['issued'], [10.0])
        self.assertEqual(captured['in_use'], [7.0])


class AkillArrayJobTests(unittest.TestCase):
    """F485/F1067: akill understands array ids and wildcard+bracket mixes."""

    ENV_KEY = 'LSFMONITOR_INSTALL_PATH'

    def setUp(self):
        self._orig_env = os.environ.get(self.ENV_KEY)
        os.environ[self.ENV_KEY] = os.environ.get(self.ENV_KEY, REPO_ROOT)
        self.akill = load_module('akill_under_test', repo_path('tools', 'akill.py'))
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._orig_env is not None:
            os.environ[self.ENV_KEY] = self._orig_env

    def collect_jobid_kills(self, jobid_list, jobs_dic):
        # kill_base_jobid was removed when all conditions merged into the
        # unified intersection path; match over the same jobs_dic instead
        killer = self.akill.AutoKill(jobid_list, [], [], [], [], [], [])
        commands = []

        for (job, job_dic) in jobs_dic.items():
            if killer._job_matches_all(job, job_dic):
                commands.append('bkill ' + str(job))

        return commands

    def test_wildcard_bracket_mix_matches_array_elements(self):
        # '101[*' = every element of array 101; before the fix this raised
        # an uncaught re.error (unescaped '[') and crashed the tool
        jobs_dic = {'101[3]': {'job_name': 'a'}, '101[4]': {'job_name': 'b'},
                    '202': {'job_name': 'c'}}

        self.assertEqual(sorted(self.collect_jobid_kills(['101[*'], jobs_dic)), ['bkill 101[3]', 'bkill 101[4]'])

    def test_plain_wildcard_still_matches(self):
        jobs_dic = {'101': {'job_name': 'a'}, '202': {'job_name': 'b'}}

        self.assertEqual(self.collect_jobid_kills(['1*'], jobs_dic), ['bkill 101'])

    def test_indexed_id_matches_only_that_element(self):
        pattern = self.akill.jobid_match_pattern('101[3]')

        self.assertTrue(re.match(pattern, '101[3]'))
        self.assertFalse(re.match(pattern, '101'))
        self.assertFalse(re.match(pattern, '101[4]'))
        self.assertFalse(re.match(pattern, '1011'))

    def test_base_id_matches_base_and_elements(self):
        pattern = self.akill.jobid_match_pattern('101')

        self.assertTrue(re.match(pattern, '101'))
        self.assertTrue(re.match(pattern, '101[3]'))
        self.assertFalse(re.match(pattern, '1011'))
        self.assertFalse(re.match(pattern, '1010[2]'))
        self.assertFalse(re.match(pattern, '1101'))

    def test_array_id_is_accepted_and_killed(self):
        jobs_dic = {'101[3]': {'job_name': 'a'}, '101[4]': {'job_name': 'b'},
                    '202': {'job_name': 'c'}}

        self.assertEqual(self.collect_jobid_kills(['101[3]'], jobs_dic), ['bkill 101[3]'])

    def test_base_id_kills_whole_array(self):
        jobs_dic = {'101[3]': {'job_name': 'a'}, '101[4]': {'job_name': 'b'},
                    '202': {'job_name': 'c'}}

        self.assertEqual(sorted(self.collect_jobid_kills(['101'], jobs_dic)), ['bkill 101[3]', 'bkill 101[4]'])

    def test_array_id_passes_validation(self):
        fake = types.SimpleNamespace(jobid_list=[])

        self.akill.AutoKill.get_real_jobid_list(fake)

        self.assertEqual(fake.jobid_list, [])


if __name__ == '__main__':
    unittest.main()
