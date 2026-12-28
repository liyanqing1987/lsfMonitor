# -*- coding: utf-8 -*-
################################
# File Name   : test_report_table_interaction.py
# Author      : liyanqing.1987
# Created On  : 2026-11-29
# Description : report.html 的表格交互契约：
#               ① table() 的超出行必须折叠在 <details> 内（全量在页面里
#               可展开），防"抓了没展示"
#               ② 页面必须带排序 JS。
################################

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import report


class TableInteractionTests(unittest.TestCase):
    """table()：排序表头 + 同表内展开全量（不拆成两张表）。"""

    def test_sortable_headers_present(self):
        html = report.table(['列A', '列B'], [('x', 1), ('y', 2)], max_rows=10)

        self.assertIn('class="sortable"', html, '表格必须带 sortable 类（排序钩子）')
        self.assertIn('onclick="sortBy(this)"', html, '表头必须带排序点击事件')

    def test_overflow_rows_stay_in_same_table(self):
        rows = [(f'flow_{i}', i) for i in range(100)]
        html = report.table(['flow', 'jobs'], rows, max_rows=40)

        # 关键：一个逻辑表只能有一张 <table>，超出行在原表内折叠（不再是第二张表）
        self.assertEqual(html.count('<table'), 1, '整表必须是单张 <table>，不得拆成两张')
        self.assertNotIn('<details', html, '不得再用 <details> 另起一张表')
        self.assertIn('class="more-row"', html, '超出 max_rows 的行必须带 more-row 类（同表内隐藏）')
        self.assertIn('还有 60 行', html, '折叠提示必须写明剩余行数')
        self.assertIn('flow_99', html, '最后一行必须仍在页面里（不得静默丢弃）')
        # 展开/收起控件在表格上方的工具条里（表头之上），不在表尾：
        # 长表展开后无需滚到底即可收起。
        self.assertIn('class="table-toolbar"', html, '必须带表格工具条（行数徽标 + 展开控件）')
        self.assertIn('onclick="toggleAll(this)"', html, '工具条必须带「查看全部」开关')
        self.assertLess(html.index('table-toolbar'), html.index('<table'),
                        '展开控件必须在表格之前（上方），不得在表尾')
        # 折叠生效完全依赖这两条 CSS：删掉任何一条都会让 more-row 默认全量铺开、
        # 点「查看全部」无反应，而上面的断言仍全绿——必须显式守护。
        self.assertIn('.more-row {display: none;}', report.STYLE,
                      '超出行默认必须隐藏（display:none），否则折叠失效')
        self.assertIn('.sortable.expanded .more-row {display: table-row;}', report.STYLE,
                      '点「查看全部」后必须靠 .expanded 规则显示 more-row')

    def test_runaway_cap_keeps_report_sane(self):
        # 超大表（如 failure_case 512k）不得全量内嵌——防呆上限仍然生效
        rows = [(f'f{i}', i) for i in range(5000)]
        html = report.table(['flow', 'jobs'], rows, max_rows=40, expand_cap=2000)

        self.assertNotIn('f4999', html, '超 expand_cap 的表不得全量内嵌')
        self.assertIn('超过报告内嵌上限', html, '超限时必须明示"仅显示前 N 行"')
        # capped 模式：工具条须报真实总数，且不得给出点了无效的假「查看全部」开关
        self.assertIn('共 5000 行', html, 'capped 表必须报真实总行数')
        self.assertNotIn('onclick="toggleAll(this)"', html,
                         'capped 时不得渲染「查看全部」开关（没有可展开的行）')

    def test_report_page_contains_sort_script(self):
        self.assertIn('function sortBy', report.SORT_SCRIPT, '页面必须内嵌排序 JS')
        self.assertIn('function toggleAll', report.SORT_SCRIPT, '页面必须内嵌展开切换 JS')
        # 折叠控件移到表头工具条后，tbody 里只剩数据行，排序直接对全部 <tr> 生效。
        self.assertIn("tbody.querySelectorAll('tr')", report.SORT_SCRIPT,
                      '排序必须覆盖 tbody 全部数据行')
        # 收起时要滚回表格顶部，避免长表展开后停在下半段。
        self.assertIn('scrollIntoView', report.SORT_SCRIPT,
                      '收起长表后必须滚回表格区，避免停在表格中部')

    def test_bar_column_survives(self):
        # 既有行为回归：数值末列的 bar 渲染不得被重构破坏
        html = report.table(['flow', 'jobs'], [('x', 5), ('y', 10)], max_rows=10)

        self.assertIn('class="bar"', html, '数值末列的 bar 条不得丢失')

    def test_column_widths_are_fixed_across_expand(self):
        # 固定布局 + colgroup：列宽只由表头和可见行决定，展开不该改变它
        rows = [(f'flow_{i}', i) for i in range(100)]
        html = report.table(['flow', 'jobs'], rows, max_rows=40)

        self.assertIn('<colgroup>', html, '必须输出 colgroup 锁定列宽')
        self.assertEqual(html.count('<col '), 2, '列数必须与表头一致')
        self.assertIn('.sortable {table-layout: fixed;}', report.STYLE,
                      '必须用固定表格布局，避免展开后重算列宽')
        self.assertIn('table-scroll', html, '表格必须包在横向滚动容器里')

    def test_columns_have_content_based_min_width(self):
        # 关键：短列（如项目/流程）不得被压到 1 个字宽；列宽按内容给足像素
        import re

        headers = ['项目', '流程', 'block', '版本', 'stage', 'setup WNS', 'hold WNS',
                   'Density', 'Congestion', 'DRC', '面积', '功耗', '运行时(s)', '发布', 'owner']
        rows = [('adam', 'pd', 'b1', 'v2.3.1-with-a-long-version-string', 'cts',
                 '-0.01', '0.00', '0.65', '0.12', '3', '1234.5', '2.3', '3600',
                 '20261129 08:00', 'owner.zhang')]
        html = report.table(headers, rows, max_rows=50)
        widths = [int(w) for w in re.findall(r'<col style="width:(\d+)px">', html)]

        self.assertEqual(len(widths), 15, 'colgroup 列数须与表头一致')
        # 版本列内容很长（34 字符），必须按内容撑开，明显宽于 min_col_px(56) 地板，
        # 否则内容自适应被删、全部压到地板宽度时断言仍恒真。
        self.assertGreater(widths[3], 200, f'版本列应按长内容撑开（{widths[3]}px）')
        self.assertGreaterEqual(widths[0], 56, f'项目列不得低于地板宽度（{widths[0]}px）')
        # 宽表应可横向滚动（总宽超容器即出滚动条，由 .table-scroll 承载）
        self.assertIn('class="table-scroll"', html)

    def test_bar_column_keeps_enough_width(self):
        # 末列 = 120px bar + 空格 + 数字 + padding，列宽必须够放二者，否则数字被截断
        import re

        rows = [(f'flow_{i}', 1000 if i == 0 else i) for i in range(50)]
        html = report.table(['flow', 'jobs'], rows, max_rows=40)
        widths = [int(w) for w in re.findall(r'<col style="width:(\d+)px">', html)]

        self.assertGreaterEqual(widths[-1], 172,
                                f'bar 末列宽度过小（{widths[-1]}px），bar 后的数字会被截断')

    def test_cells_carry_title_for_full_text(self):
        # 单元格内容可能被 ellipsis 截断，title 属性让悬停可见全文
        html = report.table(['flow', 'jobs'], [('a_very_long_flow_name_here', 3)], max_rows=10)

        self.assertIn('title="a_very_long_flow_name_here"', html,
                      '截断单元格必须带 title 提供全文')


class TableFilterTests(unittest.TestCase):
    """含项目/流程/block 的表可按列筛选。"""

    def test_filter_bar_rendered_for_filter_cols(self):
        report.reset_table_ids()
        rows = [('adam', 'pd', 'b1', 'v1'), ('orca2', 'pd', 'b2', 'v2'),
                ('adam', 'sta', 'b1', 'v3')]
        html = report.table(['项目', '流程', 'block', '版本'], rows,
                            max_rows=10, filter_cols=[0, 1, 2])

        self.assertIn('class="filter-bar"', html, '指定 filter_cols 时必须渲染筛选栏')
        self.assertEqual(html.count('<select'), 3, '项目/流程/block 各一个下拉')
        self.assertIn('id="qtbl_', html, '筛选表必须带唯一 id 供 JS 定位')
        # 选项来自该列去重值
        self.assertIn('<option value="adam">adam</option>', html)
        self.assertIn('<option value="orca2">orca2</option>', html)
        self.assertIn('<option value="pd">pd</option>', html)
        self.assertIn('<option value="sta">sta</option>', html)

    def test_no_filter_bar_without_filter_cols(self):
        html = report.table(['a', 'b'], [('x', 1)], max_rows=10)

        self.assertNotIn('filter-bar', html, '未指定 filter_cols 时不得渲染筛选栏')
        self.assertNotIn('<select', html)

    def test_filter_js_present(self):
        self.assertIn('function applyFilters', report.SORT_SCRIPT, '必须内嵌筛选 JS')
        self.assertIn('filtered-out', report.SORT_SCRIPT, '筛选 JS 必须能隐藏不匹配行')

    def test_clear_button_uses_closest_form(self):
        # span 没有 .form 属性（非表单关联元素），清除按钮必须用 closest('form')
        report.reset_table_ids()
        html = report.table(['项目', '流程'], [('adam', 'pd'), ('orca2', 'pd')],
                            max_rows=10, filter_cols=[0, 1])

        self.assertIn("this.closest('form')", html, '清除按钮必须用 closest(form) 取表单')

        # this.form 只允许出现在 select 的 onchange（select 是表单关联元素）
        for part in html.split('this.form'):
            self.assertNotIn('filter-clear', part[-80:],
                             'this.form 不得用于清除按钮（span 无 .form）')


class SnapshotKindCollapseTests(unittest.TestCase):
    """快照统计：cwd_log:<file> 必须归并成一个 cwd_log 行，不淹没 error/output。"""

    def test_cwd_log_files_collapsed_per_status(self):
        import collections

        counter = collections.Counter()
        counter[('ok', 'error')] = 5
        counter[('ok', 'output')] = 3

        for i in range(38):
            counter[('ok', f'cwd_log:file_{i}.log')] = 1

        counter[('failed', 'cwd_log:a.log')] = 2

        result = report.collapse_snapshot_kinds(counter)
        kinds = {kind for _, kind, _ in result}

        # 41 条原始 kind → error/output + 两个 cwd_log 行（ok/failed 各一）
        self.assertEqual(len(result), 4, f'应归并为 4 行，实际 {result}')
        self.assertIn('error', kinds, 'error 必须保留')
        self.assertIn('output', kinds, 'output 必须保留')

        ok_cwd = [row for row in result if row[0] == 'ok' and row[1].startswith('cwd_log')]
        self.assertEqual(len(ok_cwd), 1, 'ok 的 38 个 cwd_log:* 必须合并为一行')
        self.assertIn('38 个日志文件', ok_cwd[0][1], '合并行必须标注不同日志文件数')
        self.assertEqual(ok_cwd[0][2], 38, '合并行数量应为 38 个文件之和')


class DetailsOpenTests(unittest.TestCase):
    """「按流程指纹查看根因与证据」默认展开；其余诊断折叠区保持收起。"""

    def test_root_cause_by_flow_is_open_by_default(self):
        src_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                'engine', 'report.py')

        with open(src_path, encoding='utf-8') as handle:
            src = handle.read()

        self.assertIn('<details open><summary>按流程指纹查看根因与证据</summary>', src,
                      '根因的流程指纹下钻表必须默认展开（紧跟汇总表，是同一块信息）')

    def test_other_diagnostic_details_stay_collapsed(self):
        src_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                'engine', 'report.py')

        with open(src_path, encoding='utf-8') as handle:
            src = handle.read()

        for summary in ('未展开变量/None 命令的 flow', '待审命令（AI/人工确认后写入 profile）'):
            self.assertNotIn(f'<details open><summary>{summary}', src,
                             f'{summary} 属排查线索，应保持默认收起')


if __name__ == '__main__':
    unittest.main()
