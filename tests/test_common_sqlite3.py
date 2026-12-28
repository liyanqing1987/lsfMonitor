# -*- coding: utf-8 -*-
################################
# File Name   : test_common_sqlite3.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : SQLite helper tests (create/insert/query/update and read-only
#               handling).
################################

import os
import sqlite3
import stat
import tempfile
import time
import unittest
from unittest import mock

from common import common_sqlite3


class SqliteHelperTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_file = os.path.join(self.temp_dir.name, 'test.db')
        common_sqlite3.create_sql_table(
            self.db_file, '', 'sample', '(id INTEGER PRIMARY KEY, name TEXT)')

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_table_list_and_crud(self):
        common_sqlite3.insert_into_sql_table(self.db_file, '', 'sample', '(1, "alice")')
        common_sqlite3.insert_into_sql_table(self.db_file, '', 'sample', '(2, "bob")')

        self.assertIn('sample', common_sqlite3.get_sql_table_list(self.db_file, ''))

        data = common_sqlite3.get_sql_table_data(self.db_file, '', 'sample')
        self.assertEqual(data['id'], [1, 2])
        self.assertEqual(data['name'], ['alice', 'bob'])

        common_sqlite3.update_sql_table_data(
            self.db_file, '', 'sample', 'SET name="carol"', 'WHERE id=2')
        data = common_sqlite3.get_sql_table_data(
            self.db_file, '', 'sample', select_condition='WHERE id=2')
        self.assertEqual(data['name'], ['carol'])

    def test_create_sql_index_is_idempotent_and_used(self):
        table = 'VCS-Base-Runtime-Pkg'
        common_sqlite3.create_sql_table(
            self.db_file, '', table, '(id INTEGER PRIMARY KEY, sample_second INTEGER, start_time TEXT, name TEXT)')
        common_sqlite3.insert_into_sql_table(self.db_file, '', table, '(1, 100, "Mon 10/27 10:00", "a")')
        common_sqlite3.insert_into_sql_table(self.db_file, '', table, '(2, 200, "Mon 10/27 11:00", "b")')

        first = common_sqlite3.create_sql_index(self.db_file, '', table, 'sample_second', index_prefix='idx_license')
        second = common_sqlite3.create_sql_index(self.db_file, '', table, 'sample_second', index_prefix='idx_license')
        start_time_index = common_sqlite3.create_sql_index(self.db_file, '', table, 'start_time', index_prefix='idx_license_time')

        self.assertTrue(first)
        self.assertEqual(first, second)
        self.assertNotEqual(first, start_time_index)
        self.assertEqual(first, common_sqlite3.sql_index_name(table, 'sample_second', 'idx_license'))

        (result, conn) = common_sqlite3.connect_db_file(self.db_file, mode='read')

        try:
            index_names = [row[1] for row in conn.execute(f'PRAGMA index_list("{table}")')]
            plan = conn.execute(f'EXPLAIN QUERY PLAN SELECT * FROM "{table}" WHERE sample_second BETWEEN 1 AND 2').fetchall()
        finally:
            conn.close()

        self.assertIn(first, index_names)
        self.assertIn(start_time_index, index_names)
        self.assertTrue(any('USING INDEX' in str(row) for row in plan))

    def _make_legacy_table(self, table):
        """Create a feature table with no license indexes, as a legacy db has."""
        common_sqlite3.create_sql_table(
            self.db_file, '', table, '(id INTEGER PRIMARY KEY, sample_second INTEGER, start_time TEXT, name TEXT)')
        common_sqlite3.insert_into_sql_table(self.db_file, '', table, '(1, 100, "Mon 10/27 10:00", "a")')

    def _index_names(self, table):
        (result, conn) = common_sqlite3.connect_db_file(self.db_file, mode='read')

        try:
            return {row[1] for row in conn.execute(f'PRAGMA index_list("{table}")')}
        finally:
            conn.close()

    def test_heal_missing_indexes_adds_both_indexes(self):
        table = 'VCS-Base-Runtime-Pkg'
        self._make_legacy_table(table)

        healed = common_sqlite3.heal_missing_indexes(
            self.db_file, '', [table], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)

        self.assertEqual(healed, 1)
        self.assertIn(common_sqlite3.sql_index_name(table, 'sample_second', 'idx_license'), self._index_names(table))
        self.assertIn(common_sqlite3.sql_index_name(table, 'start_time', 'idx_license_time'), self._index_names(table))

    def test_heal_missing_indexes_is_idempotent(self):
        table = 'VCS-Base-Runtime-Pkg'
        self._make_legacy_table(table)

        common_sqlite3.heal_missing_indexes(self.db_file, '', [table], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)
        second_run = common_sqlite3.heal_missing_indexes(self.db_file, '', [table], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)

        self.assertEqual(second_run, 0)
        self.assertEqual(len(self._index_names(table)), 2)

    def test_heal_missing_indexes_skips_tables_that_already_have_them(self):
        self._make_legacy_table('indexed_table')
        common_sqlite3.heal_missing_indexes(
            self.db_file, '', ['indexed_table'], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)
        self._make_legacy_table('legacy_table')

        healed = common_sqlite3.heal_missing_indexes(
            self.db_file, '', ['indexed_table', 'legacy_table'], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)

        self.assertEqual(healed, 1)
        self.assertIn(common_sqlite3.sql_index_name('legacy_table', 'start_time', 'idx_license_time'), self._index_names('legacy_table'))

    def test_heal_missing_indexes_honors_max_tables_cap(self):
        table_list = [f'feature_{index}' for index in range(5)]

        for table in table_list:
            self._make_legacy_table(table)

        healed = common_sqlite3.heal_missing_indexes(
            self.db_file, '', table_list, common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST, max_tables=2)

        self.assertEqual(healed, 2)

        indexed_num = sum(1 for table in table_list if self._index_names(table))

        self.assertEqual(indexed_num, 2)

    def test_heal_missing_indexes_zero_cap_indexes_everything(self):
        table_list = [f'feature_{index}' for index in range(5)]

        for table in table_list:
            self._make_legacy_table(table)

        healed = common_sqlite3.heal_missing_indexes(
            self.db_file, '', table_list, common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST, max_tables=0)

        self.assertEqual(healed, len(table_list))

    def test_heal_missing_indexes_partial_targets_only_creates_that_column(self):
        table = 'legacy_table'
        self._make_legacy_table(table)

        healed = common_sqlite3.heal_missing_indexes(
            self.db_file, '', [table], [('start_time', 'idx_license_time')])

        self.assertEqual(healed, 1)
        self.assertIn(common_sqlite3.sql_index_name(table, 'start_time', 'idx_license_time'), self._index_names(table))
        self.assertNotIn(common_sqlite3.sql_index_name(table, 'sample_second', 'idx_license'), self._index_names(table))

    def test_heal_missing_indexes_handles_quoted_table_names(self):
        table = 'calibre-perc.d2d'
        self._make_legacy_table(table)

        healed = common_sqlite3.heal_missing_indexes(
            self.db_file, '', [table], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)

        self.assertEqual(healed, 1)
        self.assertEqual(len(self._index_names(table)), 2)

    def test_heal_missing_indexes_empty_table_list_is_a_noop(self):
        healed = common_sqlite3.heal_missing_indexes(
            self.db_file, '', [], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)

        self.assertEqual(healed, 0)

    def test_heal_missing_indexes_uses_the_shared_connection(self):
        table = 'legacy_table'
        self._make_legacy_table(table)
        (result, conn) = common_sqlite3.connect_db_file(self.db_file, mode='write')

        try:
            healed = common_sqlite3.heal_missing_indexes(
                self.db_file, conn, [table], common_sqlite3.LICENSE_USAGE_INDEX_TARGET_LIST)
        finally:
            conn.close()

        self.assertEqual(healed, 1)
        self.assertEqual(len(self._index_names(table)), 2)

    def test_read_only_missing_file(self):
        missing = os.path.join(self.temp_dir.name, 'missing.db')
        (result, connection) = common_sqlite3.connect_db_file(missing, mode='read')
        self.assertEqual(result, 'failed')
        self.assertEqual(connection, '')

    def test_unknown_mode_missing_file_is_read_only_and_creates_nothing(self):
        # Unknown/empty modes must behave like 'read': no auto-created db file
        # (regression: mode='' used to fall through to a RW connect that created
        # a 0-byte file, so a read-only viewer silently mutated the filesystem)
        missing = os.path.join(self.temp_dir.name, 'never_created.db')
        (result, connection) = common_sqlite3.connect_db_file(missing, mode='')
        self.assertEqual(result, 'failed')
        self.assertEqual(connection, '')
        self.assertFalse(os.path.exists(missing))

    def test_write_connection(self):
        (result, connection) = common_sqlite3.connect_db_file(self.db_file, mode='write')
        self.assertEqual(result, 'passed')
        self.assertIsNotNone(connection)
        connection.close()

    def test_corruption_error_classification(self):
        self.assertTrue(common_sqlite3._is_corruption_error(
            sqlite3.DatabaseError('database disk image is malformed')))
        self.assertFalse(common_sqlite3._is_corruption_error(
            sqlite3.OperationalError('database is locked')))
        self.assertFalse(common_sqlite3._quick_check_malformed(('ok',)))
        self.assertTrue(common_sqlite3._quick_check_malformed(('*** in database main ***',)))

    def test_shared_conn_corruption_triggers_heal(self):
        # Sampling passes a shared connection; corruption must still reach the
        # recovery flow instead of being skipped by the old orig_conn guard
        conn = common_sqlite3.connect_rw(self.db_file)

        class FakeCurs:
            def execute(self, *_args, **_kwargs):
                raise sqlite3.DatabaseError('database disk image is malformed')

            def close(self):
                pass

        with mock.patch.object(common_sqlite3, 'connect_preprocess',
                               return_value=('passed', conn, FakeCurs())), \
                mock.patch.object(common_sqlite3, '_heal_malformed_db',
                                  return_value=('failed', '')) as heal:
            common_sqlite3.insert_into_sql_table(
                self.db_file, conn, 'sample', '(1, "alice")', commit=False)

        heal.assert_called_once()
        self.assertTrue(common_sqlite3._is_healed_connection(conn))

    def test_shared_conn_non_corruption_error_does_not_heal(self):
        conn = common_sqlite3.connect_rw(self.db_file)

        class FakeCurs:
            def execute(self, *_args, **_kwargs):
                raise sqlite3.OperationalError('no such table: sample')

            def close(self):
                pass

        with mock.patch.object(common_sqlite3, 'connect_preprocess',
                               return_value=('passed', conn, FakeCurs())), \
                mock.patch.object(common_sqlite3, '_heal_malformed_db') as heal:
            common_sqlite3.insert_into_sql_table(
                self.db_file, conn, 'sample', '(1, "alice")', commit=False)

        heal.assert_not_called()

        try:
            conn.close()
        except Exception:
            pass

    def test_recovery_lock_busy_skips_rebuild(self):
        (lock_file, token) = common_sqlite3._acquire_recovery_lock(self.db_file)
        self.assertTrue(lock_file)
        self.assertTrue(token)

        try:
            with mock.patch.object(common_sqlite3, '_quick_check_malformed',
                                   return_value=True), \
                    mock.patch.object(common_sqlite3, 'MALFORMED_CONFIRM_THRESHOLD', 1):
                (result, connection) = common_sqlite3._heal_malformed_db(self.db_file, '')

            self.assertEqual(result, 'locked')
            self.assertEqual(connection, '')
            self.assertTrue(os.path.isfile(self.db_file))
        finally:
            common_sqlite3._release_recovery_lock(lock_file, token)

    def test_recovery_preserves_corrupt_file_and_writes_marker(self):
        common_sqlite3.insert_into_sql_table(self.db_file, '', 'sample', '(1, "alice")')
        common_sqlite3.insert_into_sql_table(self.db_file, '', 'sample', '(2, "bob")')

        with mock.patch.object(common_sqlite3, '_quick_check_malformed',
                               return_value=True), \
                mock.patch.object(common_sqlite3, 'MALFORMED_CONFIRM_THRESHOLD', 1):
            (result, connection) = common_sqlite3._heal_malformed_db(self.db_file, '')

        self.assertEqual(result, 'passed')
        self.assertNotEqual(connection, '')
        connection.close()

        names = os.listdir(self.temp_dir.name)
        self.assertTrue([n for n in names if '.corrupt.' in n])
        self.assertTrue([n for n in names if n.endswith('.healed')])

        data = common_sqlite3.get_sql_table_data(self.db_file, '', 'sample')
        self.assertEqual(sorted(data['id']), [1, 2])

        healed = common_sqlite3.consume_heal_markers(self.temp_dir.name, 0)
        self.assertGreaterEqual(healed, 1)
        self.assertFalse([n for n in os.listdir(self.temp_dir.name) if n.endswith('.healed')])

    def test_recovery_lock_release_ignores_foreign_token(self):
        (lock_file, token) = common_sqlite3._acquire_recovery_lock(self.db_file)

        try:
            common_sqlite3._release_recovery_lock(lock_file, 'foreign-token')
            self.assertTrue(os.path.exists(lock_file))

            common_sqlite3._release_recovery_lock(lock_file, token)
            self.assertFalse(os.path.exists(lock_file))
        finally:
            common_sqlite3._release_recovery_lock(lock_file, token)

    def test_heal_marker_uses_content_epoch(self):
        common_sqlite3._write_heal_marker(self.db_file, 'recover_ok')
        marker = self.db_file + '.healed'

        self.assertTrue(os.path.isfile(marker))

        # A future `since` must not count a marker whose own epoch is older,
        # even if the filesystem mtime looks newer (NFS clock skew)
        self.assertEqual(common_sqlite3.consume_heal_markers(
            self.temp_dir.name, time.time() + 3600), 0)
        self.assertFalse(os.path.exists(marker))

        common_sqlite3._write_heal_marker(self.db_file, 'recover_ok')
        self.assertEqual(common_sqlite3.consume_heal_markers(self.temp_dir.name, 0), 1)

    def test_heal_marker_same_second_is_counted(self):
        since = time.time()
        common_sqlite3._write_heal_marker(self.db_file, 'recover_ok')

        self.assertEqual(common_sqlite3.consume_heal_markers(self.temp_dir.name, since), 1)

    def test_old_format_marker_uses_mtime(self):
        marker = self.db_file + '.healed'

        with open(marker, 'w') as handle:
            handle.write('{"ts": "old", "event": "recover_ok"}\n')

        self.assertEqual(common_sqlite3.consume_heal_markers(
            self.temp_dir.name, time.time() - 10), 1)

    def test_recovery_failure_keeps_original_and_writes_marker(self):
        common_sqlite3.insert_into_sql_table(self.db_file, '', 'sample', '(1, "alice")')

        with mock.patch.object(common_sqlite3, '_quick_check_malformed',
                               return_value=True), \
                mock.patch.object(common_sqlite3, 'MALFORMED_CONFIRM_THRESHOLD', 1), \
                mock.patch.object(common_sqlite3, '_recover_malformed_db',
                                  side_effect=RuntimeError('boom')):
            (result, connection) = common_sqlite3._heal_malformed_db(self.db_file, '')

        self.assertEqual(result, 'failed')
        self.assertTrue(os.path.isfile(self.db_file))

        names = os.listdir(self.temp_dir.name)
        self.assertFalse([n for n in names if '.corrupt.' in n])
        self.assertTrue([n for n in names if n.endswith('.healed')])

    def test_commit_shared_skips_healed_connection(self):
        connection = sqlite3.connect(self.db_file)

        try:
            self.assertTrue(common_sqlite3.commit_shared(connection))
        finally:
            connection.close()

        healed = sqlite3.connect(self.db_file)
        common_sqlite3._mark_healed_connection(healed)
        healed.close()

        self.assertFalse(common_sqlite3.commit_shared(healed))

    def test_transient_lock_does_not_rebuild_database(self):
        error = sqlite3.OperationalError('database is locked')

        with mock.patch.object(common_sqlite3.sqlite3, 'connect', side_effect=error):
            for _ in range(common_sqlite3.MALFORMED_CONFIRM_THRESHOLD + 1):
                (result, connection) = common_sqlite3._heal_malformed_db(self.db_file, None)

                self.assertEqual(result, 'locked')
                self.assertEqual(connection, '')
                self.assertTrue(os.path.isfile(self.db_file))


class MalformedRecoveryTests(unittest.TestCase):
    def test_quoted_table_names_survive_recovery(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'app.log.db')
            source = sqlite3.connect(path)
            source.execute('CREATE TABLE "app_log_liyanqing.1987" (msg TEXT)')
            source.execute('CREATE TABLE "load_n019-123-001" (msg TEXT)')
            source.execute('CREATE TABLE plain_table (msg TEXT)')
            source.executemany('INSERT INTO "app_log_liyanqing.1987" VALUES (?)',
                               [('a',), ('b',)])
            source.executemany('INSERT INTO "load_n019-123-001" VALUES (?)', [('c',)])
            source.execute("INSERT INTO plain_table VALUES ('d')")
            source.commit()
            source.close()

            target = sqlite3.connect(':memory:')
            common_sqlite3._recover_malformed_db(path, target)
            counts = {name: target.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                      for name in ('app_log_liyanqing.1987', 'load_n019-123-001', 'plain_table')}
            target.close()

            self.assertEqual(counts, {'app_log_liyanqing.1987': 2,
                                      'load_n019-123-001': 1, 'plain_table': 1})


class HealedDbModeTests(unittest.TestCase):
    """F344: a healed db keeps its original (possibly shared) file mode."""

    def test_healed_db_keeps_shared_mode(self):
        with tempfile.TemporaryDirectory() as root:
            db_file = os.path.join(root, 'log.db')

            with open(db_file, 'wb') as handle:
                handle.write(b'this is not a sqlite database at all')

            os.chmod(db_file, 0o666)

            # The write wrappers trigger the passive self-heal; the malformed
            # confirm threshold is 3, so keep writing until the db is rebuilt
            for _ in range(8):
                common_sqlite3.create_sql_table(db_file, '', 't', 'v TEXT')

            self.assertEqual(stat.S_IMODE(os.stat(db_file).st_mode), 0o666)

            conn = sqlite3.connect(db_file)
            conn.execute('CREATE TABLE t2 (v TEXT)')
            conn.close()


if __name__ == '__main__':
    unittest.main()
