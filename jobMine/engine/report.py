# -*- coding: utf-8 -*-
################################
# File Name   : report.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : HTML report: render a cluster's knowledge store for human
#               review.
################################

import collections
import datetime
import html
import json
import os
import sqlite3

from common import common
from . import briefing, rootcause, storage
from .deconstruct import is_tool_installation
from .util import merge_case_rows, window_bounds

# Full flow cards cost ~1.1s each (collect_briefing), so only the top flows by
# job count get one; every flow stays visible in the index table.
CARDS_LIMIT = 30

STYLE = '''
body {font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      margin: 24px; color: #1a1a2e; background: #f5f6fa;}
h1 {font-size: 22px;} h2 {font-size: 17px; margin-top: 28px; border-bottom: 2px solid #dfe4ee; padding-bottom: 4px;}
h3 {font-size: 15px; margin-top: 18px;}
.cards {display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0;}
.card {background: #fff; border: 1px solid #dfe4ee; border-radius: 8px; padding: 12px 18px; min-width: 130px;}
.card .num {font-size: 24px; font-weight: 700; color: #2743a6;}
.card .lbl {font-size: 12px; color: #667;}
.card .sub {font-size: 11px; color: #889;}
table {border-collapse: collapse; width: 100%; background: #fff; font-size: 13px; margin: 8px 0;}
th {background: #eef1f8; text-align: left; padding: 6px 10px; border: 1px solid #dfe4ee;}
td {padding: 5px 10px; border: 1px solid #e8ebf3; word-break: break-all;}
.sortable td {white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 320px;}
.table-scroll {overflow-x: auto;}
.filter-bar {margin: 6px 0; display: flex; gap: 14px; align-items: center; flex-wrap: wrap; font-size: 13px;}
.filter-bar select {font-size: 13px; padding: 2px 6px; border: 1px solid #dfe4ee; border-radius: 4px; max-width: 220px;}
.filter-bar .filter-count {color: #2743a6;}
.filter-bar .filter-clear {cursor: pointer; color: #2743a6; text-decoration: underline;}
.sortable tr.filtered-out {display: none !important;}
tr:hover td {background: #f6f8ff;}
.bar {height: 12px; background: #4c6ef5; border-radius: 3px; display: inline-block; vertical-align: middle;}
.bad {color: #c92a2a; font-weight: 600;} .warn {color: #e8590c;} .ok {color: #2b8a3e;}
.small {color: #667; font-size: 12px;}
.report-window {font-size: 14px; color: #2743a6; background: #eef1f8; border-left: 4px solid #2743a6;
               border-radius: 4px; padding: 8px 12px; margin: 8px 0 4px 0; font-weight: 600;}
.toc {background: #fff; border: 1px solid #dfe4ee; border-radius: 8px; padding: 10px 16px; margin: 12px 0;}
.toc a {margin-right: 18px; color: #2743a6; text-decoration: none; font-size: 13px;}
.group-title {font-size: 19px; margin-top: 34px; padding: 8px 12px; background: #eef1f8;
              border-left: 4px solid #2743a6; border-radius: 4px;}
.grid2 {display: grid; grid-template-columns: 1fr 1fr; gap: 14px;}
@media (max-width: 900px) {.grid2 {grid-template-columns: 1fr;}}
.note {background: #fff9db; border-left: 4px solid #f0b429; padding: 8px 12px; margin: 8px 0; font-size: 13px;}
details {margin: 6px 0;} summary {cursor: pointer; color: #2743a6; font-size: 13px;}
.sortable th {cursor: pointer; user-select: none; position: relative; padding-right: 18px;}
.sortable th::after {content: "↕"; position: absolute; right: 4px; opacity: .35; font-size: 11px;}
.sortable th.sorted-asc::after {content: "↑"; opacity: 1;}
.sortable th.sorted-desc::after {content: "↓"; opacity: 1;}
.sortable {table-layout: fixed;}
.more-row {display: none;}
.sortable.expanded .more-row {display: table-row;}
.more-toggle {margin: 4px 0 8px 0; cursor: pointer; color: #2743a6; background: #eef1f8;
              border: 1px solid #dfe4ee; border-radius: 4px; padding: 4px 10px; font-size: 13px;}
.table-wrap {margin: 8px 0;}
.table-toolbar {display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
                margin: 4px 0; font-size: 12px; color: #667;}
.table-toolbar .more-toggle {margin: 0;}
.table-toolbar .row-count {font-weight: 600; color: #445;}
.table-toolbar .trunc-hint {color: #a15c00;}
.sticky-nav {position: sticky; top: 0; z-index: 50; background: #fff; border-bottom: 1px solid #dfe4ee;
             padding: 8px 16px; margin: 0 0 14px; display: flex; gap: 16px; flex-wrap: wrap;
             box-shadow: 0 2px 4px rgba(0,0,0,.05);}
.sticky-nav b {color: #889; font-size: 13px;}
.sticky-nav a {color: #2743a6; text-decoration: none; font-size: 13px;}
.sticky-nav a:hover {text-decoration: underline;}
.to-top {position: fixed; right: 24px; bottom: 24px; width: 42px; height: 42px; border-radius: 50%;
         background: #2743a6; color: #fff; display: flex; align-items: center; justify-content: center;
         text-decoration: none; font-size: 20px; line-height: 1; box-shadow: 0 2px 8px rgba(0,0,0,.25);
         z-index: 60;}
details.group-block {margin: 6px 0 20px;}
details.group-block > summary.group-title {list-style: none; cursor: pointer;}
details.group-block > summary.group-title::-webkit-details-marker {display: none;}
details.group-block > summary.group-title::before {content: "▸"; display: inline-block;
         margin-right: 8px; transition: transform .15s;}
details.group-block[open] > summary.group-title::before {transform: rotate(90deg);}
'''

# Pure front-end column sort over one table's whole tbody (hidden .more-row
# rows included, so sorting and "view all" agree). Numeric cells sort as
# numbers, everything else (including dates like "20261129 12:04" whose
# textual order is chronological) as text. Clicking a header toggles asc/desc.
SORT_SCRIPT = r"""
<script>
function sortBy(th) {
    var table = th.closest('table');
    var tbody = table.querySelector('tbody');
    var index = Array.prototype.indexOf.call(th.parentNode.children, th);
    var asc = !th.classList.contains('sorted-asc');
    table.querySelectorAll('th').forEach(function (h) {
        h.classList.remove('sorted-asc', 'sorted-desc');
    });
    th.classList.add(asc ? 'sorted-asc' : 'sorted-desc');
    var rows = Array.prototype.slice.call(tbody.querySelectorAll('tr'));
    rows.sort(function (a, b) {
        var ta = a.children[index].innerText.trim();
        var tb = b.children[index].innerText.trim();
        var na = parseFloat(ta.replace(/,/g, ''));
        var nb = parseFloat(tb.replace(/,/g, ''));
        var cmp;
        if (!isNaN(na) && !isNaN(nb)
                && /^[-+]?\d+(\.\d+)?$/.test(ta.replace(/,/g, ''))
                && /^[-+]?\d+(\.\d+)?$/.test(tb.replace(/,/g, ''))) {
            cmp = na - nb;
        } else if (ta < tb) { cmp = -1; } else if (ta > tb) { cmp = 1; } else { cmp = 0; }
        return asc ? cmp : -cmp;
    });
    rows.forEach(function (row) { tbody.appendChild(row); });
}
function syncToggleLabel(table) {
    // Keep the "view all" toggle text in step with the .expanded state,
    // whether it was flipped by the toggle itself or by applyFilters.
    var toggle = table.closest('.table-wrap').querySelector('.more-toggle');
    if (!toggle) { return; }
    toggle.innerText = table.classList.contains('expanded')
        ? toggle.dataset.collapseLabel : toggle.dataset.expandLabel;
}
function toggleAll(btn) {
    var table = btn.closest('.table-wrap').querySelector('table');
    table.classList.toggle('expanded');
    syncToggleLabel(table);
    // The toggle lives above the table now, but after expanding a long table
    // the reader may have scrolled far down before collapsing; pull the table
    // back into view so the small "view all" rows disappear from sight.
    if (!table.classList.contains('expanded')) {
        table.scrollIntoView({block: 'start'});
    }
}
function applyFilters(bar) {
    var table = document.getElementById(bar.dataset.table);
    if (!table) { return; }
    var selects = bar.querySelectorAll('select');
    var active = false;
    for (var i = 0; i < selects.length; i++) {
        if (selects[i].value !== '') { active = true; break; }
    }
    // Expand while filtering so matches hidden behind "view all" are visible;
    // collapse again when no filter is active.
    table.classList.toggle('expanded', active);
    syncToggleLabel(table);
    var rows = table.querySelectorAll('tbody tr');
    var shown = 0;
    rows.forEach(function (row) {
        var ok = true;
        for (var i = 0; i < selects.length; i++) {
            var val = selects[i].value;
            if (val === '') { continue; }
            var cell = row.children[parseInt(selects[i].dataset.col, 10)];
            var text = cell ? cell.textContent.trim() : '';
            if (text !== val) { ok = false; break; }
        }
        row.classList.toggle('filtered-out', !ok);
        if (ok) { shown++; }
    });
    var count = bar.querySelector('.filter-count');
    if (count) { count.textContent = '显示 ' + shown + ' 行'; }
}
</script>
"""


def esc(text):
    """Escape a value for HTML display."""

    return html.escape(str(text if text is not None else ''))


def h3(title, note=''):
    """Sub-section heading, one level below a group-title."""

    note_html = f' <span class="small">{note}</span>' if note else ''

    return f'<h3>{esc(title)}{note_html}</h3>'


def group(anchor, title, inner, note=''):
    """Render one top-level collapsible group with a stable anchor."""

    note_html = f' <span class="small">{note}</span>' if note else ''

    return (f'<details class="group-block" id="{anchor}" open>'
            f'<summary class="group-title">{esc(title)}{note_html}</summary>'
            f'{inner}</details>')


_table_id_counter = [0]


def reset_table_ids():
    """Reset the per-render table-id counter so ids are deterministic."""

    _table_id_counter[0] = 0


def next_table_id():
    """Return a page-unique table id for the current render."""

    _table_id_counter[0] += 1

    return f'qtbl_{_table_id_counter[0]}'


def table(headers_list, rows_list, max_rows=40, expand_cap=2000, filter_cols=None):
    """Render one HTML table with header sorting and an in-table "view all".

    Rows beyond max_rows stay in the SAME table but carry the .more-row class
    (CSS-hidden until expanded via a toggle row), so the table is never split
    into two and sorting always covers every row. expand_cap is only a
    runaway guard for the very largest tables (failure_case-scale); beyond it
    the extra rows are dropped with an explicit note.

    filter_cols: optional list of column indices; when given, a per-column
    dropdown is rendered above the table so rows can be filtered by those
    columns' exact values (e.g. 项目/流程/block). Filtering auto-expands the
    table so rows hidden behind "view all" are matched too.
    """

    if not rows_list:
        return '<p class="small">（无数据）</p>'

    numbers_list = [row[-1] for row in rows_list[:max_rows] if isinstance(row[-1], (int, float))]
    peak = max(numbers_list + [1]) if numbers_list else 0

    def render_row(row, extra_class=''):
        # title=full value keeps clipped content (nowrap + ellipsis) readable
        # on hover without widening the column. Only emit it for values long
        # enough to actually clip: repeating every short value in a second
        # attribute roughly doubles a 4k-row table's bytes for no benefit.
        def cell(value):
            text = esc(value)

            if len(str(value if value is not None else '')) > 24:
                return f'<td title="{text}">{text}</td>'

            return f'<td>{text}</td>'

        cells_list = [cell(value) for value in row[:-1]]

        if peak and isinstance(row[-1], (int, float)):
            width = max(2, int(120 * row[-1] / peak))
            cells_list.append(f'<td><span class="bar" style="width:{width}px"></span>'
                              f' {esc(row[-1])}</td>')
        else:
            # Non-numeric last columns are plain cells; dropping them made
            # several report tables silently lose their final column.
            cells_list.append(f'<td title="{esc(row[-1])}">{esc(row[-1])}</td>')

        cls = f' class="{extra_class}"' if extra_class else ''

        return f'<tr{cls}>' + ''.join(cells_list) + '</tr>'

    # Fixed layout + explicit colgroup keeps column widths stable across
    # "view all" expansion. Widths are estimated from real content (header +
    # visible rows) as pixel widths, so short columns like 项目/流程 never get
    # squeezed to one character; a wide table simply overflows and the caller
    # scrolls it horizontally (.table-scroll).
    ncols = max(1, len(headers_list))
    char_px = 8          # ~ font-size 13px; ASCII narrower, CJK ~13px — 8 is conservative
    min_col_px = 56      # never narrower than a few CJK chars + padding
    widths_px = []

    for col in range(ncols):
        header_len = len(str(headers_list[col])) if col < len(headers_list) else 0
        sample_len = header_len

        for row in rows_list[:max_rows]:
            if col < len(row):
                sample_len = max(sample_len, min(len(str(row[col])), 40))

        width = max(min_col_px, int(sample_len * char_px) + 24)

        # The last column renders a fixed ~120px bar followed by the numeric
        # value. Reserve bar + digit width + cell padding (2x10px) plus slack,
        # otherwise ellipsis clips the count that follows the bar.
        if col == ncols - 1 and peak:
            width = max(width, 120 + int(sample_len * char_px) + 40)

        widths_px.append(width)

    colgroup = '<colgroup>' + ''.join(
        f'<col style="width:{width}px">' for width in widths_px
    ) + '</colgroup>'

    filter_bar = ''
    table_id_attr = ''

    if filter_cols:
        table_id = next_table_id()
        table_id_attr = f' id="{table_id}"'
        selects_list = []

        for col in filter_cols:
            if col >= ncols:
                continue

            # trim() matches applyFilters' cell.textContent.trim() so values
            # with stray whitespace still compare equal.
            values_set = {str(row[col]).strip() for row in rows_list if col < len(row)}
            options_list = ''.join(
                f'<option value="{esc(value)}">{esc(value)}</option>'
                for value in sorted(values_set)
            )
            selects_list.append(
                f'<label>{esc(headers_list[col])} '
                f'<select data-col="{col}" onchange="applyFilters(this.form)">'
                f'<option value="">全部</option>{options_list}</select></label>'
            )

        # span has no .form property; this.closest('form') is the reliable way
        # to reach the enclosing form from a non form-associated element.
        filter_bar = (
            f'<form class="filter-bar" data-table="{table_id}" onsubmit="return false">'
            + ''.join(selects_list)
            + '<span class="filter-count"></span>'
            '<span class="filter-clear" onclick="var f=this.closest(\'form\');'
            'f.querySelectorAll(\'select\').forEach(function(s){s.value=\'\'});'
            'applyFilters(f);">清除</span></form>'
        )

    # Table-consistent truncation: every table states its true row count, and a
    # "view all / collapse" control sits ABOVE the table (not at the tail), so
    # a 5000-row expansion can be collapsed without scrolling to the bottom.
    total_rows = len(rows_list)
    hidden_count = total_rows - max_rows
    expandable = 0 < hidden_count <= expand_cap - max_rows
    capped = hidden_count > expand_cap - max_rows
    toolbar_list = [f'<span class="row-count">共 {total_rows} 行</span>']

    if expandable:
        expand_label = f'查看全部（还有 {hidden_count} 行）'
        toolbar_list.append(
            f'<span class="more-toggle" data-expand-label="{esc(expand_label)}"'
            f' data-collapse-label="收起" onclick="toggleAll(this)">{esc(expand_label)}</span>')
    elif capped:
        toolbar_list.append(
            f'<span class="trunc-hint">数据 {total_rows} 行，超过报告内嵌上限 {expand_cap} 行，'
            f'仅显示前 {max_rows} 行；完整数据请查库</span>')

    toolbar = f'<div class="table-toolbar">{"".join(toolbar_list)}</div>'
    parts_list = [f'<div class="table-wrap">{toolbar}{filter_bar}'
                  f'<div class="table-scroll"><table class="sortable"{table_id_attr}>{colgroup}<thead><tr>'
                  + ''.join(f'<th onclick="sortBy(this)">{esc(head)}</th>' for head in headers_list)
                  + '</tr></thead><tbody>']

    for row in rows_list[:max_rows]:
        parts_list.append(render_row(row))

    if expandable:
        # Extra rows stay in this same tbody as .more-row (CSS-hidden until the
        # toolbar toggle flips .expanded). Sorting still sees all of them.
        for row in rows_list[max_rows:expand_cap]:
            parts_list.append(render_row(row, 'more-row'))

    parts_list.append('</tbody></table></div></div>')

    return ''.join(parts_list)


def pct(part, total):
    """Return a percentage string."""

    return f'{100 * part / total:.1f}%' if total else 'n/a'


OUTCOME_LABELS = {'tool_error': '命令错', 'infra_oom': '内存不足', 'infra_kill': '被kill',
                  'infra_signal': '被kill', 'incomplete': '未结束'}


def queue_pair(first, second):
    """Render a p50/p95 pair; a NULL column shows '-' instead of 'None'."""

    def cell(value):
        return '-' if value is None else value

    return f'{cell(first)}/{cell(second)}'


def _with_share(label, jobs, total):
    """Return "label(pct%)", or the bare count when no total is known.

    The percent is a whole number: these cells list many items side by side, and
    a decimal in each of them is more digits than the reader can compare.
    """

    return f'{label}({100 * jobs // total}%)' if total else f'{label} {jobs}'


def exit_spread(pairs_list, total=0):
    """Render one flow's exit-code distribution as "code pct%" items.

    Every code is listed, not just the dominant one: the reader uses the codes
    to tell a compile error (1) from a licence failure (255) or a tool crash
    (139), and dropping the small codes would hide those directions.

    Only numeric codes belong here. flow_exit also stores "<empty>" (success)
    and "signal:<outcome>" keys — the latter is a bucket for jobs LSF killed
    without recording an exit code. Those jobs have no exit code, so they are
    counted in the outcome column instead and must not appear in this one.
    That is also why this column's percents do not add up to 100%: the jobs
    behind the signal bucket have no code to attribute them to.
    """

    items_list = [_with_share(code, jobs, total)
                  for code, jobs in sorted(pairs_list, key=lambda item: -item[1])
                  if code != '<empty>' and not code.startswith('signal:')]

    return ' · '.join(items_list) if items_list else '-'


def outcome_spread(pairs_list, total=0):
    """Render one flow's failure distribution.

    Only failed outcomes are listed: success is the complement and incomplete
    jobs (RUN/PEND at sampling time) are not failures, yet both would be the
    largest item in every cell and push the failure causes out of view.
    """

    items_list = [_with_share(OUTCOME_LABELS.get(outcome, outcome), jobs, total)
                  for outcome, jobs in sorted(pairs_list, key=lambda item: -item[1])
                  if outcome in rootcause.FAILED_OUTCOMES]

    return ' · '.join(items_list) if items_list else '-'


def aggregate_hotspot_rows(cases_list):
    """Reduce per-case rows to the distinct flows, ranked by failed jobs.

    failure_case keeps one row per (flow, group, case), but the exit-code and
    outcome spreads are per flow, so sibling cases would render as near
    identical rows. Ranking stays on the flow's own failed-job total: the
    caller's case-level sort puts whichever flow owns the largest single case
    first, which is not the flow with the most failures.
    """

    fails_by_flow = collections.defaultdict(int)

    for case_row in cases_list:
        fails_by_flow[case_row[0]] += case_row[5] or 0

    return sorted(fails_by_flow.items(), key=lambda item: -item[1])


def collapse_snapshot_kinds(snapshot_counter):
    """Collapse cwd_log:<file> kinds into one "cwd_log" row per status.

    Each captured cwd file name is a distinct kind ("cwd_log:sim.log",
    "cwd_log:run/x.log", ...), so the raw status-kind table drowns the real
    error/output rows under dozens of cwd_log:* entries. Merge them per status
    and annotate with the number of distinct captured files.
    """

    cwd_log_files = collections.defaultdict(set)
    normalized_counter = collections.Counter()

    for (status, kind), count in snapshot_counter.items():
        if kind.startswith('cwd_log:'):
            normalized_counter[(status, 'cwd_log')] += count
            cwd_log_files[status].add(kind)
        else:
            normalized_counter[(status, kind)] += count

    snapshot_list = []

    for (status, kind), count in sorted(normalized_counter.items()):
        if kind == 'cwd_log':
            files_count = len(cwd_log_files[status])
            kind = f'cwd_log（{files_count} 个日志文件）' if files_count else 'cwd_log'

        snapshot_list.append((status, kind, count))

    return snapshot_list


def flow_card(briefing_dict, index):
    """Render one flow's knowledge card (the agent briefing view, in HTML)."""

    item_dict = briefing_dict
    anchor = f'flow{index}'
    parts_list = [f'<h3 id="{anchor}">📦 {esc(item_dict["flow_key"])}'
                  f' <span class="small">[{esc(item_dict["stage"])} / {esc(item_dict["scope"])}]'
                  f' {item_dict["jobs"]:,} 作业 · {item_dict["users"]} 用户 ·'
                  f' 失败率 {item_dict["fail_rate"]}%</span></h3>',

                  '<table><tr><th style="width:130px">怎么提交</th>'
                  f'<td><code>{esc(item_dict["entry_command"][:150])}</code></td></tr>']

    if item_dict['param_domains']:
        param_cells = '<br>'.join(f'<b>{esc(item["param"])}</b> {item["values"]} 种取值,'
                                  f' 最常用 {esc(str(item["most_common"])[:44])}'
                                  for item in item_dict['param_domains'][:6])
        parts_list.append(f'<tr><th>参数取值域</th><td>{param_cells}</td></tr>')

    if item_dict['resources']:
        # avg_mem_mb is the median of actual max_mem samples (stats.py), not
        # the requested rusage: label it as usage, never as "申请".
        res_cells = '<br>'.join(
            f'queue={esc(item["queue"])}: {item["jobs"]} 次,'
            f' 实际用量中位数 {item["avg_rusage_mem_mb"] if item["avg_rusage_mem_mb"] is not None else "n/a"}MB,'
            f' 实用峰值 {item["peak_used_mem_mb"]}MB'
            for item in item_dict['resources'])
        parts_list.append(f'<tr><th>资源画像</th><td>{res_cells}</td></tr>')

    if item_dict.get('resource_stats'):
        # A queue with no MAX_MEM/runtime samples stores NULL percentiles;
        # render them as n/a instead of literal "None/NoneMB".
        stat_cells = '<br>'.join(
            f'queue={esc(item["queue"])}: n={item["samples"]},'
            f' mem p50/p95={item["mem_p50"] if item["mem_p50"] is not None else "n/a"}'
            f'/{item["mem_p95"] if item["mem_p95"] is not None else "n/a"}MB,'
            f' runtime p50/p95={item["runtime_p50"] if item["runtime_p50"] is not None else "n/a"}'
            f'/{item["runtime_p95"] if item["runtime_p95"] is not None else "n/a"}s'
            for item in item_dict['resource_stats'])
        parts_list.append(f'<tr><th>实际资源分位</th><td>{stat_cells}</td></tr>')

    if item_dict['steps']:
        step_cells = ' → '.join(esc(item['step']) + (f'[{esc(item["tool"])}]' if item['tool'] else '')
                                for item in item_dict['steps'][:12])
        parts_list.append(f'<tr><th>步骤链</th><td>{step_cells}</td></tr>')

    if item_dict.get('tool_versions'):
        version_cells = ', '.join(f'{esc(item["tool"])}={esc(item["version"] or "?")}'
                                  f'<span class="small">({esc(item["source"])})</span>'
                                  for item in item_dict['tool_versions'][:10])
        parts_list.append(f'<tr><th>工具版本</th><td>{version_cells}</td></tr>')

    if item_dict.get('environment'):
        env_cells = '<br>'.join(f'{esc(item["name"])}={esc(item["value"])}'
                                for item in item_dict['environment'][:8])
        parts_list.append(f'<tr><th>环境变量</th><td>{env_cells}</td></tr>')

    if item_dict['methodology_files']:
        # 完整路径不截断（与汇总表一致）；td 的 break-all 会处理换行。
        method_cells = '<br>'.join(
            f'[{esc(item["scope"])}] {esc(item["path"])}'
            + (f' -> {esc(item["real_path"])}' if item.get('real_path') else '')
            + f' ({item["lines"]} 行, {item["shared_by_flows"]} 个流程指纹共享)'
            for item in item_dict['methodology_files'][:4])
        parts_list.append(f'<tr><th>方法学资产</th><td>{method_cells}</td></tr>')

    if item_dict.get('projects'):
        project_cells = '<br>'.join(f'{esc(item["project"])}: {item["jobs"]:,} 次 / '
                                    f'{item["users"]} 用户' for item in item_dict['projects'][:4])
        parts_list.append(f'<tr><th>项目分布</th><td>{project_cells}</td></tr>')

    if item_dict.get('stage_distribution'):
        stage_cells = ', '.join(f'{esc(item["stage"])}({item["jobs"]},{esc(item["confidence"])})'
                                for item in item_dict['stage_distribution'][:6])
        parts_list.append(f'<tr><th>流程多标签</th><td>{stage_cells}</td></tr>')

    if item_dict.get('outcomes'):
        outcome_cells = ', '.join(f'{esc(item["outcome"])}({item["jobs"]})'
                                  for item in item_dict['outcomes'])
        parts_list.append(f'<tr><th>结果分布</th><td>{outcome_cells}</td></tr>')

    if item_dict['failure_modes']:
        fail_cells = '<br>'.join(f'<span class="bad">{esc(item["group"] or "(flow级)")}/{esc(item["case"] or "-")}'
                                 f' {item["fails"]}/{item["jobs"]} = {item["fail_rate"]}%</span>'
                                 f' <span class="small">{esc(item["signature"])}'
                                 + (f' · {esc(item["log_excerpt"][:80])}' if item['log_excerpt'] else '')
                                 + '</span>'
                                 for item in item_dict['failure_modes'][:5])
        parts_list.append(f'<tr><th>已知失败模式</th><td>{fail_cells}</td></tr>')

    if item_dict.get('revision_changes'):
        change_cells = '<br>'.join(f'{esc(item["kind"])} {esc(item["name"])}:'
                                   f' {esc(str(item["old"])[:30])} → {esc(str(item["new"])[:30])}'
                                   for item in item_dict['revision_changes'][:6])
        parts_list.append(f'<tr><th>本版本变更</th><td>{change_cells}</td></tr>')

    if item_dict['active_users']:
        user_cells = ', '.join(f'{esc(item["user"])}({item["jobs"]})'
                               for item in item_dict['active_users'][:6])
        parts_list.append(f'<tr><th>谁在跑</th><td>{user_cells}</td></tr>')

    parts_list.append('</table>')

    return ''.join(parts_list)


def read_rows(db_path, query, parameters=()):
    """Read rows through the cached read-only connection helper."""

    try:
        return briefing.read_rows(db_path, query, parameters)
    except sqlite3.OperationalError as warning:
        common.bprint(f'report query skipped on "{db_path}" ({warning})',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
        return []


def date_gap_rows(dates_list):
    """Annotate daily job counts with sampling gaps, newest first."""

    rows_list = []
    previous = None

    for date, jobs in reversed(dates_list):
        gap = ''

        if previous is not None:
            try:
                delta = (datetime.datetime.strptime(previous, '%Y%m%d')
                         - datetime.datetime.strptime(date, '%Y%m%d')).days
            except ValueError:
                delta = 0

            if delta > 1:
                gap = f'缺 {delta - 1} 天'

        rows_list.append((date, jobs, gap))
        previous = date

    return rows_list


def tune_summary(base):
    """Read tune_report.json into a small summary dict."""

    path = os.path.join(base, 'tune_report.json')

    if not os.path.isfile(path):
        return {}

    try:
        with open(path, encoding='utf-8') as handle:
            data_dict = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}

    return data_dict


def ai_review_summary(base):
    """Read the last AI review into {generated_at, decisions}.

    ai_review_last.json stores the raw LLM response (an OpenAI-style envelope
    with the decisions JSON embedded as a string inside choices[0].message.
    content), so this peels the envelope. Any shape mismatch returns {} —
    a report must never fail on a hand-edited or truncated review file.
    """

    path = os.path.join(base, 'ai_review_last.json')

    if not os.path.isfile(path):
        return {}

    try:
        with open(path, encoding='utf-8') as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}

    if not isinstance(payload, dict):
        return {}

    try:
        envelope = json.loads(payload.get('response') or '')
        content = envelope['choices'][0]['message']['content']
        decisions = json.loads(content).get('decisions') or []
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return {}

    clean_list = [item for item in decisions
                  if isinstance(item, dict) and item.get('decision') in
                  ('accept', 'reject', 'needs_review')]

    return {'generated_at': payload.get('generated_at', ''),
            'items': payload.get('items') or 0,
            'decisions': clean_list}


def ai_review_item_content(tune_dict, identifier):
    """Map an AI review id ("category:index") back to the tune item text.

    AI decisions only carry ids; without this mapping a reviewer cannot tell
    what "review:3" refers to. The index follows evidence_items() in
    ai_review.py, which walks the same tune_report.json lists in order.
    Unknown prefixes and out-of-range indexes return '' (never raise).
    """

    if not isinstance(tune_dict, dict):
        return ''

    kind, _, index_text = str(identifier).partition(':')

    try:
        index = int(index_text)
    except (TypeError, ValueError):
        return ''

    if not 0 <= index:
        return ''

    if kind == 'parser':
        keys_list = list(tune_dict.get('parser_needed') or {})

        return str(keys_list[index]) if index < len(keys_list) else ''

    source = {'review': ('review', 'command'),
              'pattern': ('generated_patterns_review', 'pattern'),
              'scope': ('scope_candidates', 'prefix'),
              'wrapper': ('wrapper_candidates', 'command')}.get(kind)

    if not source:
        return ''

    rows_list = tune_dict.get(source[0]) or []

    if index >= len(rows_list) or not isinstance(rows_list[index], dict):
        return ''

    return str(rows_list[index].get(source[1], '') or '')


def render(root, cluster, profile=None):
    """Render the knowledge store of one cluster into HTML."""

    reset_table_ids()
    storage.ensure_schema(root, cluster, migrate=False)
    base = storage.store_dir(root, cluster)
    flow_db, trace_db, case_db = (os.path.join(base, name)
                                  for name in ('flow.db', 'trace.db', 'case.db'))
    meta_trace_dict = dict(read_rows(trace_db, 'SELECT key, value FROM meta'))
    dates_list = sorted((key[5:], int(value)) for key, value in meta_trace_dict.items()
                        if key.startswith('jobs_'))
    # Failure ratios must use one window: flow_outcome (the numerator) only
    # covers stats_window_days, so the L0 denominator below is clipped to the
    # same window - otherwise mining long enough dilutes the fail rate.
    # stats_window_days is written to flow.db by stats.rebuild (with
    # stats_start/stats_end), NOT to trace.db, so read it from flow.db
    meta_flow_dict = dict(read_rows(flow_db, 'SELECT key, value FROM meta'))
    window_days = int(meta_flow_dict.get('stats_window_days') or 0)

    if window_days and dates_list:
        window_start, _ = window_bounds([date for date, _ in dates_list], window_days)
        windowed_dates_list = [date for date, _ in dates_list if date >= window_start]
        total_jobs = sum(count for date, count in dates_list if date >= window_start)
    else:
        windowed_dates_list = [date for date, _ in dates_list]
        total_jobs = sum(count for _, count in dates_list)

    flows_list = read_rows(flow_db, "SELECT flow_key, stage, scope, jobs, users, fail_rate,"
                                    " resolution_status, entry_command, cum_jobs, cum_users"
                                    " FROM flow WHERE status != 'dormant' ORDER BY jobs DESC")
    stage_list = read_rows(flow_db, "SELECT stage, COUNT(*), SUM(jobs) FROM flow"
                                    " WHERE status != 'dormant' GROUP BY 1 ORDER BY 3 DESC")
    project_list = read_rows(flow_db, 'SELECT project, COUNT(DISTINCT flow_key), SUM(jobs)'
                                      ' FROM flow_project GROUP BY 1 ORDER BY 3 DESC')
    scope_list = read_rows(flow_db, 'SELECT scope, COUNT(*) FROM methodology_file'
                                    ' WHERE is_current = 1 GROUP BY 1 ORDER BY 2 DESC')
    methods_list = read_rows(flow_db, 'SELECT path, lines, scope, shared_by_flows, real_path'
                                      ' FROM methodology_file'
                                      ' WHERE is_current = 1 AND shared_by_flows >= 2'
                                      ' ORDER BY shared_by_flows DESC, lines DESC')
    configs_shared_list = read_rows(
        flow_db,
        'SELECT c.path, c.kind, COUNT(DISTINCT r.flow_key), c.real_path'
        ' FROM flow_config_ref r'
        ' JOIN flow f ON f.flow_key = r.flow_key AND f.current_revision = r.revision'
        ' JOIN config_file c ON c.hash = r.hash AND c.path = r.path'
        ' WHERE c.is_current = 1'
        ' GROUP BY c.path HAVING COUNT(DISTINCT r.flow_key) >= 2'
        ' ORDER BY 3 DESC')
    configs_shared_list = [row for row in configs_shared_list
                           if not is_tool_installation(row[0])][:20]
    # ORDER BY last_seen DESC so merge keeps the newest day's signature for
    # each case; without it SQLite returns rowid order (oldest first) and the
    # hotspot table shows a stale failure signature against the 90-day totals
    cases_list = merge_case_rows(read_rows(
        case_db, "SELECT flow_key, group_name, case_name, signature, jobs, fails"
                 " FROM failure_case WHERE flow_key NOT LIKE 'noise:%'"
                 " ORDER BY last_seen DESC, fails DESC"))
    cases_list.sort(key=lambda row: row[5], reverse=True)
    # failure_case keeps one row per (flow, group, case, day), and the wrapper
    # flows (vm_remote_job2) contribute ~20k one-job rows that never reach the
    # hotspot table. Counting those rows reports "20829 failure types" for a
    # cluster that really has a few dozen failure signatures.
    case_flows_list = read_rows(case_db, 'SELECT COUNT(DISTINCT flow_key) FROM failure_case'
                                         " WHERE flow_key NOT LIKE 'noise:%'")
    # Hotspot job counts and fail rates come from flow_day, which is never
    # expired and therefore covers the flow's whole history. flow.fail_rate
    # cannot be used: it covers the 30-day stats window only and is zeroed
    # outside it, so a flow that last failed 40 days ago would show "0 jobs,
    # 0.0%" next to its 90-day failure_case failures. Note the row still mixes
    # windows: the exit-code and outcome spreads come from the 30-day
    # flow_exit/flow_outcome tables, the ranking from 90-day failure_case.
    flow_jobs_dict = collections.defaultdict(int)
    flow_fails_dict = collections.defaultdict(int)

    for flow_key, jobs, fails in read_rows(flow_db, 'SELECT flow_key, jobs, fails FROM flow_day'):
        flow_jobs_dict[flow_key] += jobs or 0
        flow_fails_dict[flow_key] += fails or 0

    # Per-flow exit-code and outcome distributions. A flow's dominant exit code
    # alone hides that the same code covers different causes (exit=2 is both a
    # command error and an OOM kill), so both are listed in full and the reader
    # can tell a tool problem from an infrastructure one.
    exit_by_flow = collections.defaultdict(list)
    outcome_by_flow = collections.defaultdict(list)

    for flow_key, code, jobs in read_rows(flow_db, 'SELECT flow_key, code, jobs FROM flow_exit'):
        exit_by_flow[flow_key].append((code, jobs))

    for flow_key, outcome, jobs in read_rows(flow_db, 'SELECT flow_key, outcome, jobs'
                                                   ' FROM flow_outcome'):
        outcome_by_flow[flow_key].append((outcome, jobs))

    pending_list = read_rows(flow_db, 'SELECT flow_key, jobs, users, days, first_seen, last_seen'
                                      ' FROM flow_pending ORDER BY jobs DESC')
    day_paths_list = storage.trace_day_files(base)
    origin_counter = collections.Counter()
    # mine mirrors each day's origin tally into trace.db meta as origin_<date>
    # (JSON), so the common case needs no per-day db open. A missing or corrupt
    # key falls back to scanning that day's origin_stat.
    origin_meta_dict = {key[7:]: value for key, value in meta_trace_dict.items()
                        if key.startswith('origin_')}

    for day_path in day_paths_list:
        date = os.path.basename(day_path)[:-3]
        origin_meta = origin_meta_dict.get(date)

        if origin_meta is not None:
            try:
                for origin, jobs in json.loads(origin_meta).items():
                    origin_counter[origin] += jobs or 0
                continue
            except (ValueError, TypeError, AttributeError):
                pass  # corrupt meta value: fall through to the day-db scan

        for origin, jobs in read_rows(day_path, 'SELECT origin, SUM(jobs) FROM origin_stat'
                                                ' GROUP BY 1'):
            origin_counter[origin] += jobs or 0

    origin_list = sorted(origin_counter.items(), key=lambda item: -item[1])

    if not origin_list and day_paths_list:
        origin_list = read_rows(day_paths_list[-1],
                                "SELECT COALESCE(NULLIF(submit_origin, ''), 'unknown'), COUNT(*)"
                                ' FROM (SELECT submit_origin FROM job LIMIT 200000)'
                                ' GROUP BY 1 ORDER BY 2 DESC')

    host_role_list = read_rows(trace_db, 'SELECT role, COUNT(*), SUM(submits), SUM(execs)'
                                         ' FROM host_role GROUP BY 1 ORDER BY 2 DESC')
    # Read meta up front: stats.rebuild stores both the (status, kind) snapshot
    # counts and the captured-failure count during its single per-day pass, so
    # report avoids re-scanning every day db (~390s JOIN + ~66s GROUP BY over 31
    # NFS dbs). Both fall back to the per-day scan for stores built before these
    # keys existed (older metas / first run after upgrade).
    meta_dict = dict(read_rows(flow_db, 'SELECT key, value FROM meta'))
    snapshot_counter = collections.Counter()
    snapshot_meta = meta_dict.get('snapshot_status_kind_counts')

    if snapshot_meta:
        try:
            for pair, count in json.loads(snapshot_meta).items():
                status, kind = pair.split('\x1f', 1)
                snapshot_counter[(status, kind)] += count
        except (ValueError, TypeError):
            # Corrupt meta must not break render; fall through to the scan.
            snapshot_counter = collections.Counter()
            snapshot_meta = None
    else:
        snapshot_meta = None

    if snapshot_meta is None:
        for day_path in day_paths_list:
            for status, kind, count in read_rows(day_path, 'SELECT status, kind, COUNT(*)'
                                                           ' FROM snapshot GROUP BY 1, 2'):
                snapshot_counter[(status, kind)] += count

    snapshot_list = collapse_snapshot_kinds(snapshot_counter)
    # Snapshot coverage must use the same window as the failure counts
    # (flow_outcome), otherwise the ratio can exceed 100%.
    window_days = int(meta_dict.get('stats_window_days') or 0)
    # stats.rebuild already counted "failed jobs with an ok evidence snapshot"
    # during its single sequential pass and stored it; read it here instead of
    # re-scanning every day db with an NFS-random job JOIN snapshot (that scan
    # measured ~390s over 31 day dbs). Fall back to the scan only for stores
    # built before this key existed.
    captured_meta = meta_dict.get('captured_failures')
    captured_from_meta = None

    if captured_meta is not None and captured_meta != '':
        try:
            captured_from_meta = int(captured_meta)
        except (ValueError, TypeError):
            # Corrupt meta value must not crash render; fall back to the scan.
            captured_from_meta = None

    if captured_from_meta is not None:
        snapshot_jobs = [(captured_from_meta,)]
    else:
        last_date = (storage.trace_dates(root, cluster) or [''])[-1]
        captured_sql = ("SELECT COUNT(DISTINCT j.job) FROM job j JOIN snapshot s ON s.job = j.job"
                        " WHERE s.status = 'ok' AND " + storage.SNAPSHOT_EVIDENCE_CLAUSE +
                        " AND j.outcome IN ('tool_error', 'infra_signal', 'infra_oom', 'infra_kill')")
        captured_params = ()

        if window_days and last_date:
            cutoff = (datetime.datetime.strptime(last_date, '%Y%m%d')
                      - datetime.timedelta(days=window_days - 1)).strftime('%Y%m%d')
            captured_sql += ' AND j.date >= ?'
            captured_params = (cutoff,)

        # A job lives in exactly one day database, so the per-day distinct counts
        # add up to the window's total.
        captured_count = 0

        for day_path in day_paths_list:
            rows_list = read_rows(day_path, captured_sql, captured_params)

            if rows_list:
                captured_count += rows_list[0][0] or 0

        snapshot_jobs = [(captured_count,)]

    exit_list = read_rows(flow_db, "SELECT CASE code WHEN '<empty>' THEN 'ok' ELSE code END, SUM(jobs)"
                                   ' FROM flow_exit GROUP BY 1 ORDER BY 2 DESC LIMIT 10')
    dormant_list = read_rows(flow_db, "SELECT COUNT(*) FROM flow WHERE status = 'dormant'")
    outcome_list = read_rows(flow_db, 'SELECT outcome, SUM(jobs) FROM flow_outcome GROUP BY 1'
                                      ' ORDER BY 2 DESC')
    root_list = read_rows(case_db, 'SELECT category, SUM(jobs) FROM root_cause GROUP BY 1'
                                   ' ORDER BY 2 DESC')
    root_flow_list = read_rows(case_db, 'SELECT flow_key, category, jobs, evidence FROM root_cause'
                                        ' ORDER BY jobs DESC LIMIT 40')
    root_meta = read_rows(case_db, 'SELECT MAX(window_start), MAX(window_end) FROM root_cause')
    queue_list = read_rows(flow_db, 'SELECT queue, jobs, users, projects, mem_req_p50,'
                                    ' mem_actual_p50, mem_actual_p95, runtime_p50, runtime_p95,'
                                    ' cpu_p95, pending_p50, pending_p95, efficiency FROM queue_stat'
                                    ' ORDER BY jobs DESC')
    user_list = read_rows(flow_db, 'SELECT user, SUM(jobs) FROM flow_user GROUP BY 1'
                                   ' ORDER BY 2 DESC LIMIT 20')
    resolution_list = read_rows(flow_db, "SELECT COALESCE(NULLIF(resolution_status, ''), 'n/a'),"
                                         ' COUNT(*), SUM(jobs) FROM flow WHERE status != \'dormant\''
                                         ' GROUP BY 1 ORDER BY 3 DESC')
    unknown_stage = read_rows(flow_db, "SELECT COUNT(*), COALESCE(SUM(jobs), 0) FROM flow"
                                       " WHERE status != 'dormant' AND stage IN ('', 'unknown')")
    scratch_tokens = getattr(profile, 'scratch_roots', None) or []
    scratch_dict = collections.defaultdict(lambda: [0, 0])

    for token in scratch_tokens:
        prefix = token.rstrip('/') + '/'

        for entry_type, jobs in read_rows(
                flow_db, 'SELECT entry_type, jobs FROM flow_entry WHERE cwd LIKE ?', (prefix + '%',)):
            scratch_dict[entry_type][0] += 1
            scratch_dict[entry_type][1] += jobs or 0

    scratch_list = sorted(((key, value[0], value[1]) for key, value in scratch_dict.items()),
                          key=lambda item: -item[2])
    bad_command_list = read_rows(flow_db, "SELECT flow_key, jobs, entry_command FROM flow"
                                          " WHERE status != 'dormant' AND (entry_command LIKE 'None %'"
                                          " OR entry_command LIKE '% None %' OR entry_command LIKE '%${%')"
                                          ' ORDER BY jobs DESC LIMIT 15')
    revision_list = read_rows(flow_db, 'SELECT flow_key, revision, kind, name, old_value, new_value'
                                       ' FROM flow_revision_change ORDER BY id DESC LIMIT 30')
    runtime_list = read_rows(flow_db, 'SELECT bucket, jobs FROM runtime_bucket WHERE cluster = ?',
                             (cluster,))
    runtime_order = ['<1m', '1-10m', '10-60m', '1-24h', '>24h', 'unknown']
    runtime_dict = dict(runtime_list)
    runtime_total = sum(runtime_dict.values())
    runtime_rows = [(bucket, runtime_dict.get(bucket, 0),
                     round(100 * runtime_dict.get(bucket, 0) / runtime_total, 2) if runtime_total else 0.0)
                    for bucket in runtime_order if runtime_dict.get(bucket, 0)]
    day_trend = read_rows(flow_db, 'SELECT date, SUM(jobs), SUM(fails) FROM flow_day GROUP BY 1'
                                   ' ORDER BY 1')
    size_buckets_list = read_rows(
        flow_db, "SELECT CASE WHEN jobs = 1 THEN '1' WHEN jobs <= 10 THEN '2-10'"
                 " WHEN jobs <= 100 THEN '11-100' WHEN jobs <= 1000 THEN '101-1000'"
                 " ELSE '>1000' END AS bucket, COUNT(*) FROM flow"
                 " WHERE status != 'dormant' GROUP BY 1")
    tune_dict = tune_summary(base)
    ai_review_dict = ai_review_summary(base)

    size_dict = dict(size_buckets_list)
    size_rows_list = [(label, size_dict[label]) for label in
                      ('1', '2-10', '11-100', '101-1000', '>1000') if label in size_dict]
    failed_jobs = sum(row[1] or 0 for row in outcome_list
                      if row[0] in ('tool_error', 'infra_signal', 'infra_oom', 'infra_kill'))
    root_total = sum(row[1] or 0 for row in root_list)
    failed_captured = snapshot_jobs[0][0] if snapshot_jobs else 0
    unknown_stage_count, unknown_stage_jobs = unknown_stage[0] if unknown_stage else (0, 0)

    # root_total comes from case.db over the rootcause window (default 7d) while
    # failed_jobs comes from flow_outcome over the stats window (default 30d).
    # Dividing them understates coverage ~4x; use the same-window failure count
    # from flow_day as the denominator instead.
    root_window_start, root_window_end = (root_meta[0] if root_meta else ('', ''))
    window_failed_jobs = sum(row[0] or 0 for row in read_rows(
        flow_db, 'SELECT SUM(fails) FROM flow_day WHERE date >= ? AND date <= ?',
        (root_window_start, root_window_end)))

    summary_list = [
        (total_jobs, 'L0 作业', f'{len(windowed_dates_list)} 天'),
        (len(flows_list), '活跃 flow', f'{dormant_list[0][0] if dormant_list else 0} 休眠'),
        (failed_jobs, '失败作业', f'占 {pct(failed_jobs, total_jobs)}'),
        # captured_failures counts failed jobs only, so the denominator is the
        # failure count too; dividing by all L0 jobs understates it ~12x.
        (failed_captured, '有日志的失败作业', f'快照 {pct(failed_captured, failed_jobs)}'),
        (root_total, '已归因失败', f'覆盖 {pct(root_total, window_failed_jobs)}（同窗口）'),
        (len(methods_list), '方法学文件',
         f'{case_flows_list[0][0] if case_flows_list else 0} 个 flow 有失败案例'),
        (len(pending_list), '观察区', '未达归档门槛'),
    ]

    cards_list = []

    # Cards are expensive (~1.1s each: collect_briefing joins flow/param/step/
    # resource/case). Generating all 3.8k active flows would take ~70 minutes,
    # so render the top CARDS_LIMIT by job count and list every flow in the
    # index table below — a reader finds the long tail there and drills down
    # with `jobmine_view show <flow>`.
    for row in flows_list[:CARDS_LIMIT]:
        card = briefing.collect_briefing(root, cluster, row[0])

        if card:
            cards_list.append(card)

    health_notes = []

    if not dates_list:
        health_notes.append('L0 没有采样记录：先运行 mine。')

    if failed_jobs and not failed_captured:
        health_notes.append('失败作业没有任何日志快照：根因只剩 exit code 推断，先部署 snapshot。')
    elif failed_jobs and failed_captured / failed_jobs < 0.2:
        health_notes.append(f'日志快照覆盖率仅 {pct(failed_captured, failed_jobs)}，'
                            '根因与排障建议的可靠性受限。')

    if not root_total:
        health_notes.append('尚未运行 rootcause：运行 jobmine_build --days 7 生成根因分布。')

    if tune_dict and tune_dict.get('coverage', {}).get('classified_jobs_pct', 100) < 95:
        health_notes.append(f"tune 命令覆盖率 {tune_dict['coverage']['classified_jobs_pct']}%，"
                            f"仍有 {tune_dict['coverage']['unknown_heads']} 个未归类命令头。")

    if unknown_stage_jobs:
        health_notes.append(f'{unknown_stage_jobs:,} 个作业的流程指纹仍无流程'
                            f'（{unknown_stage_count} 个流程指纹）。')

    parts_list = ['<!DOCTYPE html><html><head><meta charset="utf-8">',
                  f'<title>jobMine report - {esc(cluster)}</title>',
                  f'<style>{STYLE}</style>{SORT_SCRIPT}</head><body>',
                  f'<h1>jobMine 知识库报告 — {esc(cluster)}</h1>',
                  f'<div class="report-window">统计窗口 {esc(meta_dict.get("stats_start"))}'
                  f'..{esc(meta_dict.get("stats_end"))}'
                  f'（窗口上限 {esc(meta_dict.get("stats_window_days"))} 天，'
                  f'实际覆盖 {len(windowed_dates_list)} 天）'
                  f' · 生成于 {datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}</div>',
                  f'<p class="small">挖掘于 {esc(meta_dict.get("generated_at"))}'
                  f' · schema {esc(meta_dict.get("schema_version"))}'
                  f' · 数据根 {esc(root)}</p>',

                  '<div class="cards">' + ''.join(
                      f'<div class="card"><div class="num">{value:,}</div>'
                      f'<div class="lbl">{esc(label)}</div><div class="sub">{esc(sub)}</div></div>'
                      for value, label, sub in summary_list) + '</div>']

    # ---- Collapsible top-level groups -------------------------------------
    # 7 task-oriented groups instead of ~35 flat <h2> blocks. Sub-sections use
    # <h3> so the visual hierarchy matches the TOC; every group folds away.
    group_blocks = []

    overview_inner = []

    if health_notes:
        overview_inner.append(h3('数据健康提示'))
        overview_inner.extend(f'<div class="note">{esc(note)}</div>' for note in health_notes)

    overview_inner.extend([
        h3('采样与数据新鲜度'),
        table(['日期', 'L0 作业数', '缺口'], date_gap_rows(dates_list), max_rows=40),
        table(['统计项', '值'], [
            ('L0 覆盖天数', len(windowed_dates_list)),
            ('每日作业均值', round(total_jobs / len(windowed_dates_list)) if windowed_dates_list else 0),
            ('最近 mine', meta_trace_dict.get('generated_at', '')),
            ('活跃/休眠 flow', f'{len(flows_list)} / {dormant_list[0][0] if dormant_list else 0}'),
            ('解构状态 resolved', next((f'{row[1]} flow' for row in resolution_list
                                        if row[0] == 'resolved'), '0')),
            ('日志快照作业数', failed_captured),
        ], max_rows=10),
    ])
    group_blocks.append(('g-overview', '概览与数据健康', ''.join(overview_inner)))

    run_inner = [
        h3('Job runtime 分布（统计窗口）'),
        (table(['运行时长', '作业数', '占比%'], runtime_rows)
         if runtime_rows else '<p class="small">暂无数据，运行 jobmine_build 后生成。</p>'),
        h3('失败趋势（flow_day 全量累计底表）'),
        table(['日期', '作业量', '失败量', '失败率%'],
              [(date, jobs, fails, round(100 * (fails or 0) / jobs, 2) if jobs else 0.0)
               for date, jobs, fails in day_trend], max_rows=40),
        h3('结果分类（统计窗口）'),
        table(['outcome', '作业数'], outcome_list),
        h3('失败热点（按失败作业数）',
           '括号内为占该 flow 失败作业的比例。退出码列不含被 kill 的作业'
           '（LSF 未记录退出码），故其比例合计不足 100%，这部分见失败类型列。'
           '作业与失败率为全历史口径，两个分布列只覆盖近 30 天。'),
        # 作业/失败率取 flow_day 全历史口径：failure_case 只收有过失败的 case，
        # 拿它的 jobs 当分母会把全成功 case 漏掉，失败率被系统性高估。
        table(['流程指纹', '退出码分布', '失败类型分布', '作业数', '失败率%'],
              [(flow_key,
                exit_spread(exit_by_flow.get(flow_key, []),
                            sum(jobs for _code, jobs in exit_by_flow.get(flow_key, [])
                                if _code != '<empty>')),
                outcome_spread(outcome_by_flow.get(flow_key, []),
                               sum(jobs for _oc, jobs in outcome_by_flow.get(flow_key, [])
                                   if _oc in rootcause.FAILED_OUTCOMES)),
                flow_jobs_dict[flow_key],
                round(100 * flow_fails_dict[flow_key] / flow_jobs_dict[flow_key], 2)
                if flow_jobs_dict[flow_key] else 0.0)
               for flow_key, _fails in aggregate_hotspot_rows(cases_list)], max_rows=30),
        h3('退出码分布（top 10）'),
        table(['退出码', '作业数'], exit_list),
        h3('提交来源与主机角色', 'login = 用户原始命令；compute = 二次分发'),
        table(['submit_origin', '作业数（抽样）'], origin_list),
        table(['host 角色', '主机数', '累计提交', '累计执行'], host_role_list),
    ]
    group_blocks.append(('g-run', '作业运行与失败', ''.join(run_inner)))

    diagnosis_inner = [
        h3('根因分布（含证据；窗口 '
           f'{esc(root_meta[0][0] if root_meta else "")}..{esc(root_meta[0][1] if root_meta else "")}）'),
        table(['根因', '失败作业数'], root_list, max_rows=30),
        # Open by default: this is the drill-down of the root-cause summary
        # right above it, not a throwaway detail, and its 40 rows are what a
        # reader usually came for.
        '<details open><summary>按流程指纹查看根因与证据</summary>',
        table(['流程指纹', '根因', '作业数', '证据'], root_flow_list, max_rows=40),
        '</details>',
        h3('风险与异常'),
        table(['风险项', '值'], [
            (f'cwd 位于 {",".join(scratch_tokens)} 的 flow_entry', ', '.join(
                f'{row[0]}:{row[1]} 流程指纹/{row[2]} 作业' for row in scratch_list) or '无'),
            ('命令含未展开变量/None 的流程指纹', len(bad_command_list)),
            ('流程未知的流程指纹 / 作业', f'{unknown_stage_count} / {unknown_stage_jobs:,}'),
            ('解构状态分布', ', '.join(f'{row[0]}:{row[1]}' for row in resolution_list)),
        ], max_rows=10),
        '<details><summary>未展开变量/None 命令的 flow（真实的 flow bug 线索）</summary>',
        table(['流程指纹', '作业数', '命令'], bad_command_list, max_rows=20),
        '</details>',
    ]
    group_blocks.append(('g-diagnosis', '失败诊断', ''.join(diagnosis_inner)))

    resource_inner = [
        h3('队列健康（请求 vs 实际、排队与效率）'),
        table(['queue', '作业数', '用户', '项目', '申请内存 p50(MB)', '实际内存 p50/p95(MB)',
               '运行时 p50/p95(s)', 'CPU p95(s)', '排队 p50/p95(s)', 'CPU 效率',
               '申请/实际比'],
              [(row[0], row[1], row[2], row[3], row[4], queue_pair(row[5], row[6]),
                queue_pair(row[7], row[8]), row[9], queue_pair(row[10], row[11]), row[12],
                round(row[4] / row[6], 2) if row[4] and row[6] else None)
               for row in queue_list], max_rows=30),
        '<p class="small">申请/实际比 &gt; 2 表示内存申请长期偏高；CPU 效率 = 窗口内 CPU 时间 / 运行时间'
        '（即平均并行核数），长期 &lt; 1 表示核数申请可能过大。</p>',
        h3('项目与用户'),
        '<div class="grid2">',
        table(['项目', '流程指纹数', '作业量'], project_list),
        table(['用户', '作业数'], user_list),
        '</div>',
    ]
    group_blocks.append(('g-resource', '资源与队列', ''.join(resource_inner)))

    flow_inner = [
        h3('流程分布'),
        table(['流程', '流程指纹数', '作业量'], stage_list),
        h3('流程指纹规模分布（判断是否过采样）'),
        table(['单流程指纹作业量', '流程指纹数'], size_rows_list),
        h3('方法学文件 scope 分布'),
        table(['scope', '文件数'], scope_list),
        # 完整路径不截断：td 已设 word-break: break-all，长路径会自动换行。
        # 旧代码取 [-70:] 只保留尾部，导致路径开头丢失、无法辨认实际文件。
        h3('被最多流程指纹共享的方法学文件',
           '改动影响面；Makefile/脚本/include，不含二进制/厂商工具'),
        table(['路径', '行数', 'scope', '共享流程指纹数', '真实目标'],
              [(row[0],) + row[1:4] + (row[4] or '',)
               for row in methods_list], max_rows=20),
        h3('被最多流程指纹共享的流程配置（tcl/scs 等）'),
        table(['路径', '类型', '共享流程指纹数', '真实目标'],
              [(row[0], row[1], row[2], row[3] or '')
               for row in configs_shared_list], max_rows=20),
        # 名称列也是路径，保留完整；旧值/新值可能是很长的命令串，仍截断显示。
        h3('最近方法学/配置变更（flow_revision_change）'),
        table(['流程指纹', 'revision', '类型', '名称', '旧值', '新值'],
              [(row[0], row[1], row[2], row[3], str(row[4])[:40], str(row[5])[:40])
               for row in revision_list], max_rows=30),
        h3('快照统计（status × kind）'),
        table(['status', 'kind', '数量'], snapshot_list),
    ]
    group_blocks.append(('g-flow', '流程指纹与方法学', ''.join(flow_inner)))

    if tune_dict:
        coverage_dict = tune_dict.get('coverage', {})
        learning_inner = [
            h3('tune 学习与待审项'),
            table(['统计项', '值'], [
                ('生成时间', tune_dict.get('generated_at', '')),
                ('命令覆盖率%', coverage_dict.get('classified_jobs_pct')),
                ('未归类命令头', coverage_dict.get('unknown_heads')),
                ('未归类作业', coverage_dict.get('unknown_jobs')),
                ('自动生效项', len(tune_dict.get('auto_applied', []))),
                ('待审项（截断前）', tune_dict.get('review_total',
                                                len(tune_dict.get('review', [])))),
                ('parser 缺口', ', '.join(f'{k}:{v}' for k, v in
                                          list(tune_dict.get('parser_needed', {}).items())[:8])),
                ('scope 候选', ', '.join(item.get('prefix', '') for item in
                                        tune_dict.get('scope_candidates', []))),
                ('wrapper 候选', ', '.join(f"{item.get('command')}({item.get('jobs')})"
                                          for item in tune_dict.get('wrapper_candidates', [])[:5])),
            ], max_rows=12),
            '<details><summary>待审命令（AI/人工确认后写入 profile）</summary>',
            table(['命令', '作业数', '用户', '建议', '流程', '样本'],
                  [(item.get('command'), item.get('jobs'), item.get('users'),
                    item.get('suggestion'), item.get('stage', ''),
                    (item.get('samples') or [''])[0][:70])
                   for item in tune_dict.get('review', [])], max_rows=50),
            '</details>',
        ]

        review_decisions = ai_review_dict.get('decisions') or []

        if review_decisions:
            # The AI review already judges each pending item (accept / reject /
            # needs_review with a one-line reason). Only >= AUTO_CONFIDENCE
            # (0.9) accepts are written to profile automatically, so surfacing
            # the model's reasoning here is what lets a human finish the review
            # in the page instead of digging into ai_review_last.json.
            decision_label = {'accept': '采纳', 'reject': '判为噪音',
                              'needs_review': '需人工判断'}
            auto_threshold = 0.9
            decided_rows = []

            for item in review_decisions:
                decision = item.get('decision', '')
                confidence = item.get('confidence')

                try:
                    confidence_value = float(confidence)
                except (TypeError, ValueError):
                    confidence_value = 0.0

                auto_categories = ('tool_stage', 'generated_pattern')

                if (decision == 'accept' and confidence_value >= auto_threshold
                        and item.get('category') in auto_categories):
                    state = '已自动写入 profile'
                elif decision == 'accept' and item.get('category') in auto_categories:
                    state = '待确认（置信度未达 0.9）'
                elif decision == 'accept':
                    state = '人工确认后写入（该类别不自动生效）'
                elif decision == 'reject':
                    state = '不采纳（噪音）'
                else:
                    state = '需人工判断'

                proposal = item.get('proposal') or {}
                decided_rows.append((
                    str(item.get('id', '')),
                    ai_review_item_content(tune_dict, item.get('id', '')),
                    item.get('category', ''),
                    decision_label.get(decision, decision),
                    f'{confidence_value:.2f}',
                    state,
                    item.get('reason', ''),
                    ', '.join(f'{key}={value}' for key, value in proposal.items()
                              if value not in (None, '')),
                ))

            learning_inner.extend([
                h3('AI 审计结果（tune 待审项逐条判定）'),
                f'<p class="small">生成于 {esc(ai_review_dict.get("generated_at", ""))}，'
                f'共 {len(review_decisions)} 条判定。仅「采纳且置信度 ≥ 0.9」会自动写入 '
                'profile；其余保留在此供人工确认（理由可直接判断对错）。'
                'id 形如「类别:序号」，序号对应 tune 待审项列表下标，'
                '「对象内容」列已回填原对象。</p>',
                table(['id', '对象内容', '类别', 'AI 判定', '置信度', '状态', '理由', '建议写入'],
                      decided_rows, max_rows=50),
            ])

        group_blocks.append(('g-learning', '学习与审计', ''.join(learning_inner)))

    # Long 30-card tail: collapse the whole card wall so it never buries the
    # index; each card is a full per-flow table.
    cards_html = ''.join(flow_card(item, index) for index, item in enumerate(cards_list))
    pending_inner = [
        h3('观察区', 'flow_pending：未达归档门槛，L0 全量保留'),
        table(['流程指纹', '作业数', '用户', '已见天数', '首次', '末次'],
              pending_list, max_rows=50),
        h3(f'流程指纹索引（全部 {len(flows_list)} 个活跃流程指纹，按作业数降序）'),
        '<p class="small">完整清单；点表头可排序、可在首列筛选框里检索流程指纹名。'
        f'下方知识卡片只渲染前 {CARDS_LIMIT} 个（单张约 1 秒），'
        '其余流程指纹用 <code>jobmine_view show &lt;flow_key&gt;</code> 查看完整知识。</p>',
        table(['流程指纹', '流程', 'scope', '作业数', '用户数', '失败率%', '解构状态'],
              [(row[0], row[1], row[2], row[3], row[4], row[5], row[6])
               for row in flows_list], max_rows=50, expand_cap=5000,
              filter_cols=[0]),
        h3(f'流程指纹知识卡片（top {CARDS_LIMIT}，ICMate 执行任务时读取的就是这些）'),
        '<p class="small">每张卡片 = 一个 flow 的全部知识：怎么提交、参数怎么给、'
        '资源怎么申请、流程分几步、哪些是共享资产不能乱改、已知会怎么失败、卡住找谁。</p>',
        f'<details><summary>展开 {len(cards_list)} 张流程指纹知识卡片</summary>',
        cards_html,
        '</details>',
    ]
    group_blocks.append(('g-pending', '观察区与知识卡片', ''.join(pending_inner)))

    nav_links = ''.join(f'<a href="#{anchor}">{esc(title)}</a>'
                        for anchor, title, _ in group_blocks)
    parts_list.append(f'<div class="sticky-nav"><b>目录</b>{nav_links}</div>')
    parts_list.extend(group(anchor, title, inner) for anchor, title, inner in group_blocks)
    parts_list.append('<a class="to-top" href="#" title="回到顶部">↑</a>')
    parts_list.append('</body></html>')

    return ''.join(parts_list)


def write_report(root, cluster, profile=None):
    """Render and write the HTML report; return its path, or None if skipped."""

    if storage.is_building(root, cluster):
        common.bprint('knowledge store is being rebuilt by "jobmine_build"; retry later.',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)

        return None

    content = render(root, cluster, profile)

    if content is None:
        return None

    path = os.path.join(storage.store_dir(root, cluster), 'report.html')
    tmp_path = path + '.tmp'

    with open(tmp_path, 'w', encoding='utf-8') as handle:
        handle.write(content)

    os.replace(tmp_path, path)

    return path
