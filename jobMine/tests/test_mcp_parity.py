# -*- coding: utf-8 -*-
################################
# File Name   : test_mcp_parity.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : Regression tests for MCP server functional parity.
################################

import importlib.util
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_LICENSE_TEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'test_mcp_helpers.py')
_spec = importlib.util.spec_from_file_location('test_mcp_helpers_base', _LICENSE_TEST)
_test_mcp_helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_test_mcp_helpers)

load_server_module = _test_mcp_helpers.load_server_module


class McpParityTests(unittest.TestCase):
    """不变量：补全的工具返回与 view 同源的数据。"""

    @classmethod
    def setUpClass(cls):
        cls.module = load_server_module()

    def _with_store(self, flow_rows=(), entry_rows=(), param_rows=(), step_rows=(),
                    variable_rows=(), recovery_rows=()):
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        flow_conn.executemany('INSERT INTO flow (flow_key, entry_command, stage, scope, jobs,'
                              ' users, fail_rate, resolution_status, status) VALUES'
                              ' (?, ?, ?, ?, ?, ?, ?, ?, ?)', flow_rows)
        flow_conn.executemany('INSERT INTO flow_entry (flow_key, cwd, entry_type, entry_path,'
                              ' entry_target, jobs) VALUES (?, ?, ?, ?, ?, ?)', entry_rows)
        flow_conn.executemany('INSERT INTO flow_param (flow_key, param, value, count)'
                              ' VALUES (?, ?, ?, ?)', param_rows)
        flow_conn.executemany('INSERT INTO flow_step (flow_key, revision, seq, step, target, tool)'
                              ' VALUES (?, ?, ?, ?, ?, ?)', step_rows)
        flow_conn.executemany('INSERT INTO flow_variable (flow_key, revision, name, value)'
                              ' VALUES (?, ?, ?, ?)', variable_rows)
        flow_conn.executemany('INSERT INTO failure_recovery (flow_key, failure_signature,'
                              ' action_type, action_detail, attempts, successes, confidence,'
                              ' sample_jobs) VALUES (?, ?, ?, ?, ?, ?, ?, ?)', recovery_rows)
        flow_conn.commit()
        flow_conn.close()
        trace_conn.close()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        return tmp.name

    def test_resolve_flow_folds_scope_variants(self):
        self._with_store(flow_rows=[
            ('make ncrun', 'make ncrun', 'dv', 'project', 100, 3, 1.0, 'resolved', 'active'),
            ('make ncrun @ tb_chn', 'make ncrun', 'dv', 'project', 40, 2, 0.0, 'resolved', 'active'),
        ])

        results = self.module.resolve_flows({'keyword': 'ncrun', 'limit': 50})

        keys = [item['flow_key'] for item in results]
        self.assertIn('make ncrun', keys)
        self.assertNotIn('make ncrun @ tb_chn', keys, 'scope 变体必须折叠进父行')
        parent = next(item for item in results if item['flow_key'] == 'make ncrun')
        self.assertEqual(parent['jobs'], 140, '折叠后 jobs 为聚合值')
        self.assertTrue(parent.get('variants'), '折叠行必须带 variants 列表')

    def test_get_flow_steps_returns_chain(self):
        # Steps are read through v_flow_step_current, which joins on
        # flow.current_revision; a fixture without that column looks like a
        # store whose flow has no current revision.
        self._with_store(flow_rows=[
            ('make ncrun', 'make ncrun', 'dv', 'project', 100, 3, 1.0, 'resolved', 'active')],
            step_rows=[('make ncrun', 1, 1, 'synth', 'top', 'dc_shell'),
                       ('make ncrun', 1, 2, 'pr', 'top', 'innovus')],
            variable_rows=[('make ncrun', 1, 'SEED', '7')])
        self._set_current_revision('make ncrun')

        results = self.module.get_flow_steps({'flow_key': 'make ncrun'})

        self.assertEqual(len(results), 1)
        self.assertEqual([s['step'] for s in results[0]['steps']], ['synth', 'pr'])
        self.assertEqual(results[0]['source'], 'knowledge')
        # Same fields as jobmine_view show steps: dropping them was the drift
        # this test exists to catch.
        self.assertIn('source_file', results[0]['steps'][0])
        self.assertEqual(results[0]['variables'][0]['name'], 'SEED')

    def test_get_flow_params_returns_domain(self):
        self._with_store(flow_rows=[
            ('make ncrun', 'make ncrun', 'dv', 'project', 100, 3, 1.0, 'resolved', 'active')],
            param_rows=[('make ncrun', 'SEED', '1', 30), ('make ncrun', 'SEED', '2', 5)])

        results = self.module.get_flow_params({'flow_key': 'make ncrun'})

        self.assertEqual([p['value'] for p in results[0]['params']], ['1', '2'])

    def _set_current_revision(self, flow_key):
        """Point a flow at its mined revision (the views join on it)."""

        flow_db = self.module.storage.store_dir(self.module.STATE['db_root'], 'C')
        connection = self.module.storage.connect(os.path.join(flow_db, 'flow.db'),
                                                 self.module.storage.FLOW_SCHEMA)
        connection.execute('UPDATE flow SET current_revision = 1 WHERE flow_key = ?', (flow_key,))
        connection.commit()
        connection.close()

    def test_recommend_resources_includes_mem_prediction(self):
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        flow_conn.execute('INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,'
                          " fail_rate, resolution_status, status) VALUES ('make ncrun',"
                          " 'make ncrun SEED=1', 'dv', 'project', 100, 3, 1.0, 'resolved',"
                          " 'active')")
        flow_conn.execute("INSERT INTO flow_entry (flow_key, cwd, entry_type, entry_path,"
                          " entry_target, jobs) VALUES ('make ncrun', '/w', 'makefile',"
                          " 'Makefile', 'ncrun', 100)")
        flow_conn.execute("INSERT INTO flow_resource_stat (flow_key, queue, samples, mem_p50,"
                          " mem_p95, runtime_p50, runtime_p95, cpu_p95) VALUES"
                          " ('make ncrun', 'normal', 10, 1.0, 2.0, 30.0, 60.0, 4.0)")
        flow_conn.commit()
        trace_conn.close()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        # Prediction now runs inside jobmine_core.flow_resources, so that is
        # the module whose reference must be replaced.
        predict_module = self.module.jobmine_core.mem_predict
        original_predict = predict_module.predict
        self.addCleanup(setattr, predict_module, 'predict', original_predict)
        predict_module.predict = lambda job_dict: 12.5

        results = self.module.recommend_resources({'flow_key': 'make ncrun'})

        self.assertIn('mem_prediction_gb', results[0], '资源建议必须含 memPrediction 预测')
        self.assertEqual(results[0]['mem_prediction_gb'], 12.5)

    def _resource_store(self, queue_count):
        """Build a one-flow store with `queue_count` resource rows."""

        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        flow_conn.execute('INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,'
                          " fail_rate, resolution_status, status) VALUES ('make ncrun',"
                          " 'make ncrun', 'dv', 'project', 100, 3, 1.0, 'resolved', 'active')")

        for index in range(queue_count):
            flow_conn.execute('INSERT INTO flow_resource_stat (flow_key, queue, samples, mem_p50,'
                              ' mem_p95, runtime_p50, runtime_p95, cpu_p95) VALUES'
                              " ('make ncrun', ?, 10, 1.0, 2.0, 30.0, 60.0, 4.0)",
                              ('q%d' % index,))

        flow_conn.commit()
        trace_conn.close()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

    def test_recommend_resources_returns_every_queue(self):
        # A hard limit=10 dropped queues ranked after the tenth, while
        # jobmine_view show resource returns all of them.
        self._resource_store(12)
        predict_module = self.module.jobmine_core.mem_predict
        original_predict = predict_module.predict
        self.addCleanup(setattr, predict_module, 'predict', original_predict)
        predict_module.predict = lambda job_dict: 1.0

        results = self.module.recommend_resources({'flow_key': 'make ncrun'})

        self.assertEqual(len(results), 12, 'MCP 必须返回全部队列，与 view 一致')

    def test_recommend_resources_reports_unavailable_reason(self):
        # An empty mem_prediction_gb without its cause reads as "no prediction
        # needed"; the CLI prints the reason, the MCP must carry it too.
        self._resource_store(1)
        predict_module = self.module.jobmine_core.mem_predict
        original_predict = predict_module.predict
        original_reason = predict_module.unavailable_reason
        self.addCleanup(setattr, predict_module, 'predict', original_predict)
        self.addCleanup(setattr, predict_module, 'unavailable_reason', original_reason)
        predict_module.predict = lambda job_dict: None
        predict_module.unavailable_reason = lambda: 'model not built'

        results = self.module.recommend_resources({'flow_key': 'make ncrun'})

        self.assertIsNone(results[0]['mem_prediction_gb'])
        self.assertEqual(results[0]['mem_prediction_unavailable'], 'model not built')

    def test_resolve_flow_schema_exposes_filters(self):
        # The handler reads no_dispatch/include_pending; leaving them out of the
        # inputSchema made both filters unreachable for MCP clients.
        tool = next(item for item in self.module.TOOLS
                    if item.data['name'] == 'resolve_flow')
        properties = (tool.data.get('inputSchema') or {}).get('properties', {})

        for key in ('no_dispatch', 'include_pending'):
            self.assertIn(key, properties, 'resolve_flow schema 必须暴露 %s' % key)
            self.assertEqual(properties[key]['type'], 'boolean')

    def test_get_job_context_includes_root_cause_fields(self):
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')

        # job rows live in the per-day trace db under trace/, not trace.db
        import os as _os

        trace_root = _os.path.join(storage.store_dir(tmp.name, 'C'), 'trace')
        _os.makedirs(trace_root, exist_ok=True)
        day_conn = storage.open_trace_day(tmp.name, 'C', '20261116')
        day_conn.execute("INSERT INTO job (job, user, project, queue, command, cwd, outcome,"
                         " flow_key) VALUES ('1', 'u', 'p', 'q', 'cmd', '/w', 'fail',"
                         " 'make ncrun')")
        day_conn.commit()
        day_conn.close()
        trace_conn.close()
        flow_conn.close()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        results = self.module.job_context({'job': '1'})

        self.assertIn('root_cause', results[0], 'job 上下文必须含 root cause（F9701 对等缺口）')
        self.assertIn('category', results[0]['root_cause'])
        self.assertIn('recovery', results[0])

    def test_wrapper_candidates_reads_tune_report(self):
        import json

        root = self._with_store()
        report_path = os.path.join(root, 'C', 'jobmine', 'tune_report.json')

        with open(report_path, 'w', encoding='utf-8') as handle:
            json.dump({'wrapper_candidates': [
                {'command': 'mywrapper.sh', 'jobs': 500, 'users': 8,
                 'payload_tools': {' innovus': 300}, 'suggestion': 'add'}]}, handle)

        payload = self.module.list_wrapper_candidates({'limit': 10})

        self.assertEqual(payload['candidates'][0]['command'], 'mywrapper.sh')
        self.assertEqual(payload['candidates'][0]['jobs'], 500)

    def _with_job_day(self, job, flow_key, case_rows=()):
        """Build a store whose only job lives in a per-day trace database."""

        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        case_conn.executemany('INSERT INTO failure_case (case_id, flow_key, cluster, signature,'
                              ' jobs, fails, fail_rate, outcome)'
                              ' VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                              [('c%d' % index,) + row for index, row in enumerate(case_rows)])
        case_conn.commit()
        flow_conn.commit()
        trace_conn.close()
        flow_conn.close()
        case_conn.close()

        day_conn = storage.connect(storage.trace_day_path(tmp.name, 'C', '20261116'),
                                   storage.TRACE_DAY_SCHEMA)
        day_conn.execute('INSERT INTO job (job, command, cwd, user, project, queue,'
                         ' flow_key, outcome, exit_code)'
                         ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                         (job, 'make ncrun_l', '/w', 'u1', 'p', 'q', flow_key,
                          'tool_error', '2'))
        day_conn.commit()
        day_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        return tmp.name

    def test_diagnose_failure_finds_job_in_day_db(self):
        # L0 moved to trace/<date>.db in v9; a lookup against the global
        # trace.db silently returned no job at all.
        self._with_job_day('45086716', 'make ncrun_l',
                           case_rows=[('make ncrun_l', 'C', 'exit=2 term=-', 10, 4, 40.0,
                                       'tool_error'),
                                      ('make sim_run', 'C', 'exit=1 term=-', 10, 1, 10.0,
                                       'tool_error')])

        results = self.module.diagnose_failure({'job': '45086716'})

        jobs_list = [item for item in results if item.get('job') == '45086716']
        self.assertEqual(len(jobs_list), 1, '按作业诊断必须读到该作业的 L0 行')
        self.assertEqual(jobs_list[0]['flow_key'], 'make ncrun_l')
        self.assertEqual(jobs_list[0]['exit_code'], '2')

    def test_diagnose_failure_scopes_cases_to_job_flow(self):
        # Without the job's flow the cases came from unrelated top failures.
        self._with_job_day('45086716', 'make ncrun_l',
                           case_rows=[('make ncrun_l', 'C', 'exit=2 term=-', 10, 4, 40.0,
                                       'tool_error'),
                                      ('make sim_run', 'C', 'exit=1 term=-', 99, 1, 1.0,
                                       'tool_error')])

        results = self.module.diagnose_failure({'job': '45086716'})
        case_flows = {item['flow_key'] for item in results if 'case' in item}

        self.assertEqual(case_flows, {'make ncrun_l'},
                         '按作业诊断的失败案例必须限定在该作业的 flow')

    def test_get_flow_recovery_pages_past_core_limit(self):
        # core.flow_recovery caps SQL rows; the MCP tool must widen that cap to
        # limit+offset, otherwise offset>=40 returns nothing even though the
        # counts field says more edges exist.
        flow_key = 'make ncrun'
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        flow_conn.execute('INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,'
                          " fail_rate, resolution_status, status) VALUES (?, ?, 'dv',"
                          " 'project', 100, 3, 1.0, 'resolved', 'active')",
                          (flow_key, flow_key))
        flow_conn.execute("INSERT INTO episode (episode_id, cluster, user, date)"
                          " VALUES ('e1', 'C', 'u', '20261116')")
        flow_conn.execute("INSERT INTO episode_job (episode_id, job, seq, date, flow_key)"
                          " VALUES ('e1', 'j0', 0, '20261116', ?)", (flow_key,))

        for index in reversed(range(60)):
            flow_conn.execute("INSERT INTO episode_edge (episode_id, from_job, to_job,"
                              " relation, detail) VALUES ('e1', 'j0', ?, 'param_change', 'SEED')",
                              ('j%d' % (index + 1),))

        flow_conn.commit()
        trace_conn.close()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        first_page = self.module.get_flow_recovery({'flow_key': flow_key})
        second_page = self.module.get_flow_recovery({'flow_key': flow_key,
                                                     'limit': 20, 'offset': 40})

        self.assertEqual(len(first_page[0]['edges']), 40)
        self.assertEqual(len(second_page[0]['edges']), 20,
                         'offset=40 必须能翻到第 41 条以后的边')
        # The pages must cover every edge exactly once. Like the diagnose_failure
        # tie test, the tiebreaker itself is not exercised: SQLite's DISTINCT
        # temp B-tree already yields a stable order, so removing the to_job
        # tiebreaker still pages correctly here.
        first_targets = {edge['to_job'] for edge in first_page[0]['edges']}
        second_targets = {edge['to_job'] for edge in second_page[0]['edges']}

        self.assertFalse(first_targets & second_targets, '翻页不得出现重复边')
        self.assertEqual(len(first_targets | second_targets), 60,
                         '两页并集必须覆盖全部 60 条边')

    def test_diagnose_failure_matches_scope_variants(self):
        # Cases may be stored only under "<flow> @ <scope>"; an equality match
        # returned nothing while the CLI's prefix range found them.
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        flow_conn.execute("INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,"
                          " fail_rate, resolution_status, status) VALUES ('make ncrun',"
                          " 'make ncrun', 'dv', 'project', 100, 3, 1.0, 'resolved', 'active')")
        flow_conn.execute("INSERT INTO failure_recovery (flow_key, failure_signature,"
                          " action_type, action_detail, attempts, successes, confidence)"
                          " VALUES ('make ncrun @ tb_chn', 'exit=2 term=-', 'param_change',"
                          " 'SEED=1', 5, 4, 0.8)")
        flow_conn.commit()
        flow_conn.close()
        trace_conn.close()

        case_conn.execute("INSERT INTO failure_case (case_id, flow_key, cluster, signature,"
                          " jobs, fails, fail_rate, outcome) VALUES ('c1',"
                          " 'make ncrun @ tb_chn', 'C', 'exit=2 term=-', 10, 4, 40.0,"
                          " 'tool_error')")
        case_conn.commit()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        results = self.module.diagnose_failure({'flow_key': 'make ncrun'})

        case_keys = [item['flow_key'] for item in results if 'case' in item]
        recovery_list = [item for item in results if item.get('recovery')]

        self.assertIn('make ncrun @ tb_chn', case_keys, 'scope 变体案例必须被基础名查到')
        self.assertTrue(recovery_list, 'scope 变体恢复动作必须被基础名查到')
        self.assertEqual(recovery_list[0]['action_detail'], 'SEED=1')

    def test_diagnose_failure_marks_unknown_job_not_found(self):
        # A job the store never mined must not degrade into the cluster's top
        # failures: those are unrelated and read as the job's diagnosis.
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        case_conn.execute("INSERT INTO failure_case (case_id, flow_key, cluster, signature,"
                          " jobs, fails, fail_rate, outcome) VALUES ('c1', 'make other', 'C',"
                          " 'exit=2 term=-', 99, 99, 100.0, 'tool_error')")
        case_conn.commit()
        flow_conn.commit()
        trace_conn.close()
        flow_conn.close()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        results = self.module.diagnose_failure({'job': '99999999'})

        self.assertEqual([item.get('not_found') for item in results], [True])
        self.assertFalse([item for item in results if 'case' in item],
                         '未知作业不得返回无关的集群 Top 失败')

    def test_diagnose_failure_orders_ties_stably_across_pages(self):
        # Equal-fails cases must have a total order; otherwise a paged caller
        # can miss a row on one page and see it again on the next.
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        case_conn.executemany(
            "INSERT INTO failure_case (case_id, flow_key, group_name, case_name, cluster,"
            " signature, jobs, fails, fail_rate, outcome) VALUES (?, 'make ncrun', 'grp', ?,"
            " 'C', 'exit=2 term=-', 10, 5, 50.0, 'tool_error')",
            # Insert in reverse name order so insertion order differs from any
            # sorted order the query might produce.
            [('c%d' % index, 'case_%02d' % index) for index in reversed(range(25))])
        case_conn.commit()
        flow_conn.commit()
        trace_conn.close()
        flow_conn.close()
        case_conn.close()

        original_root = self.module.STATE['db_root']
        original_cluster = self.module.STATE['cluster']
        self.module.STATE['db_root'] = tmp.name
        self.module.STATE['cluster'] = 'C'
        self.addCleanup(self.module.briefing.close_connections)
        self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
        self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

        page_one = self.module.diagnose_failure({'flow_key': 'make ncrun', 'limit': 10})
        page_two = self.module.diagnose_failure({'flow_key': 'make ncrun', 'limit': 10,
                                                 'offset': 10})
        keys_one = [(item.get('group'), item.get('case')) for item in page_one]
        keys_two = [(item.get('group'), item.get('case')) for item in page_two]

        self.assertEqual(len(keys_one), 10)
        self.assertFalse(set(keys_one) & set(keys_two), '翻页不得出现重复行')
        # The pages must cover every row exactly once. The tiebreaker itself
        # cannot be exercised here: SQLite's temp B-tree for GROUP BY already
        # emits rows in group-key order, so dropping the ORDER BY tiebreaker
        # still yields stable pages (verified by mutation) — the assertion is a
        # completeness guard, not a discriminator for the tiebreaker.
        page_three = self.module.diagnose_failure({'flow_key': 'make ncrun', 'limit': 10,
                                                   'offset': 20})
        keys_three = [(item.get('group'), item.get('case')) for item in page_three]

        self.assertEqual(len(set(keys_one) | set(keys_two) | set(keys_three)), 25,
                         '三页翻完的并集必须覆盖全部 25 条')

    def test_get_flow_steps_reports_missing_flow(self):
        # A typo'd flow_key returned a bare [] that read as "flow exists but has
        # no step chain"; flag it so the caller fixes the key instead.
        self._with_store()

        results = self.module.get_flow_steps({'flow_key': 'no such flow'})

        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]['found'])
        self.assertIn('resolve_flow', results[0]['hint'])

    def test_flow_exists_uses_exact_match_not_substring(self):
        # briefing.find_flows degrades to substring matching, so a key that only
        # appears inside an unrelated flow would be reported as existing.
        self._with_store(flow_rows=[
            ('proj_top_syn', 'proj_top_syn', 'dv', 'project', 100, 3, 1.0, 'resolved', 'active')])

        results = self.module.get_flow_steps({'flow_key': 'top_syn'})

        self.assertFalse(results[0]['found'], '子串命中不得算作 flow 存在')
        self.assertIn('resolve_flow', results[0]['hint'])

    def test_flow_exists_reports_dormant_flow(self):
        # A real but dormant flow was filtered out by find_flows and reported as
        # "no flow matches"; it exists, so the hint must say so.
        self._with_store(flow_rows=[
            ('make old', 'make old', 'dv', 'project', 1, 1, 0.0, 'resolved', 'dormant')])

        results = self.module.get_flow_steps({'flow_key': 'make old'})

        self.assertTrue(results[0]['found'])
        self.assertTrue(results[0]['dormant'])
        self.assertIn('dormant', results[0]['hint'])

    def test_get_entry_offset_past_end_is_not_reported_as_empty(self):
        # Rows exist but offset overshoots: that is a paging miss, not "the flow
        # has no entries".
        self._with_store(
            flow_rows=[('make ncrun', 'make ncrun', 'dv', 'project', 100, 3, 1.0,
                        'resolved', 'active')],
            entry_rows=[('make ncrun', '/w', 'makefile', 'Makefile', 'ncrun', 100)])

        results = self.module.get_entry({'flow_key': 'make ncrun', 'offset': 100})

        self.assertEqual(results, [], '翻页越界应返回普通空列表，而不是误导性的 found 提示')

    def test_get_entry_reports_cwd_mismatch_not_missing_entries(self):
        # Entries exist, just not under the requested cwd. The bare hint said
        # "flow exists but has no entries", which reads as "this flow has no
        # entry template" and makes the caller give up instead of retrying
        # without the cwd filter.
        self._with_store(
            flow_rows=[('make ncrun', 'make ncrun', 'dv', 'project', 100, 3, 1.0,
                        'resolved', 'active')],
            entry_rows=[('make ncrun', '/proj/A', 'makefile', 'Makefile', 'ncrun', 100)])

        results = self.module.get_entry({'flow_key': 'make ncrun', 'cwd': '/proj/B'})

        self.assertTrue(results[0]['found'])
        self.assertIn('cwd', results[0]['hint'],
                      'entry 存在但被 cwd 过滤掉时，hint 必须指向 cwd 而不是"没有 entry"')

    def test_flow_exists_matches_scope_variants(self):
        # resolve_flow hands callers the collapsed base key while rows are
        # stored as "<base> @ <scope>"; an exact-only lookup reported the flow
        # as missing even though it has a variant row.
        self._with_store(flow_rows=[
            ('make ncrun @ tb_chn', 'make ncrun', 'dv', 'project', 100, 3, 1.0,
             'resolved', 'active')])

        results = self.module.get_flow_steps({'flow_key': 'make ncrun'})

        self.assertTrue(results[0]['found'],
                        '存在 "<base> @ <scope>" 变体时不得报告 flow 不存在')
        self.assertNotIn('no flow matches', results[0]['hint'])


if __name__ == '__main__':
    unittest.main()
