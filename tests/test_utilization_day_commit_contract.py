# -*- coding: utf-8 -*-
################################
# File Name   : test_utilization_day_commit_contract.py
# Author      : liyanqing.1987
# Created On  : 2026-11-28
# Description : -U 采样中 utilization_day.db 的 commit 失败必须进
#               failed_utilization_day_db_list（loud-failure 契约：
#               同文件 usage/utilization 两条路径已修，此处对齐），
#               使 -U 子进程非零退出而非静默丢当日均值。
################################

import os
import sys
import unittest


class UtilizationDayCommitContractTests(unittest.TestCase):
    def test_commit_failure_escalates_to_raise(self):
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
                    'license_sample_ud_commit_under_test',
                    os.path.join(repo_root, 'bin', 'license_sample.py'))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                sampler = module.Sampling(usage_sampling=False, utilization_sampling=True,
                                          cluster='C')
                sampler.license_dic = {
                    'srv': {'vendor_daemon': {'vd': {'feature': {
                        'f1': {'issued': 1, 'in_use': 0, 'utilization': 0.0}}}}},
                }

                # connect 返回一个可 close 的假连接；license_dic 已含 feature，
                # 写入路径执行后 commit_shared 抛错（磁盘满/锁）
                fake_conn = unittest.mock.MagicMock()
                fake_get_table_list = unittest.mock.MagicMock(return_value=[])

                with unittest.mock.patch.object(module.common_sqlite3, 'connect_db_file',
                                                return_value=('passed', fake_conn)), \
                     unittest.mock.patch.object(module.common_sqlite3, 'get_sql_table_list',
                                                fake_get_table_list), \
                     unittest.mock.patch.object(module.common_sqlite3, 'commit_shared',
                                                side_effect=Exception('commit boom')):
                    with self.assertRaises(RuntimeError,
                                           msg='utilization_day commit 失败必须 raise（进入失败退出码），'
                                               '不能只打 Warning 后 exit 0'):
                        sampler.count_utilization_day_info()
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


if __name__ == '__main__':
    unittest.main()
