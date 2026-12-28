# -*- coding: utf-8 -*-
################################
# File Name   : test_common_license.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : License command-construction and usage-table sync tests.
################################

import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import json
import time
import unittest

from support import cli_env, make_install_tree, repo_path

from common import common_license
from common import common_sqlite3

LMSTAT = os.path.join(tempfile.gettempdir(), 'lmstat')


class LicenseCommandTests(unittest.TestCase):
    def test_plain_command(self):
        info = common_license.GetLicenseInfo(lmstat_path='lmstat', bsub_command='')
        self.assertEqual(info.get_lmstat_command(), 'lmstat -a -i')

    def test_server_and_feature(self):
        info = common_license.GetLicenseInfo(
            lmstat_path=LMSTAT, bsub_command='', specified_feature='vcs')
        self.assertEqual(info.get_lmstat_command('5280@lic01'),
                         f'{LMSTAT} -a -i -c 5280@lic01 vcs')

    def test_bsub_wrapper(self):
        info = common_license.GetLicenseInfo(
            lmstat_path='lmstat', bsub_command='bsub -q normal -Is')
        self.assertEqual(info.get_lmstat_command(),
                         'bsub -q normal -Is "lmstat -a -i"')


class UsageSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_file = os.path.join(self.temp_dir.name, 'usage.db')
        self.table = 'VCS-Base-Runtime-Pkg'
        self.conn = sqlite3.connect(self.db_file)
        self.conn.execute(
            f'CREATE TABLE "{self.table}" (id INTEGER PRIMARY KEY AUTOINCREMENT,'
            ' sample_second INTEGER, sample_time TEXT, server TEXT, vendor TEXT,'
            ' feature TEXT, user TEXT, submit_host TEXT, execute_host TEXT, num TEXT,'
            ' version TEXT, start_second INTEGER, start_time TEXT)')
        self.conn.execute(
            f'INSERT INTO "{self.table}" (sample_second, sample_time, server, vendor, feature,'
            ' user, submit_host, execute_host, num, version, start_second, start_time)'
            ' VALUES (100, "old", "5280@lic01", "snpslmd", "VCS-Base-Runtime-Pkg",'
            ' "alice", "N/A", "host1", "1", "v1", 0, "Mon 10/27 10:00")')
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.temp_dir.cleanup()

    def test_updates_existing_and_inserts_new(self):
        usage_list = [
            {'user': 'alice', 'submit_host': 'N/A', 'execute_host': 'host1', 'license_num': '1',
             'version': 'v1', 'start_time': 'Mon 10/27 10:00'},
            {'user': 'bob', 'submit_host': 'N/A', 'execute_host': 'host2', 'license_num': '2',
             'version': 'v1', 'start_time': 'Tue 10/28 11:00'},
        ]

        (updated, inserted) = common_license.sync_usage_rows(
            self.conn, self.table, '5280@lic01', 'snpslmd', 'VCS-Base-Runtime-Pkg',
            usage_list, 200, '20261104_000000')
        self.conn.commit()

        self.assertEqual((updated, inserted), (1, 1))
        rows = self.conn.execute(f'SELECT user, sample_second, sample_time FROM "{self.table}" ORDER BY id').fetchall()
        self.assertEqual(rows[0], ('alice', 200, '20261104_000000'))
        self.assertEqual(rows[1][0], 'bob')
        self.assertEqual(len(rows), 2)

        # Both checkouts now exist: a second run must update, not duplicate
        (updated, inserted) = common_license.sync_usage_rows(
            self.conn, self.table, '5280@lic01', 'snpslmd', 'VCS-Base-Runtime-Pkg',
            usage_list, 300, '20261104_001000')
        self.conn.commit()

        self.assertEqual((updated, inserted), (2, 0))
        self.assertEqual(self.conn.execute(f'SELECT COUNT(*) FROM "{self.table}"').fetchone()[0], 2)

    def test_start_time_chunking(self):
        # >400 distinct start_times exercises the IN(...) chunk loop
        usage_list = [{'user': f'u{i}', 'submit_host': 'N/A', 'execute_host': 'h', 'license_num': '1',
                       'version': 'v1', 'start_time': f'Mon 10/27 {8 + i // 60:02d}:{i % 60:02d}'}
                      for i in range(450)]

        (updated, inserted) = common_license.sync_usage_rows(
            self.conn, self.table, '5280@lic01', 'snpslmd', 'VCS-Base-Runtime-Pkg',
            usage_list, 400, '20261104_010000')
        self.conn.commit()

        self.assertEqual(updated, 0)
        self.assertEqual(inserted, 450)

    def test_update_matches_across_chunks(self):
        # A pre-existing row whose start_time sorts into the FIRST chunk must
        # still be matched by a later chunk's lookup: existing_ids accumulates
        # across chunks instead of being rebuilt per chunk (if it were rebuilt,
        # the last chunk's empty-of-stale view would re-insert the stale row)
        stale = {'user': 'stale', 'submit_host': 'N/A', 'execute_host': 'h', 'license_num': '1',
                 'version': 'v1', 'start_time': 'Mon 10/27 07:59'}
        common_license.sync_usage_rows(
            self.conn, self.table, '5280@lic01', 'snpslmd', 'VCS-Base-Runtime-Pkg',
            [stale], 100, '20261104_010000')
        self.conn.commit()

        usage_list = [{'user': f'u{i}', 'submit_host': 'N/A', 'execute_host': 'h', 'license_num': '1',
                       'version': 'v1', 'start_time': f'Mon 10/27 {8 + i // 60:02d}:{i % 60:02d}'}
                      for i in range(449)]
        usage_list.append(stale)

        (updated, inserted) = common_license.sync_usage_rows(
            self.conn, self.table, '5280@lic01', 'snpslmd', 'VCS-Base-Runtime-Pkg',
            usage_list, 400, '20261104_020000')
        self.conn.commit()

        self.assertEqual(updated, 1)
        self.assertEqual(inserted, 449)


class SampleUsageSyncFailureTests(unittest.TestCase):
    """F193: one failing feature must not lose the whole vendor db write."""

    def _make_install_tree(self):
        install = tempfile.mkdtemp(prefix='f193_')
        os.makedirs(os.path.join(install, 'config'))
        db_root = os.path.join(install, 'db', 'license_server', 'srvA', 'vendA')

        with open(os.path.join(install, 'config', 'config_license.py'), 'w', encoding='utf-8') as handle:
            handle.write(f'db_path = "{os.path.join(install, "db")}"\n')

        return install, db_root

    def _load_license_sample(self, install):
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'bin', 'license_sample.py')

        # Keep the env/sys.path/home changes local to this test so nothing
        # leaks into other tests in the same process (and the ~/.lsfMonitor
        # config overlay cannot override the temp install tree's db_path)
        saved_env = os.environ.get('LSFMONITOR_INSTALL_PATH')
        saved_path = list(sys.path)
        saved_home = os.environ.get('HOME')
        fake_home = tempfile.mkdtemp(prefix='f193_home_')
        self.addCleanup(shutil.rmtree, fake_home, ignore_errors=True)
        self.addCleanup(self._restore, saved_env, saved_path, saved_home)

        os.environ['LSFMONITOR_INSTALL_PATH'] = install
        os.environ['HOME'] = fake_home

        spec = importlib.util.spec_from_file_location('f193_license_sample', script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        return module

    @staticmethod
    def _restore(saved_env, saved_path, saved_home):
        if saved_env is None:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
        else:
            os.environ['LSFMONITOR_INSTALL_PATH'] = saved_env

        if saved_home is None:
            os.environ.pop('HOME', None)
        else:
            os.environ['HOME'] = saved_home

        sys.path[:] = saved_path

    def test_failing_feature_skipped_and_rest_committed(self):
        install, db_root = self._make_install_tree()
        self.addCleanup(shutil.rmtree, install, ignore_errors=True)

        def _usage(user, start_time='Mon 11/04 10:00'):
            return {'user': user, 'submit_host': 'N/A', 'execute_host': 'h', 'license_num': '1',
                    'version': 'v1', 'start_time': start_time}

        module = self._load_license_sample(install)
        sampling = module.Sampling.__new__(module.Sampling)
        sampling.cluster = ''
        sampling.sample_second = 500
        sampling.sample_time = '20261104_120000'
        sampling.create_db_path = lambda db_path: os.makedirs(db_path, exist_ok=True)
        sampling.license_dic = {
            'srvA': {'vendor_daemon': {'vendA': {'feature': {
                'goodFeature': {'in_use_info': [_usage('alice')]},
                'badFeature': {'in_use_info': [_usage('bob')]},
            }}}},
        }

        # Pre-create both tables so both features take the sync branch
        usage_db = os.path.join(db_root, 'usage.db')
        os.makedirs(db_root, exist_ok=True)
        conn = sqlite3.connect(usage_db)

        for table in ('goodFeature', 'badFeature'):
            conn.execute(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY AUTOINCREMENT, sample_second INTEGER, sample_time TEXT, server TEXT, vendor TEXT, feature TEXT, user TEXT, submit_host TEXT, execute_host TEXT, num TEXT, version TEXT, start_second INTEGER, start_time TEXT)')

        conn.commit()
        conn.close()

        real_sync = module.common_license.sync_usage_rows

        def flaky_sync(db_conn, table_name, *args, **kwargs):
            if table_name == 'badFeature':
                raise RuntimeError('simulated sqlite failure')

            return real_sync(db_conn, table_name, *args, **kwargs)

        module.common_license.sync_usage_rows = flaky_sync
        self.addCleanup(setattr, module.common_license, 'sync_usage_rows', real_sync)
        sampling.sample_usage_info()

        conn = sqlite3.connect(usage_db)
        rows = conn.execute('SELECT "user", sample_second FROM "goodFeature"').fetchall()
        conn.close()

        self.assertEqual(rows, [('alice', 500)], 'the healthy feature must still be committed')

    def test_existing_table_without_indexes_is_healed_during_sampling(self):
        install, db_root = self._make_install_tree()
        self.addCleanup(shutil.rmtree, install, ignore_errors=True)

        module = self._load_license_sample(install)
        sampling = module.Sampling.__new__(module.Sampling)
        sampling.cluster = ''
        sampling.sample_second = 500
        sampling.sample_time = '20261104_120000'
        sampling.create_db_path = lambda db_path: os.makedirs(db_path, exist_ok=True)
        sampling.license_dic = {
            'srvA': {'vendor_daemon': {'vendA': {'feature': {
                'legacyFeature': {'in_use_info': [{'user': 'alice', 'submit_host': 'N/A', 'execute_host': 'h',
                                                   'license_num': '1', 'version': 'v1', 'start_time': 'Mon 11/04 10:00'}]},
            }}}},
        }

        # A legacy db: the table exists but carries neither license index
        usage_db = os.path.join(db_root, 'usage.db')
        os.makedirs(db_root, exist_ok=True)
        conn = sqlite3.connect(usage_db)
        conn.execute('CREATE TABLE "legacyFeature" (id INTEGER PRIMARY KEY AUTOINCREMENT, sample_second INTEGER, sample_time TEXT, server TEXT, vendor TEXT, feature TEXT, user TEXT, submit_host TEXT, execute_host TEXT, num TEXT, version TEXT, start_second INTEGER, start_time TEXT)')
        conn.commit()
        conn.close()

        sampling.sample_usage_info()

        conn = sqlite3.connect(usage_db)

        try:
            index_name_set = {row[1] for row in conn.execute('PRAGMA index_list("legacyFeature")')}
            plan_list = [row[3] for row in conn.execute('EXPLAIN QUERY PLAN SELECT * FROM "legacyFeature" WHERE start_time IN (?)', ('Mon 11/04 10:00',))]
            row_num = conn.execute('SELECT COUNT(*) FROM "legacyFeature"').fetchone()[0]
        finally:
            conn.close()

        self.assertIn(common_sqlite3.sql_index_name('legacyFeature', 'sample_second', 'idx_license'), index_name_set)
        self.assertIn(common_sqlite3.sql_index_name('legacyFeature', 'start_time', 'idx_license_time'), index_name_set)
        self.assertTrue(any('USING INDEX' in plan for plan in plan_list), plan_list)
        self.assertEqual(row_num, 1, 'sampling must still write rows after healing')

    def test_index_heal_limit_is_not_read_from_config(self):
        install, db_root = self._make_install_tree()
        self.addCleanup(shutil.rmtree, install, ignore_errors=True)

        # A stale key in an upgraded config must not change the built-in cap
        with open(os.path.join(install, 'config', 'config_license.py'), 'a', encoding='utf-8') as handle:
            handle.write('\nindex_heal_limit = 7\n')

        module = self._load_license_sample(install)

        self.assertFalse(hasattr(module.Sampling, 'index_heal_limit'))
        self.assertEqual(module.INDEX_HEAL_LIMIT, 50)


class LicenseServerValidationTests(unittest.TestCase):
    def test_malicious_server_tokens_are_rejected(self):
        for token in ('27000@host$(touch /tmp/x)', '27000@host;id',
                      '27000@host`id`', '27000@host";id;#', 'not-a-server'):
            self.assertFalse(common_license.valid_license_server(token), token)

    def test_plain_servers_are_accepted(self):
        for token in ('1717@ic-lic3', '27000@host1.example.com', '1234@10.1.2.3'):
            self.assertTrue(common_license.valid_license_server(token), token)

    def test_colon_separated_servers_are_split(self):
        text = 'setenv LM_LICENSE_FILE 27020@ic-lic7:27020@ic-lic9:5055@ic-lic2'

        self.assertEqual(common_license.extract_license_servers(text),
                         ['27020@ic-lic7', '27020@ic-lic9', '5055@ic-lic2'])

    def test_extraction_stops_at_injection_payload(self):
        tokens = common_license.extract_license_servers('27000@host$(touch /tmp/x)')

        self.assertEqual(tokens, ['27000@host'])
        self.assertFalse(any('$' in token for token in tokens))

    def test_lmstat_command_drops_invalid_server(self):
        info = common_license.GetLicenseInfo.__new__(common_license.GetLicenseInfo)
        info.lmstat_path = 'lmstat'
        info.specified_feature = ''
        info.bsub_command = ''
        command = info.get_lmstat_command('27000@h"; touch /tmp/x; echo "')

        self.assertNotIn('touch', command)
        self.assertIn('-a -i', command)

    def test_lmstat_command_keeps_valid_server(self):
        info = common_license.GetLicenseInfo.__new__(common_license.GetLicenseInfo)
        info.lmstat_path = 'lmstat'
        info.specified_feature = ''
        info.bsub_command = ''
        command = info.get_lmstat_command('27000@host1.example.com')

        self.assertIn('-c 27000@host1.example.com', command)


class LicenseStaleUsageTests(unittest.TestCase):
    """F1071: a stale usage sample must not override the fresher utilization value.

    The sampler only writes usage rows for features that are still in use, so a
    fully released feature keeps its LAST usage sample forever; using that
    sample's sum as in_use (the F1022 fix) reports the old occupancy even
    though utilization.db has fresher rows showing in_use=0.
    """

    def _build_dbs(self, vendor_dir, util_second, util_in_use, usage_second, usage_rows):
        util_conn = sqlite3.connect(os.path.join(vendor_dir, 'utilization.db'))
        util_conn.execute("CREATE TABLE 'Feat1' (sample_second INTEGER, sample_time TEXT,"
                          " issued INTEGER, in_use INTEGER)")
        util_conn.execute("INSERT INTO 'Feat1' VALUES (?, 't', 100, ?)", (util_second, util_in_use))
        util_conn.commit()
        util_conn.close()

        usage_conn = sqlite3.connect(os.path.join(vendor_dir, 'usage.db'))
        usage_conn.execute("CREATE TABLE 'Feat1' (sample_second INTEGER, user TEXT, num INTEGER,"
                           " version TEXT, start_time TEXT)")

        for (user, num) in usage_rows:
            usage_conn.execute("INSERT INTO 'Feat1' VALUES (?, ?, ?, 'v1', 't')",
                               (usage_second, user, num))

        usage_conn.commit()
        usage_conn.close()

    @staticmethod
    def _db_license(install_dir, fake_bin, root):
        result = subprocess.run(
            [sys.executable, repo_path('bin', 'bmonitor_cli.py'), 'db', 'license',
             '--feature', 'Feat1'],
            cwd=root, env=cli_env(install_dir, fake_bin), capture_output=True,
            text=True, timeout=90)

        return json.loads(result.stdout)[0]

    def test_stale_usage_falls_back_to_utilization(self):
        with tempfile.TemporaryDirectory() as root:
            (install_dir, fake_bin, _db_dir) = make_install_tree(root)

            # Feature released one hour ago: utilization has a fresh row with
            # in_use=0, usage.db's newest sample is 7 days old with 30 in use
            vendor_dir = os.path.join(install_dir, 'db', 'license', 'license_server', 'srv1', 'v1')
            os.makedirs(vendor_dir, exist_ok=True)
            now = int(time.time())
            self._build_dbs(vendor_dir, now - 3600, 0, now - 7 * 86400,
                            [('alice', 20), ('bob', 10)])

            entry = self._db_license(install_dir, fake_bin, root)

            self.assertEqual(entry['in_use'], 0)
            self.assertEqual(entry['available'], 100)
            # A stale sample must drop the user list too, not only the sum:
            # in_use=0 with a non-empty user list is self-contradictory
            self.assertEqual(entry['users'], [])

    def test_fresh_usage_sum_still_wins(self):
        with tempfile.TemporaryDirectory() as root:
            (install_dir, fake_bin, _db_dir) = make_install_tree(root)

            # Same sampling cycle: the usage sum keeps the user list and
            # in_use consistent (the original F1022 goal)
            vendor_dir = os.path.join(install_dir, 'db', 'license', 'license_server', 'srv1', 'v1')
            os.makedirs(vendor_dir, exist_ok=True)
            now = int(time.time())
            self._build_dbs(vendor_dir, now - 60, 5, now - 60,
                            [('alice', 20), ('bob', 30)])

            entry = self._db_license(install_dir, fake_bin, root)

            self.assertEqual(entry['in_use'], 50)
            self.assertEqual(entry['available'], 50)
            self.assertEqual(sum(u['num'] for u in entry['users']), 50)


if __name__ == '__main__':
    unittest.main()
