# -*- coding: utf-8 -*-
################################
# File Name   : test_common_api_summary_boundary.py
# Author      : liyanqing.1987
# Created On  : 2026-11-17
# Description : Boundary regression tests for truncated_groups.
################################

import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import common_api
from common.common_api import SUMMARY_TOP_N


class TruncatedGroupsBoundaryTests(unittest.TestCase):
    """不变量：truncated_groups 只在分组确实被丢弃时为 True。"""

    def test_exactly_top_n_groups_not_truncated(self):
        rows = [{'user': f'u{i:02d}', 'mem': 1} for i in range(SUMMARY_TOP_N)]

        summary = common_api.summarize_payload({'data': rows})

        self.assertEqual(len(summary['group_by']['user']), SUMMARY_TOP_N)
        self.assertFalse(summary['truncated_groups'],
                         f'恰好 {SUMMARY_TOP_N} 个分组全部保留时不应标记 truncated_groups')

    def test_more_than_top_n_groups_truncated(self):
        rows = [{'user': f'u{i:02d}', 'mem': 1} for i in range(SUMMARY_TOP_N + 1)]

        summary = common_api.summarize_payload({'data': rows})

        self.assertEqual(len(summary['group_by']['user']), SUMMARY_TOP_N)
        self.assertTrue(summary['truncated_groups'])

    def test_fewer_than_top_n_groups_not_truncated(self):
        rows = [{'user': f'u{i:02d}', 'mem': 1} for i in range(SUMMARY_TOP_N - 1)]

        summary = common_api.summarize_payload({'data': rows})

        self.assertFalse(summary['truncated_groups'])


if __name__ == '__main__':
    unittest.main()
