# -*- coding utf-8 -*-
################################
# File Name   : test_mcp_scope_key_roundtrip.py
# Author      : liyanqing.1987
# Created On  : 2026-11-28
# Description : resolve_flow 返回折叠基键，get_flow* 必须能用该基键取到只有
#               "base @ scope" 变体行的 scoped flow 数据（resolve→get 往返一致）。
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


class McpScopeKeyRoundtripTests(unittest.TestCase):
    """不变量：resolve 给的键必须能 get 到数据，无论库里存的是基键还是变体键。"""

    @classmethod
    def setUpClass(cls):
        cls.module = load_server_module()

    def _with_scoped_store(self, flow_rows=(), entry_rows=(), param_rows=(),
                           step_rows=(), recovery_rows=(), revision_rows=()):
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')

        if flow_rows:
            flow_conn.executemany('INSERT INTO flow (flow_key, entry_command, stage, scope, jobs,'
                                  ' users, fail_rate, resolution_status, status,'
                                  ' current_revision) VALUES'
                                  ' (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)', flow_rows)

        if entry_rows:
            flow_conn.executemany('INSERT INTO flow_entry (flow_key, cwd, entry_type, entry_path,'
                                  ' entry_target, jobs) VALUES (?, ?, ?, ?, ?, ?)', entry_rows)

        if param_rows:
            flow_conn.executemany('INSERT INTO flow_param (flow_key, param, value, count)'
                                  ' VALUES (?, ?, ?, ?)', param_rows)

        if step_rows:
            flow_conn.executemany('INSERT INTO flow_step (flow_key, revision, seq, step, target,'
                                  ' tool) VALUES (?, ?, ?, ?, ?, ?)', step_rows)

        if recovery_rows:
            flow_conn.executemany('INSERT INTO episode (episode_id, user, date) VALUES (?, ?, ?)',
                                  [(episode_id, user, date)

                                   for (episode_id, user, date, _from, _to, flow_key_row,
                                        _relation, _detail) in recovery_rows])
            flow_conn.executemany('INSERT INTO episode_job (episode_id, job, flow_key) VALUES'
                                  ' (?, ?, ?)',
                                  [(episode_id, from_job, flow_key_row)

                                   for (episode_id, user, date, from_job, _to, flow_key_row,
                                        _relation, _detail) in recovery_rows])
            flow_conn.executemany('INSERT INTO episode_edge (episode_id, from_job, to_job,'
                                  ' relation, detail) VALUES (?, ?, ?, ?, ?)',
                                  [(episode_id, from_job, to_job, relation, detail)

                                   for (episode_id, user, date, from_job, to_job, _flow_key_row,
                                        relation, detail) in recovery_rows])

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

    def _scoped_only_store(self, **extra):
        """一个只存 "base @ scope" 变体行的库（EDA 常态：flow 全部作业命中 scope）。"""

        return self._with_scoped_store(
            flow_rows=[('make sim_run @ proj_a', 'make sim_run', 'dv', 'proj_a', 30, 2,
                        0.1, 'resolved', 'active')],
            entry_rows=[('make sim_run @ proj_a', '/ic/proj/proj_a', 'cmd', 'make sim_run',
                        '', 30)],
            param_rows=[('make sim_run @ proj_a', 'RUNSET', 'fast', 30)],
            step_rows=[('make sim_run @ proj_a', 1, 1, 'make sim_run', 'sim_run', 'make')],
            # flow.current_revision 默认 0，revision 用 0 才能命中 v_flow_*_current 视图
            recovery_rows=[('ep1', 'liyanqing.1987', '20261120', '123', '124',
                            'make sim_run @ proj_a', 'param_change', 'RUNSET=fast')],
            **extra)

    def test_get_flow_resolves_base_key_to_variant(self):
        # resolve 折叠返回基键，get_flow 必须能用基键取到变体的 briefing
        self._scoped_only_store()

        results = self.module.get_flow({'flow_key': 'make sim_run'})

        self.assertTrue(results, 'resolve 给的折叠基键必须能 get 到 scoped flow 的 briefing')
        self.assertEqual(results[0]['flow_key'], 'make sim_run @ proj_a')

    def test_get_flow_params_accepts_base_key(self):
        self._scoped_only_store()

        results = self.module.get_flow_params({'flow_key': 'make sim_run'})

        self.assertTrue(results, '基键必须能取到变体的参数域')
        self.assertEqual(results[0]['params'][0]['param'], 'RUNSET')

    def test_get_flow_steps_accepts_base_key(self):
        self._scoped_only_store()

        results = self.module.get_flow_steps({'flow_key': 'make sim_run'})

        self.assertTrue(results, '基键必须能取到变体的步骤链')
        self.assertEqual(results[0]['steps'][0]['step'], 'make sim_run')

    def test_get_flow_recovery_accepts_base_key(self):
        self._scoped_only_store()

        results = self.module.get_flow_recovery({'flow_key': 'make sim_run'})

        self.assertTrue(results, '基键必须能取到变体的恢复动作')
        self.assertEqual(results[0]['edges'][0]['relation'], 'param_change')

    def test_get_flow_history_and_template_accept_base_key(self):
        self._scoped_only_store()

        history = self.module.get_flow_history({'flow_key': 'make sim_run'})
        template = self.module.get_flow_template({'flow_key': 'make sim_run'})

        self.assertTrue(history, '基键必须能取到变体的修订时间线')
        self.assertTrue(template, '基键必须能取到变体的可运行上下文')
        self.assertEqual(template[0]['entries'][0]['cwd'], '/ic/proj/proj_a')

    def test_get_entry_accepts_base_key(self):
        # get_entry 用 WHERE flow_key = ? 精确匹配，scoped flow 的 entry 行存的是
        # "<base> @ <scope>"，折叠基键查不到 → 返回 "flow exists but has no entries"
        self._scoped_only_store()

        results = self.module.get_entry({'flow_key': 'make sim_run'})

        self.assertTrue(results, 'resolve 给的折叠基键必须能取到 scoped flow 的 entry')
        self.assertEqual(results[0]['flow_key'], 'make sim_run @ proj_a')
        self.assertNotIn('hint', results[0])

    def test_get_entry_cwd_filter_keeps_underscore_literal(self):
        # "_" 是 LIKE 单字符通配，未转义时 tb_chn 会命中 tbXchn
        self._with_scoped_store(
            flow_rows=[('make sim_run', 'make sim_run', 'dv', '', 10, 1, 0.0, 'resolved', 'active')],
            entry_rows=[('make sim_run', '/ic/proj/tb_chn', 'cmd', 'make sim_run', '', 30),
                        ('make sim_run', '/ic/proj/tbXchn', 'cmd', 'make sim_run', '', 30)])

        results = self.module.get_entry({'flow_key': 'make sim_run', 'cwd': '/ic/proj/tb_chn'})

        self.assertEqual([item['cwd'] for item in results], ['/ic/proj/tb_chn'])

    def test_resolve_to_get_roundtrip(self):
        # 完整链路：resolve 给键 → 用该键 get_flow 必须非空
        self._scoped_only_store()

        resolved = self.module.resolve_flows({'keyword': 'sim_run', 'limit': 50})
        self.assertTrue(resolved)
        key = resolved[0]['flow_key']
        self.assertEqual(key, 'make sim_run')

        results = self.module.get_flow({'flow_key': key})
        self.assertTrue(results, f'resolve→get 往返失败：resolve 给 "{key}" 但 get_flow 返回空')

    def test_base_key_still_matches_exact_rows(self):
        # 无 scope 的普通 flow（库里只有基键行）不受影响
        self._with_scoped_store(
            flow_rows=[('make lint_run', 'make lint_run', 'dv', '', 10, 1, 0.0, 'resolved',
                        'active')],
            param_rows=[('make lint_run', 'MODE', 'quick', 10)])

        results = self.module.get_flow({'flow_key': 'make lint_run'})
        params = self.module.get_flow_params({'flow_key': 'make lint_run'})

        self.assertTrue(results, '基键行本身的精确匹配必须保持')
        self.assertTrue(params)

    def test_prefix_flow_key_does_not_swallow_unrelated(self):
        # 前缀不同的 flow 不得被误并入：make sim 与 make sim_run 是两个 flow
        self._with_scoped_store(
            flow_rows=[
                ('make sim_run @ proj_a', 'make sim_run', 'dv', 'proj_a', 30, 2, 0.1,
                 'resolved', 'active'),
                ('make simulation', 'make simulation', 'dv', '', 5, 1, 0.0, 'resolved', 'active'),
            ])

        sim_results = self.module.get_flow_params({'flow_key': 'make sim_run'})
        self.assertEqual([item['flow_key'] for item in sim_results],
                         ['make sim_run @ proj_a'],
                         '变体归并只认 "base @ scope" 形态，不得吞前缀相似的无关 flow')

    def test_command_keyword_resolved_to_cmd_prefix_is_kept(self):
        # find_flows 的命令名层把 "simv" 折成 "cmd:simv"，get_flow_* 不得再把
        # 解析结果丢掉、回 "no flow matches"
        self._with_scoped_store(
            flow_rows=[('cmd:simv', 'simv', 'dv', '', 12, 2, 0.0, 'resolved', 'active')],
            step_rows=[('cmd:simv', 1, 1, 'simv', 'simv', 'simv')])

        results = self.module.get_flow_steps({'flow_key': 'simv'})

        self.assertTrue(results, '命令关键字解析出的 cmd:simv 不得被 flow_key_matches 丢弃')
        self.assertEqual(results[0]['flow_key'], 'cmd:simv')


if __name__ == '__main__':
    unittest.main()


class HealthEmptyDbTests(unittest.TestCase):
    """health 对存在但损坏/空表的 flow.db 不得抛 IndexError 杀掉整个调用。"""

    @classmethod
    def setUpClass(cls):
        cls.module = load_server_module()

    def test_health_with_empty_flow_db_returns_zero_counts(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            # 0 字节 flow.db：文件存在但无 flow 表，read_rows 捕错返回 []；
            # store 布局是 <root>/<cluster>/jobmine/flow.db
            store_dir = os.path.join(tmp, 'C', 'jobmine')
            os.makedirs(store_dir)

            with open(os.path.join(store_dir, 'flow.db'), 'w'):
                pass

            original_root = self.module.STATE['db_root']
            original_cluster = self.module.STATE['cluster']
            self.module.STATE['db_root'] = tmp
            self.module.STATE['cluster'] = 'C'
            self.addCleanup(self.module.briefing.close_connections)
            self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
            self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

            try:
                result = self.module.health({})
            except Exception as error:
                self.fail(f'空 flow.db 不得让整个 health 调用变成 error（{error}）')

            item = result['clusters'][0]
            self.assertEqual(item.get('flows'), 0, '空库计数应默认 0 而非抛 IndexError')
            self.assertEqual(item.get('active_flows'), 0)


class HealthProbeWordingTests(unittest.TestCase):
    """health 必须把"可重试的锁"与"需要重建的损坏"报成不同文案。"""

    @classmethod
    def setUpClass(cls):
        cls.module = load_server_module()

    def _health_over(self, make_db):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            store_dir = os.path.join(tmp, 'C', 'jobmine')
            os.makedirs(store_dir)
            flow_db = os.path.join(store_dir, 'flow.db')
            make_db(flow_db)

            original_root = self.module.STATE['db_root']
            original_cluster = self.module.STATE['cluster']
            self.module.STATE['db_root'] = tmp
            self.module.STATE['cluster'] = 'C'
            self.addCleanup(self.module.briefing.close_connections)
            self.addCleanup(self.module.STATE.__setitem__, 'db_root', original_root)
            self.addCleanup(self.module.STATE.__setitem__, 'cluster', original_cluster)

            return self.module.health({})['clusters'][0]

    def test_missing_flow_db_is_reported_unreadable_not_busy(self):
        # No file at all: the caller must be told to rebuild, not to retry.
        item = self._health_over(lambda path: None)
        self.assertIn('unreadable', item.get('error', ''))
        self.assertNotIn('busy', item.get('error', ''))

    def test_truncated_flow_db_is_reported_unreadable_not_busy(self):
        # Garbage header: real damage, so "unreadable", and never "busy".
        def make_db(path):
            with open(path, 'wb') as handle:
                handle.write(b'not a sqlite file at all')

        item = self._health_over(make_db)
        self.assertIn('unreadable', item.get('error', ''))
        self.assertNotIn('busy', item.get('error', ''))


class DormantFlowBriefingTests(unittest.TestCase):
    """红队复审配套：dormant flow 的 briefing 必须仍然可达（dormant 是答案不是无数据）。"""

    @classmethod
    def setUpClass(cls):
        cls.module = load_server_module()

    def test_get_flow_returns_dormant_briefing(self):
        storage = self.module.storage
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        flow_conn, trace_conn, case_conn = storage.open_store(tmp.name, 'C')
        flow_conn.execute("INSERT INTO flow (flow_key, entry_command, stage, scope, jobs,"
                          " users, fail_rate, resolution_status, status) VALUES"
                          " ('make old_run', 'make old_run', 'dv', '', 5, 1, 0.0,"
                          " 'resolved', 'dormant')")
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

        results = self.module.get_flow({'flow_key': 'make old_run'})

        self.assertTrue(results,
                        'dormant flow 的 briefing 必须仍可获取（dormant 是答案，不是"无数据"）')
        self.assertEqual(results[0]['flow_key'], 'make old_run')
