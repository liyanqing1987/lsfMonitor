# -*- coding: utf-8 -*-
################################
# File Name   : test_mcp_cli_parity.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : End-to-end parity: every MCP tool must produce the same
#               envelope as the equivalent bmonitor_cli invocation.
################################

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from support import cli_env, make_install_tree, repo_path


CASES = {
    'cluster_info': {},
    'host_groups': {},
    'cluster_summary': {},
    'pending_reasons': {'top': 5},
    'jobs': {'status': 'RUN'},
    'job_detail': {'jobid': '101'},
    'job_diagnose': {'jobid': '202', 'issue': 'pend'},
    'job_history': {'jobid': '101'},
    'job_output': {'jobid': '101'},
    'hosts': {},
    'host_detail': {'host': 'cmp01'},
    'host_load': {'host': 'cmp01', 'days': 1},
    'queues': {},
    'queue_detail': {'queue': 'normal'},
    'users': {},
    'license': {'feature': 'PrimeTime'},
    'license_expires': {'feature': 'PrimeTime'},
    'license_usage': {'feature': 'PrimeTime'},
    'db_clusters': {},
    'db_job': {'jobid': '1001'},
    'db_jobs': {'days': 1, 'limit': 2},
    'db_efficiency': {'days': 1, 'top': 2},
    'db_wait_time': {'days': 1, 'top': 2},
    'db_commands': {'days': 1, 'top': 2},
    'db_job_mem': {'jobid': '1001', 'days': 1},
    'db_user': {'user': 'alice', 'days': 1},
    'db_queue': {'queue': 'normal', 'days': 1},
    'db_queue_hosts': {'queue': 'normal', 'days': 30},
    'db_group_hosts': {'group': 'pd', 'days': 30},
    'db_host_jobs': {'host': 'cmp01', 'days': 1},
    'db_host_util': {'host': 'cmp01', 'days': 1},
    'db_cluster_util': {'queue': 'normal', 'days': 1},
    'db_license_servers': {'feature': 'PrimeTime'},
    'db_license': {'feature': 'PrimeTime'},
    'db_license_usage': {'feature': 'PrimeTime', 'days': 1, 'limit': 2},
    'db_license_util': {'feature': 'PrimeTime', 'days': 1},
}

VOLATILE_KEYS = ('reported_at', 'collected_at', 'data_age_seconds')


def _write_db(path, statements):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)

    for sql in statements:
        conn.execute(sql)

    conn.commit()
    conn.close()


class McpCliParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = cls.temp_dir.name
        (cls.install_dir, cls.fake_bin, cls.db_dir) = make_install_tree(cls.root)
        cls.env = cli_env(cls.install_dir, cls.fake_bin, os.path.join(cls.root, 'home'))
        os.makedirs(os.path.join(cls.root, 'home'), exist_ok=True)

        os.makedirs(os.path.join(cls.install_dir, 'bin'), exist_ok=True)
        os.symlink(repo_path('bin', 'bmonitor_cli.py'),
                   os.path.join(cls.install_dir, 'bin', 'bmonitor_cli.py'))

        # bsub is needed by the live license path; execute the quoted lmstat
        with open(os.path.join(cls.fake_bin, 'bsub'), 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\nexec bash -c "${@: -1}"\n')

        os.chmod(os.path.join(cls.fake_bin, 'bsub'), 0o755)

        with open(os.path.join(cls.install_dir, 'config', 'license', 'LM_LICENSE_FILE'),
                  'w', encoding='utf-8') as handle:
            handle.write('27000@lic1\n')

        cls.mcp_path = repo_path('bin', 'bmonitor_mcp.py')
        spec = importlib.util.spec_from_file_location('mcp_parity', cls.mcp_path)
        cls.mcp_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mcp_mod)

        cls._create_sampling_dbs()

    @classmethod
    def _create_sampling_dbs(cls):
        now = int(time.time())
        sample_time = time.strftime('%Y%m%d_%H%M%S', time.localtime(now - 60))
        today = time.strftime('%Y%m%d', time.localtime(now))
        cluster_root = os.path.join(cls.db_dir, 'DEMO_CLUSTER')
        job_columns = ('job TEXT PRIMARY KEY, job_name TEXT, user TEXT, project TEXT,'
                       ' status TEXT, queue TEXT, command TEXT, submitted_time TEXT,'
                       ' started_time TEXT, finished_time TEXT, exit_code TEXT,'
                       ' rusage_mem TEXT, max_mem TEXT, avg_mem TEXT, cpu_time TEXT,'
                       ' idle_factor TEXT, mem TEXT, swap TEXT, pending_reasons TEXT,'
                       ' job_info TEXT')

        _write_db(os.path.join(cluster_root, 'job', today + '.db'), [
            f'CREATE TABLE job ({job_columns})',
            "INSERT INTO job VALUES ('1001','j1','alice','demo','DONE','normal','make',"
            "'Mon Oct 26 17:43:07','Mon Oct 26 17:43:07','Mon Oct 26 18:00:00','0',"
            "'1000','900','700','3600','0.5','500','10','','raw')",
            "INSERT INTO job VALUES ('1002','j2','bob','demo','EXIT','normal','make',"
            "'Mon Oct 26 17:43:07','Mon Oct 26 17:43:07','Mon Oct 26 18:00:00','2',"
            "'2000','1900','1700','3600','0.5','1500','10','','raw')",
        ])

        _write_db(os.path.join(cluster_root, 'job_data', '0_99999.db'), [
            'CREATE TABLE job_data (job_id TEXT, sample_second INTEGER, sample_time TEXT,'
            ' mem TEXT, idle_factor TEXT)',
            f"INSERT INTO job_data VALUES ('1001', {now - 120}, '{sample_time}', '500', '0.5')",
            f"INSERT INTO job_data VALUES ('1001', {now - 60}, '{sample_time}', '600', '0.6')",
        ])

        _write_db(os.path.join(cluster_root, 'user', today + '.db'), [
            'CREATE TABLE user_alice (job TEXT PRIMARY KEY, status TEXT, queue TEXT,'
            ' project TEXT, rusage_mem TEXT, max_mem TEXT)',
            "INSERT INTO user_alice VALUES ('1001','DONE','normal','demo','1000','900')",
        ])

        _write_db(os.path.join(cluster_root, 'queue.db'), [
            'CREATE TABLE queue_normal (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
            ' TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT)',
            f"INSERT INTO queue_normal VALUES ({now - 120}, '{sample_time}', '100','50','5','45','0')",
            f"INSERT INTO queue_normal VALUES ({now - 60}, '{sample_time}', '100','51','5','46','0')",
        ])

        _write_db(os.path.join(cluster_root, 'queue_host_mapping.db'), [
            'CREATE TABLE queue_normal (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
            ' hosts TEXT)',
            f"INSERT INTO queue_normal VALUES ({now - 86400}, '{sample_time}', 'cmp01 cmp02')",
        ])

        _write_db(os.path.join(cluster_root, 'group_host_mapping.db'), [
            'CREATE TABLE group_pd (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
            ' hosts TEXT)',
            f"INSERT INTO group_pd VALUES ({now - 86400}, '{sample_time}', 'cmp01 cmp02')",
        ])

        _write_db(os.path.join(cluster_root, 'host_dynamic.db'), [
            'CREATE TABLE host_cmp01 (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
            ' NJOBS TEXT, RUN TEXT, SSUSP TEXT, USUSP TEXT)',
            f"INSERT INTO host_cmp01 VALUES ({now - 120}, '{sample_time}', '2','2','0','0')",
            f"INSERT INTO host_cmp01 VALUES ({now - 60}, '{sample_time}', '2','2','0','0')",
        ])

        _write_db(os.path.join(cluster_root, 'host_load.db'), [
            'CREATE TABLE load_cmp01 (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
            ' ut TEXT, r15s TEXT, r1m TEXT, r15m TEXT, pg TEXT, ls TEXT, it TEXT, io TEXT,'
            ' tmp TEXT, swp TEXT, mem TEXT)',
            f"INSERT INTO load_cmp01 VALUES ({now - 120}, '{sample_time}', '5%','0.1','0.2','0.1','0.0','0','10','0','10G','1G','931_m')",
            f"INSERT INTO load_cmp01 VALUES ({now - 60}, '{sample_time}', '6%','0.1','0.2','0.1','0.0','0','10','0','10G','1G','900_m')",
        ])

        _write_db(os.path.join(cluster_root, 'utilization.db'), [
            'CREATE TABLE utilization_cmp01 (sample_second INTEGER PRIMARY KEY,'
            ' sample_time TEXT, slot TEXT, cpu TEXT, mem TEXT)',
            f"INSERT INTO utilization_cmp01 VALUES ({now - 120}, '{sample_time}', '50','40','30')",
            f"INSERT INTO utilization_cmp01 VALUES ({now - 60}, '{sample_time}', '55','45','35')",
        ])

        _write_db(os.path.join(cluster_root, 'utilization_day.db'), [
            'CREATE TABLE utilization_cmp01 (sample_date TEXT PRIMARY KEY, slot TEXT,'
            ' cpu TEXT, mem TEXT)',
            f"INSERT INTO utilization_cmp01 VALUES ('{today}', '50','40','30')",
        ])

        license_root = os.path.join(cls.install_dir, 'db', 'license', 'license_server',
                                    '27000@lic1', 'snpslmd')
        usage_columns = ('id INTEGER PRIMARY KEY AUTOINCREMENT, sample_second INTEGER,'
                         ' sample_time TEXT, server TEXT, vendor TEXT, feature TEXT,'
                         ' user TEXT, submit_host TEXT, execute_host TEXT, num TEXT,'
                         ' version TEXT, start_second INTEGER, start_time TEXT')

        _write_db(os.path.join(license_root, 'usage.db'), [
            f'CREATE TABLE PrimeTime ({usage_columns})',
            f"INSERT INTO PrimeTime VALUES (NULL, {now - 60}, '{sample_time}', '27000@lic1',"
            " 'snpslmd', 'PrimeTime', 'alice', 'cmp01', 'cmp01', '1', 'v2023.03',"
            f" {now - 3600}, 'Mon 10/27 10:00')",
        ])

        _write_db(os.path.join(license_root, 'utilization.db'), [
            'CREATE TABLE PrimeTime (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
            ' issued TEXT, in_use INTEGER, utilization TEXT)',
            f"INSERT INTO PrimeTime VALUES ({now - 60}, '{sample_time}', '10', 1, '10')",
        ])

        _write_db(os.path.join(license_root, 'utilization_day.db'), [
            'CREATE TABLE PrimeTime (sample_date TEXT PRIMARY KEY, issued TEXT,'
            ' in_use INTEGER, utilization TEXT)',
            f"INSERT INTO PrimeTime VALUES ('{today}', '10', 1, '10')",
        ])

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def run_cli(self, argv):
        return subprocess.run([sys.executable, repo_path('bin', 'bmonitor_cli.py')] + argv,
                              capture_output=True, text=True, encoding='utf-8',
                              env=self.env, timeout=180)

    def run_mcp(self, name, arguments):
        message = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                   'params': {'name': name, 'arguments': dict(arguments)}}
        process = subprocess.run([sys.executable, self.mcp_path],
                                 input=json.dumps(message) + '\n',
                                 capture_output=True, text=True, encoding='utf-8',
                                 env=self.env, timeout=180)
        response = json.loads(process.stdout.splitlines()[0])['result']

        return json.loads(response['content'][0]['text']), response['isError']

    def test_every_tool_matches_cli(self):
        mismatches = []

        for name, arguments in CASES.items():
            tool = self.mcp_mod.TOOL_MAP[name]
            page_size = tool.get('page_size', self.mcp_mod.DEFAULT_PAGE_SIZE)
            budget_bytes = tool.get('budget_bytes', self.mcp_mod.DEFAULT_BUDGET_BYTES)
            summary = tool.get('default_summary', False)

            (argv, error) = self.mcp_mod._build_argv(
                tool, dict(arguments), page_size, budget_bytes, summary)
            self.assertEqual(error, '', msg=f'{name}: {error}')

            process = self.run_cli(argv)
            cli_envelope = json.loads(process.stdout)
            mcp_envelope, mcp_is_error = self.run_mcp(name, arguments)

            for envelope in (cli_envelope, mcp_envelope):
                for key in VOLATILE_KEYS:
                    envelope.pop(key, None)

            ok = cli_envelope == mcp_envelope

            if not ok:
                mismatches.append({
                    'tool': name,
                    'cli_ok': cli_envelope.get('ok'),
                    'mcp_ok': mcp_envelope.get('ok'),
                    'cli_error': cli_envelope.get('error'),
                    'mcp_error': mcp_envelope.get('error'),
                    'returned': (cli_envelope.get('returned'), mcp_envelope.get('returned')),
                    'total': (cli_envelope.get('total'), mcp_envelope.get('total')),
                })

            self.assertEqual(bool(process.returncode), bool(mcp_is_error),
                             msg=f'{name}: exit-code/isError mismatch')

        self.assertEqual(mismatches, [], msg=json.dumps(mismatches, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    unittest.main()
