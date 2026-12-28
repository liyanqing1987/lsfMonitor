# -*- coding: utf-8 -*-
################################
# File Name   : test_snapshot_facts.py
# Author      : liyanqing.1987
# Created On  : 2026-11-27
# Description : stats precomputes the two snapshot aggregates report used to
#               re-derive by scanning every day db: the evidence-job set
#               (captured-failure count) and the (status, kind) count map.
#               Both must match the per-day scans exactly, or report would
#               silently change its snapshot coverage / summary numbers.
################################

import collections
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)

from jobMine.engine import snapshot, stats, storage  # noqa: E402


class SnapshotFactsTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='jobmine_snapfacts_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.root, ignore_errors=True))
        f_conn, t_conn, _ = storage.open_store(self.root, 'C')
        f_conn.close()
        t_conn.close()

    def _write_day(self, date, rows):
        conn = storage.open_trace_day(self.root, 'C', date)

        for job, status, kind in rows:
            conn.execute('INSERT OR REPLACE INTO snapshot (job, kind, src_path, dst_path,'
                         ' size, mtime, taken_at, status) VALUES (?, ?, "", "", 0, "", "", ?)',
                         (job, kind, status))

        conn.commit()
        conn.close()

    def test_facts_match_per_day_scan(self):
        rows = [
            ('j1', 'ok', 'output'),          # evidence
            ('j2', 'ok', 'error'),           # evidence
            ('j3', 'ok', 'cwd_log:sim.log'),  # evidence (cwd_log prefix)
            ('j4', 'ok', 'session:flow.json.gz'),  # NOT evidence
            ('j5', 'no_error', 'output'),    # NOT evidence (status)
            ('j2', 'ok', 'output'),          # same job, second evidence kind
        ]
        self._write_day('20261101', rows)

        evidence, counter = stats._snapshot_facts_for_day(self.root, 'C', '20261101')

        self.assertEqual(evidence, {'j1', 'j2', 'j3'})
        self.assertEqual(dict(counter), {
            ('ok', 'output'): 2,
            ('ok', 'error'): 1,
            ('ok', 'cwd_log:sim.log'): 1,
            ('ok', 'session:flow.json.gz'): 1,
            ('no_error', 'output'): 1,
        })

    def test_counter_matches_sql_group_by(self):
        rows = [('j%d' % i, 'ok' if i % 2 else 'no_error', 'kind%d' % (i % 3))
                for i in range(20)]
        self._write_day('20261102', rows)

        _, counter = stats._snapshot_facts_for_day(self.root, 'C', '20261102')

        conn = storage.connect_ro(storage.trace_day_path(self.root, 'C', '20261102'))

        try:
            sql_counter = collections.Counter(
                {(status, kind): count for status, kind, count in conn.execute(
                    'SELECT status, kind, COUNT(*) FROM snapshot GROUP BY 1, 2')})
        finally:
            conn.close()

        self.assertEqual(counter, sql_counter)

    def test_unreadable_day_contributes_nothing(self):
        # No day db exists for this date → empty set + empty counter, no raise.
        evidence, counter = stats._snapshot_facts_for_day(self.root, 'C', '20991231')

        self.assertEqual(evidence, set())
        self.assertEqual(dict(counter), {})


class LowercaseErrorLineTests(unittest.TestCase):
    """The file-level pre-filter and the per-line judgment must agree.

    The pre-filter admits a lowercase plural line ("errors: 3 in module top",
    "failure: cannot open file input.v"). When the per-line judgment rejected
    the same line, the file was archived as no_error and the evidence was lost.
    """

    def test_lowercase_plural_error_is_evidence(self):
        for line in ('errors: 3 in module top',
                     'failure: cannot open file input.v',
                     '1 violation found in clk_gen'):
            self.assertTrue(snapshot._line_has_error(line, ()), line)

    def test_benign_error_wording_stays_clean(self):
        for line in ('no errors encountered',
                     '0 errors, 5 warnings',
                     'info: all good',
                     'error checking mode enabled'):
            self.assertFalse(snapshot._line_has_error(line, ()), line)

    def test_uppercase_still_evidence(self):
        self.assertTrue(snapshot._line_has_error('ERROR: cannot open file', ()))


if __name__ == '__main__':
    unittest.main()
