# -*- coding: utf-8 -*-
################################
# File Name   : test_persona.py
# Author      : liyanqing.1987
# Created On  : 2026-10-30
# Description : Regression tests for the persona cache builder and reader.
################################

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import persona, profile, storage  # noqa: E402


def date_range(count, start=1):
    """Return YYYYMMDD strings inside October 2026."""

    return [f'202610{start + index:02d}' for index in range(count)]


def write_store(root, cluster, flows_list, projects_list, resources_list,
                flow_days_list, episodes_list):
    """Create a minimal flow.db that load_sources can read."""

    base = storage.store_dir(root, cluster)
    os.makedirs(base, exist_ok=True)
    connection = sqlite3.connect(os.path.join(base, 'flow.db'))
    connection.executescript('''
        CREATE TABLE flow (flow_key TEXT PRIMARY KEY, stage TEXT, fail_rate REAL);
        CREATE TABLE flow_project (flow_key TEXT, project TEXT, jobs INTEGER);
        CREATE TABLE flow_resource_stat (flow_key TEXT, queue TEXT, samples INTEGER,
            mem_p50 REAL, mem_p95 REAL, runtime_p95 REAL);
        CREATE TABLE flow_day_user (flow_key TEXT, date TEXT, user TEXT);
        CREATE TABLE episode (episode_id TEXT, cluster TEXT, user TEXT, project TEXT,
            cwd TEXT, date TEXT, start_time TEXT, end_time TEXT, jobs INTEGER, updated TEXT);
    ''')
    connection.executemany('INSERT INTO flow VALUES (?, ?, ?)', flows_list)
    connection.executemany('INSERT INTO flow_project VALUES (?, ?, ?)', projects_list)
    connection.executemany('INSERT INTO flow_resource_stat VALUES (?, ?, ?, ?, ?, ?)',
                           resources_list)
    connection.executemany('INSERT INTO flow_day_user VALUES (?, ?, ?)', flow_days_list)
    connection.executemany(
        'INSERT INTO episode VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        [(f'ep{index}', cluster, item[0], item[1], item[2], item[3], '', '', item[4], '')
         for index, item in enumerate(episodes_list)])
    connection.commit()
    connection.close()


class PersonaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = cls.temp_dir.name
        cls.cluster = 'TEST_CLUSTER'
        flows_list = [('flow_a', 'dv', 0.1), ('flow_b', 'pd', 0.2)]
        projects_list = [('flow_a', 'proj1', 100), ('flow_b', 'proj1', 10)]
        resources_list = [('flow_a', 'queue_dv', 20, 1024.0, 2048.0, 3600.0),
                          ('flow_b', 'queue_pd', 5, 4096.0, 8192.0, 7200.0)]
        flow_days_list = []

        for date in date_range(10):
            flow_days_list.append(('flow_a', date, 'alice'))

        for date in date_range(5, start=11):
            flow_days_list.append(('flow_b', date, 'alice'))

        for date in date_range(3):
            flow_days_list.append(('flow_a', date, 'bob'))

        for date in date_range(12):
            flow_days_list.append(('flow_a', date, 'orca_jenkins'))

        for date in date_range(19):
            flow_days_list.append(('flow_a', date, 'carol'))

        flow_days_list.append(('flow_b', '20261020', 'carol'))

        episodes_list = [('alice', 'proj1', '/ic/proj/proj1/users/alice/work', '20261015', 50),
                         ('bob', 'proj1', '/ic/proj/proj1/users/bob/work', '20261003', 10),
                         ('orca_jenkins', 'proj1',
                          '/scratch/proj1/users/orca_jenkins/regr', '20261012', 1000),
                         ('carol', 'proj1', '/scratch/proj1/users/carol/regr', '20261020', 1000)]
        write_store(cls.root, cls.cluster, flows_list, projects_list, resources_list,
                    flow_days_list, episodes_list)

        # Pin the site layer so every build in this class stays independent of
        # the shipped profile.site.json, which is an empty template after install.
        site_path = os.path.join(cls.temp_dir.name, 'profile.site.json')

        with open(site_path, 'w', encoding='utf-8') as handle:
            json.dump({'project_roots': ['/ic/proj'], 'scratch_roots': ['/scratch']}, handle)

        cls.site_patcher = mock.patch.object(profile, 'SITE_PATH', site_path)
        cls.site_patcher.start()
        cls.result = persona.build_all(cls.root, cls.cluster, days=30, end_date='20261030')

    @classmethod
    def tearDownClass(cls):
        cls.site_patcher.stop()
        cls.temp_dir.cleanup()

    def load(self, user):
        return persona.read_persona(self.root, self.cluster, user, max_age_days=7)

    def test_build_writes_every_user(self):
        self.assertEqual(self.result['users'], 4)
        self.assertTrue(os.path.isfile(persona.persona_path(self.root, self.cluster, 'alice')))

    def test_role_high_confidence(self):
        role = self.load('alice')['role']
        self.assertEqual(role['primary'], 'dv')
        self.assertEqual(role['confidence'], 'high')
        self.assertAlmostEqual(role['share'], 10 / 15, places=3)

    def test_role_low_confidence_for_thin_evidence(self):
        self.assertEqual(self.load('bob')['role']['confidence'], 'low')

    def test_service_account_by_name(self):
        self.assertEqual(self.load('orca_jenkins')['account_type'], 'service')
        self.assertIsNone(self.load('orca_jenkins')['role'])

    def test_service_account_by_behavior(self):
        payload = self.load('carol')
        self.assertEqual(payload['account_type'], 'service')
        self.assertIsNone(payload['role'])

    def test_empty_scratch_tokens_disables_scratch_detection(self):
        flow_db = os.path.join(storage.store_dir(self.root, self.cluster), 'flow.db')
        _, _, _, _, default_episodes = persona.load_sources(
            flow_db, '20261001', '20261031')
        _, _, _, _, disabled_episodes = persona.load_sources(
            flow_db, '20261001', '20261031', scratch_tokens=[])

        self.assertEqual(default_episodes['carol']['scratch_jobs'], 1000)
        self.assertEqual(disabled_episodes['carol']['scratch_jobs'], 0)

    def test_human_flows_and_projects(self):
        payload = self.load('alice')
        self.assertEqual(payload['account_type'], 'human')
        self.assertEqual(payload['flows'][0]['flow_key'], 'flow_a')
        self.assertEqual(payload['flows'][0]['days'], 10)
        self.assertEqual(payload['projects'][0]['project'], 'proj1')
        self.assertEqual(payload['queues'][0], 'queue_dv')
        self.assertEqual(payload['workdirs'][0]['path'], '/ic/proj/proj1/users/alice')

    def test_missing_cache_is_unavailable(self):
        payload = persona.read_persona(self.root, self.cluster, 'nobody')
        self.assertFalse(payload['available'])
        self.assertEqual(payload['reason'], 'persona_not_built')
        self.assertEqual(persona.render_brief(payload), '')

    def test_stale_flag(self):
        path = persona.persona_path(self.root, self.cluster, 'alice')

        with open(path, encoding='utf-8') as handle:
            payload = json.load(handle)

        payload['generated_at'] = '2026-01-01T00:00:00'

        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)

        self.assertTrue(persona.read_persona(self.root, self.cluster, 'alice')['stale'])

    def test_build_is_idempotent(self):
        path = persona.persona_path(self.root, self.cluster, 'alice')

        with open(path, encoding='utf-8') as handle:
            first = json.load(handle)

        persona.build_all(self.root, self.cluster, days=30, end_date='20261030')

        with open(path, encoding='utf-8') as handle:
            second = json.load(handle)

        first.pop('generated_at')
        second.pop('generated_at')

        self.assertEqual(first, second)

    def test_active_lock_blocks_build(self):
        lock_path = os.path.join(persona.persona_dir(self.root, self.cluster), persona.LOCK_NAME)
        open(lock_path, 'w', encoding='utf-8').close()

        try:
            result = persona.build_all(self.root, self.cluster, days=30, end_date='20261030')
        finally:
            os.unlink(lock_path)

        self.assertEqual(result['reason'], 'another build is running')

    def test_render_brief_human(self):
        text = persona.render_brief(self.load('alice'))
        self.assertIn('推断角色: dv', text)
        self.assertIn('flow_a', text)
        self.assertNotIn('权限与配额不在画像内', text)

    def test_render_heading_has_title(self):
        heading = persona.render_heading(self.load('alice'))
        self.assertTrue(heading.startswith('## 用户画像'))
        self.assertNotIn('推断角色', heading)   # heading carries no sections

    def test_render_brief_sections_select_and_order(self):
        payload = self.load('alice')
        only_role = persona.render_brief(payload, sections=('role',))
        self.assertIn('推断角色', only_role)
        self.assertNotIn('## 用户画像', only_role)   # sectioned render omits header
        self.assertNotIn('主力流程', only_role)
        # Custom order is honored: queues before role.
        ordered = persona.render_brief(payload, sections=('queues', 'role'))
        self.assertLess(ordered.find('常用队列'), ordered.find('推断角色'))

    def test_render_brief_sections_omit_stale_note(self):
        payload = self.load('alice')
        payload['stale'] = True

        first = persona.render_brief(payload, sections=('role',))
        second = persona.render_brief(payload, sections=('tools', 'queues'))
        self.assertNotIn('画像已超过', first)
        self.assertNotIn('画像已超过', second)
        self.assertIn('画像已超过', persona.render_stale(payload))

    def test_render_brief_service(self):
        text = persona.render_brief(self.load('orca_jenkins'))
        self.assertIn('service', text)
        self.assertNotIn('推断角色', text)

    def test_user_workdir(self):
        self.assertEqual(persona.user_workdir('/ic/proj/proj1/users/alice/work/tb1', 'alice'),
                         '/ic/proj/proj1/users/alice')
        self.assertEqual(persona.user_workdir('/scratch/proj/users/bob/regr', 'alice'), '')

    def test_noise_flows_are_excluded(self):
        write_store(self.root, 'NOISE_CLUSTER', [('flow_a', 'dv', 0.1), ('noise:vscode', 'unknown', 0.0)],
                    [('flow_a', 'proj1', 10)], [('flow_a', 'queue_dv', 5, 1.0, 2.0, 3.0)],
                    [('noise:vscode', date, 'dave') for date in date_range(12)]
                    + [('flow_a', date, 'dave') for date in date_range(3)],
                    [('dave', 'proj1', '/ic/proj/proj1/users/dave/work', '20261010', 5)])
        persona.build_all(self.root, 'NOISE_CLUSTER', days=30, end_date='20261030')
        payload = persona.read_persona(self.root, 'NOISE_CLUSTER', 'dave')
        self.assertEqual([item['flow_key'] for item in payload['flows']], ['flow_a'])
        self.assertEqual(payload['queues'], ['queue_dv'])

    def test_project_days_are_deduplicated(self):
        payload = self.load('alice')
        self.assertEqual(payload['projects'][0], {'project': 'proj1', 'days': 15})

    def test_borrowed_workdir_is_dropped(self):
        write_store(self.root, 'BORROW_CLUSTER', [('flow_a', 'dv', 0.1)],
                    [('flow_a', 'proj1', 10)], [('flow_a', 'queue_dv', 5, 1.0, 2.0, 3.0)],
                    [('flow_a', date, 'erin') for date in date_range(12)],
                    [('erin', 'proj1', '/ic/proj/proj1/users/frank/work', '20261010', 50),
                     ('erin', 'proj1', '/ic/proj/proj1/users/erin/work', '20261011', 10)])
        persona.build_all(self.root, 'BORROW_CLUSTER', days=30, end_date='20261030')
        payload = persona.read_persona(self.root, 'BORROW_CLUSTER', 'erin')
        self.assertEqual([item['path'] for item in payload['workdirs']],
                         ['/ic/proj/proj1/users/erin'])

    def test_unknown_stage_is_not_secondary(self):
        payload = self.load('alice')
        self.assertNotEqual(payload['role'].get('secondary'), 'unknown')

    def test_window_anchors_to_newest_mined_date_not_today(self):
        with tempfile.TemporaryDirectory() as root:
            (flow_conn, _trace, _case) = storage.open_store(root, 'TEST')
            flow_conn.close()
            storage.open_trace_day(root, 'TEST', '20200101').close()

            result = persona.build_all(root, 'TEST', days=30)

        self.assertEqual(result.get('window', {}).get('end'), '20200101',
                         'persona 窗口必须锚定最新已挖掘日，不是 today')


class PersonaPathSafetyTests(unittest.TestCase):
    def test_invalid_cluster_has_no_persona_path(self):
        self.assertEqual(persona.persona_dir('/tmp', '../../evil'), '')
        self.assertEqual(persona.persona_path('/tmp', '../../evil', 'alice'), '')
        self.assertEqual(persona.read_persona('/tmp', '../../evil', 'alice')['reason'],
                         'invalid cluster')
        self.assertEqual(persona.build_all('/tmp', '../../evil')['reason'], 'invalid cluster')


class ToolInferenceTests(unittest.TestCase):
    def test_cmd_prefix_is_the_tool(self):
        self.assertEqual(persona._tool_of_flow('cmd:verdi', {}), 'verdi')
        self.assertEqual(persona._tool_of_flow('cmd:indago', {}), 'indago')
        self.assertEqual(persona._tool_of_flow('cmd:make', {}), 'make')

    def test_wrapper_is_unwrapped_to_real_tool(self):
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'nohup xrun -R'}), 'xrun')

    def test_wrapper_flag_value_is_not_a_tool(self):
        # The value after a wrapper flag (-u NAME, -o OPT) is not the tool.
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'env -u LD_LIBRARY_PATH xrun'}),
                         'xrun')
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'bash -o pipefail innovus'}),
                         'innovus')

    def test_valueless_wrapper_flags_keep_next_token(self):
        # -i/-e/-x take no value: the following token is still the tool.
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'env -i xrun'}), 'xrun')
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'bash -e verdi'}), 'verdi')

    def test_scheduler_utilities_are_unwrapped(self):
        # nice/stdbuf/timeout/taskset are wrappers like nohup, not EDA tools.
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'nice -n 10 xrun'}), 'xrun')
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'timeout 3600 verdi'}), 'verdi')
        # taskset's own -c <cpulist> argument is not the tool.
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'taskset -c 0-3 xrun'}), 'xrun')
        # A script payload still has no tool.
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'nice -n 10 ./run.sh'}), '')

    def test_inline_code_payload_has_no_tool(self):
        # python3 -c / perl -e run source inline; it drives no application.
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'python3 -c "import sys"'}), '')
        self.assertEqual(persona._tool_of_flow('x', {'entry_command': 'perl -e "print 1"'}), '')

    def test_cd_and_module_are_not_tools(self):
        # The tool is the command AFTER cd/module/source, not the path/module.
        self.assertEqual(persona._tool_of_flow('script:a.sh', {'entry_command': 'cd work && innovus'}), 'innovus')
        self.assertEqual(persona._tool_of_flow('script:b.sh', {'entry_command': 'module load x; xrun'}), 'xrun')
        self.assertEqual(persona._tool_of_flow('script:c.sh', {'entry_command': 'source env.sh && verdi'}), 'verdi')
        # A pure script/config invocation has no tool at all.
        self.assertEqual(persona._tool_of_flow('script:d.sh', {'entry_command': 'bash run.sh'}), '')
        self.assertEqual(persona._tool_of_flow('script:e.sh', {'entry_command': '/home/u/x.sh cfg.f'}), '')
        self.assertEqual(persona._tool_of_flow('script:f.sh', {'entry_command': 'cd /a'}), '')

    def test_quoted_wrapper_payload_is_unwrapped(self):
        # bash -lc "<tool>" is the common LSF entry form; the quotes must not
        # hide the tool.
        self.assertEqual(
            persona._tool_of_flow('script:q.sh', {'entry_command': 'bash -lc "innovus"'}), 'innovus')
        self.assertEqual(
            persona._tool_of_flow('script:r.sh', {'entry_command': 'sh -c "pt_shell"'}), 'pt_shell')

    def _live(self):
        import importlib
        from engine import persona_live
        return importlib.reload(persona_live)

    def test_render_queues_lists_all(self):
        # Every accessible queue is shown; no "等N个" truncation.
        from engine import persona_live
        queues = [f'q{i}' for i in range(15)]
        text = persona_live.render_queues(queues)
        self.assertIn('可用队列:', text)
        self.assertIn('q14', text)
        self.assertNotIn('等15个', text)

    def test_render_queues_empty_is_blank(self):
        from engine import persona_live
        self.assertEqual(persona_live.render_queues([]), '')
        self.assertEqual(persona_live.render_queues(None), '')

    def test_persona_has_no_resources_renderer(self):
        # The per-user resource profile was removed (29% sample coverage + a
        # nonsensical CPU metric); its renderer must be gone.
        self.assertFalse(hasattr(persona, '_render_resources'))
        self.assertFalse(hasattr(persona, '_fmt_mb'))

    def test_accessible_queues_uses_wide_output(self):
        # Long queue names are cut at 15 chars without -w, and the cut name is
        # rejected by LSF on submit.
        from engine import persona_live

        with mock.patch.object(persona_live.shutil, 'which', return_value='/x/bqueues'), \
                mock.patch.object(persona_live.common_lsf, 'get_bqueues_info',
                                  return_value={'QUEUE_NAME': ['adamf_regression']}) as info:
            queues = persona_live.accessible_queues('alice')

        self.assertEqual(queues, ['adamf_regression'])
        self.assertIn('bqueues -w -u alice', info.call_args[0][0])

    def test_accessible_queues_rejects_non_username(self):
        # The user name is spliced into a shell command; anything with shell
        # metacharacters must be rejected before running bqueues.
        live = self._live()

        for bad in ('x; rm -rf ~', '$(id)', 'a`id`b', 'a b', '../x', ''):
            self.assertEqual(live.accessible_queues(bad), [], bad)

    def test_infer_tools_counts_jobs_and_days(self):
        flow_dict = {'cmd:verdi': {'jobs': 100}, 'cmd:vcs': {'jobs': 5}}
        dates = {'cmd:verdi': {'20261201', '20261202'}, 'cmd:vcs': {'20261201'}}
        tools = persona.infer_tools(dates, flow_dict)
        self.assertEqual(tools[0], {'tool': 'verdi', 'days': 2, 'jobs': 100})
        self.assertEqual(tools[1]['jobs'], 5)


class PersonaSafetyTests(unittest.TestCase):
    def test_unsafe_user_name_is_rejected(self):
        payload = persona.read_persona('/tmp', 'C', '../../etc/passwd')
        self.assertFalse(payload['available'])
        self.assertEqual(payload['reason'], 'invalid_user')

    def test_path_is_empty_for_unsafe_name(self):
        self.assertEqual(persona.persona_path('/tmp', 'C', '../x'), '')


if __name__ == '__main__':
    unittest.main()
