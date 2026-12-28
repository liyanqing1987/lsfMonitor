# -*- coding: utf-8 -*-
################################
# File Name   : test_bsample_cleanup.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : bsample cleanup paths: date dirs, job_data shards and single-
#               file dbs.
################################

import datetime
import importlib.util
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

BSAMPLE_PATH = os.path.join(REPO_ROOT, 'bin', 'bsample.py')


def load_bsample(install_dir):
    """Import bin/bsample.py against a throwaway install tree."""

    os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir

    if install_dir not in sys.path:
        sys.path.insert(0, install_dir)

    spec = importlib.util.spec_from_file_location('bsample_under_test', BSAMPLE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class BsampleCleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.install_dir = os.path.join(cls.temp_dir.name, 'install')
        config_dir = os.path.join(cls.install_dir, 'config')
        os.makedirs(config_dir)

        with open(os.path.join(config_dir, 'config_lsf.py'), 'w', encoding='utf-8') as handle:
            handle.write('db_path = ""\ncleanup_expire_days = {}\n')

        with open(os.path.join(config_dir, 'config_ai.py'), 'w', encoding='utf-8') as handle:
            handle.write('')

        cls.module = load_bsample(cls.install_dir)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

        if cls.env_backup is not None:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup
        else:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)

    def setUp(self):
        self.work_dir = tempfile.mkdtemp(dir=self.temp_dir.name)
        self.warnings = []

        def collect(message, *args, **kwargs):
            if kwargs.get('level') == 'Warning':
                self.warnings.append(str(message))

        self.bprint_patch = mock.patch.object(
            self.module.common, 'bprint', side_effect=collect)
        self.bprint_patch.start()

    def tearDown(self):
        self.bprint_patch.stop()

    def make_sampler(self, **overrides):
        sampler = object.__new__(self.module.Sampling)
        now = int(time.time())

        sampler.sample_second = now
        sampler.sample_time = datetime.datetime.fromtimestamp(now).strftime('%Y%m%d_%H%M%S')
        sampler.db_path = self.work_dir
        sampler.job_db_path = os.path.join(self.work_dir, 'job')
        sampler.job_data_db_path = os.path.join(self.work_dir, 'job_data')
        sampler.user_db_path = os.path.join(self.work_dir, 'user')
        sampler.cleanup_expire_days = {
            'job': 30, 'job_data': 30, 'user': 30,
            'host_load': 1, 'utilization_day': 1,
        }
        sampler.tool = 'LSF'

        for key, value in overrides.items():
            setattr(sampler, key, value)

        return sampler

    def test_cleanup_date_dir_removes_only_expired_dates(self):
        sampler = self.make_sampler()
        os.makedirs(sampler.job_db_path)
        today = datetime.datetime.today()

        names = {
            'expired': (today - datetime.timedelta(days=31)).strftime('%Y%m%d') + '.db',
            'boundary': (today - datetime.timedelta(days=30)).strftime('%Y%m%d') + '.db',
            'fresh': (today - datetime.timedelta(days=29)).strftime('%Y%m%d') + '.db',
        }

        for name in names.values():
            open(os.path.join(sampler.job_db_path, name), 'w').close()

        invalid_name = 'not_a_date.db'
        other_name = 'README.txt'
        open(os.path.join(sampler.job_db_path, invalid_name), 'w').close()
        open(os.path.join(sampler.job_db_path, other_name), 'w').close()

        sampler._cleanup_date_dir(sampler.job_db_path, 'job')

        self.assertFalse(os.path.exists(os.path.join(sampler.job_db_path, names['expired'])))
        self.assertTrue(os.path.exists(os.path.join(sampler.job_db_path, names['boundary'])))
        self.assertTrue(os.path.exists(os.path.join(sampler.job_db_path, names['fresh'])))
        self.assertTrue(os.path.exists(os.path.join(sampler.job_db_path, invalid_name)))
        self.assertTrue(os.path.exists(os.path.join(sampler.job_db_path, other_name)))

    def test_cleanup_job_data_db_removes_only_old_rows(self):
        sampler = self.make_sampler()
        os.makedirs(sampler.job_data_db_path)
        db_file = os.path.join(sampler.job_data_db_path, '0_99999.db')

        now = int(time.time())
        old_second = now - 31 * 86400
        connection = sqlite3.connect(db_file)
        connection.execute(
            'CREATE TABLE job_data (job_id TEXT, sample_second INTEGER,'
            ' sample_time TEXT, mem TEXT, idle_factor TEXT)')
        connection.execute("INSERT INTO job_data VALUES ('old', ?, '', '1', '0')",
                           (old_second,))
        connection.execute("INSERT INTO job_data VALUES ('new', ?, '', '2', '0')",
                           (now,))
        connection.commit()
        connection.close()

        sampler._cleanup_job_data_db()

        connection = sqlite3.connect(db_file)
        job_ids = [row[0] for row in connection.execute('SELECT job_id FROM job_data')]
        connection.close()

        self.assertEqual(job_ids, ['new'])

    def test_cleanup_job_data_removes_empty_db_file(self):
        sampler = self.make_sampler()
        os.makedirs(sampler.job_data_db_path)
        db_file = os.path.join(sampler.job_data_db_path, '0_99999.db')

        old_second = int(time.time()) - 31 * 86400
        connection = sqlite3.connect(db_file)
        connection.execute(
            'CREATE TABLE job_data (job_id TEXT, sample_second INTEGER,'
            ' sample_time TEXT, mem TEXT, idle_factor TEXT)')
        connection.execute("INSERT INTO job_data VALUES ('old', ?, '', '1', '0')",
                           (old_second,))
        connection.commit()
        connection.close()

        sampler._cleanup_job_data_db()

        self.assertFalse(os.path.exists(db_file))

    def test_cleanup_single_db_files_uses_correct_time_column(self):
        sampler = self.make_sampler()

        now = int(time.time())
        old_second = now - 2 * 86400

        load_db = os.path.join(sampler.db_path, 'host_load.db')
        connection = sqlite3.connect(load_db)
        connection.execute(
            'CREATE TABLE load_h1 (sample_second INTEGER PRIMARY KEY,'
            ' sample_time TEXT, ut TEXT, tmp TEXT, swp TEXT, mem TEXT)')
        connection.execute("INSERT INTO load_h1 VALUES (?, '', '1%', '0', '0', '0')",
                           (old_second,))
        connection.execute("INSERT INTO load_h1 VALUES (?, '', '2%', '0', '0', '0')",
                           (now,))
        connection.commit()
        connection.close()

        today = datetime.datetime.today()
        util_db = os.path.join(sampler.db_path, 'utilization_day.db')
        connection = sqlite3.connect(util_db)
        connection.execute(
            'CREATE TABLE utilization_day (sample_second INTEGER PRIMARY KEY,'
            ' sample_date TEXT, slot REAL, cpu REAL, mem REAL)')
        connection.execute(
            "INSERT INTO utilization_day VALUES (?, ?, 10.0, 20.0, 30.0)",
            (old_second, (today - datetime.timedelta(days=2)).strftime('%Y%m%d')))
        connection.execute(
            "INSERT INTO utilization_day VALUES (?, ?, 40.0, 50.0, 60.0)",
            (now, today.strftime('%Y%m%d')))
        connection.commit()
        connection.close()

        sampler._cleanup_single_db_files()

        connection = sqlite3.connect(load_db)
        load_seconds = [row[0] for row in connection.execute('SELECT sample_second FROM load_h1')]
        connection.close()
        self.assertEqual(load_seconds, [now])

        connection = sqlite3.connect(util_db)
        util_dates = [row[0] for row in connection.execute('SELECT sample_date FROM utilization_day')]
        connection.close()
        self.assertEqual(util_dates, [today.strftime('%Y%m%d')])

    def test_read_only_db_file_warns_without_raising(self):
        sampler = self.make_sampler()
        load_db = os.path.join(sampler.db_path, 'host_load.db')

        connection = sqlite3.connect(load_db)
        connection.execute(
            'CREATE TABLE load_h1 (sample_second INTEGER PRIMARY KEY,'
            ' sample_time TEXT, ut TEXT, tmp TEXT, swp TEXT, mem TEXT)')
        connection.execute("INSERT INTO load_h1 VALUES (1, '', '1%', '0', '0', '0')")
        connection.commit()
        connection.close()
        os.chmod(load_db, 0o444)

        try:
            sampler._cleanup_single_db_files()
        finally:
            os.chmod(load_db, 0o644)

        self.assertTrue(any('Failed on cleaning up' in message for message in self.warnings))

    def test_read_only_date_dir_warns_without_raising(self):
        sampler = self.make_sampler(cleanup_expire_days={'job': 30})
        os.makedirs(sampler.job_db_path)

        expired = (datetime.datetime.today() - datetime.timedelta(days=31)).strftime('%Y%m%d')
        db_file = os.path.join(sampler.job_db_path, expired + '.db')
        open(db_file, 'w').close()
        os.chmod(sampler.job_db_path, 0o555)

        try:
            sampler._cleanup_date_dir(sampler.job_db_path, 'job')
        finally:
            os.chmod(sampler.job_db_path, 0o755)

        self.assertTrue(os.path.exists(db_file))
        self.assertTrue(any('Failed on removing' in message for message in self.warnings))


if __name__ == '__main__':
    unittest.main()
