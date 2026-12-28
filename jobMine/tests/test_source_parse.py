# -*- coding: utf-8 -*-
################################
# File Name   : test_source_parse.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : parse_job_info must extract every bjobs -UF field without
#               guessing.
################################

import getpass
import os
import sys
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import source  # noqa: E402


# Trimmed from a real `bjobs -UF <jobid>` output: the event lines, resource
# usage block and the trailing "Output File"/"Error File" stanza are all
# preserved verbatim.
BJOBS_UF_TEXT = """\
Job <12345>, Job Name <sim_top>, User <alice>, Project <demo>, Status <EXIT>, Queue <normal>
Job Description <MemoryModify[1.0, 2.0]>
Mon Nov  3 10:00:00: Submitted from host <login01>, CWD <scratch/demo/alice/sim>, \
Output File <scratch/demo/alice/sim/sim.log>, Error File <scratch/demo/alice/sim/sim.err>;
Mon Nov  3 10:00:01: Started 2 Task(s) on Host(s) <compute01> <compute02>, \
Execution Home </home/alice>, Execution CWD <scratch/demo/alice/sim>;
Mon Nov  3 10:00:02: Resource usage collected.
     The CPU time used is 12.5 seconds.
     MEM: 1.2 Gbytes;  SWAP: 0 Mbytes;  NTHREADS: 8;  MPSCHED: 0
     MAX MEM: 2.0 Gbytes;  AVG MEM: 1.5 Gbytes
     RUNLIMIT
     15.0 min
Mon Nov  3 10:05:00: Exited with exit code 2.
Eligible pending time (seconds): 12.5
Ineligible pending time (seconds): 2.5
"""


class ParseJobInfoTests(unittest.TestCase):
    def test_all_structured_fields(self):
        parsed = source.parse_job_info(BJOBS_UF_TEXT)

        self.assertEqual(parsed['output_file'], 'scratch/demo/alice/sim/sim.log')
        self.assertEqual(parsed['error_file'], 'scratch/demo/alice/sim/sim.err')
        self.assertEqual(parsed['submit_host'], 'login01')
        self.assertEqual(parsed['exec_host'], 'compute01')
        self.assertEqual(parsed['exec_home'], '/home/alice')
        self.assertEqual(parsed['memory_modify'], 'MemoryModify[1.0, 2.0]')
        self.assertEqual(parsed['cpu_seconds'], 12.5)
        self.assertEqual(parsed['max_mem_gb'], 2.0)
        self.assertEqual(parsed['avg_mem_gb'], 1.5)
        self.assertEqual(parsed['run_limit_min'], 15.0)
        self.assertEqual(parsed['pending_seconds'], 15.0)

    def test_event_lines(self):
        parsed = source.parse_job_info(BJOBS_UF_TEXT)
        events = parsed['events']

        self.assertEqual(len(events), 4)
        self.assertEqual(events[0], {
            'time': 'Mon Nov  3 10:00:00',
            'event': 'Submitted from host <login01>, CWD <scratch/demo/alice/sim>,'
                     ' Output File <scratch/demo/alice/sim/sim.log>,'
                     ' Error File <scratch/demo/alice/sim/sim.err>;'})
        self.assertTrue(events[1]['event'].startswith('Started 2 Task(s)'))
        self.assertEqual(events[2]['event'], 'Resource usage collected.')
        self.assertEqual(events[3]['event'], 'Exited with exit code 2.')

    def test_missing_fields_stay_absent(self):
        parsed = source.parse_job_info('Job <1>, Job Name <x>, User <u>, Status <PEND>\n')

        self.assertEqual(parsed, {'events': []})
        self.assertNotIn('cpu_seconds', parsed)
        self.assertNotIn('pending_seconds', parsed)
        self.assertNotIn('output_file', parsed)

    def test_empty_and_none_input(self):
        self.assertEqual(source.parse_job_info(''), {'events': []})
        self.assertEqual(source.parse_job_info(None), {'events': []})

    def test_single_pending_window_keeps_float(self):
        parsed = source.parse_job_info('Eligible pending time (seconds): 7.25\n')

        self.assertEqual(parsed['pending_seconds'], 7.25)

    def test_event_like_line_without_timestamp_is_ignored(self):
        parsed = source.parse_job_info('Not a timestamp: just text\n'
                                       'Mon Nov  3 10:00:00: real event\n')

        self.assertEqual(parsed['events'], [{'time': 'Mon Nov  3 10:00:00',
                                             'event': 'real event'}])


class IterJobsCwdTests(unittest.TestCase):
    """bjobs -UF prints the submitted-from directory as a literal ($HOME) when
    the job was submitted from home. Every downstream consumer (snapshot log
    scan, deconstruct structure walk, flow_key scope) tests it with isdir(),
    so the literal has to be expanded before the record leaves iter_jobs."""

    def _iter_jobs_over(self, cwd_value):
        return self._iter_jobs_as(cwd_value, getpass.getuser())

    def test_home_literal_is_expanded(self):
        records = self._iter_jobs_over('$HOME/proj/sim')
        self.assertEqual(records[0]['cwd'], os.path.expandvars('$HOME/proj/sim'))
        self.assertNotIn('$HOME', records[0]['cwd'])

    def test_bare_home_literal_is_expanded(self):
        records = self._iter_jobs_over('$HOME')
        self.assertEqual(records[0]['cwd'], os.path.expanduser('~'))

    def test_tilde_prefix_is_expanded(self):
        records = self._iter_jobs_over('~/proj/sim')
        self.assertEqual(records[0]['cwd'], os.path.expanduser('~/proj/sim'))

    def test_absolute_cwd_is_untouched(self):
        records = self._iter_jobs_over('/proj/top/sim')
        self.assertEqual(records[0]['cwd'], '/proj/top/sim')

    def test_unknown_variable_is_left_alone(self):
        records = self._iter_jobs_over('$UNSET_VAR/proj')
        self.assertEqual(records[0]['cwd'], '$UNSET_VAR/proj')

    def _iter_jobs_as(self, cwd_value, user):
        import sqlite3
        import tempfile

        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, '20261105.db')
            connection = sqlite3.connect(db_path)
            connection.execute('CREATE TABLE job (job TEXT, cwd TEXT, user TEXT)')
            connection.execute('INSERT INTO job VALUES (?, ?, ?)', ('123', cwd_value, user))
            connection.commit()
            connection.close()

            return list(source.iter_jobs(db_path, ('job', 'cwd', 'user')))

    def test_home_literal_resolves_against_job_owner(self):
        # A job owned by root must not be filed under the mining process's own
        # home: the literal has to resolve against the job owner's passwd entry.
        import pwd

        records = self._iter_jobs_as('$HOME/run', 'root')
        self.assertEqual(records[0]['cwd'], os.path.join(pwd.getpwnam('root').pw_dir, 'run'))

        if pwd.getpwnam('root').pw_dir != os.path.expanduser('~'):
            self.assertNotEqual(records[0]['cwd'], os.path.expandvars('$HOME/run'))

    def test_home_literal_unknown_owner_keeps_literal(self):
        # No passwd entry: keep the literal so isdir() rejects it downstream,
        # instead of silently filing the job under the mining user's home.
        records = self._iter_jobs_as('$HOME/run', 'no_such_owner_zz')
        self.assertEqual(records[0]['cwd'], '$HOME/run')

    def test_braced_home_and_repeated_home_are_expanded(self):
        # ${HOME} is the same shell spelling as $HOME, and every occurrence
        # must be replaced, not only the first one.
        home = os.path.expanduser('~')
        self.assertEqual(self._iter_jobs_as('${HOME}/run', getpass.getuser())[0]['cwd'],
                         f'{home}/run')
        self.assertEqual(self._iter_jobs_as('$HOME/a/$HOME/b', getpass.getuser())[0]['cwd'],
                         f'{home}/a/{home}/b')

    def test_other_users_tilde_is_not_glued_to_owner_home(self):
        # "~root/x" names another account's home; gluing it to the owner's
        # home yields a plausible-looking but wrong path, so keep it literal.
        records = self._iter_jobs_as('~root/x', getpass.getuser())
        self.assertEqual(records[0]['cwd'], '~root/x')

    def test_owner_lookup_failure_keeps_literal(self):
        # An NSS backend error is not "no such user": one bad lookup must not
        # abort the whole day's mining with an escaping exception.
        from unittest import mock

        with mock.patch('pwd.getpwnam', side_effect=OSError('NSS backend down')):
            records = self._iter_jobs_as('$HOME/run', 'somebody')

        self.assertEqual(records[0]['cwd'], '$HOME/run')


if __name__ == '__main__':
    unittest.main()
