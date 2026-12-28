# -*- coding: utf-8 -*-
################################
# File Name   : test_bmonitor_cli.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : End-to-end JSON contract tests for bmonitor_cli.
################################

import datetime
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from support import cli_env, make_install_tree, repo_path

# Bind the repo's `common` package (and its common_ai submodule) before any
# test points sys.path at a temporary install tree: in-process CLI tests that
# import bmonitor_cli would otherwise capture a temp tree's common package,
# and cmd_pending_reasons' lazy `from common import common_ai` would then fail
# once that tree is cleaned up.
from common import common_ai  # noqa: E402,F401


def load_module(name, path):
    """Load a repo script that is not importable as a package module."""

    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class CliTestBase(unittest.TestCase):
    scheduler = 'lsf'

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = cls.temp_dir.name
        (cls.install_dir, cls.fake_bin, cls.db_dir) = make_install_tree(
            cls.root, scheduler=cls.scheduler)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, os.path.join(cls.root, 'home'))
        os.makedirs(os.path.join(cls.root, 'home'), exist_ok=True)

        cluster_dir = os.path.join(cls.db_dir, 'DEMO_CLUSTER')
        os.makedirs(os.path.join(cluster_dir, 'job'), exist_ok=True)
        os.makedirs(os.path.join(cluster_dir, 'user'), exist_ok=True)

        db_file = os.path.join(cluster_dir, 'job', '20260101.db')
        connection = sqlite3.connect(db_file)
        connection.execute(
            'CREATE TABLE job (job TEXT, user TEXT, project TEXT, status TEXT, queue TEXT,'
            ' command TEXT, cwd TEXT, submitted_time TEXT, started_time TEXT,'
            ' finished_time TEXT, exit_code TEXT, term_signal TEXT, rusage_mem TEXT,'
            ' max_mem TEXT, avg_mem TEXT, cpu_time TEXT, run_limit TEXT, pending_reasons TEXT)')
        connection.execute(
            "INSERT INTO job VALUES ('123','alice','demo','EXIT','normal','make run',"
            "'/tmp/work','Mon Oct 26 10:00:00','Mon Oct 26 10:01:00',"
            "'Mon Oct 26 10:02:00','2','','1000','500','300','60','','')")
        connection.execute(
            "INSERT INTO job VALUES ('123[3]','bob','demo','RUN','normal','make run',"
            "'/tmp/work','Mon Oct 26 10:00:00','Mon Oct 26 10:01:00',"
            "'','','','','600','300','30','','')")
        connection.commit()
        connection.close()

        # Array-element rows live in the job_data shards; bsample stores the
        # bjobs-printed (normalized) id as job_id
        job_data_dir = os.path.join(cluster_dir, 'job_data')
        os.makedirs(job_data_dir, exist_ok=True)
        job_data_file = os.path.join(job_data_dir, '0_99999.db')
        connection = sqlite3.connect(job_data_file)
        connection.execute(
            'CREATE TABLE job_data (job_id TEXT, sample_second INTEGER,'
            ' sample_time TEXT, mem TEXT, idle_factor TEXT)')
        connection.execute(
            "INSERT INTO job_data VALUES ('123[3]', %d, 'Mon Oct 26 10:00:30', '500', '0.5')"
            % int(time.time()))
        connection.commit()
        connection.close()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_cli(self, *arguments):
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py')] + list(arguments),
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)

        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            self.fail(f'CLI output is not JSON for {arguments}: {error}\n'
                      f'returncode={result.returncode}\n'
                      f'stdout={result.stdout!r}\n'
                      f'stderr={result.stderr!r}')

        expected_returncode = 1 if isinstance(payload, dict) and 'error' in payload else 0
        self.assertEqual(result.returncode, expected_returncode,
                         f'unexpected exit code for {arguments}: stdout={result.stdout!r}'
                         f' stderr={result.stderr!r}')

        return result, payload


class PendingReasonsFailureTests(unittest.TestCase):
    """A failed bjobs fetch must surface as an error, both for a raised
    exception and for a non-zero return code (run_command does not raise on
    command failure)."""

    def _run(self, *, raising=False, return_value=None):
        import importlib.util
        from unittest import mock

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        calls = []

        def failing_run_command(cmd, timeout=None, **kwargs):
            calls.append(cmd)

            raise RuntimeError('simulated bjobs failure')

        try:
            (install_dir, _fake_bin, _db_dir) = make_install_tree(temp_dir.name)
            os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir
            spec = importlib.util.spec_from_file_location(
                'cli_pending_under_test', repo_path('bin', 'bmonitor_cli.py'))
            cli = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cli)

            run_patch = (mock.patch.object(cli.common, 'run_command',
                                           side_effect=failing_run_command)

                         if raising
                         else mock.patch.object(cli.common, 'run_command',
                                                return_value=return_value))

            with run_patch, mock.patch.object(cli, '_json_output') as out:
                cli.cmd_pending_reasons(types.SimpleNamespace(top=5))

            return out.call_args.args[0], calls
        finally:
            if env_backup is None:
                os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
            else:
                os.environ['LSFMONITOR_INSTALL_PATH'] = env_backup

    def test_failed_prefetch_returns_error_not_null(self):
        payload, calls = self._run(raising=True)

        self.assertIn('error', payload)
        self.assertNotIn('total_pending', payload)
        self.assertEqual(len(calls), 1, 'bjobs must not be re-run after a failed fetch')

    def test_nonzero_returncode_returns_error_not_empty_list(self):
        # run_command returns (127, b'', stderr) for a missing command instead
        # of raising, so checking only the exception path reports
        # 'total_pending: 0' — indistinguishable from an idle cluster.
        payload, _calls = self._run(return_value=(127, b'', b'bjobs: command not found'))

        self.assertIn('error', payload)
        self.assertNotIn('total_pending', payload)

    def test_zero_returncode_still_reports_counts(self):
        # Guard against over-fixing: a successful fetch must keep working.
        sample = '123  alice  PEND  normal  job1\n     There are no suitable hosts for the job;\n'
        payload, _calls = self._run(return_value=(0, sample.encode(), b''))

        self.assertEqual(payload.get('total_pending'), 1)
        self.assertNotIn('error', payload)


class CliContractTests(CliTestBase):
    scheduler = 'lsf'

    def test_cluster_info(self):
        _result, payload = self.run_cli('cluster-info')
        self.assertEqual(payload['cluster'], 'DEMO_CLUSTER')
        self.assertEqual(payload['tool'], 'LSF')

    def test_jobs(self):
        _result, payload = self.run_cli('jobs')
        rows = payload

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['JOBID'], '101')

    def test_hosts(self):
        _result, payload = self.run_cli('hosts')
        rows = payload

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['host'], 'cmp01')

    def test_queues(self):
        _result, payload = self.run_cli('queues')
        rows = payload

        self.assertEqual(rows[0]['QUEUE_NAME'], 'normal')

    def test_users(self):
        _result, payload = self.run_cli('users')
        rows = payload['users']

        self.assertEqual(rows[0]['USER/GROUP'], 'alice')

    def test_host_groups(self):
        _result, payload = self.run_cli('host-groups')
        self.assertEqual(payload[0]['group'], 'pd')
        self.assertEqual(payload[0]['hosts'], ['cmp01', 'cmp02'])

    def test_host_detail(self):
        _result, payload = self.run_cli('host-detail', 'cmp01')
        self.assertEqual(payload['host'], 'cmp01')
        self.assertIn('Total', payload)

    def test_job_detail(self):
        _result, payload = self.run_cli('job', '101')
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('user'), 'alice')
        self.assertEqual(payload.get('queue'), 'normal')
        self.assertEqual(payload.get('status'), 'RUN')
        self.assertIn('make run', payload.get('command', ''))

    def test_job_array_base_id_returns_members(self):
        _result, payload = self.run_cli('job', '5001')

        self.assertTrue(payload['array'])
        self.assertEqual(payload['job'], '5001')
        self.assertEqual(payload['member_count'], 2)
        self.assertEqual(payload['members'], ['5001[1]', '5001[2]'])
        self.assertFalse(payload['truncated'])
        self.assertNotIn('error', payload)

    def test_job_array_element_returns_detail(self):
        _result, payload = self.run_cli('job', '5001[1]')

        self.assertNotIn('array', payload)
        self.assertEqual(payload.get('status'), 'RUN')
        self.assertEqual(payload.get('user'), 'alice')

    def test_diagnose_array_base_id_returns_members(self):
        _result, payload = self.run_cli('job', '5001', '--diagnose', 'pend')

        self.assertTrue(payload['array'])
        self.assertEqual(payload['issue'], 'pend')
        self.assertEqual(payload['member_count'], 2)

    def test_job_output(self):
        _result, payload = self.run_cli('job-output', '101')
        self.assertEqual(payload['jobid'], '101')
        self.assertIn('hello from job 101', payload['output'])

    def test_job_history(self):
        _result, payload = self.run_cli('job-hist', '101')
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('user'), 'alice')
        self.assertEqual(payload.get('status'), 'Done successfully')

    def test_diagnose_fail_returns_facts_without_derived_causes(self):
        _result, payload = self.run_cli('job', '201', '--diagnose', 'fail')

        self.assertNotIn('error', payload)
        self.assertEqual(payload['jobid'], '201')
        self.assertEqual(payload['status'], 'EXIT')
        self.assertEqual(payload['issue'], 'fail')
        self.assertEqual(payload.get('exit_code'), '2')
        self.assertIn('max_mem', payload)
        self.assertIn('rusage_mem', payload)
        self.assertIn('run_limit', payload)
        # OOM/run-limit judgment moved into skills/lsf_job_diagnosis
        self.assertNotIn('possible_causes', payload)

    def test_diagnose_pend_with_existing_queue(self):
        _result, payload = self.run_cli('job', '202', '--diagnose', 'pend')

        self.assertNotIn('error', payload)
        self.assertEqual(payload['status'], 'PEND')
        self.assertEqual(payload['queue'], 'normal')
        self.assertIn('Not enough slots currently available', payload['pending_reasons'])
        # Queue exists in bqueues, so its counters are attached
        self.assertIn('queue_max_slots', payload)
        self.assertEqual(payload['queue_running'], '2')

    def test_diagnose_pend_with_missing_queue(self):
        _result, payload = self.run_cli('job', '204', '--diagnose', 'pend')

        self.assertNotIn('error', payload)
        self.assertEqual(payload['queue'], 'missing_queue')
        self.assertNotIn('queue_max_slots', payload)

    def test_diagnose_slow_reports_lsload_host(self):
        _result, payload = self.run_cli('job', '203', '--diagnose', 'slow')

        self.assertNotIn('error', payload)
        self.assertEqual(payload['status'], 'RUN')
        self.assertEqual(payload['started_on'], 'cmp01')
        # Host load was found in the lsload fixture
        self.assertEqual(payload['host_status'], 'ok')
        self.assertEqual(payload['host_ut'], '5%')
        self.assertEqual(payload['host_mem'], '931_m')

    def test_diagnose_invalid_value_is_argparse_error(self):
        # argparse `choices` rejects unknown diagnose values before any query:
        # exit code 2, usage on stderr, and no JSON on stdout.
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'),
             'job', '101', '--diagnose', 'bogus'],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)

        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout.strip(), '')
        self.assertIn('invalid choice', result.stderr)

    def test_invalid_jobid_is_json_error(self):
        _result, payload = self.run_cli('job', '123; rm -rf /')
        self.assertIn('error', payload)

    def test_invalid_status_is_json_error(self):
        _result, payload = self.run_cli('jobs', '--status', 'BAD')
        self.assertIn('error', payload)

    def test_db_clusters(self):
        _result, payload = self.run_cli('db', 'clusters')
        self.assertEqual(payload[0]['cluster'], 'DEMO_CLUSTER')

    def test_db_clusters_reports_unreadable_host_load_db(self):
        # host_load.db exists but cannot be opened (corrupt / half-copied): the
        # cluster entry must say so instead of silently omitting "hosts", which
        # a JSON consumer reads as "this cluster has no hosts".
        import sqlite3

        path = os.path.join(self.db_dir, 'DEMO_CLUSTER', 'host_load.db')
        original = None

        if os.path.exists(path):
            with open(path, 'rb') as handle:
                original = handle.read()

        try:
            connection = sqlite3.connect(path)
            connection.execute('CREATE TABLE load_h1 (a TEXT)')
            connection.commit()
            connection.close()

            with open(path, 'r+b') as handle:
                handle.write(b'not a sqlite file at all')

            _result, payload = self.run_cli('db', 'clusters')

            entry = payload[0]
            self.assertNotIn('hosts', entry)
            self.assertEqual(entry.get('unreadable'), ['host_load.db'])
        finally:
            # Restore the shared fixture byte for byte: a later sibling test
            # that needs a readable host_load.db must not depend on order.
            if original is None:
                os.remove(path)
            else:
                with open(path, 'wb') as handle:
                    handle.write(original)

    def test_db_job(self):
        _result, payload = self.run_cli('db', 'job', '123')
        self.assertEqual(payload['jobid'], '123')
        self.assertEqual(payload['job']['user'], 'alice')

    def test_db_job_array_index_leading_zero_is_normalized(self):
        # The sampled DB stores the normalized id 123[3]; querying with the
        # raw 123[03] must find it instead of "not found"
        _result, payload = self.run_cli('db', 'job', '123[03]')
        self.assertEqual(payload['job']['user'], 'bob')

    def test_db_job_mem_array_index_leading_zero_is_normalized(self):
        # Same normalized job_id in the job_data shard; a raw 123[03] query
        # must return the sample point instead of a silent empty series
        _result, payload = self.run_cli('db', 'job-mem', '123[03]')
        self.assertEqual(payload['data_points'], 1)

    def test_db_jobs(self):
        _result, payload = self.run_cli('db', 'jobs', '--date', '20260101')
        rows = payload.get('jobs', payload)

        # 2 rows since the array-element fixture was added
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['job'] for row in rows}, {'123', '123[3]'})

    def test_db_jobs_limit_prefers_newest_date(self):
        import datetime

        today = datetime.date.today()
        dates_list = [(today - datetime.timedelta(days=1)).strftime('%Y%m%d'),
                      today.strftime('%Y%m%d')]
        paths_list = []

        try:
            for index, date_text in enumerate(dates_list):
                path = os.path.join(self.db_dir, 'DEMO_CLUSTER', 'job', f'{date_text}.db')
                connection = sqlite3.connect(path)
                connection.execute('CREATE TABLE job (job TEXT, user TEXT)')
                connection.execute('INSERT INTO job VALUES (?, ?)', (f'new{index}', 'alice'))
                connection.commit()
                connection.close()
                paths_list.append(path)

            _result, payload = self.run_cli('db', 'jobs', '--days', '2', '--limit', '1')

            self.assertEqual(payload['count'], 1)
            self.assertEqual(payload['jobs'][0]['finished_date'], dates_list[-1])
        finally:
            for path in paths_list:
                try:
                    os.remove(path)
                except OSError:
                    pass


class VolclavaCliTests(CliTestBase):
    scheduler = 'volclava'

    def test_cluster_info_reports_volclava(self):
        _result, payload = self.run_cli('cluster-info')
        self.assertEqual(payload['tool'], 'volclava')
        self.assertEqual(payload['cluster'], 'DEMO_CLUSTER')

    def test_jobs_use_lsf_family_parser(self):
        _result, payload = self.run_cli('jobs')
        self.assertEqual(len(payload), 2)


class OpenLavaCliTests(CliTestBase):
    scheduler = 'openlava'

    def test_cluster_info_reports_openlava(self):
        _result, payload = self.run_cli('cluster-info')
        self.assertEqual(payload['tool'], 'openlava')
        self.assertEqual(payload['cluster'], 'DEMO_CLUSTER')


class LicenseInventoryTests(CliTestBase):
    scheduler = 'lsf'

    def _make_license_db(self, vendor_dir, tables):
        os.makedirs(vendor_dir, exist_ok=True)
        connection = sqlite3.connect(os.path.join(vendor_dir, 'usage.db'))

        for table in tables:
            connection.execute(f"CREATE TABLE '{table}' (id INTEGER PRIMARY KEY, sample_second INTEGER)")

        connection.commit()
        connection.close()

    def test_inventory_cache_hit_and_invalidation(self):
        server_root = os.path.join(self.install_dir, 'db', 'license', 'license_server', '27000@lic-test')
        self._make_license_db(os.path.join(server_root, 'snpslmd'), ['PrimeTime', 'Calibre'])

        _result, first = self.run_cli('db', 'license-servers')
        _result, second = self.run_cli('db', 'license-servers')
        self.assertEqual(first, second)

        features = {vendor['vendor']: vendor['features'] for entry in first if entry['server'] == '27000@lic-test' for vendor in entry['vendors']}
        self.assertEqual(sorted(features.get('snpslmd', [])), ['Calibre', 'PrimeTime'])

        # A new vendor dir must invalidate the cached roster immediately
        self._make_license_db(os.path.join(server_root, 'cdslmd'), ['Innovus'])

        _result, third = self.run_cli('db', 'license-servers')
        features = {vendor['vendor']: vendor['features'] for entry in third if entry['server'] == '27000@lic-test' for vendor in entry['vendors']}
        self.assertEqual(features.get('cdslmd'), ['Innovus'])

        # SQLite journal churn changes the vendor dir mtime; the cache must
        # still be reused (its signature uses the roster path/inode instead)
        cache_dir = os.path.join(self.env['HOME'], '.lsfMonitor', 'cache')
        manifest_files = [name for name in os.listdir(cache_dir) if name.startswith('license_features_')]
        self.assertEqual(len(manifest_files), 1)
        manifest = os.path.join(cache_dir, manifest_files[0])

        with open(manifest, encoding='utf-8') as handle:
            cached_at = json.load(handle)['cached_at']

        journal = os.path.join(server_root, 'snpslmd', 'usage.db-journal')
        open(journal, 'w').close()
        os.remove(journal)

        self.run_cli('db', 'license-servers')

        with open(manifest, encoding='utf-8') as handle:
            self.assertEqual(json.load(handle)['cached_at'], cached_at)

        # An empty roster cached while the sampler is still creating tables
        # must be rescanned once the DB changes (empty entries carry their
        # own mtime signature)
        empty_vendor = os.path.join(server_root, 'mgcld')
        self._make_license_db(empty_vendor, [])
        self.run_cli('db', 'license-servers')

        connection = sqlite3.connect(os.path.join(empty_vendor, 'usage.db'))
        connection.execute("CREATE TABLE 'Calibre' (id INTEGER PRIMARY KEY, sample_second INTEGER)")
        connection.commit()
        connection.close()

        _result, latest = self.run_cli('db', 'license-servers')
        features = {vendor['vendor']: vendor['features'] for entry in latest if entry['server'] == '27000@lic-test' for vendor in entry['vendors']}
        self.assertEqual(features.get('mgcld'), ['Calibre'])


class LicenseInventoryTTLTests(CliTestBase):
    scheduler = 'lsf'

    def test_expired_cache_is_rebuilt(self):
        server_root = os.path.join(self.install_dir, 'db', 'license', 'license_server', '27000@lic-ttl')
        vendor_dir = os.path.join(server_root, 'snpslmd')
        db_file = os.path.join(vendor_dir, 'usage.db')
        os.makedirs(vendor_dir, exist_ok=True)

        connection = sqlite3.connect(db_file)
        connection.execute("CREATE TABLE 'PrimeTime' (id INTEGER PRIMARY KEY, sample_second INTEGER)")
        connection.commit()
        connection.close()

        self.run_cli('db', 'license-servers')

        cache_dir = os.path.join(self.env['HOME'], '.lsfMonitor', 'cache')
        manifest = os.path.join(cache_dir, [name for name in os.listdir(cache_dir) if name.startswith('license_features_')][0])

        with open(manifest, encoding='utf-8') as handle:
            cached = json.load(handle)

        # Age the cache past its TTL without touching the directory signature
        cached['cached_at'] = time.time() - 3601

        with open(manifest, 'w', encoding='utf-8') as handle:
            json.dump(cached, handle)

        # A new table in an existing DB changes neither the inode nor the
        # directory signature: only TTL expiry can surface it
        connection = sqlite3.connect(db_file)
        connection.execute("CREATE TABLE 'Calibre' (id INTEGER PRIMARY KEY, sample_second INTEGER)")
        connection.commit()
        connection.close()

        _result, payload = self.run_cli('db', 'license-servers')
        features = {vendor['vendor']: vendor['features'] for entry in payload if entry['server'] == '27000@lic-ttl' for vendor in entry['vendors']}
        self.assertEqual(sorted(features.get('snpslmd', [])), ['Calibre', 'PrimeTime'])


class LicenseInventoryFailureTests(CliTestBase):
    scheduler = 'lsf'

    def test_unreadable_roster_is_not_cached(self):
        server_root = os.path.join(self.install_dir, 'db', 'license', 'license_server', '27000@lic-fail')
        vendor_dir = os.path.join(server_root, 'snpslmd')
        os.makedirs(vendor_dir, exist_ok=True)
        db_file = os.path.join(vendor_dir, 'usage.db')

        connection = sqlite3.connect(db_file)
        connection.execute("CREATE TABLE 'PrimeTime' (id INTEGER PRIMARY KEY, sample_second INTEGER)")
        connection.commit()
        connection.close()

        os.chmod(db_file, 0)

        try:
            _result, payload = self.run_cli('db', 'license-servers')
        finally:
            os.chmod(db_file, 0o644)

        self.assertEqual(payload, [])

        cache_dir = os.path.join(self.env['HOME'], '.lsfMonitor', 'cache')
        manifests = os.listdir(cache_dir) if os.path.isdir(cache_dir) else []
        self.assertEqual([name for name in manifests if name.startswith('license_features_')], [])


class TrendDaysZeroTests(CliTestBase):
    """--days 0 (or negative) means today's data on every trend command,
    matching _date_range's documented '--days 0 = today only'."""

    scheduler = 'lsf'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cluster_dir = os.path.join(cls.db_dir, 'DEMO_CLUSTER')

        # Backdate every fixture sample by 2s: with the unfixed --days 0 the
        # window is [end, end], so a sample equal to end_second would match by
        # luck; now-2 is always strictly before end (deterministic red) yet
        # still inside today (deterministic green after the fix).
        midnight = int(time.mktime(time.strptime(time.strftime('%Y-%m-%d'), '%Y-%m-%d')))
        now = max(int(time.time()) - 2, midnight + 1)

        # The base fixture wrote the job-mem sample at time.time() — backdate
        # it too so the red phase cannot pass by the same boundary luck.
        base_conn = sqlite3.connect(os.path.join(cluster_dir, 'job_data', '0_99999.db'))
        base_conn.execute('UPDATE job_data SET sample_second = ?', (now,))
        base_conn.commit()
        base_conn.close()

        def make_table(db_name, table, columns, row):
            conn = sqlite3.connect(os.path.join(cluster_dir, db_name))
            conn.execute(f'CREATE TABLE {table} ({", ".join(columns)})')
            conn.execute(f'INSERT INTO {table} VALUES ({", ".join("?" * len(row))})', row)
            conn.commit()
            conn.close()

        make_table('host_load.db', 'load_h1',
                   ('sample_second INTEGER', 'sample_time TEXT', 'ut TEXT', 'r15s TEXT',
                    'r1m TEXT', 'r15m TEXT', 'pg TEXT', 'ls TEXT', 'it TEXT', 'io TEXT',
                    'tmp REAL', 'swp REAL', 'mem REAL'),
                   (now, 'Mon Oct 26 10:00:00', '20%', '0.1', '0.2', '0.1', '0.0',
                    '0', '10', '0', 30.0, 0.0, 40.0))
        make_table('queue.db', 'queue_normal',
                   ('sample_second INTEGER', 'sample_time TEXT', 'njobs INTEGER',
                    'pend INTEGER', 'run INTEGER'),
                   (now, 'Mon Oct 26 10:00:00', 10, 2, 8))
        make_table('utilization.db', 'utilization_h1',
                   ('sample_second INTEGER', 'sample_time TEXT', 'slot REAL',
                    'cpu REAL', 'mem REAL'),
                   (now, 'Mon Oct 26 10:00:00', 50.0, 60.0, 70.0))
        make_table('queue_host_mapping.db', 'queue_normal',
                   ('sample_second INTEGER', 'sample_time TEXT', 'hosts TEXT'),
                   (now, 'Mon Oct 26 10:00:00', 'h1 h2'))

        vendor_dir = os.path.join(cls.install_dir, 'db', 'license', 'license_server',
                                  '27000@lic-days0', 'snpslmd')
        os.makedirs(vendor_dir, exist_ok=True)

        for db_name in ('usage.db', 'utilization.db'):
            conn = sqlite3.connect(os.path.join(vendor_dir, db_name))
            conn.execute('CREATE TABLE PrimeTime (id INTEGER PRIMARY KEY,'
                         ' sample_second INTEGER, sample_time TEXT, user TEXT, num TEXT)')
            conn.execute('INSERT INTO PrimeTime (sample_second, sample_time, user, num)'
                         ' VALUES (?, ?, ?, ?)', (now, 'Mon Oct 26 10:00:00', 'alice', '1'))
            conn.commit()
            conn.close()

    def _assert_today(self, payload, key):
        self.assertNotIn('error', payload)
        self.assertGreaterEqual(payload[key], 1)

    def test_host_load_days_zero_is_today(self):
        _result, payload = self.run_cli('host-load', 'h1', '--days', '0')
        self._assert_today(payload, 'data_points')

    def test_host_load_days_negative_is_today(self):
        _result, payload = self.run_cli('host-load', 'h1', '--days', '-1')
        self._assert_today(payload, 'data_points')

    def test_db_job_mem_days_zero_is_today(self):
        _result, payload = self.run_cli('db', 'job-mem', '123[3]', '--days', '0')
        self._assert_today(payload, 'data_points')

    def test_db_queue_days_zero_is_today(self):
        _result, payload = self.run_cli('db', 'queue', 'normal', '--days', '0')
        self._assert_today(payload, 'data_points')

    def test_db_queue_hosts_days_zero_is_today(self):
        _result, payload = self.run_cli('db', 'queue-hosts', 'normal', '--days', '0')
        self._assert_today(payload, 'data_points')

    def test_db_cluster_util_days_zero_is_today(self):
        _result, payload = self.run_cli('db', 'cluster-util', '--days', '0')
        self.assertNotIn('error', payload)
        self.assertGreaterEqual(len(payload.get('trend', [])), 1)

    def test_db_license_usage_days_zero_is_today(self):
        _result, payload = self.run_cli('db', 'license-usage', '--days', '0')
        self.assertNotIn('error', payload)
        self.assertGreaterEqual(payload.get('count', 0), 1)

    def test_db_license_util_days_zero_is_today(self):
        _result, payload = self.run_cli('db', 'license-util', '--feature', 'PrimeTime',
                                         '--days', '0')
        self.assertNotIn('error', payload)
        features = payload.get('features', [])
        self.assertTrue(features)
        self.assertGreaterEqual(features[0].get('data_points', 0), 1)


class CorruptSeriesDbTests(CliTestBase):
    """F21058/F41713: an unreadable series db must exit non-zero while the
    payload keeps its legacy shape (no {"error": ...} key change) — a read
    failure collapsed into data_points:0 + exit 0 is indistinguishable from
    "no samples" for scripts and the MCP layer."""

    scheduler = 'lsf'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        # The CliTestBase fixture writes job_data/0_99999.db; corrupt the
        # job_data table so the SELECT raises but the file still opens
        import sqlite3 as _sqlite3

        db_file = os.path.join(cls.db_dir, 'DEMO_CLUSTER', 'job_data', '0_99999.db')
        conn = _sqlite3.connect(db_file)
        conn.execute('DROP TABLE job_data')
        conn.execute('CREATE TABLE job_data (job_id TEXT)')  # missing columns
        conn.commit()
        conn.close()

    def test_db_job_mem_corrupt_table_exits_nonzero_with_legacy_payload(self):
        # The CLI reads columns that no longer exist → get_sql_table_data
        # returns {} (swallowed), the probe catches the failure
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'), 'db', 'job-mem', '123[3]'],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)

        payload = json.loads(result.stdout)

        # Legacy shape preserved: same keys as the success payload
        self.assertIn('data_points', payload)
        self.assertIn('data', payload)
        self.assertNotIn('error', payload)
        self.assertEqual(payload['data_points'], 0)
        # But the exit code now distinguishes failure from "no samples"
        self.assertNotEqual(result.returncode, 0)


class CorruptTrendTableTests(CliTestBase):
    """F10200: the trend tables use sample_second (daily: sample_date) in the
    real WHERE clause; a table that keeps the name but drops that column must
    be a read failure, not "no samples". The probe must check the same keys."""

    scheduler = 'lsf'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        import sqlite3 as _sqlite3

        # A table with the right name but without the time column the query
        # filters on: get_sql_table_data raises, the plain SELECT 1 probe
        # succeeds -> the old code returned an empty series with exit 0
        for (db_name, table) in (('queue.db', 'queue_normal'),
                                 ('host_dynamic.db', 'host_h1'),
                                 ('utilization_day.db', 'utilization_h1')):
            conn = _sqlite3.connect(os.path.join(cls.db_dir, 'DEMO_CLUSTER', db_name))
            conn.execute(f'DROP TABLE IF EXISTS {table}')
            conn.execute(f'CREATE TABLE {table} (foo TEXT)')
            conn.execute(f'INSERT INTO {table} VALUES ("x")')
            conn.commit()
            conn.close()

    def _run_expect_degraded(self, *arguments):
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py')] + list(arguments),
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)

        self.assertNotEqual(result.returncode, 0,
                            f'{arguments} must exit non-zero on a read failure:'
                            f' stdout={result.stdout!r} stderr={result.stderr!r}')

        return json.loads(result.stdout)

    def test_db_queue_missing_time_column_is_degraded(self):
        payload = self._run_expect_degraded('db', 'queue', 'normal', '--days', '0')
        self.assertNotIn('error', payload)
        self.assertEqual(payload['data_points'], 0)

    def test_db_host_jobs_missing_time_column_is_degraded(self):
        payload = self._run_expect_degraded('db', 'host-jobs', 'h1', '--days', '0')
        self.assertNotIn('error', payload)
        self.assertEqual(payload['data_points'], 0)

    def test_db_host_util_daily_missing_date_column_is_degraded(self):
        payload = self._run_expect_degraded('db', 'host-util', 'h1', '--daily', '--days', '0')
        self.assertNotIn('error', payload)
        self.assertEqual(payload['data_points'], 0)

    def test_db_job_mem_missing_time_column_is_degraded(self):
        """F10200 recheck: job_data's WHERE also filters on sample_second; a
        table missing it must be degraded too, not data_points:0 + exit 0."""
        import sqlite3 as _sqlite3

        db_file = os.path.join(self.db_dir, 'DEMO_CLUSTER', 'job_data', '0_99999.db')
        conn = _sqlite3.connect(db_file)
        conn.execute('DROP TABLE IF EXISTS job_data')
        conn.execute('CREATE TABLE job_data (job_id TEXT, sample_time TEXT, mem TEXT, idle_factor TEXT)')
        conn.commit()
        conn.close()

        try:
            payload = self._run_expect_degraded('db', 'job-mem', '123[3]', '--days', '0')
            self.assertNotIn('error', payload)
            self.assertEqual(payload['data_points'], 0)
        finally:
            conn = _sqlite3.connect(db_file)
            conn.execute('DROP TABLE IF EXISTS job_data')
            conn.execute('CREATE TABLE job_data (job_id TEXT, sample_second INTEGER,'
                         ' sample_time TEXT, mem TEXT, idle_factor TEXT)')
            conn.execute("INSERT INTO job_data VALUES ('123[3]', ?, 'Mon Oct 26 10:00:30', '500', '0.5')",
                         (int(time.time()),))
            conn.commit()
            conn.close()

    def test_host_load_missing_time_column_is_degraded(self):
        """F10200 族: cmd_host_load's WHERE uses sample_second — a table
        without it must be degraded, not "No load data"."""
        import sqlite3 as _sqlite3

        db_file = os.path.join(self.db_dir, 'DEMO_CLUSTER', 'host_load.db')
        conn = _sqlite3.connect(db_file)
        conn.execute('DROP TABLE IF EXISTS load_h1')
        conn.execute('CREATE TABLE load_h1 (sample_time TEXT, ut TEXT)')
        conn.commit()
        conn.close()

        try:
            payload = self._run_expect_degraded('host-load', 'h1', '--days', '0')
            self.assertNotIn('error', payload)
            self.assertEqual(payload['data_points'], 0)
        finally:
            conn = _sqlite3.connect(db_file)
            conn.execute('DROP TABLE IF EXISTS load_h1')
            conn.execute('CREATE TABLE load_h1 (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
                         ' ut TEXT, r15s TEXT, r1m TEXT, r15m TEXT, pg TEXT, ls TEXT, it TEXT,'
                         ' io TEXT, tmp REAL, swp REAL, mem REAL)')
            conn.execute('INSERT INTO load_h1 VALUES (?, "t", "20%", "0.1", "0.2", "0.1", "0.0",'
                         ' "0", "10", "0", 30.0, 0.0, 40.0)', (int(time.time()),))
            conn.commit()
            conn.close()

    def test_queue_hosts_mapping_missing_columns_is_degraded(self):
        """F10200 族: a corrupt queue_host_mapping table must not read as
        'No mapping history' for the queue."""
        import sqlite3 as _sqlite3

        db_file = os.path.join(self.db_dir, 'DEMO_CLUSTER', 'queue_host_mapping.db')
        conn = _sqlite3.connect(db_file)
        conn.execute('DROP TABLE IF EXISTS queue_normal')
        conn.execute('CREATE TABLE queue_normal (sample_time TEXT)')
        conn.commit()
        conn.close()

        try:
            payload = self._run_expect_degraded('db', 'queue-hosts', 'normal', '--days', '0')
            self.assertNotIn('error', payload)
            self.assertEqual(payload['data_points'], 0)
        finally:
            conn = _sqlite3.connect(db_file)
            conn.execute('DROP TABLE IF EXISTS queue_normal')
            conn.execute('CREATE TABLE queue_normal (sample_second INTEGER PRIMARY KEY,'
                         ' sample_time TEXT, hosts TEXT)')
            conn.execute('INSERT INTO queue_normal VALUES (?, "t", "h1 h2")', (int(time.time()),))
            conn.commit()
            conn.close()

    def test_unknown_queue_mapping_is_not_a_read_failure(self):
        """F10200 族回归防护: an absent mapping table is 'no mapping', not a
        read failure (PRAGMA on a missing table must not be mistaken for one).
        The error form means the not-found path, not the degraded path."""
        _result, payload = self.run_cli('db', 'queue-hosts', 'no_such_queue', '--days', '0')
        self.assertIn('error', payload)
        self.assertIn('not found or no data', payload['error'])
        self.assertNotIn('features_read_failed', payload)

    def test_license_unreadable_feature_table_is_degraded(self):
        """F10200 族: a feature table that exists but cannot be read must be
        counted as degraded, not silently reported as zero usage. Also guards
        the (rows, failed) return contract from the _process refactor."""
        import sqlite3 as _sqlite3

        vendor_dir = os.path.join(self.install_dir, 'db', 'license', 'license_server',
                                  '27000@lic-badddr', 'snpslmd')
        os.makedirs(vendor_dir, exist_ok=True)
        db_file = os.path.join(vendor_dir, 'usage.db')

        # Roster is readable (has the table) but the table lacks sample_second,
        # so the usage SELECT breaks while sqlite_master still lists it
        conn = _sqlite3.connect(db_file)
        conn.execute("CREATE TABLE 'PrimeTime' (id INTEGER PRIMARY KEY, user TEXT)")
        conn.commit()
        conn.close()

        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'),
             'db', 'license-usage', '--days', '0'],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)

        self.assertNotIn('Traceback', result.stderr)
        payload = json.loads(result.stdout)
        # The unreadable feature is surfaced, and the run signals failure
        self.assertNotEqual(result.returncode, 0)
        self.assertGreaterEqual(payload.get('features_read_failed', 0), 1)

    def test_degraded_envelope_reports_ok_false(self):
        """F21092: --envelope must not claim ok:true while exiting 1."""
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'),
             'db', 'queue', 'normal', '--days', '0', '--envelope'],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)

        envelope = json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(envelope['ok'])
        self.assertTrue(envelope.get('degraded'))


class ClusterUtilQueueDimTests(CliTestBase):
    """cluster-util --queue: mapping change points must steer per-sample
    membership — a host only counts from its joining change point on, and a
    sample before the first change point falls back to the earliest mapping.
    """

    scheduler = 'lsf'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cluster_dir = os.path.join(cls.db_dir, 'DEMO_CLUSTER')
        now = int(time.time())

        # queue 'normal' membership: h1 only -> h1+h2 (two change points)
        mapping_conn = sqlite3.connect(os.path.join(cluster_dir, 'queue_host_mapping.db'))
        mapping_conn.execute('CREATE TABLE queue_normal (sample_second INTEGER,'
                             ' sample_time TEXT, hosts TEXT)')
        mapping_conn.execute("INSERT INTO queue_normal VALUES (?, '', 'h1')", (now - 100,))
        mapping_conn.execute("INSERT INTO queue_normal VALUES (?, '', 'h1 h2')", (now - 50,))
        mapping_conn.commit()
        mapping_conn.close()

        conn = sqlite3.connect(os.path.join(cluster_dir, 'utilization.db'))
        conn.execute('CREATE TABLE utilization_h1 (sample_second INTEGER, sample_time TEXT,'
                     ' slot REAL, cpu REAL, mem REAL)')
        conn.execute('CREATE TABLE utilization_h2 (sample_second INTEGER, sample_time TEXT,'
                     ' slot REAL, cpu REAL, mem REAL)')

        # h1: before the first change point, between the two, after the second
        for second, slot in ((now - 150, 20.0), (now - 90, 10.0), (now - 40, 30.0)):
            conn.execute('INSERT INTO utilization_h1 VALUES (?, "", ?, 0.0, 0.0)',
                         (second, slot))

        # h2: one sample before its join point (must NOT be averaged in),
        # one after
        conn.execute('INSERT INTO utilization_h2 VALUES (?, "", ?, 0.0, 0.0)',
                     (now - 90, 99.0))
        conn.execute('INSERT INTO utilization_h2 VALUES (?, "", ?, 0.0, 0.0)',
                     (now - 40, 30.0))
        conn.commit()
        conn.close()

        cls.early_second = now - 150
        cls.mid_second = now - 90
        cls.late_second = now - 40

    def test_queue_membership_follows_change_points(self):
        _result, payload = self.run_cli('db', 'cluster-util', '--queue', 'normal', '--days', '2')

        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('dimension'), 'queue')
        self.assertEqual(payload.get('name'), 'normal')
        self.assertEqual(payload.get('hosts'), 2)

        slots = {row['sample_second']: row['slot'] for row in payload.get('trend', [])}

        # Before the first change point the earliest mapping (h1 only) applies
        self.assertIn(self.early_second, slots)
        self.assertAlmostEqual(slots[self.early_second], 20.0)

        # h2's 99.0 sample at mid_second must be excluded (not yet a member);
        # a broken membership check would average it in as (10.0 + 99.0) / 2
        self.assertAlmostEqual(slots[self.mid_second], 10.0)

        # After h2 joins, both hosts count
        self.assertAlmostEqual(slots[self.late_second], 30.0)

    def test_queue_without_mapping_history_errors(self):
        _result, payload = self.run_cli('db', 'cluster-util', '--queue', 'no_such_queue',
                                         '--days', '2')

        self.assertIn('error', payload)


class HelpQuickRefTests(CliTestBase):
    """The main --help quick-ref lists every command's main filters, keeps
    the same kind of params consistent, and the jobs --status help matches
    valid_status."""

    scheduler = 'lsf'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def run_help(*arguments):
            return subprocess.run(
                [sys.executable, repo_path('bin', 'bmonitor_cli.py')] + list(arguments),
                cwd=cls.root, env=cls.env, capture_output=True, text=True, timeout=60).stdout

        cls.help_text = run_help('--help')
        cls.jobs_help_text = run_help('jobs', '--help')

    def _quick_ref_line(self, command):
        # Only the epilog quick-ref, not the argparse subcommand listing
        # (which also prints lines starting with the command names).
        quick_ref = self.help_text.split('命令速查', 1)[-1]

        for line in quick_ref.splitlines():
            if line.strip().startswith(command + ' '):
                return line

        return ''

    def test_quick_ref_lists_main_filters(self):
        cases = [('jobs', '--limit'),
                 ('hosts', '--limit'),
                 ('db jobs', '--queue'),
                 ('db jobs', '--exit-code'),
                 ('db jobs', '--limit'),
                 ('db user', '--date'),
                 ('db host-util', '--days'),
                 ('db cluster-util', '--days'),
                 ('db license-usage', '--user'),
                 ('db license-util', '--days')]

        for command, param in cases:
            self.assertIn(param, self._quick_ref_line(command),
                          f'quick-ref line for "{command}" misses {param}')

    def test_jobs_help_lists_all_valid_statuses(self):
        for status in ('UNKWN', 'WAIT', 'ZOMBI'):
            self.assertIn(status, self.jobs_help_text)


class DailyMidSecondTests(CliTestBase):
    """_daily_mid_second must match the GUI UTILIZATION tab's representative
    instant (pandas naive-as-UTC noon). A one-timezone drift silently picks a
    different queue/group member set for the day: 67.5% of real mapping
    change points fall inside the divergence window on a UTC+8 host."""

    scheduler = 'lsf'

    def test_daily_mid_second_matches_gui_naive_utc_noon(self):
        import datetime as dt

        expected = int(dt.datetime.strptime('20260101', '%Y%m%d').replace(
            hour=12, tzinfo=dt.timezone.utc).timestamp())
        script = ("import importlib.util, sys;"
                  "spec = importlib.util.spec_from_file_location('bm', sys.argv[1]);"
                  "bm = importlib.util.module_from_spec(spec);"
                  "spec.loader.exec_module(bm);"
                  "print(bm._daily_mid_second(sys.argv[2]))")
        result = subprocess.run(
            [sys.executable, '-c', script,
             repo_path('bin', 'bmonitor_cli.py'), '20260101'],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(int(result.stdout.strip()), expected)


class LicenseUsageLimitTests(CliTestBase):
    """db license-usage must cap returned rows and keep the NEWEST ones:
    --limit N caps each feature at 2*N, the default applies a 5000/feature
    safety cap, and the per-user filter runs before the cap (pushed down into
    SQL) so filtering can't silently drop the target user's rows past it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        vendor_dir = os.path.join(cls.install_dir, 'db', 'license', 'license_server',
                                  '27000@lic-limit', 'cadencelmd')
        os.makedirs(vendor_dir, exist_ok=True)

        cls.usage_now = int(time.time())
        now = cls.usage_now
        connection = sqlite3.connect(os.path.join(vendor_dir, 'usage.db'))
        connection.execute('CREATE TABLE Virtuoso (sample_second INTEGER,'
                            ' sample_time TEXT, user TEXT, num TEXT)')
        connection.execute('CREATE TABLE Calibre (sample_second INTEGER,'
                            ' sample_time TEXT, user TEXT, num TEXT)')
        # Ascending sample_second; bob holds the OLDEST 100 rows. A SQL-level
        # user filter still finds them; a Python filter after the newest-5000
        # cap would return nothing.
        connection.executemany(
            'INSERT INTO Virtuoso (sample_second, sample_time, user, num) VALUES (?, ?, ?, ?)',
            [(now - 20000 + i, 'Mon Oct 26 10:00:00', 'bob' if i < 100 else 'alice', '1')
             for i in range(5001)])
        # A second feature proves the cap is per-feature, not global.
        connection.executemany(
            'INSERT INTO Calibre (sample_second, sample_time, user, num) VALUES (?, ?, ?, ?)',
            [(now - 20000 + i, 'Mon Oct 26 10:00:00', 'carol', '1') for i in range(5001)])
        connection.commit()
        connection.close()

    def test_db_license_usage_default_cap(self):
        _result, payload = self.run_cli('db', 'license-usage', '--days', '7')
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('count'), 10000)

    def test_db_license_usage_limit_caps_per_feature(self):
        _result, payload = self.run_cli('db', 'license-usage', '--days', '7', '--limit', '5')
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('count'), 20)

    def test_db_license_usage_limit_keeps_newest_rows(self):
        _result, payload = self.run_cli('db', 'license-usage', '--days', '7',
                                        '--feature', 'Virtuoso', '--limit', '5')
        self.assertNotIn('error', payload)
        usage = payload.get('usage', [])
        self.assertEqual(len(usage), 10)

        # The cap must keep the newest 2*N rows of the window, re-reversed to
        # ascending output order — not the oldest ones
        seconds = [row.get('sample_second') for row in usage]
        expected = [self.usage_now - 20000 + i for i in range(4991, 5001)]
        self.assertEqual(seconds, expected)

    def test_db_license_usage_user_filter_runs_before_cap(self):
        # bob's rows are the oldest 100; a Python-side filter after a cap on
        # the newest 5000 rows (all alice) would return 0
        _result, payload = self.run_cli('db', 'license-usage', '--days', '7',
                                        '--feature', 'Virtuoso', '--user', 'bob')
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('count'), 100)

        _result, payload = self.run_cli('db', 'license-usage', '--days', '7',
                                        '--feature', 'Virtuoso', '--user', 'bob', '--limit', '5')
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('count'), 10)


class HostUtilDailyDownsampleTests(CliTestBase):
    """host-util --daily 也必须遵守 100 点上限并在 envelope 中声明。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cluster_dir = os.path.join(cls.db_dir, 'DEMO_CLUSTER')
        path = os.path.join(cluster_dir, 'utilization_day.db')
        connection = sqlite3.connect(path)
        connection.execute(
            'CREATE TABLE utilization_h1 (sample_date TEXT, slot REAL,'
            ' cpu REAL, mem REAL)')
        today = datetime.date.today()
        rows = []

        for index in range(300):
            sample_date = (today - datetime.timedelta(days=index)).strftime('%Y%m%d')
            rows.append((sample_date, 50.0, 60.0, 70.0))

        connection.executemany('INSERT INTO utilization_h1 VALUES (?, ?, ?, ?)', rows)
        connection.commit()
        connection.close()

    def test_daily_trend_declares_downsample(self):
        _result, payload = self.run_cli(
            'db', 'host-util', 'h1', '--daily', '--days', '3650', '--envelope')

        self.assertNotIn('error', payload)
        self.assertTrue(payload.get('downsampled'), payload)
        self.assertEqual(payload.get('original_points'), 300)


class ClusterUtilDownsampleTests(CliTestBase):
    """cluster-util 把趋势压缩到 100 点时必须在 envelope 中声明。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cluster_dir = os.path.join(cls.db_dir, 'DEMO_CLUSTER')
        path = os.path.join(cluster_dir, 'utilization.db')
        connection = sqlite3.connect(path)
        connection.execute(
            'CREATE TABLE utilization_h1 (sample_second INTEGER, sample_time TEXT,'
            ' slot REAL, cpu REAL, mem REAL)')
        rows = []

        for index in range(300):
            second = 1700000000 + index * 60
            rows.append((second, time.strftime('%Y%m%d_%H%M%S', time.localtime(second)),
                         50.0, 60.0, 70.0))

        connection.executemany('INSERT INTO utilization_h1 VALUES (?, ?, ?, ?, ?)', rows)
        connection.commit()
        connection.close()

    def test_cluster_util_declares_downsample(self):
        _result, payload = self.run_cli(
            'db', 'cluster-util', '--days', '3650', '--envelope')

        self.assertNotIn('error', payload)
        self.assertTrue(payload.get('downsampled'), payload)
        self.assertEqual(payload.get('original_points'), 300)
        self.assertEqual(payload.get('data', {}).get('data_points'), 100)


class MixedHostGroupScopeTests(unittest.TestCase):
    """F1045: mixed host + host-group values expand the group tokens."""

    def _scope(self, specified, known, groups):
        # bmonitor_cli loads configs at import time: point it at a temp tree
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        (install_dir, _fake_bin, _db_dir) = make_install_tree(temp_dir.name)

        env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir
        self.addCleanup(lambda: os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
                        if env_backup is None else os.environ.__setitem__('LSFMONITOR_INSTALL_PATH', env_backup))

        patch_module = load_module('bmonitor_cli_under_test', repo_path('bin', 'bmonitor_cli.py'))

        with mock.patch.object(patch_module.common_lsf, 'get_bmgroup_info', return_value=groups):
            facts = {'job_specified_hosts': specified, 'job_queue': ''}

            return patch_module._counterfactual_scope(facts, known)

    def test_mixed_host_and_group_expands_group(self):
        (allowed, _scope, _filtered) = self._scope('h1 flow', {'h1', 'h2', 'h3'}, {'flow': ['h2', 'h3']})

        self.assertEqual(allowed, {'h1', 'h2', 'h3'})

    def test_pure_group_still_expands(self):
        (allowed, _scope, _filtered) = self._scope('flow', {'h1', 'h2', 'h3'}, {'flow': ['h2', 'h3']})

        self.assertEqual(allowed, {'h2', 'h3'})

    def test_pure_host_unchanged(self):
        (allowed, _scope, _filtered) = self._scope('h1', {'h1', 'h2', 'h3'}, {'flow': ['h2', 'h3']})

        self.assertEqual(allowed, {'h1'})


class CliBatch3Tests(unittest.TestCase):
    """F256 / F957 / F258 / F1022 / F297 through the real CLI."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = cls.temp_dir.name
        (cls.install_dir, cls.fake_bin, cls.db_dir) = make_install_tree(cls.root)
        cls.home_dir = os.path.join(cls.root, 'home')
        os.makedirs(cls.home_dir, exist_ok=True)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, cls.home_dir)

        cluster_dir = os.path.join(cls.db_dir, 'DEMO_CLUSTER')
        os.makedirs(os.path.join(cluster_dir, 'job'), exist_ok=True)
        db_file = os.path.join(cluster_dir, 'job', '20260101.db')
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE job (job TEXT, user TEXT, project TEXT, status TEXT, queue TEXT,'
                     ' command TEXT, cwd TEXT, submitted_time TEXT, started_time TEXT,'
                     ' finished_time TEXT, exit_code TEXT, term_signal TEXT, rusage_mem TEXT,'
                     ' max_mem TEXT, avg_mem TEXT, cpu_time TEXT, run_limit TEXT, pending_reasons TEXT)')

        # Inserted oldest-first, like the real sampler (bjobs prints in finish order)
        for (job, finished) in (('1', '10:00'), ('2', '10:30'), ('3', '11:00'), ('4', '11:30')):
            conn.execute('INSERT INTO job VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (job, 'alice', 'demo', 'EXIT', 'normal', 'make run', '/tmp/work',
                          'Mon Oct 26 10:00:00', 'Mon Oct 26 10:01:00',
                          f'Mon Oct 26 {finished}', '2', '', '1000', '500', '300', '60', '', ''))

        conn.commit()
        conn.close()

        # License dbs: utilization.db sampled at T2, usage.db at T1 (separate processes)
        vendor_dir = os.path.join(os.path.dirname(cls.db_dir), 'license', 'license_server', 'srv1', 'v1')
        os.makedirs(vendor_dir, exist_ok=True)
        util_conn = sqlite3.connect(os.path.join(vendor_dir, 'utilization.db'))
        util_conn.execute("CREATE TABLE 'Feat1' (sample_second INTEGER, sample_time TEXT,"
                          " issued INTEGER, in_use INTEGER)")
        util_conn.execute("INSERT INTO 'Feat1' VALUES (200, 't2', 100, 38)")
        util_conn.commit()
        util_conn.close()
        # Same sampling cycle as the utilization row (200) so the usage sum
        # is fresh enough to override utilization's in_use
        usage_conn = sqlite3.connect(os.path.join(vendor_dir, 'usage.db'))
        usage_conn.execute("CREATE TABLE 'Feat1' (sample_second INTEGER, user TEXT, num INTEGER,"
                           " version TEXT, start_time TEXT)")
        usage_conn.execute("INSERT INTO 'Feat1' VALUES (200, 'alice', 20, 'v1', 't')")
        usage_conn.execute("INSERT INTO 'Feat1' VALUES (200, 'bob', 30, 'v1', 't')")
        usage_conn.commit()
        usage_conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_cli(self, *arguments):
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py')] + list(arguments),
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=90)

        return result

    def test_db_jobs_limit_keeps_newest_rows(self):
        result = self.run_cli('db', 'jobs', '--date', '20260101', '--limit', '2')
        payload = json.loads(result.stdout)

        jobs = [row['job'] for row in payload['jobs']]

        self.assertEqual(jobs, ['4', '3'], f'got {jobs}')

    def test_db_jobs_exact_limit_marks_truncated(self):
        result = self.run_cli('db', 'jobs', '--date', '20260101', '--limit', '4', '--envelope')
        payload = json.loads(result.stdout)

        self.assertEqual(len(payload['data']['jobs']), 4)
        self.assertTrue(payload.get('source_truncated'), 'exactly N matches must mark truncated')

    def test_db_license_in_use_matches_user_sample(self):
        result = self.run_cli('db', 'license', '--feature', 'Feat1')
        payload = json.loads(result.stdout)

        entry = payload[0]

        self.assertEqual(entry['in_use'], 50)
        self.assertEqual(sum(user['num'] for user in entry['users']), 50)

    def test_pending_reasons_runs_bjobs_once(self):
        my_bin = os.path.join(self.root, 'mybin')
        os.makedirs(my_bin, exist_ok=True)
        bjobs_path = os.path.join(my_bin, 'bjobs')

        with open(bjobs_path, 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\n'
                          'echo "bjobs $*" >> "$0".log\n'
                          'printf "JOBID  USER  STAT  QUEUE\\n'
                          '123  u1  PEND  normal\\n'
                          '  Reason one;\\n'
                          '124  u2  PEND  normal\\n'
                          '  Reason two;\\n"\n')

        os.chmod(bjobs_path, 0o755)
        env = dict(self.env)
        env['PATH'] = my_bin + os.pathsep + env['PATH']

        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'), 'pending-reasons'],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=90)

        with open(bjobs_path + '.log', encoding='utf-8') as handle:
            pend_calls = [line for line in handle.read().splitlines() if '-p' in line]

        payload = json.loads(result.stdout)
        self.assertEqual(payload['total_pending'], 2)
        self.assertEqual(len(pend_calls), 1, f'bjobs -p ran {len(pend_calls)} times')

    def test_hosts_status_help_lists_real_values(self):
        result = self.run_cli('hosts', '--help')

        self.assertIn('closed_Full', result.stdout)
        self.assertNotIn('hosts --status closed\n', result.stdout)


class CorruptDayDbReportingTests(CliTestBase):
    """A day db that opens but cannot be read must be reported, not counted as
    an empty day, by db jobs / db efficiency / db commands alike.

    Regression for the window path of db jobs (get_sql_table_data folded the
    SELECT error into {} = "no jobs that day") and for the sibling commands
    whose payload had no unreadable_dates/read_failed at all.
    """

    def _corrupt_today_job_db(self):
        # The window is "last N days", so the corrupt file must be today's.
        today = datetime.datetime.now().strftime('%Y%m%d')
        db_file = os.path.join(self.db_dir, 'DEMO_CLUSTER', 'job', today + '.db')

        # The class-level fixture is shared, so a previous test in this class
        # may already have left the corrupt file here.
        if os.path.exists(db_file):
            os.remove(db_file)

        connection = sqlite3.connect(db_file)
        connection.execute(
            'CREATE TABLE job (job TEXT, user TEXT, project TEXT, status TEXT, queue TEXT,'
            ' command TEXT, cwd TEXT, submitted_time TEXT, started_time TEXT,'
            ' finished_time TEXT, exit_code TEXT, term_signal TEXT, rusage_mem TEXT,'
            ' max_mem TEXT, avg_mem TEXT, cpu_time TEXT, run_limit TEXT, pending_reasons TEXT)')
        connection.executemany(
            "INSERT INTO job VALUES (?, 'alice', 'demo', 'DONE', 'normal', 'make run',"
            " '/tmp/work', 'Mon Oct 26 10:00:00', 'Mon Oct 26 10:01:00',"
            " 'Mon Oct 26 10:02:00', '0', '', '1000', '500', '300', '60', '', '')",
            [(f'c{index}',) for index in range(2000)])
        connection.commit()
        connection.close()

        # Keep the header and early pages valid; corrupt the tail so the db
        # opens (connect succeeds) but a SELECT raises "database disk image is
        # malformed" — exactly the half-copied-file case.
        size = os.path.getsize(db_file)

        with open(db_file, 'r+b') as handle:
            handle.seek(size // 2)
            handle.write(b'\x00' * (size - size // 2))

        return today

    def test_db_jobs_window_reports_unreadable_day(self):
        today = self._corrupt_today_job_db()
        _result, payload = self.run_cli('db', 'jobs', '--days', '1')

        self.assertTrue(payload.get('read_failed'), payload)
        self.assertIn(today, payload.get('unreadable_dates', []))

    def test_db_efficiency_reports_unreadable_day(self):
        today = self._corrupt_today_job_db()
        _result, payload = self.run_cli('db', 'efficiency', '--days', '1')

        self.assertTrue(payload.get('read_failed'), payload)
        self.assertIn(today, payload.get('unreadable_dates', []))

    def test_db_commands_reports_unreadable_day(self):
        today = self._corrupt_today_job_db()
        _result, payload = self.run_cli('db', 'commands', '--days', '1')

        self.assertTrue(payload.get('read_failed'), payload)
        self.assertIn(today, payload.get('unreadable_dates', []))


class SingleQueryStrictnessTests(unittest.TestCase):
    """job/job-diagnose/host-groups must ask the getter for strict mode, so a
    dead scheduler raises LsfCommandError instead of looking like "not found"
    or an empty list; cluster-summary must report an unreachable scheduler."""

    def _cli(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')

        try:
            (install_dir, _fake_bin, _db_dir) = make_install_tree(temp_dir.name)
            os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir
            spec = importlib.util.spec_from_file_location(
                'cli_strict_under_test', repo_path('bin', 'bmonitor_cli.py'))
            cli = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cli)

            return cli
        finally:
            if env_backup is None:
                os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
            else:
                os.environ['LSFMONITOR_INSTALL_PATH'] = env_backup

    def test_cmd_job_requests_strict_bjobs(self):
        cli = self._cli()

        with mock.patch.object(cli.common_lsf, 'get_bjobs_uf_info',
                               return_value={}) as getter, \
                mock.patch.object(cli, '_json_output'):
            cli.cmd_job(types.SimpleNamespace(jobid='101'))

        self.assertTrue(getter.call_args.kwargs.get('strict'),
                        'cmd_job must pass strict=True so a dead scheduler raises')

    def test_cmd_job_diagnose_requests_strict_bjobs(self):
        cli = self._cli()

        with mock.patch.object(cli.common_lsf, 'get_bjobs_uf_info',
                               return_value={}) as getter, \
                mock.patch.object(cli, '_json_output'):
            cli.cmd_job_diagnose(types.SimpleNamespace(jobid='101', diagnose='pend'))

        self.assertTrue(getter.call_args.kwargs.get('strict'))

    def test_cmd_host_groups_requests_strict_bmgroup(self):
        cli = self._cli()

        with mock.patch.object(cli.common_lsf, 'get_bmgroup_info',
                               return_value={}) as getter, \
                mock.patch.object(cli, '_json_output') as out:
            cli.cmd_host_groups(types.SimpleNamespace())

        self.assertTrue(getter.call_args.kwargs.get('strict'))
        self.assertEqual(out.call_args.args[0], [])

    def test_cluster_summary_unreachable_scheduler_reports_error(self):
        # cmd_cluster_summary does `from common import common_ai` inline, so the
        # patch target is the real module the CLI resolves at call time.
        cli = self._cli()
        empty_metrics = {'tool': '', 'host_total': 0, 'slots_total': None}

        with mock.patch.object(cli.common_lsf, 'get_lsid_info',
                               return_value=('', '', '', '')), \
                mock.patch.object(common_ai, '_collect_raw_data', return_value={}), \
                mock.patch.object(common_ai, 'compute_cluster_metrics',
                                  return_value=empty_metrics), \
                mock.patch.object(cli, '_json_output') as out:
            cli.cmd_cluster_summary(types.SimpleNamespace())

        self.assertIn('error', out.call_args.args[0])

    def test_cluster_summary_healthy_cluster_returns_metrics(self):
        cli = self._cli()
        healthy = {'tool': 'LSF', 'host_total': 4, 'slots_total': 96}

        with mock.patch.object(cli.common_lsf, 'get_lsid_info',
                               return_value=('LSF', '10.1', 'C', 'm')), \
                mock.patch.object(common_ai, '_collect_raw_data', return_value={}), \
                mock.patch.object(common_ai, 'compute_cluster_metrics',
                                  return_value=healthy), \
                mock.patch.object(cli, '_json_output') as out:
            cli.cmd_cluster_summary(types.SimpleNamespace())

        self.assertEqual(out.call_args.args[0], healthy)

    def test_strict_bjobs_failure_raises_lsf_command_error(self):
        # main() only catches LsfCommandError; a dead scheduler reached through
        # strict must raise that type (a plain RuntimeError escapes as a
        # traceback instead of a JSON error).
        from common import common_lsf

        with mock.patch.object(common_lsf, 'get_lsid_info',
                               return_value=('LSF', '10.1', 'C', 'm')), \
                mock.patch.object(common_lsf.common, 'run_command',
                                  return_value=(255, b'', b'mbatchd down')):
            with self.assertRaises(common_lsf.LsfCommandError):
                common_lsf.get_bjobs_uf_info('bjobs -UF 101', strict=True)

    def test_host_detail_unknown_host_stays_error_not_cluster_dump(self):
        cli = self._cli()

        def failed_run_command(cmd, timeout=None, **kwargs):
            return (255, b'', b'bhosts: host not found')

        with mock.patch.object(cli.common, 'run_command',
                               side_effect=failed_run_command), \
                mock.patch.object(cli.common_lsf, 'get_lsload_info',
                                  return_value={'HOST_NAME': ['cmp01', 'cmp02']}), \
                mock.patch.object(cli, '_json_output') as out:
            cli.cmd_host_detail(types.SimpleNamespace(host='ghosthost'))

        self.assertIn('error', out.call_args.args[0],
                      'unknown host must stay a clean error, not a cluster payload')


if __name__ == '__main__':
    unittest.main()
