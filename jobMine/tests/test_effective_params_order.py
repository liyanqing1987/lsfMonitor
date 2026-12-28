# -*- coding: utf-8 -*-
################################
# File Name   : test_effective_params_order.py
# Author      : liyanqing.1987
# Created On  : 2026-11-23
# Description : effective_params merges same-named TCL config variables from
#               multiple config files of one flow revision; without an
#               explicit ORDER BY the winner depends on row order, so the same
#               flow can report different values on repeated diagnoses.
################################

import json
import os
import sys
import tempfile
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import jobmine_core, storage  # noqa: E402


def _flow_db_conn(root, cluster):
    return storage.open_store(root, cluster)[0]


class EffectiveParamsOrderTests(unittest.TestCase):
    def _make_store(self, analyze=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root, cluster = tmp.name, 'C'
        flow_conn = _flow_db_conn(root, cluster)
        flow_conn.execute("INSERT INTO flow (flow_key, entry_command, stage, scope, jobs,"
                          " users, fail_rate, resolution_status, status, current_revision)"
                          " VALUES ('cmd:run', 'run', 'dv', 'project', 1, 1, 0.0,"
                          " 'resolved', 'active', 1)")
        # z_first.tcl inserts first (rowid order), a_second.tcl second. With
        # only the composite-PK index driving the join the plan returns rows in
        # path order (a first); after ANALYZE the planner flips to the other
        # order (z first) — so without an explicit ORDER BY the winner of a
        # same-named variable depends on the query plan, not on any contract.
        for index, (path, seed) in enumerate((('z_first.tcl', '111'), ('a_second.tcl', '222'))):
            digest = 'hash_%d' % index
            parsed = json.dumps({'kind': 'tcl', 'variables': {'SEED': seed}})
            flow_conn.execute(
                "INSERT INTO config_file (hash, path, kind, parsed, first_seen, last_seen,"
                " is_current) VALUES (?, ?, 'tcl', ?, '20261123', '20261123', 1)",
                (digest, path, parsed))
            flow_conn.execute(
                "INSERT INTO flow_config_ref (flow_key, revision, path, hash)"
                " VALUES ('cmd:run', 1, ?, ?)", (path, digest))

        if analyze:
            flow_conn.execute('ANALYZE')

        flow_conn.commit()
        flow_conn.close()

        trace_root = os.path.join(storage.store_dir(root, cluster), 'trace')
        os.makedirs(trace_root, exist_ok=True)
        day_conn = storage.open_trace_day(root, cluster, '20261123')
        day_conn.execute("INSERT INTO job (job, user, project, queue, command, cwd, outcome,"
                         " flow_key) VALUES ('1', 'u', 'p', 'q', 'cmd', '/w', 'fail',"
                         " 'cmd:run')")
        day_conn.commit()
        day_conn.close()

        return root

    def test_same_named_variable_is_plan_independent(self):
        # Both plans (index order and ANALYZE-flipped order) must report the
        # same value: the winner follows the explicit ORDER BY r.path
        # contract, not the query plan.
        for analyze in (False, True):
            with self.subTest(analyze=analyze):
                root = self._make_store(analyze=analyze)
                result = jobmine_core.effective_params(root, 'C', '1')
                seed = next(item for item in result['params'] if item['param'] == 'SEED')
                self.assertEqual(seed['value'], '222')


if __name__ == '__main__':
    unittest.main()
