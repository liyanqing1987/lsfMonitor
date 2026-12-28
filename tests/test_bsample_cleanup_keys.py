# -*- coding: utf-8 -*-
################################
# File Name   : test_bsample_cleanup_keys.py
# Author      : liyanqing.1987
# Created On  : 2026-11-23
# Description : cleanup_expire_days key mapping: pre-rename 'host'/'load' keys
#               in an existing config_lsf.py must still drive host_dynamic /
#               host_load retention, otherwise a site-customized value is
#               silently ignored after the db rename.
################################

import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)
BSAMPLE_PATH = os.path.join(REPO_ROOT, 'bin', 'bsample.py')


def load_bsample(install_dir, cleanup_days_literal):
    os.environ['LSFMONITOR_INSTALL_PATH'] = install_dir

    if install_dir not in sys.path:
        sys.path.insert(0, install_dir)

    config_dir = os.path.join(install_dir, 'config')

    with open(os.path.join(config_dir, 'config_lsf.py'), 'w', encoding='utf-8') as handle:
        handle.write(f'db_path = ""\ncleanup_expire_days = {cleanup_days_literal}\n')

    with open(os.path.join(config_dir, 'config_ai.py'), 'w', encoding='utf-8') as handle:
        handle.write('')

    spec = importlib.util.spec_from_file_location('bsample_cleanup_keys_under_test', BSAMPLE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class CleanupKeyMappingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.env_backup = os.environ.get('LSFMONITOR_INSTALL_PATH')
        self.addCleanup(self.restore_env)

    def restore_env(self):
        if self.env_backup is not None:
            os.environ['LSFMONITOR_INSTALL_PATH'] = self.env_backup
        else:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)

    def build_sampler(self, cleanup_days_literal):
        install_dir = os.path.join(self.temp_dir.name, 'install')
        os.makedirs(os.path.join(install_dir, 'config'))
        module = load_bsample(install_dir, cleanup_days_literal)

        with mock.patch.object(module.common_lsf, 'get_lsid_info',
                               return_value=('LSF', '10.1', 'TEST_CLUSTER', 'master')), \
             mock.patch.object(module.common_db_path, 'resolve_db_path',
                               return_value=os.path.join(self.temp_dir.name, 'db')):
            sampler = module.Sampling(False, False, False, False, False, False,
                                      False, False, False, False, False, False)

        return sampler

    def test_legacy_host_load_keys_map_to_new_names(self):
        sampler = self.build_sampler("{'host': 30, 'load': 45}")

        self.assertEqual(sampler.cleanup_expire_days['host_dynamic'], 30)
        self.assertEqual(sampler.cleanup_expire_days['host_load'], 45)

    def test_new_keys_take_precedence_over_defaults(self):
        sampler = self.build_sampler("{'host_dynamic': 10, 'host_load': 20, 'host_static': 99}")

        self.assertEqual(sampler.cleanup_expire_days['host_dynamic'], 10)
        self.assertEqual(sampler.cleanup_expire_days['host_load'], 20)
        # host_static is accepted for config symmetry but never cleaned by row
        self.assertEqual(sampler.cleanup_expire_days['host_static'], 99)

    def test_defaults_apply_when_config_is_empty(self):
        sampler = self.build_sampler('{}')

        self.assertEqual(sampler.cleanup_expire_days['host_dynamic'], 365)
        self.assertEqual(sampler.cleanup_expire_days['host_load'], 365)


if __name__ == '__main__':
    unittest.main()
