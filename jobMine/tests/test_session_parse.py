# -*- coding: utf-8 -*-
################################
# File Name   : test_session_parse.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : vManager session parsing must never abort a build on a
#               malformed file, and must expose dispatch resources, launch
#               summary and control definitions.
################################

import gzip
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import mine, session_parse  # noqa: E402


class SessionParseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp_dir.name, 'flow.json.gz')

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write(self, data, compressed=True):
        if compressed:
            with gzip.open(self.path, 'wt', encoding='utf-8') as handle:
                json.dump(data, handle)
        else:
            with open(self.path, 'w', encoding='utf-8') as handle:
                json.dump(data, handle)

    def test_valid_session_summary(self):
        self._write({'flow': {'fqn': 'session_a', 'number-of-jobs': 12,
                              'max-runs-in-parallel': 4},
                     'job-definitions': [
                         {'cmd-type': 'RUN', 'fqn': 'tests.t1', 'logical-name': 'l1'},
                         {'cmd-type': 'COMPILE', 'fqn': 'c1'},
                         {'cmd-type': 'RUN', 'fqn': 'tests.t2'},
                     ]})

        summary = session_parse.parse_session_summary(self.path)

        self.assertEqual(summary['session_name'], 'session_a')
        self.assertEqual(summary['jobs'], 12)
        self.assertEqual(summary['parallel'], 4)
        self.assertEqual(summary['groups'], {'RUN': 2, 'COMPILE': 1})
        self.assertEqual(len(summary['tests']), 2)

    def test_malformed_structures_return_none_or_empty(self):
        cases = [
            [],
            {'flow': ['bad'], 'job-definitions': []},
            {'flow': {}, 'job-definitions': 'not-a-list'},
            {'flow': {}, 'job-definitions': {'a': 1}},
            {'flow': {}, 'job-definitions': 7},
        ]

        for index, data in enumerate(cases):
            with self.subTest(index=index):
                self._write(data)

                self.assertFalse(session_parse.parse_session_summary(self.path))

    def test_non_dict_entries_are_skipped(self):
        self._write({'flow': {}, 'job-definitions': [1, 'x', None, {'cmd-type': 'RUN'}]})

        summary = session_parse.parse_session_summary(self.path)

        self.assertEqual(summary['groups'], {'RUN': 1})
        self.assertEqual(len(summary['tests']), 1)

    def test_unreadable_and_oversized_files(self):
        self.assertIsNone(session_parse.parse_session_summary(
            os.path.join(self.temp_dir.name, 'missing.json.gz')))

        with open(self.path, 'wb') as handle:
            handle.write(b'not gzip, not json')

        self.assertIsNone(session_parse.parse_session_summary(self.path))

        self._write({'flow': {}, 'job-definitions': []})

        self.assertIsNone(session_parse.parse_session_summary(self.path, max_bytes=8))

    def test_scalar_type_mismatch_is_normalized(self):
        self._write({'flow': {'fqn': 123, 'number-of-jobs': [1, 2],
                              'max-runs-in-parallel': 'bad'},
                     'job-definitions': [{'cmd-type': 'RUN'}]})

        summary = session_parse.parse_session_summary(self.path)

        self.assertEqual(summary['session_name'], 'flow.json.gz')
        self.assertEqual(summary['jobs'], 1)
        self.assertEqual(summary['parallel'], 0)

    def test_plain_json_fallback(self):
        self._write({'flow': {'fqn': 'plain'}, 'job-definitions': []}, compressed=False)

        summary = session_parse.parse_session_summary(self.path)

        self.assertEqual(summary['session_name'], 'plain')

    def test_default_limit_admits_a_10mb_session(self):
        # IC1 flow.json.gz decompresses to p50 5MB / p90 28MB; the old 8MB
        # default rejected 44% of real sessions. A ~10MB payload must load.
        self._write({'flow': {'fqn': 'big', 'number-of-jobs': 2},
                     'job-definitions': [{'cmd-type': 'RUN', 'fqn': 'a___b___c',
                                          'args': ['x' * (10 * 1024 * 1024)]}]})

        summary = session_parse.parse_session_summary(self.path)

        self.assertIsNotNone(summary)
        self.assertEqual(summary['session_name'], 'big')
        self.assertEqual(len(session_parse.parse_session_jobs(self.path)), 1)

    def test_explicit_limit_still_bounds_reads(self):
        self._write({'flow': {'fqn': 's'}, 'job-definitions': [{'args': ['x' * 2000]}]})

        self.assertIsNone(session_parse.parse_session_summary(self.path, max_bytes=500))
        self.assertEqual(session_parse.parse_session_jobs(self.path, max_bytes=500), [])


class WriteSessionProfilesTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp_dir.name, 'flow.json.gz')

        with gzip.open(self.path, 'wt', encoding='utf-8') as handle:
            json.dump([], handle)

        self.flow_conn = sqlite3.connect(':memory:')
        self.flow_conn.execute('CREATE TABLE flow (flow_key TEXT, is_dispatch INTEGER,'
                               ' current_revision INTEGER)')
        self.flow_conn.execute('CREATE TABLE flow_session (flow_key TEXT, revision INTEGER,'
                               ' session_name TEXT, jobs INTEGER, parallel INTEGER,'
                               ' groups TEXT, tests TEXT, updated TEXT,'
                               " dispatch_params TEXT DEFAULT '', log_path TEXT DEFAULT '',"
                               " queuing_policy TEXT DEFAULT '', tools TEXT DEFAULT '',"
                               ' logical_jobs INTEGER DEFAULT 0)')
        self.flow_conn.execute('CREATE TABLE flow_session_job (flow_key TEXT, session_name TEXT,'
                               ' job_name TEXT, logical TEXT, cmd_type TEXT, tool TEXT,'
                               ' dispatch_params TEXT, estimated_seconds INTEGER, log_hint TEXT,'
                               " outcome TEXT DEFAULT '', exit_code TEXT DEFAULT '', updated TEXT,"
                               ' PRIMARY KEY (flow_key, session_name, job_name))')
        self.flow_conn.execute("INSERT INTO flow VALUES ('cmd:vm', 1, 2)")
        self.day_conn = sqlite3.connect(':memory:')
        self.day_conn.execute('CREATE TABLE job (job TEXT, flow_key TEXT, job_name TEXT,'
                              " outcome TEXT DEFAULT '', exit_code TEXT DEFAULT '')")
        self.day_conn.execute('CREATE TABLE snapshot (job TEXT, kind TEXT, dst_path TEXT)')
        self.day_conn.execute("INSERT INTO job (job, flow_key) VALUES ('101', 'cmd:vm')")
        self.launch_path = os.path.join(self.temp_dir.name, 'jobs_manager_launch.json')
        self.day_conn.execute("INSERT INTO snapshot VALUES ('101', 'session:flow.json.gz', ?)",
                              (self.path,))
        self.day_conn.execute("INSERT INTO snapshot VALUES"
                              " ('101', 'session:jobs_manager_launch.json', ?)",
                              (self.launch_path,))

    def tearDown(self):
        self.flow_conn.close()
        self.day_conn.close()
        self.temp_dir.cleanup()

    def test_bad_session_is_skipped_without_raising(self):
        written = mine.write_session_profiles(self.flow_conn, self.day_conn, 'DEMO', '20261107')

        self.assertEqual(written, 0)
        self.assertEqual(self.flow_conn.execute('SELECT COUNT(*) FROM flow_session').fetchone()[0], 0)

    def test_valid_session_is_attached(self):
        with gzip.open(self.path, 'wt', encoding='utf-8') as handle:
            json.dump({'flow': {'fqn': 's1', 'number-of-jobs': 3},
                       'job-definitions': [
                           {'cmd-type': 'RUN', 'fqn': 'sess___grp___case',
                            'command': 'xrun -f run.f', 'args': ['-l', 'case.log']},
                           {'cmd-type': 'PRE_GROUP', 'fqn': 'sess___grp___pre'}]}, handle)

        with open(self.launch_path, 'w', encoding='utf-8') as handle:
            json.dump({'dispatch-params': '-q dv -R "rusage[mem=8000]"',
                       'log': '/tmp/vm_brun.log', 'jobs': 3,
                       'queuing-policy': 'VSIF_ORDER'}, handle)

        self.day_conn.execute("UPDATE job SET job_name = 'sess___grp___case__run_1',"
                              " outcome = 'tool_error', exit_code = '1' WHERE job = '101'")
        written = mine.write_session_profiles(self.flow_conn, self.day_conn, 'DEMO', '20261107')

        self.assertEqual(written, 1)
        row = self.flow_conn.execute(
            'SELECT flow_key, revision, session_name, jobs, dispatch_params, log_path,'
            ' queuing_policy, tools, logical_jobs FROM flow_session').fetchone()

        self.assertEqual(row[:4], ('cmd:vm', 2, 's1', 3))
        self.assertEqual(row[4], '-q dv -R "rusage[mem=8000]"')
        self.assertEqual(row[5], '/tmp/vm_brun.log')
        self.assertEqual(row[6], 'VSIF_ORDER')
        self.assertEqual(json.loads(row[7]), {'xrun': 1})
        self.assertEqual(row[8], 2)

        jobs_list = self.flow_conn.execute(
            'SELECT job_name, cmd_type, tool, log_hint, outcome, exit_code'
            ' FROM flow_session_job ORDER BY job_name').fetchall()

        self.assertEqual(jobs_list[0][:4], ('sess___grp___case', 'RUN', 'xrun', 'case.log'))
        self.assertEqual(jobs_list[0][4:], ('tool_error', '1'))
        self.assertEqual(jobs_list[1][1:3], ('PRE_GROUP', ''))

    def test_shared_session_file_is_parsed_once_per_path(self):
        # An array job shares one session file across thousands of snapshot
        # rows (52x on IC1); the cache must be keyed by path, not (job, path).
        with gzip.open(self.path, 'wt', encoding='utf-8') as handle:
            json.dump({'flow': {'fqn': 's1', 'number-of-jobs': 2},
                       'job-definitions': [{'cmd-type': 'RUN', 'fqn': 'sess___grp___case'}]},
                      handle)

        for job in range(102, 105):
            self.day_conn.execute(
                "INSERT INTO job (job, flow_key, job_name) VALUES (?, 'cmd:vm', ?)",
                (str(job), f'j{job}'))
            self.day_conn.execute(
                "INSERT INTO snapshot VALUES (?, 'session:flow.json.gz', ?)", (str(job), self.path))

        from engine import session_parse as sp
        calls = []
        original = sp.parse_session_summary

        def counting(path, max_bytes=None):
            calls.append(path)
            return original(path, max_bytes=max_bytes)

        with mock.patch.object(mine.session_parse, 'parse_session_summary', counting):
            written = mine.write_session_profiles(self.flow_conn, self.day_conn, 'DEMO', '20261107')

        # one call per distinct path: the shared flow.json.gz once, plus the
        # launch sidecar inserted by setUp
        self.assertEqual(calls.count(self.path), 1)
        self.assertEqual(len(calls), len(set(calls)))
        self.assertEqual(written, 1)

    def test_shared_path_registers_every_job_not_only_first(self):
        # A cache hit must still register the job: when the first job sharing a
        # session file is not a dispatch flow, the later dispatch job must not
        # be dropped (F10236).
        self.day_conn.execute('DELETE FROM snapshot')
        self.day_conn.execute('DELETE FROM job')

        with gzip.open(self.path, 'wt', encoding='utf-8') as handle:
            json.dump({'flow': {'fqn': 's1', 'number-of-jobs': 2},
                       'job-definitions': [{'cmd-type': 'RUN', 'fqn': 'sess___grp___case'}]},
                      handle)

        self.flow_conn.execute("INSERT INTO flow VALUES ('cmd:other', 0, 1)")
        self.day_conn.execute("INSERT INTO job (job, flow_key) VALUES ('201', 'cmd:other')")
        self.day_conn.execute("INSERT INTO job (job, flow_key) VALUES ('202', 'cmd:vm')")
        self.day_conn.execute(
            "INSERT INTO snapshot VALUES ('201', 'session:flow.json.gz', ?)", (self.path,))
        self.day_conn.execute(
            "INSERT INTO snapshot VALUES ('202', 'session:flow.json.gz', ?)", (self.path,))

        written = mine.write_session_profiles(self.flow_conn, self.day_conn, 'DEMO', '20261107')

        self.assertEqual(written, 1)
        self.assertEqual(
            self.flow_conn.execute('SELECT flow_key FROM flow_session').fetchall(),
            [('cmd:vm',)])

    def test_max_session_bytes_is_passed_to_parse(self):
        with gzip.open(self.path, 'wt', encoding='utf-8') as handle:
            json.dump({'flow': {'fqn': 's1'}, 'job-definitions': []}, handle)

        seen = []
        original = session_parse.parse_session_summary

        def spy(path, max_bytes=None):
            seen.append(max_bytes)
            return original(path, max_bytes=max_bytes)

        with mock.patch.object(mine.session_parse, 'parse_session_summary', spy):
            mine.write_session_profiles(self.flow_conn, self.day_conn, 'DEMO', '20261107',
                                        max_session_bytes=1234)

        self.assertTrue(seen)
        self.assertEqual(set(seen), {1234})


class LaunchSummaryTests(unittest.TestCase):
    def test_launch_summary_reads_dispatch_resources(self):
        with tempfile.TemporaryDirectory() as base:
            launch_path = os.path.join(base, 'jobs_manager_launch.json')

            with open(launch_path, 'w', encoding='utf-8') as handle:
                json.dump({'name': 's__0_JOBS_MANAGER', 'dir': '/chain_0',
                           'log': '/chain_0/vm_brun.log',
                           'dispatch-params': '-q dv -R "rusage[mem=8000]"',
                           'jobs': 20, 'queuing-policy': 'VSIF_ORDER', 'drm': 'local'}, handle)

            summary = session_parse.parse_launch_summary(launch_path)

        self.assertEqual(summary['dispatch_params'], '-q dv -R "rusage[mem=8000]"')
        self.assertEqual(summary['log'], '/chain_0/vm_brun.log')
        self.assertEqual(summary['jobs'], 20)
        self.assertEqual(summary['queuing_policy'], 'VSIF_ORDER')


class SessionJobDefinitionTests(unittest.TestCase):
    def _write_flow(self, definitions):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = os.path.join(temp_dir.name, 'flow.json.gz')

        with gzip.open(path, 'wt', encoding='utf-8') as handle:
            json.dump({'flow': {'fqn': 's1'}, 'job-definitions': definitions}, handle)

        return path

    def test_session_jobs_extract_tool_and_log_hint(self):
        path = self._write_flow([
            {'cmd-type': 'RUN', 'fqn': 'sess___grp___case', 'logical-name': '3',
             'command': 'xrun -f run.f', 'args': ['-l', 'case.log'],
             'dispatch-params': '-q dv', 'estimated-duration': 120},
            {'cmd-type': 'PRE_GROUP', 'fqn': 'sess___grp___pre', 'command': 'PRE_GROUP'}])

        jobs_list = session_parse.parse_session_jobs(path)

        self.assertEqual(len(jobs_list), 2)
        self.assertEqual(jobs_list[0]['tool'], 'xrun')
        self.assertEqual(jobs_list[0]['log_hint'], 'case.log')
        self.assertEqual(jobs_list[0]['estimated_seconds'], 120)
        self.assertEqual(jobs_list[1]['tool'], '')

    def test_control_definition_without_tool_is_not_counted(self):
        path = self._write_flow([
            {'cmd-type': 'RUN', 'fqn': 'sess___grp___a', 'command': 'RUN'},
            {'cmd-type': 'RUN', 'fqn': 'sess___grp___b', 'command': 'vcs -f run.f'}])

        summary = session_parse.parse_session_summary(path)

        self.assertEqual(summary['tools'], {'vcs': 1})


if __name__ == '__main__':
    unittest.main()
