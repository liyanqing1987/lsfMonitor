# -*- coding: utf-8 -*-
################################
# File Name   : test_report_flow_index.py
# Author      : liyanqing.1987
# Created On  : 2026-11-29
# Description : Flow 索引表与卡片上限契约：
#               ① CARDS_LIMIT = 30（单张卡片 ~1.1s，全量 3.8k 要 70 分钟）
#               ② 索引表覆盖全部活跃 flow（按作业数降序 = 最高频在前）
#               ③ title 属性只给长值，避免大表体积翻倍
################################

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import report


class FlowCardLimitTests(unittest.TestCase):
    def test_cards_limit_is_30(self):
        self.assertEqual(report.CARDS_LIMIT, 30,
                         '卡片数上限 30：每张约 1.1 秒，超过会显著拖慢构建')

    def test_index_table_lists_every_flow(self):
        rows = [(f'flow_{i}', 'dv', '', 1000 - i, 2, 1.0, 'resolved') for i in range(500)]

        html = report.table(
            ['flow_key', 'stage', 'scope', '作业数', '用户数', '失败率%', '解构状态'],
            rows, max_rows=50, expand_cap=5000, filter_cols=[0])

        self.assertIn('flow_0', html, '索引必须包含最高频 flow')
        self.assertIn('flow_499', html, '索引必须包含末尾 flow（全量覆盖）')
        self.assertIn('查看全部', html, '超过 max_rows 的部分必须可展开')


class CellTitleTests(unittest.TestCase):
    """title 属性只用于长值；短值重复写一遍会让 4k 行表体积翻倍。"""

    def test_short_values_have_no_title(self):
        html = report.table(['a', 'b'], [('x', 1)], max_rows=10)

        self.assertNotIn('title="x"', html, '短值不应写 title 属性')

    def test_long_values_keep_title(self):
        long_text = 'a' * 60
        html = report.table(['a', 'b'], [(long_text, 1)], max_rows=10)

        self.assertIn(f'title="{long_text}"', html, '长值必须保留 title（悬浮看全文）')


if __name__ == '__main__':
    unittest.main()
