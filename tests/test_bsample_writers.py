# -*- coding: utf-8 -*-
################################
# File Name   : test_bsample_writers.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : bsample sampler writers: fake parser dictionaries in, SQLite
#               rows out; the cluster-analyze report takes its lmstat settings
#               from config_license.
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
    os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir

    if install_dir not in sys.path:
        sys.path.insert(0, install_dir)

    spec = importlib.util.spec_from_file_location('bsample_writer_under_test', BSAMPLE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class BsampleWriterTests(unittest.TestCase):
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

    def read_rows(self, db_name, table_name):
        connection = sqlite3.connect(os.path.join(self.work_dir, db_name))

        try:
            cursor = connection.execute(f"SELECT * FROM '{table_name}'")
            columns = [description[0] for description in cursor.description]
            rows = cursor.fetchall()
        finally:
            connection.close()

        return columns, rows

    def test_sample_load_info(self):
        lsload = {
            'HOST_NAME': ['h1', 'h2'],
            'ut': ['', '250%'],
            'r15s': ['0.1', '0.2'],
            'r1m': ['0.3', '0.4'],
            'r15m': ['0.5', '0.6'],
            'pg': ['0.0', '0.1'],
            'ls': ['1', '2'],
            'it': ['3', '4'],
            'io': ['5', '6'],
            'tmp': ['10_m', '20_m'],
            'swp': ['1_g', '2_g'],
            'mem': ['500_m', '600_m'],
        }

        with mock.patch.object(self.module.common_lsf, 'get_lsload_info',
                               return_value=lsload):
            self.sampler.sample_load_info()

        columns, rows = self.read_rows('host_load.db', 'load_h1')
        self.assertEqual(columns, ['sample_second', 'sample_time', 'ut', 'r15s', 'r1m',
                                   'r15m', 'pg', 'ls', 'it', 'io', 'tmp', 'swp', 'mem'])
        self.assertEqual(rows[0][0], self.sampler.sample_second)
        self.assertEqual(rows[0][2], '0%')
        self.assertEqual(rows[0][3:10], ('0.1', '0.3', '0.5', '0.0', '1', '3', '5'))
        self.assertEqual(rows[0][10:], ('10_m', '1_g', '500_m'))

        _columns, rows = self.read_rows('host_load.db', 'load_h2')
        self.assertEqual(rows[0][2], '100%')
        self.assertEqual(rows[0][10], '20_m')

    def test_sample_host_info(self):
        bhosts = {
            'HOST_NAME': ['h1'],
            'STATUS': ['ok'],
            'JL/U': ['-'],
            'MAX': ['64'],
            'NJOBS': ['2'],
            'RUN': ['1'],
            'SSUSP': ['0'],
            'USUSP': ['1'],
            'RSV': ['0'],
        }

        with mock.patch.object(self.module.common_lsf, 'get_bhosts_info',
                               return_value=bhosts):
            self.sampler.sample_host_info()

        columns, rows = self.read_rows('host_dynamic.db', 'host_h1')
        self.assertEqual(columns, ['sample_second', 'sample_time', 'STATUS', 'JL/U',
                                   'MAX', 'NJOBS', 'RUN', 'SSUSP', 'USUSP', 'RSV'])
        self.assertEqual(rows[0][2:], ('ok', '-', '64', '2', '1', '0', '1', '0'))

    def test_sample_host_static_info_is_change_point(self):
        lshosts = {
            'HOST_NAME': ['h1'],
            'type': ['X86_64'],
            'model': ['Intel_P8362'],
            'cpuf': ['28.0'],
            'ncpus': ['60'],
            'maxmem': ['992.1G'],
            'maxswp': ['127.9G'],
            'server': ['Yes'],
            # lshosts prints this header in uppercase; the stored column is lowercase
            'RESOURCES': ['(M1T volcengine rocky)'],
        }

        with mock.patch.object(self.module.common_lsf, 'get_lshosts_info',
                               return_value=lshosts):
            self.sampler.sample_host_static_info()

        columns, rows = self.read_rows('host_static.db', 'host_config')
        self.assertEqual(columns, ['host', 'sample_second', 'sample_time', 'type', 'model',
                                   'cpuf', 'ncpus', 'maxmem', 'maxswp', 'server', 'resources'])
        # The spaced RESOURCES value must survive intact, not be truncated to "(M1T"
        self.assertEqual(rows[0][3:], ('X86_64', 'Intel_P8362', '28.0', '60',
                                       '992.1G', '127.9G', 'Yes', '(M1T volcengine rocky)'))

        # The same spec must not add a second row
        self.sampler.sample_second += 1

        with mock.patch.object(self.module.common_lsf, 'get_lshosts_info',
                               return_value=lshosts):
            self.sampler.sample_host_static_info()

        _columns, rows = self.read_rows('host_static.db', 'host_config')
        self.assertEqual(len(rows), 1)

        # A changed maxmem records a new change point, keeping the old one
        upgraded = dict(lshosts)
        upgraded['maxmem'] = ['1.9T']
        self.sampler.sample_second += 1

        with mock.patch.object(self.module.common_lsf, 'get_lshosts_info',
                               return_value=upgraded):
            self.sampler.sample_host_static_info()

        _columns, rows = self.read_rows('host_static.db', 'host_config')
        self.assertEqual(len(rows), 2)
        self.assertEqual(sorted(row[7] for row in rows), ['1.9T', '992.1G'])

    def test_sample_load_info_tolerates_missing_columns(self):
        # openlava/LSF variants may not print every lsload column; a missing one
        # must leave its own cell empty instead of shifting later values left
        lsload = {
            'HOST_NAME': ['h1'],
            'ut': ['5%'],
            'tmp': ['10_m'],
            'swp': ['1_g'],
            'mem': ['500_m'],
        }

        with mock.patch.object(self.module.common_lsf, 'get_lsload_info',
                               return_value=lsload):
            self.sampler.sample_load_info()

        _columns, rows = self.read_rows('host_load.db', 'load_h1')
        self.assertEqual(rows[0][3:10], ('', '', '', '', '', '', ''))
        self.assertEqual(rows[0][10:], ('10_m', '1_g', '500_m'))

    def test_sample_queue_info(self):
        bhosts = {'HOST_NAME': ['h1'], 'MAX': ['4']}
        queue_host = {'normal': ['h1']}
        bqueues = {
            'QUEUE_NAME': ['normal'],
            'NJOBS': ['2'],
            'PEND': ['1'],
            'RUN': ['1'],
            'SUSP': ['0'],
            'PRIO': ['40'],
            'STATUS': ['Open:Active'],
            'PJOBS': ['1'],
            'RSV': ['0'],
        }

        with mock.patch.object(self.module.common_lsf, 'get_bhosts_info',
                               return_value=bhosts), \
                mock.patch.object(self.module.common_lsf, 'get_queue_host_info',
                                  return_value=queue_host), \
                mock.patch.object(self.module.common_lsf, 'get_bqueues_info',
                                  return_value=bqueues), \
                mock.patch.object(self.module.common_lsf, 'get_lshosts_info',
                                  return_value={'HOST_NAME': ['h1'], 'ncpus': ['8'], 'maxmem': ['16G']}):
            self.sampler.sample_queue_info()

        columns, rows = self.read_rows('queue.db', 'queue_normal')
        # PRIO/STATUS/PJOBS/RSV are appended after the counters
        self.assertEqual(columns, ['sample_second', 'sample_time', 'TOTAL',
                                   'NJOBS', 'PEND', 'RUN', 'SUSP',
                                   'PRIO', 'STATUS', 'PJOBS', 'RSV',
                                   'NCPUS', 'MEM'])
        self.assertEqual(rows[0][2:], ('4', '2', '1', '1', '0', '40', 'Open:Active', '1', '0', '8', '16.0'))

        _columns, rows = self.read_rows('queue.db', 'queue_ALL')
        # ALL sums the counters; PRIO/STATUS are per-queue and stay blank
        self.assertEqual(rows[0][2:], ('4', '2', '1', '1', '0', '', '', '1', '0', '8', '16.0'))

    def test_sample_queue_info_tolerates_missing_priority_columns(self):
        # A dialect whose bqueues lacks PRIO/STATUS/PJOBS/RSV must store blanks,
        # not raise (the parser returns only the columns the tool printed).
        bhosts = {'HOST_NAME': ['h1'], 'MAX': ['4']}
        queue_host = {'normal': ['h1']}
        bqueues = {'QUEUE_NAME': ['normal'], 'NJOBS': ['2'], 'PEND': ['1'],
                   'RUN': ['1'], 'SUSP': ['0']}

        with mock.patch.object(self.module.common_lsf, 'get_bhosts_info',
                               return_value=bhosts), \
                mock.patch.object(self.module.common_lsf, 'get_queue_host_info',
                                  return_value=queue_host), \
                mock.patch.object(self.module.common_lsf, 'get_bqueues_info',
                                  return_value=bqueues), \
                mock.patch.object(self.module.common_lsf, 'get_lshosts_info',
                                  return_value={'HOST_NAME': ['h1'], 'ncpus': ['8'], 'maxmem': ['16G']}):
            self.sampler.sample_queue_info()

        _columns, rows = self.read_rows('queue.db', 'queue_normal')
        self.assertEqual(rows[0][2:], ('4', '2', '1', '1', '0', '', '', '', '', '8', '16.0'))

    def test_sample_queue_info_alters_preexisting_old_table(self):
        # An existing queue_<name> table from before the upgrade only has the
        # old columns; the sampler must append the new ones in place so the
        # positional INSERT still lines up.
        import sqlite3 as sqlite3_module

        db_file = os.path.join(self.work_dir, 'queue.db')
        conn = sqlite3_module.connect(db_file)
        conn.execute('CREATE TABLE "queue_normal" (sample_second INTEGER PRIMARY KEY,'
                     ' sample_time TEXT, TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT)')
        conn.execute('INSERT INTO "queue_normal" VALUES (1, \'20260101_000000\','
                     ' \'4\', \'0\', \'0\', \'0\', \'0\')')
        conn.commit()
        conn.close()

        bhosts = {'HOST_NAME': ['h1'], 'MAX': ['4']}
        queue_host = {'normal': ['h1']}
        bqueues = {'QUEUE_NAME': ['normal'], 'NJOBS': ['2'], 'PEND': ['1'], 'RUN': ['1'],
                   'SUSP': ['0'], 'PRIO': ['40'], 'STATUS': ['Open:Active'],
                   'PJOBS': ['1'], 'RSV': ['0']}

        with mock.patch.object(self.module.common_lsf, 'get_bhosts_info',
                               return_value=bhosts), \
                mock.patch.object(self.module.common_lsf, 'get_queue_host_info',
                                  return_value=queue_host), \
                mock.patch.object(self.module.common_lsf, 'get_bqueues_info',
                                  return_value=bqueues), \
                mock.patch.object(self.module.common_lsf, 'get_lshosts_info',
                                  return_value={'HOST_NAME': ['h1'], 'ncpus': ['8'], 'maxmem': ['16G']}):
            self.sampler.sample_queue_info()

        columns, rows = self.read_rows('queue.db', 'queue_normal')
        self.assertEqual(columns[-6:], ['PRIO', 'STATUS', 'PJOBS', 'RSV', 'NCPUS', 'MEM'])
        self.assertEqual(rows[-1][2:], ('4', '2', '1', '1', '0', '40', 'Open:Active', '1', '0', '8', '16.0'))

    def test_mapping_samplers_raise_when_lsf_returns_nothing(self):
        # bqueues/bmgroup failure yields {} from the parser; the sampler must
        # not report a successful "0 saved" run (F9001/F9002)
        for method_name, patch_name in (('sample_queue_host_mapping_info', 'get_queue_host_info'),
                                        ('sample_host_group_mapping_info', 'get_bmgroup_info')):
            with self.subTest(method=method_name):
                with mock.patch.object(self.module.common_lsf, patch_name, return_value={}):
                    with self.assertRaises(RuntimeError):
                        getattr(self.sampler, method_name)()

    def test_sample_utilization_info_clamps_slot_and_handles_zero_mem(self):
        bhosts = {
            'HOST_NAME': ['h1', 'h2', 'h3'],
            'NJOBS': ['5', '2', '1'],
            'MAX': ['4', '4', '0'],
            'STATUS': ['ok', 'ok', 'ok'],
        }
        lshosts = {
            'HOST_NAME': ['h1', 'h2', 'h3'],
            'maxmem': ['16G', '0G', '16G'],
        }
        lsload = {
            'HOST_NAME': ['h1', 'h2', 'h3'],
            'ut': ['50%', '0%', '10%'],
            'mem': ['8G', '1G', 'N/A'],
        }

        with mock.patch.object(self.module.common_lsf, 'get_bhosts_info',
                               return_value=bhosts), \
                mock.patch.object(self.module.common_lsf, 'get_lshosts_info',
                                  return_value=lshosts), \
                mock.patch.object(self.module.common_lsf, 'get_lsload_info',
                                  return_value=lsload):
            self.sampler.sample_utilization_info()

        columns, rows = self.read_rows('utilization.db', 'utilization_h1')
        # percentage columns keep their position; raw absolutes are appended
        self.assertEqual(columns, ['sample_second', 'sample_time', 'slot', 'cpu', 'mem',
                                   'slot_max', 'slot_used', 'maxmem_mb', 'mem_used_mb'])
        self.assertEqual(float(rows[0][2]), 100.0)
        self.assertEqual(rows[0][3], '50')
        self.assertEqual(float(rows[0][4]), 50.0)
        # h1: 4 slots / 5 running, 16G total / 8G free -> 8G used
        self.assertEqual(rows[0][5], '4')
        self.assertEqual(rows[0][6], '5')
        self.assertEqual(float(rows[0][7]), 16 * 1024.0)
        self.assertEqual(float(rows[0][8]), 8 * 1024.0)

        _columns, rows = self.read_rows('utilization.db', 'utilization_h2')
        self.assertEqual(float(rows[0][2]), 50.0)
        self.assertEqual(float(rows[0][4]), 0.0)

        _columns, rows = self.read_rows('utilization.db', 'utilization_h3')
        self.assertEqual(float(rows[0][2]), 0.0)
        self.assertEqual(float(rows[0][4]), 0.0)


if __name__ == '__main__':
    unittest.main()
