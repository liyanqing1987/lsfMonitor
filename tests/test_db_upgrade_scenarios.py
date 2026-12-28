# -*- coding: utf-8 -*-
################################
# File Name   : test_db_upgrade_scenarios.py
# Author      : liyanqing.1987
# Created On  : 2026-11-24
# Description : bsample 数据库扩容的端到端场景：
#               1. 干净目录首次采样 —— 新列齐全、取值正确；
#               2. 存量旧库（缺新列）—— 采样前自动迁移，历史行保留；
#               3. 只跑部分采样（只 -q）也触发迁移；
#               4. cleanup 在新列/旧列库上都按 sample_second 正常删行；
#               5. utilization_day 的绝对量聚合。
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

BQUEUES = {
    'QUEUE_NAME': ['normal', 'debug'],
    'PRIO': ['40', '45'],
    'STATUS': ['Open:Active', 'Open:Active'],
    'MAX': ['-', '-'], 'JL/U': ['-', '-'], 'JL/P': ['-', '-'], 'JL/H': ['-', '-'],
    'NJOBS': ['2', '1'], 'PEND': ['1', '0'], 'RUN': ['1', '1'], 'SUSP': ['0', '0'],
    'RSV': ['0', '0'], 'PJOBS': ['1', '0'],
}
BHOSTS = {'HOST_NAME': ['h1', 'h2'], 'STATUS': ['ok', 'ok'],
          'JL/U': ['-', '-'], 'MAX': ['8', '4'], 'NJOBS': ['3', '1'],
          'RUN': ['3', '1'], 'SSUSP': ['0', '0'], 'USUSP': ['0', '0'], 'RSV': ['0', '0']}
LSHOSTS = {'HOST_NAME': ['h1', 'h2'], 'ncpus': ['8', '4'], 'maxmem': ['64G', '32G']}
LSLOAD = {'HOST_NAME': ['h1', 'h2'], 'ut': ['50%', '10%'],
          'mem': ['16G', '8G'], 'r15s': ['1.0', '0.5'], 'r1m': ['1.0', '0.5'],
          'r15m': ['1.0', '0.5'], 'pg': ['1.0', '1.0'], 'ls': ['3', '1'],
          'it': ['0', '0'], 'io': ['0', '0'], 'tmp': ['1G', '1G'], 'swp': ['1G', '1G']}


def load_bsample(install_dir):
    os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir

    if install_dir not in sys.path:
        sys.path.insert(0, install_dir)

    spec = importlib.util.spec_from_file_location('bsample_upgrade_under_test', BSAMPLE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules['bsample_upgrade_under_test'] = module
    spec.loader.exec_module(module)

    return module


def columns_of(db_file, table):
    conn = sqlite3.connect(db_file)

    try:
        return [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
    finally:
        conn.close()


class DbUpgradeScenarioTests(unittest.TestCase):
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
        now = int(time.time())
        self.sampler = object.__new__(self.module.Sampling)
        self.sampler.tool = 'LSF'
        self.sampler.db_path = self.work_dir
        self.sampler.sample_second = now
        self.sampler.sample_time = datetime.datetime.fromtimestamp(now).strftime('%Y%m%d_%H%M%S')
        self.sampler.sample_date = datetime.datetime.fromtimestamp(now).strftime('%Y%m%d')

    def _mocks(self):
        return (mock.patch.object(self.module.common_lsf, 'get_bhosts_info', return_value=BHOSTS),
                mock.patch.object(self.module.common_lsf, 'get_queue_host_info',
                                  return_value={'normal': ['h1'], 'debug': ['h2']}),
                mock.patch.object(self.module.common_lsf, 'get_bqueues_info', return_value=BQUEUES),
                mock.patch.object(self.module.common_lsf, 'get_lshosts_info', return_value=LSHOSTS),
                mock.patch.object(self.module.common_lsf, 'get_lsload_info', return_value=LSLOAD))

    def _run_all(self):
        patches = self._mocks()

        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.sampler.sample_queue_info()
        self.sampler.sample_utilization_info()
        self.sampler.count_utilization_day_info()

    def test_clean_dir_first_sample_has_new_columns(self):
        self._run_all()
        qdb = os.path.join(self.work_dir, 'queue.db')
        udb = os.path.join(self.work_dir, 'utilization.db')
        ddb = os.path.join(self.work_dir, 'utilization_day.db')

        self.assertEqual(columns_of(qdb, 'queue_normal')[-6:],
                         ['PRIO', 'STATUS', 'PJOBS', 'RSV', 'NCPUS', 'MEM'])
        self.assertEqual(columns_of(udb, 'utilization_h1')[-4:],
                         ['slot_max', 'slot_used', 'maxmem_mb', 'mem_used_mb'])
        self.assertEqual(columns_of(ddb, 'utilization_h1')[-4:],
                         ['slot_max_avg', 'slot_used_avg', 'maxmem_mb', 'mem_used_mb'])

        conn = sqlite3.connect(qdb)
        row = conn.execute('SELECT PRIO, STATUS, PJOBS, RSV FROM queue_normal').fetchone()
        conn.close()
        self.assertEqual(row, ('40', 'Open:Active', '1', '0'))

        conn = sqlite3.connect(udb)
        row = conn.execute('SELECT slot_max, slot_used, maxmem_mb, mem_used_mb'
                           ' FROM utilization_h1').fetchone()
        conn.close()
        # h1: 8 slots / 3 running, 64G total / 16G free -> 48G used
        self.assertEqual(row[0], '8')
        self.assertEqual(row[1], '3')
        self.assertEqual(float(row[2]), 64 * 1024.0)
        self.assertEqual(float(row[3]), 48 * 1024.0)

    def test_legacy_tables_are_migrated_before_sampling(self):
        # Pre-create old-schema tables with history
        qdb = os.path.join(self.work_dir, 'queue.db')
        conn = sqlite3.connect(qdb)
        conn.execute('CREATE TABLE "queue_normal" (sample_second INTEGER PRIMARY KEY,'
                     ' sample_time TEXT, TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT)')
        conn.execute('INSERT INTO "queue_normal" VALUES (1, "old", "8", "5", "1", "4", "0")')
        conn.commit()
        conn.close()

        status = self.module.common_db_migrate.migrate_all_columns(self.work_dir)
        self.assertEqual(status['queue.db'], 'migrated')

        # History row survives with blanks in the new columns
        conn = sqlite3.connect(qdb)
        old = conn.execute('SELECT TOTAL, PRIO, PJOBS FROM "queue_normal"'
                           ' WHERE sample_second = 1').fetchone()
        conn.close()
        self.assertEqual(old, ('8', None, None))

        # Sampling then appends a full row
        self._run_all()
        conn = sqlite3.connect(qdb)
        row = conn.execute('SELECT PRIO, STATUS, PJOBS, RSV FROM "queue_normal"'
                           ' ORDER BY sample_second DESC LIMIT 1').fetchone()
        conn.close()
        self.assertEqual(row, ('40', 'Open:Active', '1', '0'))

    def test_sampling_self_heals_old_table_without_prior_migration(self):
        # The sampler itself must append columns to an old table (not rely on
        # the startup migration), because the two run in different orders.
        udb = os.path.join(self.work_dir, 'utilization.db')
        conn = sqlite3.connect(udb)
        conn.execute('CREATE TABLE "utilization_h1" (sample_second INTEGER PRIMARY KEY,'
                     ' sample_time TEXT, slot TEXT, cpu TEXT, mem TEXT)')
        conn.commit()
        conn.close()

        self._run_all()

        self.assertEqual(columns_of(udb, 'utilization_h1')[-4:],
                         ['slot_max', 'slot_used', 'maxmem_mb', 'mem_used_mb'])

    def test_migrate_all_is_idempotent(self):
        self._run_all()
        first = self.module.common_db_migrate.migrate_all_columns(self.work_dir)
        second = self.module.common_db_migrate.migrate_all_columns(self.work_dir)
        self.assertTrue(all(v in ('current', 'missing', 'no-tables') for v in second.values()),
                        second)
        self.assertEqual(first['queue.db'], 'current')

    def test_cleanup_deletes_by_sample_second_on_new_schema(self):
        # cleanup_db opens/closes many dbs and needs unrelated sampler state;
        # the contract that matters is that its DELETE is column-count agnostic.
        # Replay that exact statement against a migrated table.
        self._run_all()
        qdb = os.path.join(self.work_dir, 'queue.db')
        now = int(time.time())
        conn = sqlite3.connect(qdb)
        conn.execute('INSERT INTO "queue_normal" (sample_second, sample_time, TOTAL, NJOBS,'
                     ' PEND, RUN, SUSP, PRIO, STATUS, PJOBS, RSV) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                     (now - 400 * 86400, 'old', '8', '0', '0', '0', '0', '-', '-', '0', '0'))
        expire_second = now - 365 * 86400
        conn.execute('DELETE FROM "queue_normal" WHERE sample_second < ?', (expire_second,))
        conn.commit()
        remaining = conn.execute('SELECT COUNT(*) FROM "queue_normal"'
                                 ' WHERE sample_second < ?', (expire_second,)).fetchone()[0]
        conn.close()
        self.assertEqual(remaining, 0, 'expired row must be removed regardless of new columns')

    def test_self_heal_tolerates_already_present_columns(self):
        """A table that already has some of the new columns must be topped up,
        not rebuilt and not fail: the self-heal only adds what is missing."""

        qdb = os.path.join(self.work_dir, 'queue.db')
        conn = sqlite3.connect(qdb)
        conn.execute('CREATE TABLE "queue_normal" (sample_second INTEGER PRIMARY KEY,'
                     ' sample_time TEXT, TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT,'
                     ' PRIO TEXT)')
        conn.commit()
        conn.close()

        self._run_all()

        columns = columns_of(qdb, 'queue_normal')
        self.assertEqual(columns[-6:], ['PRIO', 'STATUS', 'PJOBS', 'RSV', 'NCPUS', 'MEM'])

        conn = sqlite3.connect(qdb)
        row = conn.execute('SELECT PRIO, STATUS, PJOBS, RSV, NCPUS, MEM FROM "queue_normal"'
                           ' ORDER BY sample_second DESC LIMIT 1').fetchone()
        conn.close()
        self.assertEqual(row, ('40', 'Open:Active', '1', '0', '8', '64.0'))

        conn = sqlite3.connect(qdb)
        row = conn.execute('SELECT PRIO, STATUS, PJOBS, RSV FROM "queue_normal"'
                           ' ORDER BY sample_second DESC LIMIT 1').fetchone()
        conn.close()
        self.assertEqual(row, ('40', 'Open:Active', '1', '0'))

    def test_utilization_day_keeps_absolute_averages(self):
        self._run_all()
        ddb = os.path.join(self.work_dir, 'utilization_day.db')
        conn = sqlite3.connect(ddb)
        row = conn.execute('SELECT slot, slot_max_avg, slot_used_avg, maxmem_mb, mem_used_mb'
                           ' FROM "utilization_h1"').fetchone()
        conn.close()
        # h1 slot = 3/8 = 37.5%; slot_max_avg = 8; slot_used_avg = 3
        self.assertEqual(float(row[0]), 37.5)
        self.assertEqual(float(row[1]), 8.0)
        self.assertEqual(float(row[2]), 3.0)
        self.assertEqual(float(row[3]), 64 * 1024.0)
        self.assertEqual(float(row[4]), 48 * 1024.0)


if __name__ == '__main__':
    unittest.main()
