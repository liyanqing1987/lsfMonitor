# -*- coding: utf-8 -*-
################################
# File Name   : test_akill_unified_path.py
# Author      : liyanqing.1987
# Created On  : 2026-11-22
# Description : akill 单条件与多条件统一走交集路径的红→绿测试。
#               根因：单条件 -m/-q/-u 曾直接发 "bkill <条件> 0"，0 是 LSF
#               "全部匹配作业" 占位符，会作用于该队列/主机上所有用户的
#               作业；-j/-J/-c/-s 与多条件路径则基于 bjobs 仅作用于本人
#               作业。统一后所有条件都走 _job_matches_all 交集匹配 +
#               expected_users 双保险（bjobs 异常返回时也不漏杀他人作业）。
################################

import getpass
import importlib.util
import os
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CURRENT_USER = getpass.getuser()


def load_akill():
    """Load akill.py as a module, mirroring test_recent_changes.py's loader."""

    spec = importlib.util.spec_from_file_location('akill_unified_test', os.path.join(REPO_ROOT, 'tools', 'akill.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def make_jobs_dic():
    """Return the bjobs result fixture: one own job and one other-user job."""

    return {
        '101': {'user': CURRENT_USER, 'queue': 'normal', 'job_name': 'sim_a', 'command': 'make sim',
                'submitted_time': 'Nov 20 10:00', 'started_on': 'hostA'},
        '102': {'user': 'other', 'queue': 'normal', 'job_name': 'sim_b', 'command': 'make sim',
                'submitted_time': 'Nov 21 11:00', 'started_on': 'hostB'},
        '103': {'user': CURRENT_USER, 'queue': 'regress', 'job_name': 'syn', 'command': 'make syn',
                'submitted_time': 'Nov 22 09:00', 'started_on': 'hostA'},
    }


class AkillUnifiedPathTests(unittest.TestCase):
    """所有条件共享一条交集路径：只删 bjobs 返回集合中匹配的作业，绝不发 bkill ... 0。"""

    ENV_KEY = 'LSFMONITOR_INSTALL_PATH'

    def setUp(self):
        self._orig_env = os.environ.get(self.ENV_KEY)
        os.environ[self.ENV_KEY] = os.environ.get(self.ENV_KEY, REPO_ROOT)
        self.akill = load_akill()
        self.jobs_dic = make_jobs_dic()
        self.commands = []
        self.bjobs_commands = []
        self.addCleanup(self._restore_env)
        self._patch_bjobs()

    def _restore_env(self):
        if self._orig_env is not None:
            os.environ[self.ENV_KEY] = self._orig_env

    def _patch_bjobs(self):
        """Patch get_bjobs_uf_info to record the command and return the fixture unfiltered."""

        def fake_bjobs(command=None, **_kwargs):
            self.bjobs_commands.append(command)

            return dict(self.jobs_dic)

        self._orig_bjobs = self.akill.common_lsf.get_bjobs_uf_info
        self.akill.common_lsf.get_bjobs_uf_info = fake_bjobs
        self.addCleanup(lambda: setattr(self.akill.common_lsf, 'get_bjobs_uf_info', self._orig_bjobs))

    def _run(self, **conditions):
        """Run AutoKill with the given condition lists and record bkill commands."""

        lists = {
            'jobid_list': [], 'job_name_list': [], 'command_list': [], 'submit_time_list': [],
            'execute_host_list': [], 'queue_list': [], 'user_list': [],
        }
        lists.update(conditions)
        killer = self.akill.AutoKill(**lists)
        killer.run_command = self.commands.append
        killer.run()

        return self.commands

    def test_single_queue_only_kills_own_jobs(self):
        # -q normal 只删本人的作业（job 102 属于 other），不发 bkill -q normal 0
        self.assertEqual(self._run(queue_list=['normal']), ['bkill 101'])

    def test_single_queue_queries_bjobs_for_current_user(self):
        # 单条件缺 -u 时 bjobs 按当前用户查询
        self._run(queue_list=['normal'])

        self.assertEqual(self.bjobs_commands, ['bjobs -u ' + CURRENT_USER + ' -r -p -UF'])

    def test_single_host_only_kills_own_jobs(self):
        # -m hostB 属于别人，结果为空而不是"全部匹配"
        self.assertEqual(self._run(execute_host_list=['hostB']), [])

    def test_single_user_with_explicit_other_user(self):
        # -u other 显式指定他人时才删他人作业
        self.assertEqual(self._run(user_list=['other'], queue_list=['normal']), ['bkill 102'])

    def test_single_job_name_matches_only_own(self):
        self.assertEqual(self._run(job_name_list=['sim_a']), ['bkill 101'])

    def test_single_command_matches_only_own(self):
        self.assertEqual(self._run(command_list=['make syn']), ['bkill 103'])

    def test_never_sends_bkill_zero(self):
        # 任何条件组合都不得出现 LSF 全部匹配占位符 0 结尾的 bkill
        for conditions in (
            {'queue_list': ['normal']},
            {'execute_host_list': ['hostA']},
            {'user_list': ['other']},
            {'jobid_list': ['10*']},
            {'job_name_list': ['sim*']},
        ):
            self._run(**conditions)

        self.assertTrue(all(not command.rstrip().endswith(' 0') for command in self.bjobs_commands + self.commands))

    def test_malformed_bjobs_answer_never_leaks_other_users_jobs(self):
        # 双保险：bjobs 返回里混入他人作业（如 -u 过滤失效）时也不误杀
        self.jobs_dic['999'] = {'user': 'stranger', 'queue': 'normal', 'job_name': 'sim_a',
                                'command': 'make sim', 'submitted_time': 'Nov 22 10:00', 'started_on': 'hostA'}

        self.assertEqual(self._run(queue_list=['normal']), ['bkill 101'])

    def test_multi_condition_still_intersects(self):
        # 多条件交集语义保持不变：-q normal -m hostA 只删本人的
        self.assertEqual(self._run(queue_list=['normal'], execute_host_list=['hostA']), ['bkill 101'])

    def test_jobid_pattern_helpers_unchanged(self):
        # 既有数组语义回归：基号匹配整个数组，元素号只匹配该元素
        base_pattern = self.akill.jobid_match_pattern('101')

        self.assertTrue(self.akill.re.match(base_pattern, '101'))
        self.assertTrue(self.akill.re.match(base_pattern, '101[3]'))
        self.assertFalse(self.akill.re.match(base_pattern, '1011'))

        element_pattern = self.akill.jobid_match_pattern('101[3]')
        self.assertTrue(self.akill.re.match(element_pattern, '101[3]'))
        self.assertFalse(self.akill.re.match(element_pattern, '101[4]'))

    def test_wildcard_jobid_in_unified_path(self):
        # -j 10* 通配符在统一路径下仍逐作业匹配（101 与 103 都是本人作业）
        self.assertEqual(self._run(jobid_list=['10*']), ['bkill 101', 'bkill 103'])


if __name__ == '__main__':
    unittest.main()
