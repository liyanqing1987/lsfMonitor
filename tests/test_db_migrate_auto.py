# -*- coding: utf-8 -*-
################################
# File Name   : test_db_migrate_auto.py
# Author      : liyanqing.1987
# Created On  : 2026-11-23
# Description : Automatic host.db -> host_dynamic.db / load.db -> host_load.db
#               migration run by bsample: column order must match what bsample
#               writes (positional INSERT), old rows must survive, the legacy
#               file must be kept as a dated backup, and runs must be idempotent.
################################

import importlib.util
import hashlib
import inspect
import os
import sqlite3
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)
MIGRATE_PATH = os.path.join(REPO_ROOT, 'common', 'common_db_migrate.py')

HOST_DYNAMIC_COLUMNS = ['sample_second', 'sample_time', 'STATUS', 'JL/U', 'MAX',
                        'NJOBS', 'RUN', 'SSUSP', 'USUSP', 'RSV']
HOST_LOAD_COLUMNS = ['sample_second', 'sample_time', 'ut', 'r15s', 'r1m', 'r15m',
                     'pg', 'ls', 'it', 'io', 'tmp', 'swp', 'mem']


def load_module(install_dir):
    os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir

    if install_dir not in sys.path:
        sys.path.insert(0, install_dir)

    spec = importlib.util.spec_from_file_location('common_db_migrate_under_test', MIGRATE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class HostDbMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.install_dir = os.path.join(cls.temp_dir.name, 'install')
        os.makedirs(os.path.join(cls.install_dir, 'config'))

        # common module imports resolve against the install dir
        cls.module = load_module(cls.install_dir)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

        if cls.env_backup is not None:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup
        else:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)

    def setUp(self):
        self.cluster_dir = tempfile.mkdtemp(dir=self.temp_dir.name)
        self.write_legacy_dbs()

    def write_legacy_dbs(self):
        host_conn = sqlite3.connect(os.path.join(self.cluster_dir, 'host.db'))

        for host in ('h1', 'h2'):
            host_conn.execute(f'CREATE TABLE "host_{host}" (sample_second INTEGER PRIMARY KEY,'
                              ' sample_time TEXT, NJOBS TEXT, RUN TEXT, SSUSP TEXT, USUSP TEXT)')
            host_conn.executemany(f'INSERT INTO "host_{host}" VALUES (?,?,?,?,?,?)',
                                  [(1000 + i, f't{i}', '2', '1', '0', '1') for i in range(3)])

        host_conn.commit()
        host_conn.close()

        load_conn = sqlite3.connect(os.path.join(self.cluster_dir, 'load.db'))

        for host in ('h1', 'h2'):
            load_conn.execute(f'CREATE TABLE "load_{host}" (sample_second INTEGER PRIMARY KEY,'
                              ' sample_time TEXT, ut TEXT, tmp TEXT, swp TEXT, mem TEXT)')
            load_conn.executemany(f'INSERT INTO "load_{host}" VALUES (?,?,?,?,?,?)',
                                  [(1000 + i, f't{i}', '50%', '10G', '0M', f'{i}G') for i in range(3)])

        load_conn.commit()
        load_conn.close()

    def columns(self, db_name, table_name):
        conn = sqlite3.connect(os.path.join(self.cluster_dir, db_name))

        try:
            return [row[1] for row in conn.execute(f'PRAGMA table_info("{table_name}")')]
        finally:
            conn.close()

    def test_migrates_and_reorders_columns(self):
        for (legacy_name, new_name, schema) in self.module.MIGRATIONS:
            status = self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)
            self.assertEqual(status, 'migrated')

        self.assertEqual(self.columns('host_dynamic.db', 'host_h1'), HOST_DYNAMIC_COLUMNS)
        self.assertEqual(self.columns('host_load.db', 'load_h1'), HOST_LOAD_COLUMNS)

        # Old values land in their own columns, new ones are NULL
        conn = sqlite3.connect(os.path.join(self.cluster_dir, 'host_dynamic.db'))
        rows = conn.execute('SELECT sample_second, NJOBS, RUN, SSUSP, USUSP, STATUS'
                            ' FROM host_h1 ORDER BY sample_second').fetchall()
        conn.close()
        self.assertEqual(rows[0], (1000, '2', '1', '0', '1', None))

        conn = sqlite3.connect(os.path.join(self.cluster_dir, 'host_load.db'))
        rows = conn.execute('SELECT sample_second, ut, tmp, swp, mem, r15s'
                            ' FROM load_h1 ORDER BY sample_second').fetchall()
        conn.close()
        self.assertEqual(rows[2], (1002, '50%', '10G', '0M', '2G', None))

    def test_legacy_kept_as_dated_backup(self):
        (legacy_name, new_name, schema) = self.module.MIGRATIONS[0]
        self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)

        self.assertFalse(os.path.exists(os.path.join(self.cluster_dir, 'host.db')))
        backups = [name for name in os.listdir(self.cluster_dir) if name.startswith('host.db.')]

        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0][len('host.db.'):].isdigit())

    def test_idempotent_after_migration(self):
        for (legacy_name, new_name, schema) in self.module.MIGRATIONS:
            self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)

        for (legacy_name, new_name, schema) in self.module.MIGRATIONS:
            status = self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)
            self.assertEqual(status, 'no-legacy')

        self.assertEqual(self.columns('host_dynamic.db', 'host_h1'), HOST_DYNAMIC_COLUMNS)

    def test_no_legacy_file_is_noop(self):
        empty_dir = tempfile.mkdtemp(dir=self.temp_dir.name)
        (legacy_name, new_name, schema) = self.module.MIGRATIONS[0]
        status = self.module.migrate_db_file(empty_dir, legacy_name, new_name, schema)

        self.assertEqual(status, 'no-legacy')
        self.assertFalse(os.path.exists(os.path.join(empty_dir, new_name)))

    def test_existing_complete_new_file_is_not_overwritten(self):
        # A real (complete) new db must be respected: the exists shortcut only
        # skips when the file is a usable sqlite db with tables. An empty file
        # is deliberately NOT complete here (covered by the incomplete test).
        (legacy_name, new_name, schema) = self.module.MIGRATIONS[0]
        complete = sqlite3.connect(os.path.join(self.cluster_dir, new_name))
        complete.execute('CREATE TABLE "host_h1" (sample_second INTEGER PRIMARY KEY)')
        complete.commit()
        complete.close()

        status = self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)

        self.assertEqual(status, 'exists')
        # The legacy file must be left untouched when the new one already exists
        self.assertTrue(os.path.exists(os.path.join(self.cluster_dir, legacy_name)))

    def test_scratch_dir_env_is_honored(self):
        scratch = tempfile.mkdtemp(dir=self.temp_dir.name)
        os.environ['LSFMONITOR_SCRATCH_DIR'] = scratch

        try:
            self.assertEqual(self.module._pick_scratch_dir(self.cluster_dir), scratch)
        finally:
            os.environ.pop('LSFMONITOR_SCRATCH_DIR', None)

    def test_partial_scratch_file_is_discarded(self):
        # Simulate an interrupted previous run: the real scratch file name is
        # <scratch_dir>/lsfmonitor_migrate_<legacy>_<db_dir_hash>, so a stale
        # one must live there to actually exercise the discard branch.
        (legacy_name, new_name, schema) = self.module.MIGRATIONS[0]
        scratch = tempfile.mkdtemp(dir=self.temp_dir.name)
        os.environ['LSFMONITOR_SCRATCH_DIR'] = scratch
        db_dir_tag = hashlib.sha1(self.cluster_dir.encode('utf-8')).hexdigest()[:12]
        scratch_file = os.path.join(scratch, f'lsfmonitor_migrate_{legacy_name}_{db_dir_tag}')

        with open(scratch_file, 'wb') as handle:
            handle.write(b'garbage that is not a sqlite db')

        try:
            status = self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)
        finally:
            os.environ.pop('LSFMONITOR_SCRATCH_DIR', None)

        self.assertEqual(status, 'migrated')
        self.assertEqual(self.columns('host_dynamic.db', 'host_h1'), HOST_DYNAMIC_COLUMNS)
        # The stale scratch file is gone after a successful retry
        self.assertFalse(os.path.exists(scratch_file))

    def test_incomplete_new_file_is_not_treated_as_exists(self):
        # A half-copied new file (the cross-fs failure mode) must be re-migrated,
        # not trusted by the exists shortcut.
        (legacy_name, new_name, schema) = self.module.MIGRATIONS[0]
        truncated = os.path.join(self.cluster_dir, new_name)

        with open(truncated, 'wb') as handle:
            handle.write(b'')          # zero-byte leftover

        status = self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)

        self.assertEqual(status, 'migrated')
        self.assertEqual(self.columns('host_dynamic.db', 'host_h1'), HOST_DYNAMIC_COLUMNS)

    def test_internal_sqlite_tables_do_not_fail_migration(self):
        # sqlite_stat1 (from a manual ANALYZE) must not be handed to
        # _rebuild_table: CREATE TABLE sqlite_stat1__migrate_tmp raises
        # "object name reserved for internal use" and the whole migration fails
        conn = sqlite3.connect(os.path.join(self.cluster_dir, 'host.db'))
        conn.execute('ANALYZE')
        conn.commit()
        conn.close()

        (legacy_name, new_name, schema) = self.module.MIGRATIONS[0]
        status = self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)

        self.assertEqual(status, 'migrated')
        self.assertEqual(self.columns('host_dynamic.db', 'host_h1'), HOST_DYNAMIC_COLUMNS)

    def test_lock_file_persists_after_migration(self):
        # The lock file must NOT be unlinked after use: a waiter still holds
        # the removed inode while a newcomer locks a freshly created one, and
        # both would enter the critical section.
        (legacy_name, new_name, schema) = self.module.MIGRATIONS[0]
        self.module.migrate_db_file(self.cluster_dir, legacy_name, new_name, schema)

        lock_file = os.path.join(self.cluster_dir, f'.host_db_migrate_{legacy_name}.lock')
        self.assertTrue(os.path.exists(lock_file))

    def test_scratch_file_is_per_db_dir(self):
        # The scratch name must carry a db_dir hash: two clusters migrating the
        # same legacy name on one machine (or sharing LSFMONITOR_SCRATCH_DIR)
        # must not overwrite each other's rebuild-in-progress file.
        (legacy_name, _new_name, _schema) = self.module.MIGRATIONS[0]
        other_dir = tempfile.mkdtemp(dir=self.temp_dir.name)

        tag1 = hashlib.sha1(self.cluster_dir.encode('utf-8')).hexdigest()[:12]
        tag2 = hashlib.sha1(other_dir.encode('utf-8')).hexdigest()[:12]
        self.assertNotEqual(tag1, tag2)

        # _do_migrate builds the scratch name from the tag, so the two db dirs
        # get distinct scratch files
        source = inspect.getsource(self.module._do_migrate)
        self.assertIn('lsfmonitor_migrate_{legacy_name}_{db_dir_tag}', source)
        self.assertIn('hashlib.sha1(db_dir.encode', source)


if __name__ == '__main__':
    unittest.main()
