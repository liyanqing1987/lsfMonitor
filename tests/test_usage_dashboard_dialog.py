# -*- coding: utf-8 -*-
################################
# File Name   : test_usage_dashboard_dialog.py
# Author      : liyanqing.1987
# Created On  : 2026-11-26
# Description : Usage dashboard aggregation: launch stats, sampler freshness
#               (rowid-tail read) and the administrator check
#               (config.py administrators).
################################

import datetime
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from gui import usage_dashboard_dialog
from gui.usage_dashboard_dialog import (is_administrator, _launch_stats,
                                         _max_sample_time, _parse_tool)


def _make_log_db(path, rows_by_user):
    """Create a log.db with one app_log_<user> table per given user."""
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE app_log_demo_user (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                 'date TEXT, time TEXT, user TEXT, login_user TEXT, cwd TEXT, command TEXT, host TEXT)')

    for row in rows_by_user:
        conn.execute('INSERT INTO app_log_demo_user (date, time, user, login_user, cwd, command, host) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?)', row)

    conn.commit()
    conn.close()


def _make_sampler_db(path, sample_time):
    """Create a one-table sampler db with the given last sample_time."""
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE queue_normal (sample_second INTEGER, sample_time TEXT, run INTEGER)')
    conn.execute('INSERT INTO queue_normal VALUES (1, ?, 1)', (sample_time,))
    conn.commit()
    conn.close()


class ParseToolTests(unittest.TestCase):
    def test_wrapper_path_and_py_suffix_map_to_tool_name(self):
        self.assertEqual(_parse_tool('/opt/bin/bmonitor -t JOBS'), 'bmonitor')
        self.assertEqual(_parse_tool('bmonitor.py -j 123'), 'bmonitor')

    def test_empty_command(self):
        self.assertEqual(_parse_tool(''), '(unknown)')
        self.assertEqual(_parse_tool(None), '(unknown)')


class LaunchStatsTests(unittest.TestCase):
    def test_stats_aggregate_users_and_tools(self):
        # Dates are relative to today so the week/month columns stay stable.
        today = datetime.date.today()
        recent = today.isoformat()
        month_only = (today - datetime.timedelta(days=20)).isoformat()
        old = (today - datetime.timedelta(days=60)).isoformat()

        with tempfile.TemporaryDirectory() as base:
            db_file = os.path.join(base, 'log.db')
            _make_log_db(db_file, [
                (recent, '10:00:00', 'demo_user', 'demo_user', '/tmp', 'bmonitor -t JOBS', 'h1'),
                (recent, '11:00:00', 'demo_user', 'demo_user', '/tmp', 'bmonitor_cli jobs', 'h1'),
                (month_only, '09:00:00', 'demo_user', 'demo_user', '/tmp', 'bmonitor -t JOBS', 'h1'),
                (old, '09:00:00', 'demo_user', 'demo_user', '/tmp', 'license_monitor', 'h1'),
            ])

            with mock.patch.object(usage_dashboard_dialog, '_log_db_file', return_value=db_file):
                stats = _launch_stats()

            self.assertEqual(stats['total'], 4)
            self.assertEqual(stats['users'], 1)
            self.assertEqual(stats['user_rows'][0][0], 'demo_user')
            self.assertEqual(stats['user_rows'][0][1], 4)
            self.assertEqual(stats['user_rows'][0][4], recent)

            # Row shape is [tool, total, week, month]; the week/month columns
            # must be counted per tool, not left at zero.
            tools = {row[0]: row[1:] for row in stats['tool_rows']}
            self.assertEqual(tools['bmonitor'], [2, 1, 2])
            self.assertEqual(tools['bmonitor_cli'], [1, 1, 1])
            self.assertEqual(tools['license_monitor'], [1, 0, 0])

    def test_days_window_limits_totals(self):
        # Relative dates: a hardcoded "recent" date would drop out of the
        # 7-day window a week later and fail on its own.
        today = datetime.date.today()
        recent = today.isoformat()
        old = (today - datetime.timedelta(days=60)).isoformat()

        with tempfile.TemporaryDirectory() as base:
            db_file = os.path.join(base, 'log.db')
            _make_log_db(db_file, [
                (recent, '10:00:00', 'demo_user', 'demo_user', '/tmp', 'bmonitor', 'h1'),
                (old, '10:00:00', 'demo_user', 'demo_user', '/tmp', 'bmonitor', 'h1'),
            ])

            with mock.patch.object(usage_dashboard_dialog, '_log_db_file', return_value=db_file):
                stats = _launch_stats(days=7)

            self.assertEqual(stats['total'], 1)
            self.assertEqual(stats['users'], 1)

    def test_missing_db_returns_empty_stats(self):
        with mock.patch.object(usage_dashboard_dialog, '_log_db_file', return_value=''):
            stats = _launch_stats()

        self.assertEqual(stats['total'], 0)
        self.assertEqual(stats['user_rows'], [])
        self.assertEqual(stats['tool_rows'], [])


class SamplerFreshnessTests(unittest.TestCase):
    def test_fresh_and_stale_rows(self):
        # A sample from one hour ago is fresh; one from two days ago is stale.
        fresh_sample = (datetime.datetime.now()
                        - datetime.timedelta(hours=1)).strftime('%Y%m%d_%H%M%S')
        stale_sample = (datetime.datetime.now()
                        - datetime.timedelta(hours=48)).strftime('%Y%m%d_%H%M%S')
        fresh_db = os.path.join(tempfile.mkdtemp(), 'fresh.db')
        stale_db = os.path.join(tempfile.mkdtemp(), 'stale.db')

        with tempfile.TemporaryDirectory() as base:
            os.makedirs(os.path.join(base, 'lsf', 'TEST_CLUSTER'), exist_ok=True)
            _make_sampler_db(fresh_db, fresh_sample)
            os.rename(fresh_db, os.path.join(base, 'lsf', 'TEST_CLUSTER', 'queue.db'))
            os.makedirs(os.path.join(base, 'license', 'license_server', '1700@lic1', 'vdb'), exist_ok=True)
            _make_sampler_db(stale_db, stale_sample)
            os.rename(stale_db, os.path.join(base, 'license', 'license_server', '1700@lic1', 'vdb', 'utilization.db'))

            with mock.patch.object(usage_dashboard_dialog, '_resolve_subsystem_db_root',
                                   side_effect=lambda name: os.path.join(base, name)):
                rows = usage_dashboard_dialog._sampler_freshness()

        self.assertEqual(len(rows), 2)
        # Stalest first: the 48h license row before the 1h LSF row.
        self.assertEqual([row[0] for row in rows],
                         ['1700@lic1 / vdb', 'LSF TEST_CLUSTER'])
        self.assertFalse(rows[0][4])
        self.assertTrue(rows[1][4])

    def test_readable_tail_matches_last_sample(self):
        with tempfile.TemporaryDirectory() as base:
            db_file = os.path.join(base, 'queue.db')
            # Sampler rows are append-only and time-ordered: the rowid tail IS
            # the newest sample, which is the contract _max_sample_time relies on
            _make_sampler_db(db_file, '20261125_130000')
            conn = sqlite3.connect(db_file)
            conn.execute("INSERT INTO queue_normal VALUES (2, '20261126_130000', 1)")
            conn.commit()
            conn.close()

            self.assertEqual(_max_sample_time(db_file), '20261126_130000')

    def test_fresh_after_short_circuits_on_any_fresh_table(self):
        # A healthy db must still be recognised as fresh when a short-circuit
        # bound is supplied (the scan stops at the first table past it).
        with tempfile.TemporaryDirectory() as base:
            db_file = os.path.join(base, 'utilization.db')
            _make_sampler_db(db_file, '20261126_120000')
            conn = sqlite3.connect(db_file)
            conn.execute('CREATE TABLE feature_b (sample_second INTEGER, sample_time TEXT)')
            conn.execute("INSERT INTO feature_b VALUES (1, '20261126_130000')")
            conn.commit()
            conn.close()

            self.assertGreaterEqual(
                _max_sample_time(db_file, '20261126_100000'), '20261126_100000')

    def test_frozen_old_table_does_not_mask_fresh_one(self):
        # License dbs hold one table per feature; a feature dropped from lmstat
        # leaves its table frozen. The newest table must win, not the first.
        with tempfile.TemporaryDirectory() as base:
            db_file = os.path.join(base, 'utilization.db')
            _make_sampler_db(db_file, '20200101_000000')
            conn = sqlite3.connect(db_file)
            conn.execute('CREATE TABLE feature_new (sample_second INTEGER, sample_time TEXT, in_use INTEGER)')
            conn.execute("INSERT INTO feature_new VALUES (1, '20261126_130000', 1)")
            conn.commit()
            conn.close()

            self.assertEqual(_max_sample_time(db_file), '20261126_130000')

    def test_missing_db_returns_empty_string(self):
        self.assertEqual(_max_sample_time('/nonexistent/x.db'), '')


class AdministratorTests(unittest.TestCase):
    def test_config_py_administrators(self):
        config = mock.Mock()
        config.administrators = 'root alice'

        with mock.patch.object(usage_dashboard_dialog.common_config, 'load_default_config', return_value=config):
            self.assertTrue(is_administrator('alice'))
            self.assertFalse(is_administrator('bob'))

    def test_unset_administrators_default_to_root(self):
        # Old deployments' config.py predates this variable: root must keep
        # working (and only root) without an upgrade step
        with mock.patch.object(usage_dashboard_dialog.common_config, 'load_default_config', return_value=None):
            self.assertTrue(is_administrator('root'))
            self.assertFalse(is_administrator('anyone'))

    def test_all_keyword_admits_everyone(self):
        config = mock.Mock()
        config.administrators = 'ALL'

        with mock.patch.object(usage_dashboard_dialog.common_config, 'load_default_config', return_value=config):
            self.assertTrue(is_administrator('anyone'))

    def test_license_administrators_are_a_separate_concept(self):
        # config.py administrators must be the ONLY source: a name listed in
        # a config_license module attribute must not grant dashboard access
        license_config = mock.Mock(spec=['license_administrators'])
        license_config.license_administrators = 'carol'

        with mock.patch.object(usage_dashboard_dialog.common_config, 'load_default_config', return_value=None):
            self.assertFalse(is_administrator('carol'))

    def test_administrators_list_does_not_crash(self):
        # Writing administrators as a Python list is natural; .split() on it
        # raises inside the panel-menu registration slot, where an unhandled
        # exception aborts the whole GUI.
        config = mock.Mock(spec=['administrators'])
        config.administrators = ['root', 'alice']

        with mock.patch.object(usage_dashboard_dialog.common_config, 'load_default_config',
                               return_value=config):
            self.assertTrue(is_administrator('alice'))
            self.assertFalse(is_administrator('bob'))


class DashboardTableOrderTests(unittest.TestCase):
    """The documented default order is Total descending for the user/tool
    tables and least-fresh first for the sampler table."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _make_dialog(self):
        dialog = usage_dashboard_dialog.UsageDashboardDialog.__new__(
            usage_dashboard_dialog.UsageDashboardDialog)
        dialog._load_thread = None
        dialog._load_overlay = None

        return dialog

    def test_fill_table_restores_total_descending(self):
        from PyQt5.QtWidgets import QTableWidget
        dialog = self._make_dialog()
        table = QTableWidget(0, 2)
        table._numeric_columns = {1}

        dialog._fill_table(table, [['alice', 2], ['bob', 1]], sort_column=1)

        self.assertEqual([table.item(row, 0).text() for row in range(table.rowCount())],
                         ['alice', 'bob'])

    def test_fill_table_restores_least_fresh_first(self):
        from PyQt5.QtWidgets import QTableWidget
        dialog = self._make_dialog()
        table = QTableWidget(0, 2)
        table._numeric_columns = {1}

        dialog._fill_table(table, [['fresh', 1], ['stale', 97]], sort_column=1)

        self.assertEqual([table.item(row, 0).text() for row in range(table.rowCount())],
                         ['stale', 'fresh'])

    def test_fill_table_sorts_by_fourth_column_like_refresh(self):
        # _refresh sorts the sampler table by column 3 (hours since last
        # sample); the two cases above only ever exercise column 1, so a wrong
        # column index at that call site would go unnoticed.
        from PyQt5.QtWidgets import QTableWidget
        dialog = self._make_dialog()
        table = QTableWidget(0, 4)
        table._numeric_columns = {3}

        dialog._fill_table(table, [['a', 'x', 'y', 1], ['b', 'x', 'y', 97]], sort_column=3)

        self.assertEqual([table.item(row, 0).text() for row in range(table.rowCount())],
                         ['b', 'a'])

    def test_fill_table_sets_tooltip(self):
        from PyQt5.QtWidgets import QTableWidget
        dialog = self._make_dialog()
        table = QTableWidget(0, 1)

        dialog._fill_table(table, [['/ic/software/cad_tools/bin/lsfMonitor.py']])

        self.assertEqual(table.item(0, 0).toolTip(), '/ic/software/cad_tools/bin/lsfMonitor.py')


if __name__ == '__main__':
    unittest.main()
