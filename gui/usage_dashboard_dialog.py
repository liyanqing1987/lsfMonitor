# -*- coding: utf-8 -*-
################################
# File Name   : usage_dashboard_dialog.py
# Author      : liyanqing.1987
# Created On  : 2026-11-26
# Description : Function -> Usage dashboard dialog: read-only aggregate view
#               of app launches (log.db) and sampler freshness (lsf/license).
#               Admin-only entry (config.py administrators); the menu item
#               is not registered otherwise. Aggregation lives here too —
#               single consumer, so no common module.
################################

import os
import sys
import glob
import sqlite3
import datetime

from concurrent.futures import ThreadPoolExecutor

if 'LSFMONITOR_INSTALL_PATH' in os.environ:
    sys.path.append(os.environ['LSFMONITOR_INSTALL_PATH'])

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QColor, QFont
from PyQt5.QtWidgets import (QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
                             QPushButton, QTableWidget, QTableWidgetItem,
                             QVBoxLayout)

from common import common_app_log
from common import common_config
from common import common_db_path
from common import common_sqlite3
from gui import theme
from gui.loading_card import LoadingOverlay

APP_LOG_TABLE_PREFIX = 'app_log_'
# A sampler is considered stale after this many hours without a new sample
FRESH_HOURS = 24


# ============================================================================
# Administrator check (config.py administrators; license_administrators in
# config_license.py is a separate license-panel concept)
# ============================================================================

def is_administrator(user):
    """True when user is in config.py administrators (default 'root')."""
    name_list = _administrator_list()

    return ('all' in name_list) or ('ALL' in name_list) or (user in name_list)


def _administrator_list():
    """Administrator names from config.py administrators.

    Defaults to ['root'] when the key is missing — old deployments' config.py
    predates this variable and must keep working (root sees the dashboard)
    without an upgrade step.
    """
    try:
        config = common_config.load_default_config()
        value = getattr(config, 'administrators', '') if config else ''
    except Exception:
        value = ''

    # A list is a natural way to write this in config.py; this runs inside the
    # panel-menu registration slot, where an unhandled exception aborts the GUI
    if isinstance(value, (list, tuple, set)):
        return [str(name) for name in value] or ['root']

    return value.split() if value else ['root']


# ============================================================================
# Aggregation (read-only; safe against the live shared db tree)
# ============================================================================

def _connect_ro(db_file):
    """Best-effort read-only connection; None when the db is missing or
    unreadable (the dashboard shows what it can, never raises)."""
    if not os.path.isfile(db_file):
        return None

    try:
        return common_sqlite3.connect_ro(db_file)
    except sqlite3.Error:
        return None


def _parse_tool(command):
    """Reduce a logged command line to the tool name shown in the dashboard.

    Wrapper paths like .../bin/bmonitor and 'bmonitor.py' both map to
    'bmonitor'; unknown commands keep their first token.
    """
    tokens = str(command or '').split()

    if not tokens:
        return '(unknown)'

    name = os.path.basename(tokens[0])

    if name.endswith('.py'):
        name = name[:-3]

    return name or '(unknown)'


def _launch_stats(user_filter='', days=0):
    """Aggregate app_log_<user> tables in log.db.

    Returns:
      {'total', 'users', 'active_7d', 'active_30d',
       'user_rows': [[user, total, week, month, last_date], ...],
       'tool_rows': [[tool, total, week, month], ...]}
    Both row lists sorted by total desc (the dashboard's default view);
    users re-sort by clicking the column headers.
    days > 0 limits every count to launches within the last N days.
    """
    stats = {'total': 0, 'users': 0, 'active_7d': 0, 'active_30d': 0,
             'user_rows': [], 'tool_rows': []}

    db_file = _log_db_file()

    if not db_file:
        return stats

    conn = _connect_ro(db_file)

    if conn is None:
        return stats

    today = datetime.date.today()
    week_ago = (today - datetime.timedelta(days=7)).isoformat()
    month_ago = (today - datetime.timedelta(days=30)).isoformat()
    since_date = (today - datetime.timedelta(days=days)).isoformat() if days > 0 else ''

    user_rows = []
    tool_dic = {}

    try:
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'app_log_%'")]

        for table_name in tables:
            user = table_name[len(APP_LOG_TABLE_PREFIX):]

            if user_filter and user_filter != user:
                continue

            where = "WHERE date >= ?" if since_date else ''
            params = (since_date,) if since_date else ()

            try:
                (total, last_date) = conn.execute(
                    f"SELECT COUNT(*), MAX(date) FROM \"{table_name}\" {where}", params).fetchone()
                week = conn.execute(
                    f"SELECT COUNT(*) FROM \"{table_name}\" WHERE date >= ?", (week_ago,)).fetchone()[0]
                month = conn.execute(
                    f"SELECT COUNT(*) FROM \"{table_name}\" WHERE date >= ?", (month_ago,)).fetchone()[0]

                for (command, date, count) in conn.execute(
                        f"SELECT command, date, COUNT(*) FROM \"{table_name}\" {where} "
                        'GROUP BY command, date', params):
                    _bump_tool(tool_dic, command, count, date, week_ago, month_ago)
            except sqlite3.Error:
                continue

            if not total:
                continue

            user_rows.append([user, total, week, month, str(last_date or '')])
            stats['total'] += total
            stats['active_7d'] += 1 if week else 0
            stats['active_30d'] += 1 if month else 0
    finally:
        conn.close()

    stats['users'] = len(user_rows)
    user_rows.sort(key=lambda row: -row[1])
    stats['user_rows'] = user_rows

    tool_rows = [[tool] + bucket for (tool, bucket) in tool_dic.items()]
    tool_rows.sort(key=lambda row: -row[1])
    stats['tool_rows'] = tool_rows

    return stats


def _bump_tool(tool_dic, command, count, date, week_ago, month_ago):
    """Fold one command's launch count into the per-tool [total, week, month] bucket."""
    tool = _parse_tool(command)
    bucket = tool_dic.setdefault(tool, [0, 0, 0])
    bucket[0] += count

    if date and date >= week_ago:
        bucket[1] += count

    if date and date >= month_ago:
        bucket[2] += count


def _log_db_file():
    """Shared log.db path, same resolution as common_app_log writes."""
    try:
        return common_app_log.init_app_log_db()
    except Exception:
        return ''


def _sampler_freshness():
    """Check lsf/license sampler freshness across clusters and license servers.

    Returns [[name, kind, last_sample, hours_ago, fresh], ...], stalest first
    (largest hours_ago first). Read-only: one tail read per db, license dbs
    read in parallel (71 servers × ~35ms serial ≈ 2.5s over NFS; 8 workers
    bring it under 0.5s).
    """
    rows = []
    now = datetime.datetime.now()
    # Short-circuit bound: any table newer than this proves the db is fresh.
    fresh_after = (now - datetime.timedelta(hours=FRESH_HOURS)).strftime('%Y%m%d_%H%M%S')

    for queue_db in sorted(glob.glob(os.path.join(
            _resolve_subsystem_db_root('lsf'), '*', 'queue.db'))):
        cluster = os.path.basename(os.path.dirname(queue_db))
        last_time = _max_sample_time(queue_db, fresh_after)

        if last_time:
            _append_fresh_row(rows, f'LSF {cluster}', 'LSF', last_time, now)

    util_dbs = sorted(glob.glob(os.path.join(
        _resolve_subsystem_db_root('license'), 'license_server', '*', '*', 'utilization.db')))

    with ThreadPoolExecutor(max_workers=8) as pool:
        last_times = list(pool.map(
            lambda path: _max_sample_time(path, fresh_after), util_dbs))

    for (util_db, last_time) in zip(util_dbs, last_times):
        parts = util_db.split(os.sep)
        server = parts[-3]
        vendor = parts[-2]

        if last_time:
            _append_fresh_row(rows, f'{server} / {vendor}', 'License', last_time, now)

    rows.sort(key=lambda row: (-row[3], row[0]))

    return rows


def _resolve_db_root():
    """Shared db root: config.py db_path, else $LSFMONITOR_INSTALL_PATH/db."""
    try:
        default_config = common_config.load_default_config()
        db_path = getattr(default_config, 'db_path', '') if default_config else ''
    except Exception:
        db_path = ''

    return db_path or os.path.join(os.environ.get('LSFMONITOR_INSTALL_PATH', ''), 'db')


def _resolve_subsystem_db_root(name):
    """A subsystem's db root, via the same resolver the samplers use.

    A site that sets config_<name>.db_path (or a cluster override) writes its
    sampler dbs there; scanning only the top-level config.py path would find
    nothing and the dashboard would silently report no samplers at all.
    """
    try:
        subsystem_config = common_config.load_config(name)
    except Exception:
        return os.path.join(_resolve_db_root(), name)

    return common_db_path.resolve_db_path(subsystem_config, name)


def _max_sample_time(db_file, fresh_after=''):
    """Newest sample_time across the db's data tables; '' when unreadable.

    Read-only tail read per table, newest wins. Sampled rows are append-only,
    so the rowid tail is the table's MAX(sample_time) without a full scan.
    Taking the newest across ALL tables matters for license dbs: they hold one
    table per feature and a feature that disappears from lmstat stops being
    written while its table lingers (cleanup keeps rows ~90 days) — reading
    only one table could report that stale table as the vendor's freshness.

    fresh_after short-circuits the scan. One sampling pass writes every table
    in a db, so a table newer than fresh_after proves the whole db is fresh;
    stopping there keeps a healthy tree at one tail read per db instead of one
    per table. The returned time is then that table's tail (>= fresh_after),
    which is enough to call the sampler fresh.
    """
    conn = _connect_ro(db_file)

    if conn is None:
        return ''

    last = ''

    try:
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]

        for table_name in tables:
            try:
                value = conn.execute(
                    f'SELECT sample_time FROM "{table_name}" '
                    'ORDER BY rowid DESC LIMIT 1').fetchone()
            except sqlite3.Error:
                continue

            if value and value[0]:
                text = str(value[0])

                if text > last:
                    last = text

                    if fresh_after and last >= fresh_after:
                        break
    except sqlite3.Error:
        pass
    finally:
        conn.close()

    return last


def _append_fresh_row(rows, name, kind, sample_time, now):
    """Append [name, kind, last_sample, hours_ago, fresh] for one sampler."""
    try:
        last_dt = datetime.datetime.strptime(sample_time, '%Y%m%d_%H%M%S')
    except ValueError:
        return

    hours_ago = round((now - last_dt).total_seconds() / 3600, 1)

    rows.append([name, kind, sample_time, hours_ago, hours_ago <= FRESH_HOURS])


# ============================================================================
# Dialog UI (AntD-ish cards on the slate page, palette from theme.py)
# ============================================================================

class _NumericItem(QTableWidgetItem):
    """Table item that sorts numerically: numeric text (int/float) compares by
    value, anything else falls back to string comparison.

    Qt's default item sort is string-based, which would order 9 > 100; the
    dashboard's count/hours columns are all numeric text.
    """

    def __lt__(self, other):
        def to_number(text):
            try:
                return float(text)
            except (TypeError, ValueError):
                return None

        mine = to_number(self.text())
        theirs = to_number(other.text())

        if mine is not None and theirs is not None:
            return mine < theirs

        return super().__lt__(other)


def _card_style(background):
    """Shared white-card QSS: rounded corners + soft shadow tint by theme."""
    return (
        f'QFrame {{ background: {background}; border: 1px solid {theme.BORDER};'
        ' border-radius: 8px; }'
    )


def _kpi_card(caption, value, accent):
    """One KPI card: colored accent bar + big number + caption below."""
    frame = QFrame()
    frame.setStyleSheet(_card_style(theme.BG_WHITE))
    frame.setFixedHeight(86)

    layout = QHBoxLayout(frame)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    # Left accent bar (the AntD mini-card signature)
    bar = QFrame()
    bar.setFixedWidth(4)
    bar.setStyleSheet(f'background: {accent}; border: none; border-radius: 2px;')
    layout.addWidget(bar)

    # Number + caption
    text_layout = QVBoxLayout()
    text_layout.setContentsMargins(14, 10, 14, 10)
    text_layout.setSpacing(2)

    value_label = QLabel(str(value))
    value_label.setStyleSheet(
        f'color: {theme.TEXT_PRIMARY}; font-size: 22px; font-weight: 700;'
        f'font-family: {theme.FONT_FAMILY}; background: transparent; border: none;')
    caption_label = QLabel(caption)
    caption_label.setStyleSheet(
        f'color: {theme.TEXT_SECONDARY}; font-size: {theme.FONT_SIZE - 2}px;'
        f'font-family: {theme.FONT_FAMILY}; background: transparent; border: none;')

    text_layout.addWidget(value_label)
    text_layout.addWidget(caption_label)
    layout.addLayout(text_layout, 1)

    return frame


def _section_header(icon, title, subtitle=''):
    """Section header bar: icon + bold title (+ right-aligned subtitle)."""
    frame = QFrame()
    frame.setStyleSheet('background: transparent; border: none;')

    layout = QHBoxLayout(frame)
    layout.setContentsMargins(2, 0, 2, 0)
    layout.setSpacing(8)

    icon_label = QLabel(icon)
    icon_label.setStyleSheet(
        f'color: {theme.PRIMARY}; font-size: {theme.FONT_SIZE + 1}px;'
        ' background: transparent; border: none;')

    title_label = QLabel(title)
    title_label.setStyleSheet(
        f'color: {theme.TEXT_PRIMARY}; font-size: {theme.FONT_SIZE}px;'
        f'font-weight: 600; font-family: {theme.FONT_FAMILY};'
        ' background: transparent; border: none;')

    layout.addWidget(icon_label)
    layout.addWidget(title_label)
    layout.addStretch(1)

    if subtitle:
        hint_label = QLabel(subtitle)
        hint_label.setStyleSheet(
            f'color: {theme.TEXT_DISABLED}; font-size: {theme.FONT_SIZE - 3}px;'
            ' background: transparent; border: none;')
        layout.addWidget(hint_label)

    return frame


class _DashboardLoadThread(QThread):
    """Background loader: launch stats + sampler freshness in one worker.

    The freshness scan opens one db per sampler (71 license servers on a
    production tree, each 30-90ms over NFS); running it on the GUI thread
    kept the dialog invisible for ~3s after the menu click.
    """

    loaded = pyqtSignal(object, object)   # (stats, freshness_rows)

    def run(self):
        try:
            stats = _launch_stats()
            freshness = _sampler_freshness()
        except Exception:  # noqa: BLE001 - the dialog shows the error state
            stats = {'total': 0, 'users': 0, 'active_7d': 0, 'active_30d': 0,
                     'user_rows': [], 'tool_rows': []}
            freshness = []

        self.loaded.emit(stats, freshness)


class UsageDashboardDialog(QDialog):
    """Lightweight admin dashboard: launch stats + sampler freshness.

    The dialog opens immediately with empty tables and a loading note; the
    db scans run in a background thread and fill the tables when done.
    """

    def __init__(self, parent=None):
        super().__init__(parent)

        self.setWindowTitle('lsfMonitor Usage Dashboard')
        self.setModal(True)
        self.resize(1020, 720)

        # Page background matches the main window's slate page
        self.setStyleSheet(f'QDialog {{ background: {theme.BG_PAGE}; }}')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)

        # ---- Title row ----
        layout.addWidget(self._gen_title_row())

        # ---- KPI cards ----
        self.kpi_row = QHBoxLayout()
        self.kpi_row.setSpacing(12)
        self.kpi_total = _kpi_card('累计启动', '-', theme.PRIMARY)
        self.kpi_users = _kpi_card('用户总数', '-', theme.PRIMARY)
        self.kpi_week = _kpi_card('近 7 天活跃', '-', theme.STATUS_RUN)
        self.kpi_month = _kpi_card('近 30 天活跃', '-', theme.CHART_SERIES[3])
        self.kpi_stale = _kpi_card('采样器异常', '-', theme.STATUS_EXIT)

        for card in (self.kpi_total, self.kpi_users, self.kpi_week,
                     self.kpi_month, self.kpi_stale):
            self.kpi_row.addWidget(card, 1)

        layout.addLayout(self.kpi_row)

        # ---- Launches by user / by tool ----
        # F21086: only the GUI writes app_log_* rows today (gui/main_window
        # records each launch); CLI tools are not counted. Label the source
        # honestly instead of claiming CLI coverage the data does not have.
        layout.addWidget(_section_header('📊', '使用统计',
                                         '来源 db/log/log.db（GUI 每次启动记一行，CLI 暂不计入，点击列标题排序）'))
        self.user_table = self._gen_table(['User', 'Total', '近 7 天', '近 30 天', '最后使用'],
                                          numeric_columns=(1, 2, 3))
        layout.addWidget(self.user_table, stretch=5)

        self.tool_table = self._gen_table(['Tool', 'Total', '近 7 天', '近 30 天'],
                                          numeric_columns=(1, 2, 3))
        layout.addWidget(self.tool_table, stretch=3)

        # ---- Sampler freshness ----
        layout.addWidget(_section_header('💓', '采样健康',
                                         'LSF / License 各采样器最后落库时间，超 24 小时标红'))
        self.fresh_table = self._gen_table(['采样器', '类型', '最后采样', '距今（小时）', '状态'],
                                           numeric_columns=(3,))
        layout.addWidget(self.fresh_table, stretch=5)

        # ---- Buttons ----
        button_row = QHBoxLayout()
        button_row.addStretch(1)

        close_button = QPushButton('关闭')
        close_button.setDefault(True)
        close_button.clicked.connect(self.accept)
        button_row.addWidget(close_button)

        layout.addLayout(button_row)

        self._load_thread = None
        self._load_overlay = None
        self._start_data_load()

    # ---- UI builders ----

    def _gen_title_row(self):
        """Dialog title row: monitor icon + title + subtitle."""
        frame = QFrame()
        frame.setStyleSheet('background: transparent; border: none;')

        layout = QHBoxLayout(frame)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(8)

        icon_label = QLabel('📈')
        icon_label.setStyleSheet('font-size: 20px; background: transparent; border: none;')

        title_label = QLabel('Usage Dashboard')
        title_font = QFont()
        title_font.setBold(True)
        title_font.setPointSize(theme.FONT_SIZE + 3)
        title_label.setFont(title_font)
        title_label.setStyleSheet(
            f'color: {theme.TEXT_PRIMARY}; background: transparent; border: none;')

        subtitle_label = QLabel('lsfMonitor 使用情况一览（只读）')
        subtitle_label.setStyleSheet(
            f'color: {theme.TEXT_DISABLED}; background: transparent; border: none;')

        layout.addWidget(icon_label)
        layout.addWidget(title_label)
        layout.addWidget(subtitle_label)
        layout.addStretch(1)

        return frame

    def _gen_table(self, headers, numeric_columns=()):
        """Create one dashboard table.

        Click-to-sort stays enabled (the header shows the sort indicator);
        numeric_columns get _NumericItem cells so counts/hours sort by value
        instead of Qt's default string comparison.
        """
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table._numeric_columns = set(numeric_columns)

        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.ExtendedSelection)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(30)

        # Content-sized columns; the dialog's resizeEvent spreads the leftover
        # width evenly (a Stretch first column gave short "User"/"Tool"
        # headers the entire empty space instead)
        header = table.horizontalHeader()

        for column in range(len(headers)):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)

        header.setStretchLastSection(False)

        return table

    # ---- Data ----

    def _set_kpi(self, card, value):
        """Update a KPI card's big number (child order: bar, value, caption)."""
        value_label = card.findChildren(QLabel)[0]
        value_label.setText(str(value))

    def _start_data_load(self):
        """Start the background db scans behind a centered loading overlay.

        A bottom one-line grey note was easy to miss; the shared loading
        overlay dims the empty tables, shows a large spinner glyph, a bold
        title and an indeterminate progress bar so "still loading" is
        unmistakable.
        """
        self._load_overlay = LoadingOverlay(
            self, '正在加载数据',
            '正在读取使用统计与采样落库时间，约需数秒，请稍候…')
        # Let clicks fall through to the dialog (notably its 关闭 button);
        # closeEvent already waits for the loader thread, so closing mid-scan
        # is safe. Without this the overlay swallows every click until done.
        self._load_overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._load_overlay.resize_to_parent()
        self._load_overlay.show()

        self._load_thread = _DashboardLoadThread(self)
        self._load_thread.loaded.connect(self._on_data_loaded)
        self._load_thread.start()

    def _on_data_loaded(self, stats, freshness):
        """Fill tables with the background scan results (GUI thread)."""
        self._load_thread = None

        if self._load_overlay is not None:
            self._load_overlay.hide()
            self._load_overlay.deleteLater()
            self._load_overlay = None

        stale_count = sum(1 for row in freshness if not row[4])

        self._set_kpi(self.kpi_total, stats['total'])
        self._set_kpi(self.kpi_users, stats['users'])
        self._set_kpi(self.kpi_week, stats['active_7d'])
        self._set_kpi(self.kpi_month, stats['active_30d'])
        self._set_kpi(self.kpi_stale, stale_count)

        self._fill_table(self.user_table, stats['user_rows'], sort_column=1)
        self._fill_table(self.tool_table, stats['tool_rows'], sort_column=1)
        self._fill_table(self.fresh_table, freshness, sort_column=3)
        self._spread_column_widths(refit=True)

        # Freshness: color the status column (green fresh / red stale) and
        # fade the hours of stale samplers into red so the worst rows pop
        for row in range(self.fresh_table.rowCount()):
            fresh = self.fresh_table.item(row, 4).data(Qt.UserRole)
            status_color = theme.STATUS_RUN if fresh else theme.STATUS_EXIT
            self.fresh_table.item(row, 4).setForeground(QColor(status_color))

            if not fresh:
                self.fresh_table.item(row, 3).setForeground(QColor(theme.STATUS_EXIT))

    def resizeEvent(self, event):
        """Spread each table's leftover width evenly across its columns."""
        super().resizeEvent(event)

        if self._load_overlay is not None:
            self._load_overlay.resize_to_parent()

        self._spread_column_widths()

    def showEvent(self, event):
        """Apply the spread once on first show (resize fires before the
        tables have their final geometry)."""
        super().showEvent(event)

        self._spread_column_widths()

    def closeEvent(self, event):
        """Wait briefly for the loader thread so closing mid-scan is safe."""
        if self._load_thread is not None:
            self._load_thread.wait(3000)

        super().closeEvent(event)

    def _spread_column_widths(self, refit=False):
        """Give each table's columns an equal share of the leftover width.

        refit re-measures the content first: the first call happens on showEvent,
        when the tables are still empty, and the widths it computes would
        otherwise stay frozen once the rows arrive.
        """
        for table in (getattr(self, name, None) for name in ('user_table', 'tool_table', 'fresh_table')):
            if table is None:
                continue

            header = table.horizontalHeader()

            if refit and table.rowCount():
                for column in range(table.columnCount()):
                    table.resizeColumnToContents(column)

            if header.sectionResizeMode(0) != QHeaderView.Interactive:
                # Columns are still ResizeToContents; switching to Interactive
                # freezes the content widths so the even spread below sticks.
                for column in range(table.columnCount()):
                    header.setSectionResizeMode(column, QHeaderView.Interactive)

            used = sum(table.columnWidth(column) for column in range(table.columnCount()))
            extra = (table.viewport().width() - used) // max(table.columnCount(), 1)

            if extra > 0:
                for column in range(table.columnCount()):
                    table.setColumnWidth(column, table.columnWidth(column) + extra)

    def _fill_table(self, table, rows, sort_column=None, sort_order=Qt.DescendingOrder):
        # Sorting stays enabled across refills: temporarily disable while
        # inserting rows so Qt does not re-sort mid-fill (row/column mismatch)
        table.setSortingEnabled(False)
        table.setRowCount(0)

        for (row_index, row) in enumerate(rows):
            table.insertRow(row_index)

            for (column, value) in enumerate(row):
                if column in getattr(table, '_numeric_columns', ()):
                    item = _NumericItem(str(value))
                else:
                    item = QTableWidgetItem(str(value))

                item.setTextAlignment(Qt.AlignCenter if column else Qt.AlignLeft | Qt.AlignVCenter)

                # Long tool paths and license server names get elided by the
                # column width; keep the full text reachable on hover.
                item.setToolTip(str(value))

                if isinstance(value, bool):
                    item.setData(Qt.UserRole, value)
                    item.setText('✓ OK' if value else '✕ STALE')

                table.setItem(row_index, column, item)

        table.setSortingEnabled(True)

        # Re-enabling sorting makes Qt re-sort by the header's current
        # indicator, which is column 0 (the name) on first load. Restore the
        # documented order instead: Total descending, or oldest-sample first.
        if sort_column is not None and table.rowCount():
            table.sortItems(sort_column, sort_order)
