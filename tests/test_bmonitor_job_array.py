# -*- coding: utf-8 -*-
################################
# File Name   : test_bmonitor_job_array.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : bmonitor_cli array base-id resolution.
################################

import importlib.util
import os
import tempfile
import unittest
from unittest import mock

from support import make_install_tree

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI_PATH = os.path.join(REPO_ROOT, 'bin', 'bmonitor_cli.py')


def make_job_dic(*job_key_list):
    return {job_key: {'status': 'RUN', 'user': 'alice'} for job_key in job_key_list}


class ResolveJobEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        install_dir, _fake_bin, _db_dir = make_install_tree(cls.temp_dir.name, scheduler='lsf')
        spec = importlib.util.spec_from_file_location('bmonitor_cli_array_under_test', CLI_PATH)
        module = importlib.util.module_from_spec(spec)

        with mock.patch.dict(os.environ, {'LSFMONITOR_INSTALL_PATH': install_dir}):
            spec.loader.exec_module(module)

        cls.cli = module

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def test_exact_hit(self):
        job, array_info = self.cli._resolve_job_entry(make_job_dic('101', '5001[1]'), '101')

        self.assertEqual(job['user'], 'alice')
        self.assertIsNone(array_info)

    def test_base_id_returns_member_summary(self):
        job, array_info = self.cli._resolve_job_entry(make_job_dic('5001[1]', '5001[2]'), '5001')

        self.assertEqual(job, {})
        self.assertEqual(array_info['job'], '5001')
        self.assertEqual(array_info['member_count'], 2)
        self.assertEqual(array_info['members'], ['5001[1]', '5001[2]'])
        self.assertFalse(array_info['truncated'])

    def test_members_are_sorted_numerically(self):
        _job, array_info = self.cli._resolve_job_entry(
            make_job_dic('5001[10]', '5001[2]', '5001[1]'), '5001')

        self.assertEqual(array_info['members'], ['5001[1]', '5001[2]', '5001[10]'])

    def test_member_preview_is_capped(self):
        job_key_list = ['6000[%d]' % i for i in range(1, 26)]
        _job, array_info = self.cli._resolve_job_entry(make_job_dic(*job_key_list), '6000')

        self.assertEqual(array_info['member_count'], 25)
        self.assertEqual(len(array_info['members']), self.cli.ARRAY_MEMBER_PREVIEW_LIMIT)
        self.assertTrue(array_info['truncated'])

    def test_unknown_id_returns_nothing(self):
        job, array_info = self.cli._resolve_job_entry(make_job_dic('5001[1]'), '9999')

        self.assertEqual(job, {})
        self.assertIsNone(array_info)

    def test_element_with_leading_zero_hits_exact(self):
        job, array_info = self.cli._resolve_job_entry(make_job_dic('5001[3]'), '5001[03]')

        self.assertEqual(job['user'], 'alice')
        self.assertIsNone(array_info)

    def test_other_base_id_is_not_matched(self):
        job, array_info = self.cli._resolve_job_entry(make_job_dic('50011[1]'), '5001')

        self.assertEqual(job, {})
        self.assertIsNone(array_info)


if __name__ == '__main__':
    unittest.main()
