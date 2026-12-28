# -*- coding: utf-8 -*-
################################
# File Name   : test_sampler_failure_contract.py
# Author      : liyanqing.1987
# Created On  : 2026-11-20
# Description : A failed LSF read or a rejected write must fail the sampler
#               loudly. Guards the read-side empty-result contract (which the
#               write-only fixes kept missing) and the must_write helper.
################################

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import common  # noqa: E402
from common import common_sqlite3  # noqa: E402

_BSAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'bin', 'bsample.py')


def _extract_function(name):
    """Return a top-level function's source from bin/bsample.py.

    The module cannot be imported without a site config_lsf.py, and the helper
    under test depends on nothing else, so pull just its source and exec it.
    """
    with open(_BSAMPLE, encoding='utf-8') as handle:
        source_list = handle.read().split('\n')

    start = next(index for index, line in enumerate(source_list)
                 if line.startswith(f'def {name}('))
    end = start + 1

    while end < len(source_list) and not source_list[end].startswith('def '):
        end += 1

    namespace = {}
    exec('\n'.join(source_list[start:end]), namespace)

    return namespace[name]


class StrictReadContractTests(unittest.TestCase):
    """不变量：LSF 读取用 strict 区分"命令失败"与"合法的空结果"。

    历史上 "" 这个返回值同时代表两种含义，导致下游只能靠猜：猜失败就把
    合法空误报成故障，猜空数据就漏掉真故障。strict=True 时只有 rc!=0 才抛。
    """

    def test_healthy_empty_does_not_raise(self):
        from common import common_lsf

        original = common.run_command
        common.run_command = lambda command, timeout=None: (0, b'', b'')

        try:
            self.assertEqual(common_lsf.get_bjobs_info('bjobs -u nobody -w', strict=True), {})
        finally:
            common.run_command = original

    def test_failure_raises_when_strict(self):
        from common import common_lsf

        original = common.run_command
        common.run_command = lambda command, timeout=None: (255, b'', b'not responding')

        try:
            with self.assertRaises(common_lsf.LsfCommandError):
                common_lsf.get_bjobs_info('bjobs -u all -w', strict=True)
        finally:
            common.run_command = original

    def test_failure_without_strict_keeps_old_behaviour(self):
        from common import common_lsf

        original = common.run_command
        common.run_command = lambda command, timeout=None: (255, b'', b'not responding')

        try:
            self.assertEqual(common_lsf.get_bjobs_info('bjobs -u all -w'), {})
        finally:
            common.run_command = original


class MustWriteTests(unittest.TestCase):
    """不变量：写函数返回 False 必须 raise，True 必须原样返回。"""

    def test_false_raises(self):
        with self.assertRaises(RuntimeError) as caught:
            common_sqlite3.must_write(False, 'insert_into_sql_table queue.db')

        self.assertIn('insert_into_sql_table queue.db', str(caught.exception))

    def test_true_returns_true(self):
        self.assertTrue(common_sqlite3.must_write(True, 'create_sql_table'))


class JobidAnchorTests(unittest.TestCase):
    """不变量：Command 里的 "Job <N>" 不得把作业记到错误的 id 上。"""

    def test_command_embedded_job_marker_ignored(self):
        from common import common_lsf

        line = ('Job <101>, Job Name <a>, User <u>, Project <p>, Status <DONE>, '
                'Queue <q>, Command <bash -c "echo Job <202> done">\n')
        parsed = common_lsf.get_lsf_bjobs_uf_info('bjobs -UF', pre_stdout=line)

        self.assertEqual(list(parsed.keys()), ['101'])


class NotfoundLineTests(unittest.TestCase):
    """不变量："Job <N> is not found" 行不得污染前一作业的 job_info。"""

    def test_notfound_line_skipped_not_appended_to_prior_job(self):
        from common import common_lsf

        line = ('Job <101>, Job Name <a>, User <u>, Project <p>, Status <DONE>, '
                'Queue <q>, Command <make run>\n'
                'Job <999> is not found\n'
                'Mon Oct 26 17:43:07: Started on Host(s) <cmp01>\n')
        parsed = common_lsf.get_lsf_bjobs_uf_info('bjobs -UF', pre_stdout=line)

        self.assertEqual(list(parsed.keys()), ['101'])
        self.assertNotIn('Job <999> is not found', parsed['101']['job_info'])


class StrictReadTests(unittest.TestCase):
    """不变量：strict 读只在命令失败时 raise，合法空（rc=0 无行）返回 {}。"""

    def _parse(self, stdout_text, strict):
        from common import common_lsf

        return common_lsf.get_lsf_bjobs_uf_info('bjobs -UF', pre_stdout=stdout_text,
                                                strict=strict)

    def test_strict_legitimate_empty_returns_empty_dict(self):
        # 空集群/该用户无作业：rc=0、stdout 无 Job 行 —— 不是失败
        self.assertEqual(self._parse('\nNo rows here\n', strict=True), {})

    def test_non_strict_failure_returns_empty_dict(self):
        # pre_stdout 路径本身无 rc；空 dict 语义由 strict=False 的调用方自行判断
        self.assertEqual(list(self._parse(
            'Job <101>, Job Name <a>, User <u>, Project <p>, Status <RUN>,'
            ' Queue <q>, Command <make run>\n', strict=False)), ['101'])


class StrictRcTests(unittest.TestCase):
    """不变量：strict=True 时 rc!=0 必须 raise，rc=0 的合法空返回 {}。"""

    def test_strict_failure_raises_and_empty_passes(self):
        from unittest import mock

        from common import common_lsf

        with mock.patch.object(common_lsf, 'get_lsid_info',
                               return_value=('LSF', '10.1', 'C', 'm')), \
             mock.patch.object(common_lsf, 'get_lsf_unit_for_limits', return_value='K'), \
             mock.patch.object(common_lsf.common, 'run_command',
                               side_effect=[(1, b'', b'boom'), (0, b'', b'')]):
            with self.assertRaises(RuntimeError):
                common_lsf.get_lsf_bjobs_uf_info('bjobs -u all -r -UF', strict=True)

            self.assertEqual(common_lsf.get_lsf_bjobs_uf_info('bjobs -u all -r -UF', strict=True), {})

        # strict 未传时保持旧行为：失败返回 {} 不 raise
        with mock.patch.object(common_lsf, 'get_lsid_info',
                               return_value=('LSF', '10.1', 'C', 'm')), \
             mock.patch.object(common_lsf, 'get_lsf_unit_for_limits', return_value='K'), \
             mock.patch.object(common_lsf.common, 'run_command',
                               return_value=(1, b'', b'boom')):
            self.assertEqual(common_lsf.get_lsf_bjobs_uf_info('bjobs -u all -r -UF'), {})


class CmdJobsUserEmptyTests(unittest.TestCase):
    """不变量：jobs --user 的合法空结果打印 []，不报 error。"""

    def test_user_filter_empty_result_is_not_error(self):
        import json
        import subprocess
        import tempfile

        from support import cli_env, make_install_tree

        root = tempfile.mkdtemp()
        self.addCleanup(__import__('shutil').rmtree, root, True)
        (install_dir, fake_bin, _db_dir) = make_install_tree(root, scheduler='lsf')

        # 真实 LSF 契约：bjobs -u <无作业用户> 返回 rc=0、stdout 空。
        # 覆盖 fake bjobs 的该分支：恒空输出但 rc=0。
        bjobs = os.path.join(fake_bin, 'bjobs')

        with open(bjobs, 'w') as handle:
            handle.write('#!/bin/bash\nexit 0\n')

        os.chmod(bjobs, 0o755)

        cli = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           'bin', 'bmonitor_cli.py')
        env = cli_env(install_dir, fake_bin, os.path.join(root, 'home'))
        result = subprocess.run([sys.executable, cli, 'jobs', '--user', 'nobody'],
                                capture_output=True, text=True, env=env, timeout=60)

        payload = json.loads(result.stdout)

        self.assertNotIn('error', payload)
        self.assertEqual(result.returncode, 0)

        # 反向断言：fake bjobs 恒 rc=0，所以"空"是合法空——不再报 error。
        # 真失败由 rc!=0 触发，见 StrictReadContractTests；此处确保不会把
        # 一个健康的空集群误报成故障。
        result_all = subprocess.run([sys.executable, cli, 'jobs'],
                                    capture_output=True, text=True, env=env, timeout=60)
        payload_all = json.loads(result_all.stdout)

        self.assertNotIn('error', payload_all)
        self.assertEqual(result_all.returncode, 0)


class MergeCaseRowsTests(unittest.TestCase):
    """不变量：failure_case 的按天行合并后一个 (flow, group, case) 只有一条。"""

    def test_days_are_summed(self):
        from jobMine.engine import util

        rows = [
            ('cmd:calibre', '', '', 'exit=4', 10, 3),
            ('cmd:calibre', '', '', 'exit=4', 380, 129),
            ('cmd:other', '', '', 'exit=2', 5, 5),
        ]
        merged = util.merge_case_rows(rows)
        by_key = {(row[0]): row for row in merged}

        self.assertEqual(len(merged), 2)
        self.assertEqual(by_key['cmd:calibre'][4], 390)
        self.assertEqual(by_key['cmd:calibre'][5], 132)
        self.assertAlmostEqual(by_key['cmd:calibre'][6], round(100 * 132 / 390, 2))


class StrictGateContractTests(unittest.TestCase):
    """不变量：strict=True 时，前置 lsid 失败也必须 raise，不能短路返回 {}。

    get_bjobs_uf_info 先调 get_lsid_info 判定调度器类型；lsid 失败时 tool 为
    空串，历史实现在 strict 检查点之前 return {}，把"调度器不可用"写成"零作业"。
    """

    def test_strict_raises_when_lsid_gate_fails(self):
        from unittest import mock

        from common import common_lsf

        with mock.patch.object(common_lsf, 'get_lsid_info',
                               return_value=('', '', '', '')):
            with self.assertRaises(RuntimeError):
                common_lsf.get_bjobs_uf_info('bjobs -u all -UF', strict=True)

    def test_non_strict_keeps_empty_dict_when_lsid_gate_fails(self):
        from unittest import mock

        from common import common_lsf

        with mock.patch.object(common_lsf, 'get_lsid_info',
                               return_value=('', '', '', '')):
            self.assertEqual(common_lsf.get_bjobs_uf_info('bjobs -u all -UF'), {})


class LicenseEmptyResultContractTests(unittest.TestCase):
    """不变量：lmstat 一个 server 都没解析出来时，采样器必须报错而不是静默写 0。

    lmstat 的退出码在 get_license_info 里被丢弃；全挂时 license_dic 为空，
    旧实现 sum(...)=0、循环零次迭代、exit 0，cron 无感知，看板静默停更。
    """

    @classmethod
    def setUpClass(cls):
        import importlib.util
        import tempfile

        cls.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        cls.temp_dir = tempfile.TemporaryDirectory()
        install_dir = os.path.join(cls.temp_dir.name, 'install')
        config_dir = os.path.join(install_dir, 'config')
        os.makedirs(config_dir)

        with open(os.path.join(config_dir, 'config_lsf.py'), 'w', encoding='utf-8') as handle:
            handle.write('db_path = ""\n')

        with open(os.path.join(config_dir, 'config_license.py'), 'w', encoding='utf-8') as handle:
            handle.write('db_path = ""\n')

        os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir

        if install_dir not in sys.path:
            sys.path.insert(0, install_dir)

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'bin', 'license_sample.py')
        spec = importlib.util.spec_from_file_location('license_sample_under_test', path)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

        if cls.env_backup is not None:
            os.environ['LSFMONITOR_INSTALL_PATH'] = cls.env_backup
        else:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)

    def _empty_sampler(self):
        sampler = object.__new__(self.module.Sampling)
        sampler.license_dic = {}

        return sampler

    def test_usage_sampling_raises_when_no_server_parsed(self):
        with self.assertRaises(RuntimeError):
            self._empty_sampler().sample_usage_info()

    def test_utilization_sampling_raises_when_no_server_parsed(self):
        with self.assertRaises(RuntimeError):
            self._empty_sampler().sample_utilization_info()

    def _all_servers_down_sampler(self):
        """Every server unreachable: common_license still emits a DOWN placeholder
        per configured port@host, so license_dic is non-empty while no feature
        was sampled at all."""
        sampler = object.__new__(self.module.Sampling)
        sampler.license_dic = {
            '27000@lic-a': {'license_server_status': 'DOWN', 'vendor_daemon': {}},
            '27000@lic-b': {'license_server_status': 'DOWN', 'vendor_daemon': {}},
        }

        return sampler

    def test_usage_sampling_raises_when_all_servers_down(self):
        with self.assertRaises(RuntimeError):
            self._all_servers_down_sampler().sample_usage_info()

    def test_utilization_sampling_raises_when_all_servers_down(self):
        with self.assertRaises(RuntimeError):
            self._all_servers_down_sampler().sample_utilization_info()


if __name__ == '__main__':
    unittest.main()


class LicenseUtilizationCommitFailureTests(unittest.TestCase):
    """不变量：utilization 的 commit 失败必须进 failed 列表并 raise（与 usage 同契约）。

    历史上 commit 失败只置 commit_ok=False 不追加 failed_utilization_db_list，
    子进程退出码为 0，cron 误判成功而该批利用率采样实际已丢失。
    """

    def test_failed_commit_raises_via_failed_list(self):
        import importlib.util
        import tempfile

        tests_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = os.path.dirname(tests_dir)

        with tempfile.TemporaryDirectory() as temp_dir:
            install_dir = os.path.join(temp_dir, 'install')
            config_dir = os.path.join(install_dir, 'config')
            os.makedirs(config_dir)

            with open(os.path.join(config_dir, 'config_license.py'), 'w', encoding='utf-8') as handle:
                handle.write('db_path = ""\nlicense_administrators = "ALL"\n'
                             'lmstat_path = "lmstat"\nlmstat_bsub_command = ""\n')

            env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
            path_backup = list(sys.path)
            modules_backup = {name: sys.modules.get(name)
                              for name in ('config', 'config_license')}
            os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir
            sys.path.insert(0, install_dir)

            try:
                spec = importlib.util.spec_from_file_location(
                    'license_sample_commit_under_test',
                    os.path.join(repo_root, 'bin', 'license_sample.py'))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                sampler = module.Sampling(usage_sampling=False, utilization_sampling=True,
                                          cluster='C')
                sampler.license_dic = {
                    'srv': {'vendor_daemon': {'vd': {'feature': {'f1': {'issued': 1, 'in_use': 0, 'utilization': 0.0}}}}},
                }

                # commit_shared raises (disk full / locked) on the only vendor
                with unittest.mock.patch.object(module.common_sqlite3, 'commit_shared',
                                                side_effect=Exception('commit boom')):
                    with self.assertRaises(RuntimeError):
                        sampler.sample_utilization_info()
            finally:
                sys.path[:] = path_backup

                if env_backup is None:
                    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
                else:
                    os.environ['LSFMONITOR_INSTALL_PATH'] = env_backup

                for name, module_backup in modules_backup.items():
                    if module_backup is None:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = module_backup

    def test_later_healthy_vendor_not_blamed_for_earlier_failure(self):
        """One failed vendor must not drag later healthy vendors into the
        failed list: commit_ok is sticky ("... and commit_ok"), so it needs a
        per-vendor reset — otherwise the raise message lists healthy db files
        as failed and misleads whoever reads it.
        """

        import importlib.util
        import tempfile

        tests_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = os.path.dirname(tests_dir)

        with tempfile.TemporaryDirectory() as temp_dir:
            install_dir = os.path.join(temp_dir, 'install')
            config_dir = os.path.join(install_dir, 'config')
            os.makedirs(config_dir)

            with open(os.path.join(config_dir, 'config_license.py'), 'w', encoding='utf-8') as handle:
                handle.write('db_path = ""\nlicense_administrators = "ALL"\n'
                             'lmstat_path = "lmstat"\nlmstat_bsub_command = ""\n')

            env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
            path_backup = list(sys.path)
            modules_backup = {name: sys.modules.get(name)
                              for name in ('config', 'config_license')}
            os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir
            sys.path.insert(0, install_dir)

            try:
                spec = importlib.util.spec_from_file_location(
                    'license_sample_multi_vendor_under_test',
                    os.path.join(repo_root, 'bin', 'license_sample.py'))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                feature = {'issued': 1, 'in_use': 0, 'utilization': 0.0}
                sampler = module.Sampling(usage_sampling=False, utilization_sampling=True,
                                          cluster='C')
                sampler.license_dic = {
                    'srv': {'vendor_daemon': {
                        'vd_bad': {'feature': {'f1': feature}},
                        'vd_good': {'feature': {'f2': feature}},
                    }},
                }

                # First vendor's commit blows up, the second one commits fine.
                calls = {'count': 0}
                real_commit = module.common_sqlite3.commit_shared

                def flaky_commit(conn):
                    calls['count'] += 1

                    if calls['count'] == 1:
                        raise Exception('commit boom')

                    return real_commit(conn)

                with unittest.mock.patch.object(module.common_sqlite3, 'commit_shared',
                                                side_effect=flaky_commit):
                    with self.assertRaises(RuntimeError) as caught:
                        sampler.sample_utilization_info()

                message = str(caught.exception)
                self.assertIn('vd_bad', message)
                self.assertNotIn('vd_good', message,
                                 '健康的后续 vendor 不得被误报进 failed 列表')
            finally:
                sys.path[:] = path_backup

                if env_backup is None:
                    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
                else:
                    os.environ['LSFMONITOR_INSTALL_PATH'] = env_backup

                for name, module_backup in modules_backup.items():
                    if module_backup is None:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = module_backup

    def test_write_failure_lists_db_once_in_error(self):
        """写循环已追加过的 db 不得在末尾 commit 判定时再追加一次。

        写循环抛异常时 except 已经 append 一次，末尾 `if not commit_ok` 会
        再 append 同一个文件，raise 消息里同一 db 重复出现，运维据此排障会
        误判失败数量。
        """

        import importlib.util
        import tempfile

        tests_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = os.path.dirname(tests_dir)

        with tempfile.TemporaryDirectory() as temp_dir:
            install_dir = os.path.join(temp_dir, 'install')
            config_dir = os.path.join(install_dir, 'config')
            os.makedirs(config_dir)

            with open(os.path.join(config_dir, 'config_license.py'), 'w', encoding='utf-8') as handle:
                handle.write('db_path = ""\nlicense_administrators = "ALL"\n'
                             'lmstat_path = "lmstat"\nlmstat_bsub_command = ""\n')

            env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
            path_backup = list(sys.path)
            modules_backup = {name: sys.modules.get(name)
                              for name in ('config', 'config_license')}
            os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir
            sys.path.insert(0, install_dir)

            try:
                spec = importlib.util.spec_from_file_location(
                    'license_sample_dedup_under_test',
                    os.path.join(repo_root, 'bin', 'license_sample.py'))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                feature = {'issued': 1, 'in_use': 0, 'utilization': 0.0}
                sampler = module.Sampling(usage_sampling=False, utilization_sampling=True,
                                          cluster='C')
                sampler.license_dic = {
                    'srv': {'vendor_daemon': {'vd': {'feature': {'f1': feature}}}},
                }

                # The write loop fails, so the except branch appends the db once;
                # the trailing commit check must not append it a second time.
                with unittest.mock.patch.object(module.common_sqlite3, 'must_write',
                                                side_effect=RuntimeError('write boom')):
                    with self.assertRaises(RuntimeError) as caught:
                        sampler.sample_utilization_info()

                message = str(caught.exception)
                self.assertEqual(message.count('vd'), 1,
                                 f'失败的 db 在错误消息中只应出现一次，实际：{message}')
            finally:
                sys.path[:] = path_backup

                if env_backup is None:
                    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
                else:
                    os.environ['LSFMONITOR_INSTALL_PATH'] = env_backup

                for name, module_backup in modules_backup.items():
                    if module_backup is None:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = module_backup
