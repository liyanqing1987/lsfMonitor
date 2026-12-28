# -*- coding: utf-8 -*-
################################
# File Name   : test_fix_round_remine_and_partial_day.py
# Author      : liyanqing.1987
# Created On  : 2026-11-27
# Description : Regression tests for the --fix round: write_l0 must drop jobs an
#               upstream day no longer has (no ghosts after re-mine), rootcause
#               and tune must buffer per day so a half-copied day never leaks
#               partial rows into their aggregates, and make_target must treat a
#               glued redirect (&>log / >log) as a redirect, not a target.
################################

import os
import sys
import tempfile
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import command, mine, rootcause, storage  # noqa: E402


def make_store(base):
    """Create an empty knowledge store and return its root."""

    root = os.path.join(base, 'lsf')
    flow_conn, trace_conn, _ = storage.open_store(root, 'C')
    flow_conn.close()
    trace_conn.close()

    return root


class WriteL0RemineTests(unittest.TestCase):
    """Re-mining a day that shrank must not leave stale jobs behind."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = make_store(self.temp_dir.name)
        self.day_conn = storage.open_trace_day(self.root, 'C', '20261105')
        self.addCleanup(self.day_conn.close)

    @staticmethod
    def _job_ids(conn):
        return sorted((row[0] for row in conn.execute('SELECT job FROM job')),
                      key=lambda value: (value is None, value))

    def test_remine_with_fewer_jobs_drops_the_missing_ones(self):
        first = [{'job': f'j{index}', 'cluster': 'C', 'date': '20261105',
                  'command': 'make all'} for index in range(5)]
        mine.write_l0(self.day_conn, first)
        self.assertEqual(self._job_ids(self.day_conn), ['j0', 'j1', 'j2', 'j3', 'j4'])

        # Upstream lost j3/j4 (LSF CLEAN_PERIOD); re-mine must reflect exactly
        # this smaller list, not keep the ghosts via INSERT OR REPLACE alone.
        second = [{'job': f'j{index}', 'cluster': 'C', 'date': '20261105',
                   'command': 'make all'} for index in range(3)]
        mine.write_l0(self.day_conn, second)
        self.assertEqual(self._job_ids(self.day_conn), ['j0', 'j1', 'j2'])

    def test_remine_still_drops_ghosts_when_a_job_id_is_blank(self):
        mine.write_l0(self.day_conn, [{'job': f'j{index}', 'cluster': 'C', 'date': '20261105',
                                       'command': 'make all'} for index in range(3)])

        # A blank id reaches incoming as NULL; the ghost diff must not go
        # silently empty on it (NOT IN would match nothing at all here).
        second = [{'job': 'j0', 'cluster': 'C', 'date': '20261105', 'command': 'make all'},
                  {'job': None, 'cluster': 'C', 'date': '20261105', 'command': 'make all'}]
        mine.write_l0(self.day_conn, second)
        self.assertEqual(self._job_ids(self.day_conn), ['j0'])

    def test_remine_to_empty_clears_both_tables(self):
        # A command carrying KEY=VALUE populates job_param; without one the
        # final COUNT assertion would hold even if DELETE FROM job_param were
        # removed, giving no protection against the param-ghost regression.
        mine.write_l0(self.day_conn, [{'job': 'j0', 'cluster': 'C', 'date': '20261105',
                                       'command': 'make all SEED=123'}])
        self.assertEqual(
            self.day_conn.execute('SELECT COUNT(*) FROM job_param').fetchone()[0], 1)

        self.assertEqual(mine.write_l0(self.day_conn, []), 0)
        self.assertEqual(self._job_ids(self.day_conn), [])
        self.assertEqual(
            self.day_conn.execute('SELECT COUNT(*) FROM job_param').fetchone()[0], 0)


class PartialDayBufferTests(unittest.TestCase):
    """A day that fails mid-iteration must contribute zero rows downstream."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = make_store(self.temp_dir.name)
        self.query = ('SELECT job, date, flow_key, user, queue, command, exit_code,'
                      ' term_signal, outcome, rusage_mem, max_mem, run_limit,'
                      ' started_time, finished_time FROM job')

    def test_iter_day_rows_records_skipped_date_when_a_day_is_unreadable(self):
        # A truly unreadable day db (not valid sqlite) must be reported in
        # skipped_dates and contribute no rows, while good days still stream.
        good = storage.open_trace_day(self.root, 'C', '20261101')
        mine.write_l0(good, [{'job': 'g1', 'cluster': 'C', 'date': '20261101',
                              'command': 'make all'}])
        good.close()

        # Write garbage where the day db should be so sqlite3 raises on read.
        broken_path = storage.trace_day_path(self.root, 'C', '20261102')

        with open(broken_path, 'wb') as handle:
            handle.write(b'not a sqlite database')

        skipped = set()
        rows = list(storage.iter_day_rows(self.root, 'C', ['20261101', '20261102'],
                                          self.query, skipped_dates=skipped))

        self.assertIn('20261102', skipped)
        self.assertEqual([row[0] for row in rows], ['g1'])

    def test_rootcause_rebuild_drops_a_day_that_fails_mid_iteration(self):
        # The core partial-day contract: iter_day_rows yields some rows of a
        # corrupt day BEFORE it raises, so a caller without per-day buffering
        # would keep those leaked rows. Build a large day, corrupt its tail so
        # a SELECT streams part of it and then fails, and assert none of that
        # day's failed jobs reach root_cause.
        root = self.root
        day = '20261103'
        conn = storage.open_trace_day(root, 'C', day)
        rows = [{'job': f'p{index}', 'cluster': 'C', 'date': day, 'command': 'vcs -full64',
                 'flow_key': 'vcs', 'outcome': 'tool_error', 'exit_code': '1'}
                for index in range(4000)]
        mine.write_l0(conn, rows)
        conn.close()

        # Overwrite the second half of the file with zeros: the header and early
        # pages stay valid, so the walk streams some rows then hits a malformed
        # page (verified: sqlite3 raises DatabaseError after partial output).
        path = storage.trace_day_path(root, 'C', day)
        size = os.path.getsize(path)
        self.assertGreater(size, 4096)

        with open(path, 'r+b') as handle:
            handle.seek(size // 2)
            handle.write(b'\x00' * (size - size // 2))

        stats = rootcause.rebuild(root, 'C', window_days=7, end_date=day)

        # Every job of the corrupt day was dropped, not partially counted.
        self.assertEqual(stats['jobs'], 0)


class GluedRedirectTests(unittest.TestCase):
    """``make &>log`` / ``make >log`` must not return the redirect as target."""

    class _Profile:
        make_commands = ('make', 'gmake')
        shell_commands = frozenset()
        noise_heads = frozenset()

        @staticmethod
        def is_noise(head):
            return False

    def setUp(self):
        self.profile = self._Profile()
        self.addCleanup(lambda: None)

    def test_glued_redirects_are_not_targets(self):
        for command_text in ('make &>run.log', 'make >build.log',
                             'make 2>build.log 2>&1', 'make > build.log',
                             'make &>>run.log', 'make &>> run.log',
                             'make 1> out.log', 'make 3> x'):
            self.assertIsNone(command.make_target(command_text, self.profile),
                              f'{command_text!r} 的重定向不应被当作 make target')

    def test_real_target_after_separated_redirect(self):
        # A bare operator (``&>>``/``1>``) is followed by a separate target
        # word; the make target must be the word after that, not the file name.
        self.assertEqual(command.make_target('make &>> build.log ncrun_l', self.profile),
                         'ncrun_l')
        self.assertEqual(command.make_target('make 1> out.log ncrun_l', self.profile),
                         'ncrun_l')

    def test_real_target_after_glued_redirect(self):
        self.assertEqual(
            command.make_target('make -j8 &>run.log ncrun_l', self.profile),
            'ncrun_l')


if __name__ == '__main__':
    unittest.main()
