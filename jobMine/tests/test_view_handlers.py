# -*- coding: utf-8 -*-
################################
# File Name   : test_view_handlers.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : Smoke coverage of every jobmine_view handler on an empty store.
################################

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import source, storage  # noqa: E402

import jobmine_view  # noqa: E402


class EmptyStoreHandlerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        patcher = mock.patch.object(source, 'current_cluster', return_value='C')
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_view(self, argv):
        output, error = io.StringIO(), io.StringIO()

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            return_code = jobmine_view.main(['--db-root', self.root] + argv)

        return return_code, output.getvalue(), error.getvalue()

    @staticmethod
    def last_json(text):
        """Skip any preceding warnings and parse the JSON document."""

        lines = text.splitlines()
        start = next(index for index, line in enumerate(lines)
                     if line.strip().startswith(('[', '{')))

        return json.loads('\n'.join(lines[start:]))

    def test_json_handlers_return_parseable_payloads(self):
        cases = (
            ('list', ['--json', 'list'], list),
            ('show', ['--json', 'show', 'no_such_flow'], list),
            ('diagnose-job', ['--json', 'diagnose', '12345'], list),
            ('diagnose-flow', ['--json', 'diagnose', 'no_such_flow'], list),
            ('user', ['--json', 'user'], dict),
            ('wrappers', ['--json', 'wrappers'], dict),
        )

        for name, argv, expected_type in cases:
            with self.subTest(handler=name):
                return_code, output, _ = self.run_view(argv)
                self.assertEqual(return_code, 0)
                self.assertIsInstance(self.last_json(output), expected_type)

    def test_list_and_show_are_empty(self):
        return_code, output, _ = self.run_view(['--json', 'list'])
        self.assertEqual(return_code, 0)
        self.assertEqual(self.last_json(output), [])

        return_code, output, _ = self.run_view(['--json', 'show', 'no_such_flow'])
        self.assertEqual(return_code, 0)
        self.assertEqual(self.last_json(output), [])

    def test_diagnose_flow_returns_empty_cluster_entry(self):
        return_code, output, _ = self.run_view(['--json', 'diagnose', 'no_such_flow'])

        self.assertEqual(return_code, 0)
        payload = self.last_json(output)
        self.assertEqual([item['cluster'] for item in payload], ['C'])
        self.assertEqual(payload[0]['failures'], [])
        self.assertEqual(payload[0]['recovery'], [])
        # An unbuilt store still reports freshness keys (empty), so consumers
        # never have to special-case their absence.
        self.assertEqual(payload[0]['freshness']['generated_at'], '')

    def test_user_falls_back_to_environment_user(self):
        def read_persona(root, cluster, user, max_age_days):
            return {'user': user, 'cluster': cluster, 'available': True}

        with mock.patch.dict(os.environ, {'USER': 'fallback-user'}), \
                mock.patch.object(jobmine_view.persona_engine, 'read_persona',
                                  side_effect=read_persona):
            return_code, output, _ = self.run_view(['--json', 'user'])

        self.assertEqual(return_code, 0)
        payload = self.last_json(output)
        self.assertEqual(payload['persona']['user'], 'fallback-user')
        self.assertTrue(payload['persona']['available'])

    def test_user_without_persona_stays_empty(self):
        """No cache + accessible queues must not fabricate a persona payload."""

        with mock.patch.dict(os.environ, {'USER': 'no-cache-user'}), \
                mock.patch.object(jobmine_view.persona_engine, 'read_persona',
                                  return_value={'available': False}), \
                mock.patch.object(jobmine_view.core.persona_live, 'accessible_queues',
                                  return_value=['adamf']):
            return_code, output, _ = self.run_view(['--json', 'user'])

        self.assertEqual(return_code, 0)
        self.assertEqual(self.last_json(output), {'persona': {}})

    def test_user_json_stays_parseable_when_bqueues_fails(self):
        """A failed bqueues must not print its error into the JSON stdout."""

        with mock.patch.dict(os.environ, {'USER': 'alice'}), \
                mock.patch.object(jobmine_view.persona_engine, 'read_persona',
                                  return_value={'available': True, 'user': 'alice'}), \
                mock.patch.object(jobmine_view.core.persona_live.shutil, 'which',
                                  return_value='/x/bqueues'), \
                mock.patch.object(jobmine_view.core.persona_live.common_lsf.common, 'run_command',
                                  return_value=(1, b'', b'LSF is down')):
            return_code, output, _ = self.run_view(['--json', 'user'])

        self.assertEqual(return_code, 0)
        # The whole stdout must be one JSON document: a bqueues failure printed
        # ahead of it would make json.loads fail.
        self.assertEqual(json.loads(output)['persona']['user'], 'alice')


class DiagnoseFreshnessTests(unittest.TestCase):
    """diagnose must state which windows built the verdict and how old it is.

    stats and rootcause use different windows (30d vs 7d by default), so a
    single "data is N days old" line would hide the口径 mismatch.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name

        for database, schema, values in (
                ('flow.db', storage.FLOW_SCHEMA,
                 {'generated_at': '2026-11-14T20:28:02', 'stats_window_days': '30',
                  'stats_start': '20261002', 'stats_end': '20261031'}),
                ('case.db', storage.CASE_SCHEMA,
                 {'rootcause_window_days': '7', 'rootcause_start': '20261025',
                  'rootcause_end': '20261031'})):
            connection = storage.connect(os.path.join(storage.store_dir(self.root, 'C'), database),
                                         schema)

            try:
                storage.set_meta(connection, values)
            finally:
                connection.close()

    def test_windows_and_lag_are_reported(self):
        summary_dict = jobmine_view.freshness(self.root, 'C')

        self.assertEqual(summary_dict['generated_at'], '2026-11-14T20:28:02')
        self.assertEqual(summary_dict['stats_window_days'], '30')
        self.assertEqual(summary_dict['rootcause_window_days'], '7')
        self.assertEqual(summary_dict['rootcause_start'], '20261025')
        self.assertIsInstance(summary_dict['data_lag_days'], int)
        self.assertGreaterEqual(summary_dict['data_lag_days'], 0)

    def test_missing_metadata_degrades_to_empty_values(self):
        with tempfile.TemporaryDirectory() as fresh_root:
            summary_dict = jobmine_view.freshness(fresh_root, 'C')

        self.assertEqual(summary_dict['generated_at'], '')
        self.assertIsNone(summary_dict['data_lag_days'])

    def test_print_freshness_handles_absent_store(self):
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            jobmine_view.print_freshness({'generated_at': '', 'data_lag_days': None})

        self.assertIn('no build timestamp', output.getvalue())

    def test_print_freshness_shows_both_windows(self):
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            jobmine_view.print_freshness(jobmine_view.freshness(self.root, 'C'))

        text = output.getvalue()
        self.assertIn('stats window    : 30 天 (20261002..20261031)', text)
        self.assertIn('rootcause window: 7 天 (20261025..20261031)', text)


class DriftedStoreJsonTests(unittest.TestCase):
    """A schema-drifted store must not break the --json stdout contract.

    main() runs the schema check before the handler prints its payload, so
    the drift warning has to go to stderr; anything on stdout in front of
    the JSON document makes consumers' json.loads fail.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        patcher = mock.patch.object(source, 'current_cluster', return_value='C')
        patcher.start()
        self.addCleanup(patcher.stop)
        storage.WARNED_SCHEMA_DRIFT.clear()
        self.addCleanup(storage.WARNED_SCHEMA_DRIFT.clear)

        flow_conn, _, _ = storage.open_store(self.root, 'C')
        storage.set_meta(flow_conn, {'schema_version': '1'})
        flow_conn.close()

    def test_drift_warning_stays_off_json_stdout(self):
        output, error = io.StringIO(), io.StringIO()

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            return_code = jobmine_view.main(['--db-root', self.root, '--json', 'list'])

        self.assertEqual(return_code, 0)
        self.assertIn('schema is v1', error.getvalue())
        self.assertEqual(json.loads(output.getvalue()), [])


class TrendAndRecoveryTests(unittest.TestCase):
    """show trend / show recovery expose data that was mined but unreadable."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        patcher = mock.patch.object(source, 'current_cluster', return_value='C')
        patcher.start()
        self.addCleanup(patcher.stop)

        flow_conn, _, _ = storage.open_store(self.root, 'C')
        flow_conn.execute("INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
                          " fail_rate, resolution_status, status) VALUES ('make sim', 'make sim',"
                          " 'dv', 'project', 30, 2, 10.0, 'resolved', 'active')")
        flow_conn.executemany('INSERT INTO flow_day (flow_key, date, jobs, users, fails)'
                              ' VALUES (?, ?, ?, ?, ?)',
                              [('make sim', '20261115', 10, 2, 1),
                               ('make sim', '20261116', 20, 2, 5)])
        flow_conn.execute("INSERT INTO episode (episode_id, cluster, user, project, cwd, date) VALUES"
                          " ('ep1', 'C', 'u1', 'p1', '/w', '20261116')")
        flow_conn.executemany('INSERT INTO episode_job (episode_id, job, seq, date, flow_key)'
                              ' VALUES (?, ?, ?, ?, ?)',
                              [('ep1', '100', 0, '20261116', 'make sim'),
                               ('ep1', '101', 1, '20261116', 'make sim')])
        flow_conn.executemany('INSERT INTO episode_edge (episode_id, from_job, to_job, relation,'
                              ' detail) VALUES (?, ?, ?, ?, ?)',
                              [('ep1', '100', '101', 'retry', ''),
                               ('ep1', '100', '101', 'param_change', 'WAVE:0->1'),
                               ('ep1', '100', '101', 'flow_change', 'make sim->make run')])
        flow_conn.commit()
        flow_conn.close()

    def run_view(self, argv):
        output, error = io.StringIO(), io.StringIO()

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            return_code = jobmine_view.main(['--db-root', self.root] + argv)

        return return_code, output.getvalue(), error.getvalue()

    def test_trend_returns_daily_series(self):
        return_code, output, _ = self.run_view(['--json', 'show', 'make sim', 'trend'])

        self.assertEqual(return_code, 0)
        days = json.loads(output)['make sim']
        self.assertEqual([day['date'] for day in days], ['20261115', '20261116'])
        self.assertEqual(days[1]['fails'], 5)

    def test_recovery_skips_retry_and_orders_reproducible_first(self):
        return_code, output, _ = self.run_view(['--json', 'show', 'make sim', 'recovery'])

        self.assertEqual(return_code, 0)
        edges = json.loads(output)['make sim']
        relations = [edge['relation'] for edge in edges]

        # A bare retry carries no fix to reproduce, so it is not listed.
        self.assertNotIn('retry', relations)
        self.assertEqual(relations[0], 'param_change',
                         '可直接复现的改动必须排在其他改动之前')
        self.assertEqual(edges[0]['detail'], 'WAVE:0->1')

    def test_recovery_reports_counts_for_unlisted_relations(self):
        _, output, _ = self.run_view(['show', 'make sim', 'recovery'])

        self.assertIn('param_change 1', output)
        self.assertIn('flow_change 1', output)

    def test_unknown_flow_warns_on_stderr_and_returns_zero(self):
        for section in ('trend', 'recovery'):
            with self.subTest(section=section):
                return_code, output, error = self.run_view(['show', 'no_such_flow', section])

                self.assertEqual(return_code, 0)
                self.assertEqual(output, '')
                self.assertIn('no recovery edges' if section == 'recovery'
                              else 'no daily series', error)


class UnresolvableClusterTests(unittest.TestCase):
    """F21084: an unresolvable cluster is a failure, not an empty store —
    every subcommand must exit 1 instead of exit-0 empty output."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name

    def run_view(self, argv):
        output, error = io.StringIO(), io.StringIO()

        with mock.patch.object(source, 'current_cluster', return_value=''), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            return_code = jobmine_view.main(['--db-root', self.root] + argv)

        return return_code, output.getvalue(), error.getvalue()

    def test_list_exits_nonzero_without_cluster(self):
        return_code, output, error = self.run_view(['list'])

        self.assertEqual(return_code, 1)
        self.assertEqual(output.strip(), '')
        self.assertIn('cannot determine the current cluster', error)

    def test_diagnose_exits_nonzero_without_cluster(self):
        return_code, _output, _error = self.run_view(['diagnose', '12345'])
        self.assertEqual(return_code, 1)


if __name__ == '__main__':
    unittest.main()
