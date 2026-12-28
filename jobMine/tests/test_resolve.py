# -*- coding: utf-8 -*-
################################
# File Name   : test_resolve.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : `jobmine resolve` keyword filtering for pending flows, the
#               interaction between flow folding and --limit, and the
#               flow_pending fail_rate computation.
################################

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import jobmine_core, profile, storage  # noqa: E402


def make_args(**overrides):
    values = dict(keyword='', stage='', project='', user='', cwd='',
                  no_dispatch=False, include_pending=False, limit=50,
                  json=True, db_root='', cluster='C', profile='',
                  date='', days=1, window=30)
    values.update(overrides)

    return argparse.Namespace(**values)


def run_resolve(root, args):
    output = io.StringIO()

    with mock.patch.object(jobmine_core.source, 'current_cluster', return_value='C'), \
            contextlib.redirect_stdout(output):
        jobmine_core.cmd_resolve(args, profile.Profile.load(),
                                 type('Cfg', (), {'db_path': root})())

    return json.loads(output.getvalue())


class ResolvePendingFilterTests(unittest.TestCase):
    def test_include_pending_respects_keyword(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, _, _ = storage.open_store(root, 'C')
            flow_conn.execute(
                "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                " fail_rate, first_seen, last_seen, resolution_status, status, is_dispatch)"
                " VALUES ('make sim','make sim','dv','project','C',5,1,0,"
                "'20261101','20261105','resolved','active',0)")
            flow_conn.execute(
                "INSERT INTO flow_pending (flow_key, first_seen, last_seen, days,"
                " jobs, users, fail_rate, entry_command) VALUES"
                " ('make sim_pending','20261101','20261102',2,4,1,0,'make sim_pending')")
            flow_conn.execute(
                "INSERT INTO flow_pending (flow_key, first_seen, last_seen, days,"
                " jobs, users, fail_rate, entry_command) VALUES"
                " ('make unrelated','20261101','20261102',2,4,1,0,'make unrelated')")
            flow_conn.commit()
            flow_conn.close()

            results = run_resolve(root, make_args(keyword='sim', include_pending=True,
                                                  db_root=root))
            keys = {item['flow_key'] for item in results}

            self.assertIn('make sim', keys)
            self.assertIn('make sim_pending', keys)
            self.assertNotIn('make unrelated', keys)


class ResolveScopeFoldLimitTests(unittest.TestCase):
    def test_limit_applies_after_folding(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, _, _ = storage.open_store(root, 'C')

            for i in range(60):
                flow_conn.execute(
                    "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                    " fail_rate, first_seen, last_seen, resolution_status, status, is_dispatch)"
                    " VALUES (?, 'make famA', 'rtl', ?, 'C', ?, 3, 0,"
                    " '20261101', '20261105', 'active', 'active', 0)",
                    (f'make famA @ tb_{i:02d}', f'tb_{i:02d}', 150 - i))

            for name, jobs in (('make famB', 50), ('make famC', 40)):
                flow_conn.execute(
                    "INSERT INTO flow (flow_key, entry_command, stage, scope, clusters, jobs, users,"
                    " fail_rate, first_seen, last_seen, resolution_status, status, is_dispatch)"
                    " VALUES (?, ?, 'rtl', '', 'C', ?, 3, 0,"
                    " '20261101', '20261105', 'active', 'active', 0)", (name, name, jobs))

            flow_conn.commit()
            flow_conn.close()

            results = run_resolve(root, make_args(limit=50, db_root=root))
            keys = {item['flow_key'] for item in results}

            # The variant-heavy famA family must not eat the whole limit
            self.assertIn('make famB', keys)
            self.assertIn('make famC', keys)

            # The folded parent must aggregate every variant, not only the
            # ones that happened to fit under the raw LIMIT
            fama = next(item for item in results if item['flow_key'] == 'make famA')
            self.assertEqual(fama['jobs'], 7230)


class FlowPendingFailRateTests(unittest.TestCase):
    """F503: flow_pending fail_rate is computed from the entry, not 0.0."""

    def test_fail_rate_computed_from_cum_fails(self):
        from engine import mine

        entry = {'first_seen': '20261101', 'last_seen': '20261110', 'cum_days': 3,
                 'cum_jobs': 10, 'cum_users': 4, 'entry_command': 'make run',
                 'cum_fails': 5, 'jobs': 10, 'exit': Counter()}

        row = mine.pending_row(entry)

        self.assertEqual(row[5], 50.0)

    def test_missing_cum_fails_is_a_loud_error(self):
        from engine import mine

        # cum_fails is injected for every valid item before pending_row runs;
        # a caller that skips the injection is a bug to fix at the caller,
        # not a silent 0% to misread
        entry = {'first_seen': '20261101', 'last_seen': '20261110', 'cum_days': 3,
                 'cum_jobs': 10, 'cum_users': 4, 'entry_command': 'make run',
                 'jobs': 10, 'exit': Counter({'<empty>': 8})}

        with self.assertRaises(KeyError):
            mine.pending_row(entry)


if __name__ == '__main__':
    unittest.main()
