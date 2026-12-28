# -*- coding: utf-8 -*-
################################
# File Name   : test_cli_contract.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : End-to-end tests for the bmonitor_cli output contract
#               (--envelope).
################################

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from support import cli_env, make_install_tree, repo_path


class CliContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = cls.temp_dir.name
        (cls.install_dir, cls.fake_bin, cls.db_dir) = make_install_tree(cls.root)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, os.path.join(cls.root, 'home'))
        os.makedirs(os.path.join(cls.root, 'home'), exist_ok=True)
        cls.cli = repo_path('bin', 'bmonitor_cli.py')

        cluster_dir = os.path.join(cls.db_dir, 'DEMO_CLUSTER')
        os.makedirs(os.path.join(cluster_dir, 'job'), exist_ok=True)
        cls.cluster_dir = cluster_dir

        job_file = os.path.join(cluster_dir, 'job', time.strftime('%Y%m%d') + '.db')
        connection = sqlite3.connect(job_file)
        connection.execute(
            'CREATE TABLE job (job TEXT PRIMARY KEY, job_name TEXT, user TEXT, project TEXT,'
            ' status TEXT, queue TEXT, command TEXT, submitted_time TEXT, started_time TEXT,'
            ' finished_time TEXT, exit_code TEXT, rusage_mem TEXT, max_mem TEXT, avg_mem TEXT,'
            ' cpu_time TEXT, idle_factor TEXT, mem TEXT, swap TEXT, pending_reasons TEXT,'
            ' job_info TEXT)')

        for jobid, user, status, expense, finished in (('1001', 'alice', 'DONE', '1000', 'Mon Oct 26 18:00:00'),
                                                        ('1002', 'bob', 'EXIT', '2000', 'Mon Oct 26 18:10:00'),
                                                        ('1003', 'alice', 'DONE', '3000', 'Mon Oct 26 18:20:00')):
            connection.execute(
                'INSERT INTO job VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (jobid, 'case' + jobid, user, 'demo', status, 'normal', 'make',
                 'Mon Oct 26 17:43:07', 'Mon Oct 26 17:43:07', finished,
                 '0' if status == 'DONE' else '2', expense, '900', '700', '3600',
                 '0.5', '500', '10', '', 'raw text'))

        connection.commit()
        connection.close()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_cli(self, *args):
        process = subprocess.run(
            [sys.executable, self.cli] + list(args),
            capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=120)

        return process.returncode, process.stdout, process.stderr

    def run_json(self, *args, expected_rc=0):
        (returncode, stdout, stderr) = self.run_cli(*args)
        self.assertEqual(returncode, expected_rc, msg=stderr[:800])

        return json.loads(stdout)

    def test_legacy_output_is_unchanged(self):
        payload = self.run_json('jobs')

        self.assertIsInstance(payload, list)
        self.assertEqual(payload[0]['JOBID'], '101')

    def test_envelope_is_opt_in_and_after_subcommand(self):
        envelope = self.run_json('jobs', '--envelope')

        self.assertTrue(envelope['ok'])
        self.assertEqual(envelope['schema_version'], '1.0')
        self.assertEqual(envelope['command'], 'jobs')
        self.assertEqual(envelope['source'], 'bjobs -w')
        self.assertEqual(envelope['cluster'], 'DEMO_CLUSTER')
        self.assertEqual(envelope['data'][0]['job_id'], 101)
        self.assertEqual(envelope['data'][0]['status'], 'RUN')

    def test_envelope_fields_projection(self):
        envelope = self.run_json('--envelope', '--fields', 'job_id,status', 'jobs')

        self.assertEqual(envelope['data'][0], {'job_id': 101, 'status': 'RUN'})
        self.assertEqual(set(envelope['fields'].values()), {'job_id', 'status'})

    def test_envelope_pagination_and_cursor(self):
        first = self.run_json('--envelope', '--page-size', '1', 'jobs')

        self.assertEqual(first['returned'], 1)
        self.assertEqual(first['total'], 2)
        self.assertTrue(first['truncated'])

        second = self.run_json('--envelope', '--page-size', '1',
                               '--cursor', first['next_cursor'], 'jobs')

        self.assertEqual(second['data'][0]['job_id'], 102)
        self.assertFalse(second['truncated'])

    def test_envelope_summary(self):
        envelope = self.run_json('--envelope', '--summary', 'jobs')
        summary = envelope['data']

        self.assertEqual(summary['row_count'], 2)
        self.assertEqual(summary['group_by']['status'], {'RUN': 1, 'EXIT': 1})
        self.assertTrue(envelope['summary_mode'])
        self.assertEqual(envelope['total'], 2)

    def test_summary_top_by_numeric_field(self):
        envelope = self.run_json('--envelope', '--summary', 'hosts')
        top_mem = envelope['data']['top']['mem']

        self.assertEqual(top_mem[0]['host'], 'cmp01')
        self.assertEqual(top_mem[0]['value'], 931.0)

    def test_missing_queue_returns_error(self):
        with tempfile.TemporaryDirectory() as root:
            (install_dir, fake_bin, _db_dir) = make_install_tree(root)
            env = cli_env(install_dir, fake_bin)

            with open(os.path.join(fake_bin, 'bqueues'), 'w', encoding='utf-8') as handle:
                handle.write('#!/bin/bash\n'
                             'if [[ "$*" == *"-l"* ]]; then\n'
                             '  case "$*" in\n'
                             '    *normal*) cat <<\'EOF\'\n'
                             + 'QUEUE: normal\n  USERS: all\n  HOSTS: cmp01 cmp02\n'
                             + 'EOF\n'
                             '    ;;\n'
                             '  esac\n'
                             '  exit 0\n'
                             'fi\n'
                             'cat <<\'EOF\'\n'
                             'QUEUE_NAME      PRIO STATUS          MAX\n'
                             'normal           30  Open:Active       -\n'
                             'EOF\n')

            os.chmod(os.path.join(fake_bin, 'bqueues'), 0o755)

            process = subprocess.run(
                [sys.executable, self.cli, '--envelope', 'queue', 'no_such_queue'],
                capture_output=True, text=True, encoding='utf-8', env=env, timeout=120)

            self.assertEqual(process.returncode, 1)
            envelope = json.loads(process.stdout)
            self.assertFalse(envelope['ok'])
            self.assertIn('not found', envelope['error'])

    def test_source_truncation_is_reported(self):
        envelope = self.run_json('--envelope', 'jobs', '--limit', '1')

        self.assertTrue(envelope['source_truncated'])
        self.assertTrue(envelope['truncated'])
        self.assertFalse(envelope['total_exact'])
        self.assertEqual(len(envelope['data']), 1)

    def test_compact_output_is_one_line(self):
        (returncode, stdout, _stderr) = self.run_cli('--envelope', '--compact', 'queues')

        self.assertEqual(returncode, 0)
        self.assertEqual(len(stdout.strip().splitlines()), 1)
        self.assertTrue(json.loads(stdout)['ok'])

    def test_error_envelope_exits_nonzero(self):
        envelope = self.run_json('--envelope', 'job', 'not-a-jobid', expected_rc=1)

        self.assertFalse(envelope['ok'])
        self.assertIn('error', envelope)
        self.assertNotIn('data', envelope)

    def test_job_mem_request_uses_normalized_rusage_mem(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location('bmonitor_cli_contract', self.cli)
        module = importlib.util.module_from_spec(spec)

        with mock.patch.dict(os.environ, {'LSFMONITOR_INSTALL_PATH': self.install_dir}):
            spec.loader.exec_module(module)

        self.assertEqual(module._job_mem_request_mb(
            {'rusage_mem': 3.9, 'requested_resources': 'rusage[mem=4000]'}), 3.9)
        self.assertIsNone(module._job_mem_request_mb({'rusage_mem': ''}))

    def test_missing_rule_file_is_reported(self):
        envelope = self.run_json('--envelope', 'job', '202', '--diagnose', 'pend')
        findings = envelope['data'].get('findings') or {}

        self.assertFalse(findings.get('matched'))
        self.assertIn('规则文件缺失', findings.get('note', ''))

    def test_diagnose_types_are_normalized(self):
        envelope = self.run_json('--envelope', 'job', '202', '--diagnose', 'pend')
        data = envelope['data']

        self.assertEqual(data['job_id'], 202)
        self.assertEqual(data['status'], 'PEND')
        self.assertEqual(data['queue_running'], 2)
        self.assertIsNone(data['queue_max_slots'])

    def test_diagnose_fail_has_no_derived_causes(self):
        # The OOM/run-limit heuristics moved into lsf_job_diagnosis; the CLI
        # must return only facts, not a second copy of the judgment
        envelope = self.run_json('--envelope', 'job', '201', '--diagnose', 'fail')
        data = envelope['data']

        self.assertNotIn('possible_causes', data)
        self.assertIn('exit_code', data)
        self.assertIn('term_signal', data)

    def test_host_memory_and_percent_are_numeric(self):
        envelope = self.run_json('--envelope', 'hosts')
        entry = envelope['data'][0]

        self.assertEqual(entry['host'], 'cmp01')
        self.assertEqual(entry['ut'], 5.0)
        self.assertEqual(entry['mem'], 931.0)
        self.assertEqual(entry['maxmem'], 16384.0)

    def test_db_jobs_contract(self):
        envelope = self.run_json('--envelope', 'db', 'jobs', '--days', '1')
        jobs = envelope['data']['jobs']

        self.assertEqual(len(jobs), 3)
        # Newest first: the latest finished job of the day leads the list
        self.assertEqual(jobs[0]['job_id'], 1003)
        self.assertRegex(jobs[0]['finished_time'], r'^\d{4}-10-26T18:20')
        self.assertEqual(jobs[0]['rusage_mem'], 3000.0)

    def test_db_jobs_source_truncation(self):
        envelope = self.run_json('--envelope', 'db', 'jobs', '--days', '1', '--limit', '1')

        self.assertTrue(envelope['source_truncated'])
        self.assertEqual(envelope['data']['count'], 1)

    def test_db_summary_excludes_identifiers(self):
        envelope = self.run_json('--envelope', '--summary', 'db', 'jobs', '--days', '1')
        metrics = envelope['data']['metrics']

        self.assertNotIn('job_id', metrics)
        self.assertIn('rusage_mem', metrics)

    def test_contract_does_not_require_pyqt_or_numpy(self):
        blocker_dir = os.path.join(self.root, 'blocker')
        os.makedirs(blocker_dir, exist_ok=True)

        with open(os.path.join(blocker_dir, 'sitecustomize.py'), 'w', encoding='utf-8') as handle:
            handle.write(
                'import sys\n'
                'class Blocker:\n'
                '    def find_spec(self, fullname, path=None, target=None):\n'
                '        if fullname.split(".")[0] in ("PyQt5", "numpy"):\n'
                '            raise ImportError("blocked for test: " + fullname)\n'
                '        return None\n'
                'sys.meta_path.insert(0, Blocker())\n')

        env = dict(self.env)
        env['PYTHONPATH'] = blocker_dir + os.pathsep + env.get('PYTHONPATH', '')

        process = subprocess.run(
            [sys.executable, self.cli, '--envelope', 'pending-reasons'],
            capture_output=True, text=True, encoding='utf-8', env=env, timeout=120)

        self.assertEqual(process.returncode, 0, msg=process.stderr[:800])
        self.assertTrue(json.loads(process.stdout)['ok'])


if __name__ == '__main__':
    unittest.main()
