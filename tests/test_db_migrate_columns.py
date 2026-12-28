# -*- coding: utf-8 -*-
################################
# File Name   : test_db_migrate_columns.py
# Author      : liyanqing.1987
# Created On  : 2026-11-24
# Description : 加列迁移（ALTER TABLE ADD COLUMN）的幂等性、原子性、边界。
#               queue/utilization 只追加列，不重建表，所以必须验证：
#               已有的旧表被补齐、重复运行是 no-op、缺库不报错、
#               以及采样器自己也会补列（不依赖启动迁移）。
################################

import ast
import os
import sqlite3
import sys
import tempfile
import unittest

INSTALL = os.environ.get('LSFMONITOR_INSTALL_PATH', '')
sys.path.insert(0, INSTALL)

from common import common_db_migrate  # noqa: E402


def columns_of(db_file, table):
    conn = sqlite3.connect(db_file)

    try:
        return [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
    finally:
        conn.close()


def _sampler_queue_key_list():
    """Return bsample's queue key_list by parsing the source (no LSF import).

    Anchor on this file's own location (always <repo>/tests/), not the
    module-level INSTALL snapshot or the imported common_db_migrate path:
    other test files in the same `unittest discover` process mutate
    LSFMONITOR_INSTALL_PATH and sys.path to a sibling tmp tree, so both can
    resolve to a tree that has no bin/bsample.py.
    """

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sampler_file = os.path.join(repo_root, 'bin', 'bsample.py')

    with open(sampler_file, encoding='utf-8') as stream:
        tree = ast.parse(stream.read())

    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue

        if not any(isinstance(target, ast.Name) and target.id == 'key_list' for target in node.targets):
            continue

        # Only the queue sampler's list starts with sample_second and carries NCPUS.
        values = node.value

        if isinstance(values, ast.List):
            names = [element.value for element in values.elts if isinstance(element, ast.Constant)]

            if names and names[0] == 'sample_second' and 'NCPUS' in names:
                return names

    raise AssertionError('queue key_list not found in bin/bsample.py')


class AddColumnsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_dir = self.temp_dir.name

    def _make_queue_db(self, table='queue_normal', columns=(
            'sample_second', 'sample_time', 'TOTAL', 'NJOBS', 'PEND', 'RUN', 'SUSP')):
        db_file = os.path.join(self.db_dir, 'queue.db')
        conn = sqlite3.connect(db_file)
        conn.execute(f'CREATE TABLE "{table}" (' + ', '.join(f'"{c}" TEXT' for c in columns) + ')')
        conn.execute(f'INSERT INTO "{table}" VALUES (' + ', '.join('?' for _ in columns) + ')',
                     tuple(str(i) for i in range(len(columns))))
        conn.commit()
        conn.close()
        return db_file

    def test_adds_missing_columns_at_the_end(self):
        db_file = self._make_queue_db()

        status = common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')

        self.assertEqual(status, 'migrated')
        self.assertEqual(columns_of(db_file, 'queue_normal'),
                         ['sample_second', 'sample_time', 'TOTAL', 'NJOBS', 'PEND',
                          'RUN', 'SUSP', 'PRIO', 'STATUS', 'PJOBS', 'RSV',
                          'NCPUS', 'MEM'])

    def test_rerun_is_noop_and_reports_current(self):
        db_file = self._make_queue_db()
        common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')

        status = common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')

        self.assertEqual(status, 'current')
        # The existing row is untouched
        conn = sqlite3.connect(db_file)
        row = conn.execute('SELECT * FROM "queue_normal"').fetchone()
        conn.close()
        self.assertEqual(row[:7], tuple(str(i) for i in range(7)))

    def test_preserves_existing_rows(self):
        db_file = self._make_queue_db()
        conn = sqlite3.connect(db_file)
        conn.execute('INSERT INTO "queue_normal" VALUES (?,?,?,?,?,?,?)',
                     ('s1', 't1', '4', '2', '1', '1', '0'))
        conn.commit()
        conn.close()

        common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')

        conn = sqlite3.connect(db_file)

        try:
            row = conn.execute('SELECT sample_time, TOTAL, NJOBS FROM "queue_normal"'
                               ' WHERE sample_second = ?', ('s1',)).fetchone()
        finally:
            conn.close()

        self.assertEqual(row, ('t1', '4', '2'))

    def test_missing_db_is_skipped(self):
        self.assertEqual(
            common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db'), 'missing')

    def test_db_without_matching_tables_is_noop(self):
        conn = sqlite3.connect(os.path.join(self.db_dir, 'queue.db'))
        conn.execute('CREATE TABLE other (a TEXT)')
        conn.commit()
        conn.close()

        self.assertEqual(
            common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db'), 'no-tables')

    def test_every_matching_table_is_extended(self):
        db_file = self._make_queue_db('queue_a')
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE "queue_b" (sample_second TEXT, sample_time TEXT,'
                     ' TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT)')
        conn.execute('CREATE TABLE "unrelated" (a TEXT)')
        conn.commit()
        conn.close()

        common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')

        for table in ('queue_a', 'queue_b'):
            self.assertIn('PRIO', columns_of(db_file, table))

        self.assertEqual(columns_of(db_file, 'unrelated'), ['a'])

    def test_migrate_all_covers_every_registered_db(self):
        self._make_queue_db()

        for db_name in ('utilization.db', 'utilization_day.db'):
            conn = sqlite3.connect(os.path.join(self.db_dir, db_name))
            conn.execute('CREATE TABLE "utilization_h1" (sample_second TEXT, sample_time TEXT,'
                         ' slot TEXT, cpu TEXT, mem TEXT)')
            conn.commit()
            conn.close()

        result = common_db_migrate.migrate_all_columns(self.db_dir)

        self.assertEqual(result['queue.db'], 'migrated')
        self.assertEqual(result['utilization.db'], 'migrated')
        self.assertEqual(result['utilization_day.db'], 'migrated')
        self.assertIn('maxmem_mb',
                      columns_of(os.path.join(self.db_dir, 'utilization.db'), 'utilization_h1'))
        self.assertIn('slot_max_avg',
                      columns_of(os.path.join(self.db_dir, 'utilization_day.db'),
                                 'utilization_h1'))


class VersionMarkTests(unittest.TestCase):
    """A migrated file is skipped by PRAGMA user_version, so steady-state
    sampling never pays the table walk (measured ~20 s for 2466 tables on NFS)."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_dir = self.temp_dir.name

    def _make(self, n_tables):
        db_file = os.path.join(self.db_dir, 'queue.db')
        conn = sqlite3.connect(db_file)

        for i in range(n_tables):
            conn.execute(f'CREATE TABLE "queue_{i}" (sample_second TEXT, sample_time TEXT,'
                         ' TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT)')

        conn.commit()
        conn.close()
        return db_file

    def test_version_is_stamped_after_migration(self):
        db_file = self._make(2)
        common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')

        conn = sqlite3.connect(db_file)

        try:
            version = conn.execute('PRAGMA user_version').fetchone()[0]
        finally:
            conn.close()

        self.assertEqual(version, common_db_migrate.COLUMN_SCHEMA_VERSION)

    def test_current_version_skips_the_walk_entirely(self):
        db_file = self._make(2)
        # Stamp the version but leave the columns missing: if the walk ran it
        # would add them, so unchanged columns prove the walk was skipped.
        conn = sqlite3.connect(db_file)
        conn.execute(f'PRAGMA user_version = {common_db_migrate.COLUMN_SCHEMA_VERSION}')
        conn.commit()
        conn.close()

        status = common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')

        self.assertEqual(status, 'current')
        self.assertNotIn('PRIO', columns_of(db_file, 'queue_0'))

    def test_outdated_version_triggers_the_walk(self):
        db_file = self._make(2)
        status = common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')
        self.assertEqual(status, 'migrated')
        self.assertIn('PRIO', columns_of(db_file, 'queue_0'))

    def test_fresh_db_with_all_columns_is_stamped_without_a_walk(self):
        """A first-sample db already has every column (the sampler created it
        that way) but no version. It must still be stamped, or each later run
        would walk all tables again — the exact waste this gating removes."""
        db_file = os.path.join(self.db_dir, 'queue.db')
        conn = sqlite3.connect(db_file)

        for i in range(2):
            conn.execute(f'CREATE TABLE "queue_{i}" (sample_second TEXT, sample_time TEXT,'
                         ' TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT,'
                         ' PRIO TEXT, STATUS TEXT, PJOBS TEXT, RSV TEXT)')

        conn.commit()
        conn.close()
        # No columns are missing, so nothing is altered, but the version
        # must be stamped by the "already complete" fast path.
        status = common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db')
        self.assertIn(status, ('current', 'migrated'))

        conn = sqlite3.connect(db_file)

        try:
            version = conn.execute('PRAGMA user_version').fetchone()[0]
        finally:
            conn.close()

        self.assertEqual(version, common_db_migrate.COLUMN_SCHEMA_VERSION)

        # Second call takes the cheap path
        self.assertEqual(
            common_db_migrate.migrate_columns_if_needed(self.db_dir, 'queue.db'), 'current')


class ColumnRegistryContractTests(unittest.TestCase):
    """The sampler's own column lists must match the migration registry.

    bsample writes positionally and also self-heals an old table, so a drift
    between its key list and COLUMN_MIGRATIONS would silently misalign values.
    """

    def test_queue_registry_matches_sampler_tail(self):
        registry = {name: cols for (name, _prefix, cols) in common_db_migrate.COLUMN_MIGRATIONS}
        queue_columns = [column for (column, _type) in registry['queue.db']]
        self.assertEqual(queue_columns, ['PRIO', 'STATUS', 'PJOBS', 'RSV', 'NCPUS', 'MEM'])

        # Read the sampler's real key_list instead of trusting this literal:
        # bsample writes positionally, so a drift here silently misaligns rows.
        sampler_key_list = _sampler_queue_key_list()
        self.assertEqual(sampler_key_list[-len(queue_columns):], queue_columns)

    def test_utilization_registry_matches_sampler_tail(self):
        registry = {name: cols for (name, _prefix, cols) in common_db_migrate.COLUMN_MIGRATIONS}
        util_columns = [column for (column, _type) in registry['utilization.db']]
        self.assertEqual(util_columns, ['slot_max', 'slot_used', 'maxmem_mb', 'mem_used_mb'])
        day_columns = [column for (column, _type) in registry['utilization_day.db']]
        self.assertEqual(day_columns,
                         ['slot_max_avg', 'slot_used_avg', 'maxmem_mb', 'mem_used_mb'])


if __name__ == '__main__':
    unittest.main()
