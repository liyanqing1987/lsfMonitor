# -*- coding: utf-8 -*-
################################
# File Name   : ai_panel.py
# Author      : liyanqing.1987
# Created On  : 2026-08-24
# Description : AI helpdesk panel. Owns an inner QTabWidget with an 'AI' chat
#               tab and an 'ANALYZE' report tab; its exports go through the
#               host menubar
################################

import os
import sys
import re
import shlex
import time
import getpass
import datetime
import html

from PyQt5.QtCore import Qt, QTimer, QUrl, QRectF, QSize, pyqtSignal
from PyQt5.QtGui import QPainter, QPainterPath, QPen, QPixmap, QIcon, QTextCharFormat, QTextBlockFormat, QTextImageFormat, QTextLength, QTextTableFormat, QTextDocument, QColor, QFont
from PyQt5.QtWidgets import QWidget, QGridLayout, QTextEdit, QPushButton, QMessageBox, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QSplitter, QTabWidget, QLineEdit, QFrame, QMenu, QAction, QApplication, QDialog, QGraphicsDropShadowEffect

# QWebEngineView renders HTML reports inline (optional; falls back to browser if
# absent). Disable GPU compositing to avoid "Xlib: sequence lost" on some X setups
os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--disable-gpu')

# The Chromium sandbox crashes under root, so QWebEngineView is not loaded for
# root and the panel falls back to an external browser
IS_ROOT = os.geteuid() == 0

try:
    if IS_ROOT:
        raise ImportError('root: QWebEngineView disabled (Chromium sandbox)')

    from PyQt5.QtWebEngineWidgets import QWebEngineView

    HAS_WEBENGINE = True
except ImportError:
    QWebEngineView = None
    HAS_WEBENGINE = False

LSFMONITOR_INSTALL_PATH = os.environ.get('LSFMONITOR_INSTALL_PATH', '.')

if LSFMONITOR_INSTALL_PATH not in sys.path:
    sys.path.append(LSFMONITOR_INSTALL_PATH)

from common import common
from common import common_ai
from common import common_config
from common import common_pyqt5
from gui.panel_base import PanelBase
from gui.loading_card import ProgressCardDialog
from gui.theme import PRIMARY, STATUS_RUN

# config_lsf (db_path, lmstat_*), config_ai (ai_*) and config_license (lmstat_*)
# Loaded by panel name so each config_* lives in its own sys.modules slot
config_lsf = common_config.load_config_required('lsf')
config_ai = common_config.load_config_required('ai')
config_license = common_config.load_config_required('license')

from gui.version import USER


# ANALYZE tab config: all per-report-kind differences live in this dict, shared
# by sub-tab construction, report-list loading, and the analyze trigger/done
# labels
_ANALYZE_TAB_CONFIG_DICT = {
    'job': {
        'title': 'JOB',
        'button': 'Analyze Specified Job',
        'input_label': 'Job(s):',
        'input_placeholder': '输入 jobid（多个用空格或逗号分隔，回车生成）',
        'no_target': '请输入要分析的 jobid。',
        'placeholder': '点击 Analyze Specified Job 生成单作业分析报告',
        'empty': '暂无作业报告。点击 Analyze Specified Job 生成。',
        'dialog': 'Job Analyze',
        'working': '正在分析作业 {target}，请稍候 ...',
        'done_prefix': '作业分析完成',
    },
    'user': {
        'title': 'USER',
        'button': 'Analyze User Jobs',
        'input_label': 'User(s):',
        'input_placeholder': '用户名（默认当前用户，多个用空格或逗号分隔，回车生成）',
        'input_default': getpass.getuser(),
        'no_target': '请输入要分析的用户名。',
        'placeholder': '点击 Analyze User Jobs 生成用户作业分析报告',
        'empty': '暂无用户报告。点击 Analyze User Jobs 生成。',
        'dialog': 'User Jobs Analyze',
        'working': '正在分析用户 {target} 的作业，请稍候 ...',
        'done_prefix': '用户作业分析完成',
    },
    'queue': {
        'title': 'QUEUE',
        'button': 'Analyze Queue Load',
        'input_label': 'Queue(s):',
        'input_placeholder': '输入队列名（多个用空格或逗号分隔，回车生成）',
        'no_target': '请输入要分析的队列名。',
        'placeholder': '点击 Analyze Queue Load 生成队列负载分析报告',
        'empty': '暂无队列报告。点击 Analyze Queue Load 生成。',
        'dialog': 'Queue Analyze',
        'working': '正在分析队列 {target}，请稍候 ...',
        'done_prefix': '队列分析完成',
    },
    'cluster': {
        'title': 'CLUSTER',
        'button': 'Analyze Cluster Status',
        'placeholder': '点击 Analyze Cluster Status 生成集群分析报告',
        'empty': '暂无集群报告。点击 Analyze Cluster Status 生成。',
        'dialog': 'Cluster Analyze',
        'working': '正在分析集群状况，请稍候 ...',
        'done_prefix': '集群分析完成',
    },
}


class AiPanel(PanelBase):
    """
    AI helpdesk panel. Inner tabs: AI (chat) and ANALYZE (JOB/USER/QUEUE/
    CLUSTER report generation plus the generated-report list).
    """

    def __init__(self, context, parent=None, args=None):
        super().__init__(context, parent)

        # AI state variables
        self.ai_thread = None
        self.ai_messages = []
        self.ai_skills = []
        self.ai_configured = False
        self.dark_mode = getattr(args, 'dark_mode', False) if args else False

        # Build the AI chat tab UI and load AI resources
        self.build_ai_tab()

    def apply_entry_args(self, args):
        """No AI-specific filters; only honor the shared --tab selection."""
        super().apply_entry_args(args)

    def cleanup(self):
        """Stop every background thread on application exit.

        References are kept on purpose: dropping a thread that refused to stop
        would destroy a live QThread and abort the process.
        """
        self._stop_thread(self.ai_thread)

        for thread in list(getattr(self, '_ai_pending_threads', [])):
            self._stop_thread(thread)

        for thread in list(getattr(self, '_analyze_threads', {}).values()):
            self._stop_thread(thread)

    @staticmethod
    def _stop_thread(thread):
        """Cooperative stop + bounded wait for one panel-owned thread."""

        if thread is not None and thread.isRunning():
            thread.stop()
            thread.wait(3000)

    # ---- For AI TAB (begin) ----
    def build_ai_tab(self):
        """
        Generate the AI helpdesk tab.
        """
        global config_ai

        # Reload config_ai with a cluster-specific override if one exists, so a
        # single install can serve multiple clusters with different AI settings
        # (api_base_url / api_key / model). Cluster is populated by LsfPanel
        # during its init; AI panel is lazy-built when first shown, so context
        # already has it. Falls back to the base config when no override exists
        cluster = getattr(self.context, 'cluster', None)

        if cluster:
            try:
                config_ai = common_config.reload_config_for_cluster(cluster, 'ai')
            except Exception as error:
                common.bprint(f'Failed to reload cluster AI config for "{cluster}": {error}', level='Warning')

        # Check if AI is configured
        self.ai_configured = False

        if hasattr(config_ai, 'ai_api_base_url') and config_ai.ai_api_base_url and hasattr(config_ai, 'ai_api_key') and config_ai.ai_api_key and hasattr(config_ai, 'ai_model_name') and config_ai.ai_model_name:
            self.ai_configured = True

        # Container widget for the AI tab
        self.ai_tab = QWidget()

        # Chat display area
        self.ai_tab_chat_text = QTextEdit(self.ai_tab)
        self.ai_tab_chat_text.setReadOnly(True)
        # The tool-trace toggle is an <a href="ai-trace-toggle">. QTextEdit has
        # no anchorClicked signal (that belongs to QTextBrowser), so the click
        # is detected from the release event's position instead
        self.ai_tab_chat_text.mouseReleaseEvent = self._chat_mouse_release_event
        # Custom context menu: Copy explicitly writes the selection to the
        # system clipboard (QClipboard.Clipboard mode = Ctrl+V target). The
        # default QTextEdit Copy can land in the X11 PRIMARY selection on some
        # desktops (ETX/X11), so Ctrl+V into a terminal/editor pastes nothing
        self.ai_tab_chat_text.setContextMenuPolicy(Qt.CustomContextMenu)
        self.ai_tab_chat_text.customContextMenuRequested.connect(self._chat_context_menu)
        self._create_chat_avatars()

        if not self.ai_configured:
            self.ai_tab_chat_text.setHtml('<p>AI helpdesk is not configured.</p><p>Please set <b>ai_api_base_url</b>, <b>ai_api_key</b>, and <b>ai_model_name</b> in config_ai.py.</p>')
        else:
            self.ai_tab_chat_text.setHtml(self._welcome_html())

        # Input area: rounded card holding a borderless auto-grow input plus a
        # bottom tool row (hint / Clear / round send button)
        self.ai_tab_input = AiInputBox(self.ai_tab)
        self.ai_tab_input.setPlaceholderText('Ask AI about LSF jobs, cluster status, licenses ...')
        self.ai_tab_input.send_requested.connect(self.ai_tab_send_message)

        if not self.ai_configured:
            self.ai_tab_input.setEnabled(False)

        # Send button: a paper-plane style icon drawn with QPainter, so it reads
        # clearly at 28px where a text arrow does not
        self.ai_tab_send_button = QPushButton(self.ai_tab)
        self.ai_tab_send_button.setObjectName('aiSendButton')
        self.ai_tab_send_button.setToolTip('发送（Enter）')
        self.ai_tab_send_button.setCursor(Qt.PointingHandCursor)
        self.ai_tab_send_button.setFixedSize(28, 28)
        self.ai_tab_send_button.setIcon(self._make_send_icon('#FFFFFF'))
        self.ai_tab_send_button.setIconSize(QSize(16, 16))
        self.ai_tab_send_button.clicked.connect(self.ai_tab_send_message)

        # Stop button: shown only while the AI is responding
        self.ai_tab_stop_button = QPushButton(self.ai_tab)
        self.ai_tab_stop_button.setObjectName('aiStopButton')
        self.ai_tab_stop_button.setToolTip('停止生成')
        self.ai_tab_stop_button.setCursor(Qt.PointingHandCursor)
        self.ai_tab_stop_button.setFixedSize(28, 28)
        self.ai_tab_stop_button.setIcon(self._make_stop_icon())
        self.ai_tab_stop_button.setIconSize(QSize(14, 14))
        self.ai_tab_stop_button.clicked.connect(self.ai_tab_stop_generation)
        self.ai_tab_stop_button.setVisible(False)

        ai_tab_clear_button = QPushButton('Clear', self.ai_tab)
        ai_tab_clear_button.setObjectName('aiClearButton')
        ai_tab_clear_button.setCursor(Qt.PointingHandCursor)
        ai_tab_clear_button.setFixedHeight(24)
        ai_tab_clear_button.clicked.connect(self.ai_tab_clear_chat)

        ai_tab_hint = QLabel('Enter 发送 · Shift+Enter 换行', self.ai_tab)
        ai_tab_hint.setObjectName('aiInputHint')

        tool_row = QHBoxLayout()
        tool_row.setContentsMargins(0, 0, 0, 0)
        tool_row.setSpacing(8)
        tool_row.addWidget(ai_tab_hint)
        tool_row.addStretch()
        tool_row.addWidget(ai_tab_clear_button)
        tool_row.addWidget(self.ai_tab_stop_button)
        tool_row.addWidget(self.ai_tab_send_button)

        input_card = QFrame(self.ai_tab)
        input_card.setObjectName('aiInputCard')
        input_card_layout = QVBoxLayout(input_card)
        input_card_layout.setContentsMargins(12, 8, 10, 8)
        input_card_layout.setSpacing(4)
        input_card_layout.addWidget(self.ai_tab_input)
        input_card_layout.addLayout(tool_row)

        # Layout
        ai_tab_grid = QGridLayout()
        ai_tab_grid.setContentsMargins(8, 8, 8, 8)
        ai_tab_grid.setSpacing(8)
        ai_tab_grid.addWidget(self.ai_tab_chat_text, 0, 0)
        ai_tab_grid.addWidget(input_card, 1, 0)
        ai_tab_grid.setRowStretch(0, 1)
        self.ai_tab.setLayout(ai_tab_grid)

        # Message + input colours follow the active theme. ai_panel previously
        # hardcoded #FFFFFF so the whole panel stayed white in dark mode while
        # the rest of the window went dark
        if self.dark_mode:
            chat_bg = '#19232D'
            chat_border = '#3A4452'
            card_bg = '#1E2A35'
            card_border = '#3A4452'
            card_focus_border = '#60A5FA'
            input_text = '#E6EAF0'
            hint_text = '#6B7A8C'
            clear_text = '#94A3B8'
            clear_hover_bg = '#2A3744'
            send_bg = '#2563EB'
            send_hover_bg = '#3B82F6'
            stop_bg = '#DC2626'
            stop_hover_bg = '#EF4444'
            self._ai_bubble_bg = None
            self._ai_text_color = '#E6EAF0'
            self._user_bubble_bg = '#164E63'
            self._user_bubble_border = '#0E7490'
            self._user_text_color = '#E6EAF0'
            self._code_block_bg = '#0F172A'
            self._code_block_border = '#3A4452'
            self._code_block_text = '#E6EAF0'
        else:
            chat_bg = '#FFFFFF'
            chat_border = '#E5E9F0'
            card_bg = '#FFFFFF'
            card_border = '#CBD5E1'
            card_focus_border = PRIMARY
            input_text = '#0F172A'
            hint_text = '#94A3B8'
            clear_text = '#64748B'
            clear_hover_bg = '#F1F5F9'
            send_bg = PRIMARY
            send_hover_bg = '#3B82F6'
            stop_bg = '#DC2626'
            stop_hover_bg = '#EF4444'
            self._ai_bubble_bg = None
            self._ai_text_color = '#1F2937'
            self._user_bubble_bg = '#ECFEFF'
            self._user_bubble_border = '#A5F3FC'
            self._user_text_color = '#0F172A'
            self._code_block_bg = '#F1F5F9'
            self._code_block_border = '#E2E8F0'
            self._code_block_text = '#1F2937'

        # Initialize the streaming state before the first message
        self._init_streaming_state()

        # The card carries the border, radius and shadow; the inner QTextEdit is
        # borderless and transparent so the two read as one rounded surface.
        # QGraphicsDropShadowEffect cannot be set from QSS, so it is applied in
        # code below
        input_card.setStyleSheet(f"""
            QFrame#aiInputCard {{
                background: {card_bg};
                border: 1px solid {card_border};
                border-radius: 16px;
            }}
            AiInputBox {{
                background: transparent;
                border: none;
                padding: 4px 6px 0 6px;
                color: {input_text};
                selection-background-color: {card_focus_border};
            }}
            AiInputBox:focus {{
                border: none;
            }}
            QLabel#aiInputHint {{
                color: {hint_text};
                font-size: 11px;
                padding-left: 6px;
            }}
            QPushButton#aiClearButton {{
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 2px 8px;
                color: {clear_text};
            }}
            QPushButton#aiClearButton:hover {{
                background: {clear_hover_bg};
            }}
            QPushButton#aiSendButton {{
                background: {send_bg};
                border: none;
                border-radius: 14px;
            }}
            QPushButton#aiSendButton:hover {{
                background: {send_hover_bg};
            }}
            QPushButton#aiSendButton:disabled {{
                background: {'#3A4452' if self.dark_mode else '#E2E8F0'};
            }}
            QPushButton#aiStopButton {{
                background: {stop_bg};
                border: none;
                border-radius: 14px;
            }}
            QPushButton#aiStopButton:hover {{
                background: {stop_hover_bg};
            }}
        """)

        # Soft card shadow (QSS has no box-shadow)
        shadow = QGraphicsDropShadowEffect(input_card)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(15, 23, 42, 28 if not self.dark_mode else 120))
        input_card.setGraphicsEffect(shadow)

        self.ai_tab_chat_text.setStyleSheet(f"""
            QTextEdit {{
                background: {chat_bg};
                border: 1px solid {chat_border};
                border-radius: 12px;
                padding: 8px;
                font-size: 14px;
            }}
        """)

        # Line height has no QSS equivalent in QTextEdit. QTextDocument only
        # applies it per block, so set it through the default block format
        # renderer by walking blocks after content changes would be intrusive;
        # instead rely on the font's natural leading plus the 14px size above
        # and keep spacing at the block margins

        # Add to main_tab
        self.main_tab.addTab(self.ai_tab, 'AI')

        # Build the ANALYZE tab (Cluster Analyze button + history report list)
        self.build_analyze_tab()

        # Init conversation history
        self.ai_messages = [{"role": "system", "content": common_ai.SYSTEM_PROMPT + f"\n\nCurrent user: {USER}"}]

        install_path = os.environ.get('LSFMONITOR_INSTALL_PATH', '.')

        # Load skills
        common.bprint('Loading AI skills ...', date_format='%Y-%m-%d %H:%M:%S')
        skills_dir = os.path.join(install_path, 'skills')
        self.ai_skills = common_ai.load_skills(skills_dir)

    def build_analyze_tab(self):
        """Build the ANALYZE tab: JOB/USER/QUEUE/CLUSTER sub-tabs, each with button + list + web."""
        self.analyze_tab = QWidget()
        layout = QVBoxLayout(self.analyze_tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._analyze_views = {}

        # Analyze thread tracking: keyed by (kind, target) so multiple jobs
        # can run concurrently (each jobid is its own key). Other kinds
        # (user/queue/cluster) naturally have a single target
        self._analyze_threads = {}    # (kind, target) -> AnalyzeReportThread
        self._analyze_msgboxes = {}   # (kind, target) -> QMessageBox
        self._analyze_canceled = {}   # (kind, target) -> bool
        self._analyze_starts = {}     # (kind, target) -> float (start time)

        # Wrap the QTabWidget in a QFrame (Box+Raised) that paints the tab-
        # strip background. QTabWidget under Fusion+QSS does NOT paint the
        # area to the right of the last tab — it shows through to the parent
        # This is the EXACT same pattern used by lsf_panel.job_tab_frame3 /
        # chartFrame (JOB page MEMORY/IDLE_FACTOR sub-tabs), which is proven
        # to work correctly: the frame (chartFrame/analyzeFrame) fills the
        # right-side gap with a tuned background color, and the QTabWidget's
        # QSS paints its own QTabBar/QSS area on top
        self.analyze_subtabs_frame = QFrame(self.analyze_tab)
        self.analyze_subtabs_frame.setFrameShadow(QFrame.Raised)
        self.analyze_subtabs_frame.setFrameShape(QFrame.Box)
        self.analyze_subtabs_frame.setObjectName('analyzeFrame')
        _frame_layout = QVBoxLayout(self.analyze_subtabs_frame)
        _frame_layout.setContentsMargins(0, 0, 0, 0)

        self.analyze_subtabs = QTabWidget(self.analyze_subtabs_frame)
        self.analyze_subtabs.setObjectName('analyzeSubTab')
        # BoldAwareTabBar prevents label clipping when font-weight:600 kicks in
        # on the selected tab (same reason as chartTab / mainTab)
        self.analyze_subtabs.setTabBar(common_pyqt5.BoldAwareTabBar())
        # Do NOT set autoFillBackground / QPalette on the QTabWidget — that
        # creates two overlapping paint layers (frame + widget) and causes a
        # visible colour seam. chartTab also skips these and relies solely on
        # the wrapping frame to fill the gap

        for kind in ('job', 'user', 'queue', 'cluster'):
            tab = self._build_report_subtab(kind, _ANALYZE_TAB_CONFIG_DICT[kind])
            self.analyze_subtabs.addTab(tab, _ANALYZE_TAB_CONFIG_DICT[kind]['title'])

        self.analyze_subtabs.setCurrentIndex(0)
        _frame_layout.addWidget(self.analyze_subtabs)
        layout.addWidget(self.analyze_subtabs_frame, 1)

        # Lazy-load name/queue completers on first edit of the input
        for kind in ('user', 'queue'):
            input_widget = self._analyze_views[kind]['input']

            if input_widget is not None:
                input_widget.textChanged.connect(lambda _text, k=kind: self._ensure_input_completer(k))

        self.main_tab.addTab(self.analyze_tab, 'ANALYZE')

        # Populate with existing reports (deferred so it doesn't block startup)
        QTimer.singleShot(0, self.load_analyze_reports)

    def _build_report_subtab(self, kind, cfg):
        """Build one ANALYZE sub-tab (action bar + splitter[list + web]) from its config."""
        tab = QWidget()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setContentsMargins(8, 8, 8, 8)
        tab_layout.setSpacing(6)

        # Action bar (QFrame matches lsf_panel frame0 style)
        action_frame = QFrame(tab)
        action_frame.setFrameShadow(QFrame.Raised)
        action_frame.setFrameShape(QFrame.Box)
        bar = QHBoxLayout(action_frame)

        button = QPushButton(cfg['button'], action_frame)
        button.setFixedHeight(28)
        # QPushButton.clicked emits a checked(bool) argument; it must be absorbed
        # by the _checked placeholder, otherwise it would overwrite the default
        # argument k and _start_analyze would receive False
        button.clicked.connect(lambda _checked, k=kind: self._start_analyze(k))
        bar.addWidget(button)

        input_widget = None

        if cfg.get('input_label'):
            bar.addSpacing(12)
            bar.addWidget(QLabel(cfg['input_label']))
            input_widget = QLineEdit(action_frame)

            if cfg.get('input_default'):
                input_widget.setText(cfg['input_default'])

            input_widget.setPlaceholderText(cfg['input_placeholder'])
            input_widget.returnPressed.connect(lambda k=kind: self._start_analyze(k))
            bar.addWidget(input_widget, 1)
        else:
            bar.addStretch(1)

        # Purge button: reports accumulate per user (no automatic cleanup), so
        # let the owner drop stale ones on demand
        purge_button = QPushButton('清理旧报告', action_frame)
        purge_button.setFixedHeight(28)
        purge_button.setToolTip('删除本用户该类别下超过指定天数的报告')
        purge_button.clicked.connect(lambda _checked, k=kind: self._purge_old_reports(k))
        bar.addSpacing(8)
        bar.addWidget(purge_button)

        tab_layout.addWidget(action_frame)

        splitter = QSplitter(Qt.Horizontal, tab)
        list_widget = QListWidget(tab)
        list_widget.setFixedWidth(220)
        list_widget.currentRowChanged.connect(lambda row, k=kind: self._show_selected_report(k, row))
        list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        list_widget.customContextMenuRequested.connect(lambda pos, k=kind, lw=list_widget: self._report_context_menu(k, lw, pos))
        splitter.addWidget(list_widget)
        web_view = self._build_report_view(tab, cfg, list_widget)
        splitter.addWidget(web_view)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        tab_layout.addWidget(splitter, 1)

        self._analyze_views[kind] = {
            'tab': tab,
            'list': list_widget,
            'web': web_view,
            'input': input_widget,
            'button': button,
            'purge': purge_button,
        }

        return tab

    def _build_report_view(self, parent, cfg, list_widget):
        """Build the right-side report view: QWebEngineView (normal user) or a
        path+open-button fallback (root, where Chromium sandbox is unavailable).

        The fallback stores its QLabel on ._path_label and the QPushButton on
        ._open_button, so _show_selected_report can branch by HAS_WEBENGINE.
        """
        if HAS_WEBENGINE:
            web_view = QWebEngineView(parent)
            web_view.setHtml(self._placeholder_html(cfg['placeholder']))

            return web_view

        fallback = QWidget(parent)
        layout = QVBoxLayout(fallback)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        # Single row: button first, path after, with the path wrapping
        row = QHBoxLayout()

        open_button = QPushButton('用浏览器打开')
        open_button.setEnabled(False)
        open_button.setFixedHeight(28)
        open_button.clicked.connect(lambda _checked, lw=list_widget: self._open_selected_report_browser(lw))

        path_label = QLabel(cfg['placeholder'])
        path_label.setWordWrap(True)
        path_label.setStyleSheet('color:#64748B;')

        row.addWidget(open_button)
        row.addWidget(path_label, 1)
        layout.addLayout(row)
        layout.addStretch(1)

        fallback._path_label = path_label
        fallback._open_button = open_button

        return fallback

    def _open_selected_report_browser(self, list_widget):
        """Fallback open handler: open the currently-selected report in the
        system browser via _open_in_browser (reused for its LD_LIBRARY_PATH fix).
        """
        row = list_widget.currentRow()
        item = list_widget.item(row) if row >= 0 else None

        if item is None:
            return

        report_path = item.data(Qt.UserRole)

        if report_path and os.path.isfile(report_path):
            self._open_in_browser(report_path)

    @staticmethod
    def _list_report_files(report_dir):
        """Return *.html report filenames sorted by mtime desc (newest first).

        Sort by file mtime rather than name: legacy reports used a timestamp-less
        name (e.g. <jobid>.html) that sorts before the newer <jobid>_<timestamp>.html
        names and would be auto-selected, re-rendering stale reports whose inline
        JS had a syntax bug.
        """
        if not os.path.isdir(report_dir):
            return []

        try:
            names = os.listdir(report_dir)
        except OSError:
            return []

        stamped = []

        for name in names:
            path = os.path.join(report_dir, name)

            # Skip symlinks: never render a link that could point at an
            # arbitrary file inside the embedded browser
            if not name.endswith('.html') or os.path.islink(path):
                continue

            try:
                stamped.append((os.path.getmtime(path), name))
            except OSError:
                # A concurrent delete (e.g. the purge button) may remove the
                # file between listdir and stat; skipping keeps the Qt slot
                # from aborting the GUI
                continue

        stamped.sort(key=lambda entry: entry[0], reverse=True)

        return [name for (_, name) in stamped]

    def _purge_old_reports(self, kind):
        """Delete this user's reports of a kind older than N days (default 30).

        Reports accumulate with no automatic cleanup, so this gives the owner
        an on-demand way to drop stale ones. Only touches the caller's own
        owner-only directory, so nothing else can be affected.
        """
        from PyQt5.QtWidgets import QInputDialog

        cfg = _ANALYZE_TAB_CONFIG_DICT[kind]
        days, ok = QInputDialog.getInt(self, '清理旧报告',
                                       f'删除超过多少天的{cfg["title"]}报告（天）：', 30, 1, 3650)

        if not ok:
            return

        report_dir = common_ai.resolve_report_dir(kind, cluster=self.context.cluster or '')
        cutoff = time.time() - days * 86400
        stale = []

        for name in self._list_report_files(report_dir):
            path = os.path.join(report_dir, name)

            try:
                if os.path.getmtime(path) < cutoff:
                    stale.append(path)
            except OSError:
                continue

        if not stale:
            QMessageBox.information(self, '清理旧报告', f'没有超过 {days} 天的报告。')

            return

        reply = QMessageBox.question(self, '清理旧报告',
                                     f'将删除 {len(stale)} 份超过 {days} 天的报告，是否继续？',
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)

        if reply != QMessageBox.Yes:
            return

        failed = 0

        for path in stale:
            try:
                os.remove(path)
            except OSError:
                failed += 1

        self.load_analyze_reports()
        result = f'已删除 {len(stale) - failed} 份报告。'

        if failed:
            result += f'\n{failed} 份删除失败（可能已被占用或无权限）。'

        QMessageBox.information(self, '清理旧报告', result)

    def load_analyze_reports(self):
        """Scan <ai_db_path>/ai_report/<owner>/<kind>/ for *.html and fill each sub-tab list."""
        for kind, view in self._analyze_views.items():
            report_dir = common_ai.resolve_report_dir(kind, cluster=self.context.cluster or '')
            reports = self._list_report_files(report_dir)

            list_widget = view['list']
            list_widget.clear()

            for report_name in reports:
                label = report_name.replace('.html', '')
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, os.path.join(report_dir, report_name))
                list_widget.addItem(item)

            if list_widget.count() > 0:
                list_widget.setCurrentRow(0)
            else:
                # QWebEngineView shows a placeholder HTML; the root fallback
                # widget shows the message in its path label + disabled button
                if HAS_WEBENGINE:
                    view['web'].setHtml(self._placeholder_html(_ANALYZE_TAB_CONFIG_DICT[kind]['empty']))
                else:
                    view['web']._path_label.setText(_ANALYZE_TAB_CONFIG_DICT[kind]['empty'])
                    view['web']._open_button.setEnabled(False)

    @staticmethod
    def _placeholder_html(msg):
        return ('<html><body style="font-family:sans-serif;color:#64748B;padding:24px;">'
                f'<p>{msg}</p></body></html>')

    def _show_selected_report(self, kind, row):
        """Render the selected report of the given kind inline (QWebEngineView)
        or update the fallback path label + open button (root)."""
        if row < 0:
            return

        view = self._analyze_views.get(kind)

        if view is None:
            return

        item = view['list'].item(row)

        if item is None:
            return

        report_path = item.data(Qt.UserRole)

        if not (report_path and os.path.isfile(report_path)) or os.path.islink(report_path):
            return

        # The report dir is owner-only (0o700), so every listed file is ours;
        # render it in the embedded browser, or show the fallback path when
        # WebEngine is unavailable
        if HAS_WEBENGINE:
            view['web'].load(QUrl.fromLocalFile(report_path))
        else:
            view['web']._path_label.setText(report_path)
            view['web']._open_button.setEnabled(True)

    def _report_context_menu(self, kind, list_widget, pos):
        """Right-click menu on a report list item: Open / Delete / Rename."""
        item = list_widget.itemAt(pos)

        if item is None:
            return

        report_path = item.data(Qt.UserRole) or ''
        menu = QMenu(list_widget)

        # The menu runs a nested event loop (exec_) in which an analyze thread
        # may finish and reload the list (clear() destroys every QListWidgetItem).
        # Capture the path up front and re-resolve the item on trigger instead of
        # touching a possibly-deleted C++ object, which aborts the process.
        open_action = QAction('用浏览器打开', menu)
        open_action.triggered.connect(lambda _, path=report_path: self._open_in_browser(path))
        menu.addAction(open_action)
        menu.addSeparator()

        rename_action = QAction('Rename', menu)
        rename_action.triggered.connect(
            lambda _, k=kind, lw=list_widget, path=report_path: self._rename_report(k, lw, path))
        menu.addAction(rename_action)

        delete_action = QAction('Delete', menu)
        delete_action.triggered.connect(
            lambda _, k=kind, lw=list_widget, path=report_path: self._delete_report(k, lw, path))
        menu.addAction(delete_action)

        menu.exec_(list_widget.viewport().mapToGlobal(pos))

    def _delete_report(self, kind, list_widget, report_path):
        """Delete a report file and remove it from the list."""
        if not report_path or not os.path.isfile(report_path):
            return

        reply = QMessageBox.question(self, 'Delete Report',
                                     f'Delete report?\n\n{os.path.basename(report_path)}',
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)

        if reply != QMessageBox.Yes:
            return

        try:
            os.remove(report_path)
        except PermissionError:
            QMessageBox.warning(self, 'Permission Denied', f'No permission to delete:\n{report_path}')

            return
        except OSError as e:
            QMessageBox.warning(self, 'Error', f'Failed to delete report:\n{e}')

            return

        # The list may have been reloaded under an open menu; just refresh it
        # rather than touching a possibly-deleted item.
        self.load_analyze_reports()

    def _rename_report(self, kind, list_widget, report_path):
        """Rename a report file and refresh the list."""
        if not report_path or not os.path.isfile(report_path):
            return

        old_name = os.path.basename(report_path)
        old_base = old_name.replace('.html', '')

        from PyQt5.QtWidgets import QInputDialog

        new_base, ok = QInputDialog.getText(self, 'Rename Report', 'New name (without .html):', text=old_base)

        if not ok or not new_base.strip():
            return

        new_base = new_base.strip()
        new_name = new_base + '.html' if not new_base.endswith('.html') else new_base
        new_path = os.path.join(os.path.dirname(report_path), new_name)

        if new_path == report_path:
            return

        try:
            os.rename(report_path, new_path)
        except PermissionError:
            QMessageBox.warning(self, 'Permission Denied', f'No permission to rename:\n{report_path}')

            return
        except OSError as e:
            QMessageBox.warning(self, 'Error', f'Failed to rename report:\n{e}')

            return

        # Refresh the list; the renamed file appears under its new name.
        self.load_analyze_reports()

    def _ensure_input_completer(self, kind):
        """Lazy-load the name/queue completer the first time an input is edited.

        Source: user → busers (USER/GROUP), queue → bqueues (QUEUE_NAME). Loaded
        once and cached; failures are silent so typing still works.
        """
        attr = f'_{kind}_completer_set'

        if getattr(self, attr, False):
            return

        setattr(self, attr, True)

        view = self._analyze_views.get(kind)

        if view is None or view['input'] is None:
            return

        try:
            from common import common_lsf

            if kind == 'user':
                busers_dict = common_lsf.get_busers_info()
                values_list = busers_dict.get('USER/GROUP', [])
            elif kind == 'queue':
                bqueues_dict = common_lsf.get_bqueues_info()
                values_list = bqueues_dict.get('QUEUE_NAME', [])
            else:
                return

            if values_list:
                view['input'].setCompleter(common_pyqt5.get_completer(values_list))
        except Exception:
            pass

    def _welcome_html(self):
        """Welcome/intro shown in the chat area on first show and after Clear.

        Introduces the lsfMonitor sub-pages and the typical problems the AI
        can help diagnose and resolve (job PEND/SLOW/FAIL, cluster analyze,
        license usage, etc.).
        """
        # Welcome text colours follow the active theme: the chat canvas is dark
        # (#19232D) in dark mode, so the light-theme dark text (#0F172A/#334155)
        # would be nearly invisible — switch to light text then
        if self.dark_mode:
            text_main = '#CBD5E1'
            text_head = '#FFFFFF'
            text_muted = '#94A3B8'
            text_accent = '#60A5FA'
        else:
            text_main = '#334155'
            text_head = '#0F172A'
            text_muted = '#64748B'
            text_accent = '#2563EB'

        return (
            f'<div style="color:{text_main}; font-size:13px; line-height:1.6;">'
            f'<p style="font-size:15px; color:{text_head};"><b>👋 你好，我是 lsfMonitor AI 助手</b></p>'
            '<p>lsfMonitor 是统一的 IC 基础设施监控与运维平台，包含以下面板：</p>'
            '<table cellspacing="0" cellpadding="4" style="font-size:13px;">'
            f'<tr><td valign="top" style="color:{text_accent};"><b>LSF</b></td>'
            '<td>集群作业监控：JOB（单作业详情）/ JOBS（作业列表）/ HOSTS（主机）/ LOAD（负载曲线）/ USERS（用户统计）/ QUEUES（队列）/ UTILIZATION（利用率）</td></tr>'
            f'<tr><td valign="top" style="color:{text_accent};"><b>LICENSE</b></td>'
            '<td>EDA License 监控：SERVER / FEATURE / EXPIRES（到期）/ USAGE（占用）/ CURVE（曲线）/ UTILIZATION</td></tr>'
            f'<tr><td valign="top" style="color:{text_accent};"><b>RUN</b></td>'
            '<td>批量运维：在多台主机上并行执行 shell 命令（按 Queue/Group 筛选主机）</td></tr>'
            f'<tr><td valign="top" style="color:{text_accent};"><b>AI</b></td>'
            '<td>即本页，AI 诊断与问答助手</td></tr>'
            '</table>'
            f'<p style="margin-top:10px; color:{text_head};"><b>我能帮你解决这些典型问题：</b></p>'
            '<ul style="margin-top:2px;">'
            '<li><b>作业 PEND（排队不动）</b>：分析 pending reason，定位是资源不足、队列限制、预约占用还是 license 缺失，给出处置建议。</li>'
            '<li><b>作业 SLOW（运行缓慢）</b>：结合主机负载、CPU/内存、IO 与历史 rusage，判断是主机争抢、内存超用还是 IO 瓶颈。</li>'
            '<li><b>作业 FAIL/EXIT（异常退出）</b>：解读退出码与终止信号，区分 OOM、超时被杀、license 检出失败或命令错误。</li>'
            '<li><b>集群健康分析</b>：一键生成集群现状报告，发现队列拥塞、主机不可达、负载失衡等问题并给出可执行操作。</li>'
            '<li><b>License 排障</b>：查询 feature 占用、剩余、谁在持有、服务器健康与到期情况。</li>'
            '<li><b>历史作业查询</b>：按 job id / 用户 / 队列 / 状态 / 日期查已完成作业记录。</li>'
            '<li><b>批量操作</b>：跨主机批量执行命令排查问题。</li>'
            '</ul>'
            f'<p style="margin-top:10px; color:{text_muted};">直接输入你的问题即可，例如「<b>job 12345 为什么一直 pend</b>」「<b>哪些主机负载最高</b>」「<b>calibre 的 license 还剩多少</b>」。</p>'
            '</div>'
        )

    def _chat_context_menu(self, pos):
        """Right-click menu for the chat area.

        Copy explicitly writes the selected text to the system clipboard
        (QClipboard.Clipboard mode = the Ctrl+V target). QTextEdit's default
        Copy can land in the X11 PRIMARY selection on some desktops, where
        Ctrl+V into a terminal/editor pastes nothing — this guarantees the
        selection reaches the clipboard.
        """
        cursor = self.ai_tab_chat_text.textCursor()

        menu = QMenu(self.ai_tab_chat_text)

        copy_action = QAction('Copy', menu)
        copy_action.setEnabled(cursor.hasSelection())
        copy_action.triggered.connect(self._copy_chat_selection)
        menu.addAction(copy_action)

        select_all_action = QAction('Select All', menu)
        select_all_action.triggered.connect(self.ai_tab_chat_text.selectAll)
        menu.addAction(select_all_action)

        menu.exec_(self.ai_tab_chat_text.viewport().mapToGlobal(pos))

    @staticmethod
    def _make_send_icon(color):
        """Paper-plane send icon: a filled triangle pointing up-right."""
        size = 32
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)

        path = QPainterPath()
        path.moveTo(6, 16)
        path.lineTo(26, 6)
        path.lineTo(18, 26)
        path.lineTo(14, 19)
        path.closeSubpath()

        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawPath(path)
        painter.end()

        return QIcon(pixmap)

    @staticmethod
    def _make_stop_icon():
        """Stop icon: a filled rounded square."""
        size = 32
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor('#FFFFFF'))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(QRectF(9, 9, 14, 14), 3, 3)
        painter.end()

        return QIcon(pixmap)

    def ai_tab_stop_generation(self):
        """User asked to abort the current answer; keep what already streamed."""
        thread = getattr(self, 'ai_thread', None)

        if thread is None or not thread.isRunning():
            return

        self._ai_turn_had_error = True
        self._ai_remove_thinking_if_any()
        self._release_ai_thread()
        self._set_busy_state(False)

        self.ai_tab_on_error('已停止生成', is_abort=True)

    def _ai_remove_thinking_if_any(self):
        """Clear the Thinking placeholder if it is still on screen."""
        if getattr(self, '_ai_first_token', False):
            self._ai_tab_remove_thinking()

    def _set_busy_state(self, busy):
        """Toggle Send / Stop buttons to reflect whether the AI is working."""
        self.ai_tab_send_button.setVisible(not busy)
        self.ai_tab_stop_button.setVisible(busy)

    def _copy_chat_selection(self):
        """Copy the chat selection to the system clipboard (Ctrl+V target)."""
        cursor = self.ai_tab_chat_text.textCursor()

        if not cursor.hasSelection():
            return

        text = cursor.selectedText()

        # QTextCursor.selectedText uses U+2029 (paragraph separator) for
        # newlines; convert to '\n' so pasted text has real line breaks
        text = text.replace('\u2029', '\n')

        # setText() with no mode arg defaults to QClipboard.Clipboard (the
        # Ctrl+V target). Don't pass mode=QApplication.clipboard().Clipboard —
        # accessing the enum via the instance is unreliable in PyQt5 and can
        # make setText silently fail
        QApplication.clipboard().setText(text)

    def _create_chat_avatars(self):
        """Create the user and AI avatar icons.

        The user avatar is a disc carrying the first letter of the login name.
        The AI avatar is a minimal robot head: a rounded square, two eyes and a
        short antenna — three shapes only, so it stays crisp at 26px where a
        detailed figure (mouth, chin, cheeks) fuses into noise.
        """
        size = 32
        doc = self.ai_tab_chat_text.document()

        # Circular clip path
        clip = QPainterPath()
        clip.addEllipse(0, 0, size, size)

        # ---- User avatar: blue disc, white initial ----
        user_pm = QPixmap(size, size)
        user_pm.fill(Qt.transparent)

        painter = QPainter(user_pm)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipPath(clip)
        painter.fillRect(0, 0, size, size, QColor(PRIMARY))
        painter.setPen(QColor('#FFFFFF'))
        font = painter.font()
        font.setPixelSize(16)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(user_pm.rect(), Qt.AlignCenter, (USER or 'U').strip()[:1].upper())
        painter.end()

        # ---- AI avatar: green disc, white robot head ----
        ai_pm = QPixmap(size, size)
        ai_pm.fill(Qt.transparent)

        painter = QPainter(ai_pm)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipPath(clip)
        painter.fillRect(0, 0, size, size, QColor(STATUS_RUN))

        # Head
        painter.setBrush(QColor('#FFFFFF'))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(QRectF(7, 11, 18, 14), 4.5, 4.5)

        # Two antennae, angled outward like a snail's eyestalks — reads better
        # than a single centred mast at small sizes
        painter.setPen(QPen(QColor('#FFFFFF'), 1.8, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(12, 12, 9, 7)
        painter.drawLine(20, 12, 23, 7)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#FFFFFF'))
        painter.drawEllipse(QRectF(7.2, 4.5, 3.5, 3.5))
        painter.drawEllipse(QRectF(21.3, 4.5, 3.5, 3.5))

        # Eyes
        painter.setBrush(QColor(STATUS_RUN))
        painter.drawEllipse(QRectF(11.5, 16, 3.5, 3.5))
        painter.drawEllipse(QRectF(17, 16, 3.5, 3.5))
        painter.end()

        doc.addResource(2, QUrl("user_avatar"), user_pm)
        doc.addResource(2, QUrl("ai_avatar"), ai_pm)

    def _check_lsf_ready(self):
        """Return True if LSF context is available; show warning and return False otherwise."""
        if not self.context.cluster_db_path:
            QMessageBox.warning(
                self, 'AI',
                'AI features require an active LSF environment. '
                'Please switch to the LSF panel first.'
            )
            return False

        return True

    def ai_tab_send_message(self):
        """
        Send user message to AI and start streaming response.
        """
        if not self.ai_configured:
            return

        if not self._check_lsf_ready():
            return

        user_text = self.ai_tab_input.toPlainText().strip()

        if not user_text:
            return

        # Don't send while AI is still responding
        if self.ai_thread and self.ai_thread.isRunning():
            return

        # Display user message (right-aligned bubble with avatar). Bubble
        # background/text come from self._user_bubble_bg / _user_text_color, so
        # the colors must be set explicitly — the QTextEdit palette would
        # otherwise render unreadable text on the bubble
        user_html = html.escape(user_text).replace('\n', '<br>')
        self.ai_tab_chat_text.append(
            f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-top:14px;"><tr>'
            f'<td width="20%"></td>'
            f'<td align="right" style="padding-right:6px;">'
            f'<table cellspacing="0" cellpadding="0" style="background-color:{self._user_bubble_bg}; '
            f'border:1px solid {self._user_bubble_border}; border-radius:8px;">'
            f'<tr><td style="padding:8px 12px; -qt-block-indent:0;">'
            f'<span style="color:{self._user_text_color};">{user_html}</span></td></tr></table>'
            f'</td>'
            f'<td width="36" valign="top" style="padding:2px 0 0 0;">'
            f'<img src="user_avatar" width="26" height="26"></td>'
            f'</tr></table>'
        )
        self.ai_tab_input.clear()

        # Track timing and tool calls for the current question
        self._ai_send_time = time.time()
        self._ai_chat_cleared = False

        self._current_ai_question = user_text
        self._current_ai_tool_calls = []

        # Add to messages
        self.ai_messages.append({"role": "user", "content": user_text})

        # Trim context if too long (keep system prompt + last 30 messages).
        # Start from the first user message so an assistant(tool_calls)/tool
        # pair is never split: OpenAI rejects a leading tool message
        if len(self.ai_messages) > 40:
            trimmed = self.ai_messages[-30:]
            start = next((i for i, msg in enumerate(trimmed) if msg.get('role') == 'user'), None)

            if start is None:
                trimmed = [msg for msg in trimmed if msg.get('role') != 'tool']
            else:
                trimmed = trimmed[start:]

            self.ai_messages = [self.ai_messages[0]] + trimmed

        # Dangerous-command list and lmstat invocation come from config_ai /
        # config_license
        dangerous_commands = common_ai.DEFAULT_DANGEROUS_COMMANDS

        if hasattr(config_ai, 'ai_dangerous_commands') and config_ai.ai_dangerous_commands:
            dangerous_commands = config_ai.ai_dangerous_commands.split()

        lmstat_path = config_license.lmstat_path if hasattr(config_license, 'lmstat_path') else 'lmstat'
        lmstat_bsub_command = config_license.lmstat_bsub_command if hasattr(config_license, 'lmstat_bsub_command') else ''

        # Insert the AI avatar + "Thinking." placeholder and prepare the
        # streaming cell
        self._ai_first_block_of_turn = True
        self._ai_turn_had_error = False
        self._ai_tab_start_ai_block()

        # Start AI thread
        self.ai_thread = common_ai.AiChatThread(
            api_base_url=config_ai.ai_api_base_url,
            api_key=config_ai.ai_api_key,
            model_name=config_ai.ai_model_name,
            messages=self.ai_messages,
            db_path=self.context.cluster_db_path,
            license_dic=self.context.license_dic,
            lmstat_path=lmstat_path,
            lmstat_bsub_command=lmstat_bsub_command,
            dangerous_commands=dangerous_commands,
            skills=self.ai_skills,
            debug=False
        )
        self.ai_thread.token_received.connect(self.ai_tab_on_token)
        self.ai_thread.tool_call_start.connect(self.ai_tab_on_tool_start)
        self.ai_thread.tool_call_result.connect(self.ai_tab_on_tool_result)
        self.ai_thread.finished_signal.connect(self.ai_tab_on_finished)
        self.ai_thread.error_signal.connect(self.ai_tab_on_error)
        self.ai_thread.confirm_requested.connect(self.ai_handle_confirm_request)
        self.ai_thread.status_signal.connect(self.ai_tab_on_status)
        self.ai_thread.sources_signal.connect(self.ai_tab_on_sources)
        self._ai_sources = {}
        # Collect the streamed text so on_finished can re-render the block as
        # Markdown (QTextCursor has no incremental markdown inserter in Qt5)
        self._ai_streamed_text = []
        self._set_busy_state(True)
        self.ai_thread.start()

    def _ai_tab_start_ai_block(self):
        """Insert robot avatar with animated 'Thinking...' placeholder, set block format for streaming."""
        cursor = self.ai_tab_chat_text.textCursor()
        cursor.movePosition(cursor.End)
        block_start_pos = cursor.position()

        # Track block positions: the first block of a turn anchors where the
        # turn began; every block updates the latest start position. When the
        # final answer arrives, _ai_tab_flush_intermediate_blocks removes
        # everything between the two (the reasoning streamed between tool
        # calls), keeping only the final block
        is_first_block = getattr(self, '_ai_first_block_of_turn', True)

        if is_first_block:
            self._ai_turn_start_pos = block_start_pos
            self._ai_first_block_of_turn = False

        self._ai_last_block_start_pos = block_start_pos

        # Two-column table: left=avatar, right=message area (mirrors user HTML table)
        table_fmt = QTextTableFormat()
        table_fmt.setBorder(0)
        table_fmt.setCellPadding(6)
        table_fmt.setCellSpacing(0)
        # A wider gap before a turn than between the blocks of one turn, so
        # consecutive messages read as a group
        table_fmt.setTopMargin(14 if is_first_block else 6)
        table_fmt.setBottomMargin(4)
        table_fmt.setRightMargin(80)
        table_fmt.setColumnWidthConstraints([
            QTextLength(QTextLength.FixedLength, 36),
            QTextLength(QTextLength.PercentageLength, 100),
        ])
        table = cursor.insertTable(1, 2, table_fmt)

        # Left cell: avatar
        avatar_cursor = table.cellAt(0, 0).firstCursorPosition()
        img_fmt = QTextImageFormat()
        img_fmt.setName("ai_avatar")
        img_fmt.setWidth(26)
        img_fmt.setHeight(26)
        avatar_cursor.insertImage(img_fmt)

        # Right cell: message area. No bubble fill for the AI side (ICMate
        # style: assistant text sits directly on the canvas)
        self._ai_msg_cell = table.cellAt(0, 1)

        if self._ai_bubble_bg:
            cell_fmt = self._ai_msg_cell.format()
            cell_fmt.setBackground(QColor(self._ai_bubble_bg))
            self._ai_msg_cell.setFormat(cell_fmt)

        cursor = self._ai_msg_cell.firstCursorPosition()

        # Animated status placeholder in gray italic
        self._ai_thinking_pos = cursor.position()
        self._ai_thinking_fmt = QTextCharFormat()
        self._ai_thinking_fmt.setForeground(QColor('#999999'))
        self._ai_thinking_fmt.setFontItalic(True)
        self._ai_status_base = 'Thinking'
        cursor.insertText('Thinking.', self._ai_thinking_fmt)
        self._ai_first_token = True
        self._ai_thinking_dots = 1

        # Start dot animation timer
        if not hasattr(self, '_ai_thinking_timer'):
            self._ai_thinking_timer = QTimer(self)
            self._ai_thinking_timer.timeout.connect(self._ai_tab_animate_thinking)

        self._ai_thinking_timer.start(500)

        # Normal text format for streaming content (13px matches the welcome
        # page; the QTextEdit QSS default of 14px looks oversized here)
        self._ai_text_fmt = QTextCharFormat()
        self._ai_text_fmt.setForeground(QColor(self._ai_text_color))
        self._ai_text_fmt.setFontPointSize(13 * 72 / 96)

        self.ai_tab_chat_text.setTextCursor(cursor)
        self.ai_tab_chat_text.ensureCursorVisible()

    def _ai_frame_end_position(self):
        """Return the last valid cursor position inside the current AI message cell."""
        if hasattr(self, '_ai_msg_cell') and self._ai_msg_cell:
            return self._ai_msg_cell.lastCursorPosition().position()

        # Fallback: document end
        return self.ai_tab_chat_text.document().characterCount() - 1

    def _ai_tab_animate_thinking(self):
        """Cycle dots on the status text: Thinking. -> Thinking.. -> Thinking..."""
        if not self._ai_first_token:
            self._ai_thinking_timer.stop()
            return

        self._ai_thinking_dots = (self._ai_thinking_dots % 3) + 1
        text = self._ai_status_base + '.' * self._ai_thinking_dots

        doc_length = self.ai_tab_chat_text.document().characterCount()
        end_pos = self._ai_frame_end_position()

        if self._ai_thinking_pos >= doc_length or end_pos >= doc_length:
            self._ai_thinking_timer.stop()
            return

        cursor = self.ai_tab_chat_text.textCursor()
        cursor.setPosition(self._ai_thinking_pos)
        cursor.setPosition(end_pos, cursor.KeepAnchor)
        cursor.insertText(text, self._ai_thinking_fmt)
        self.ai_tab_chat_text.setTextCursor(cursor)
        self.ai_tab_chat_text.ensureCursorVisible()

    def _ai_tab_remove_thinking(self):
        """Remove 'Thinking...' placeholder and stop animation."""
        if not self._ai_first_token:
            return

        self._ai_first_token = False

        if hasattr(self, '_ai_thinking_timer'):
            self._ai_thinking_timer.stop()

        doc_length = self.ai_tab_chat_text.document().characterCount()
        end_pos = self._ai_frame_end_position()

        if self._ai_thinking_pos >= doc_length or end_pos >= doc_length:
            return

        cursor = self.ai_tab_chat_text.textCursor()
        cursor.setPosition(self._ai_thinking_pos)
        cursor.setPosition(end_pos, cursor.KeepAnchor)
        cursor.removeSelectedText()
        self.ai_tab_chat_text.setTextCursor(cursor)

    def _ai_tab_flush_intermediate_blocks(self):
        """Remove this turn's intermediate AI blocks once the answer is final.

        Tool-call rounds each start their own block; the text streamed between
        them is working state, so when the final block completes, everything
        from the turn's first block up to (not including) the final block is
        flushed from the chat.
        """
        # An error turn keeps its streamed blocks: they are the troubleshooting
        # evidence (which tool call ran, what the model said before failing).
        if getattr(self, '_ai_turn_had_error', False):
            return

        start = getattr(self, '_ai_turn_start_pos', -1)
        end = getattr(self, '_ai_last_block_start_pos', -1)

        if start < 0 or end <= start:
            return

        doc_length = self.ai_tab_chat_text.document().characterCount()

        if end >= doc_length:
            return

        cursor = self.ai_tab_chat_text.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, cursor.KeepAnchor)
        cursor.removeSelectedText()
        self.ai_tab_chat_text.setTextCursor(cursor)

    def ai_tab_on_token(self, token):
        """Append a single token to the chat display (streaming)."""
        if getattr(self, '_ai_chat_cleared', False):
            return

        self._ai_tab_remove_thinking()

        if not hasattr(self, '_ai_streamed_text'):
            self._ai_streamed_text = []

        self._ai_streamed_text.append(token)

        cursor = self._ai_msg_cell.lastCursorPosition() if hasattr(self, '_ai_msg_cell') and self._ai_msg_cell else self.ai_tab_chat_text.textCursor()
        cursor.insertText(token, self._ai_text_fmt)
        self.ai_tab_chat_text.setTextCursor(cursor)
        self.ai_tab_chat_text.ensureCursorVisible()

    def ai_tab_on_status(self, status):
        """Update the animated status text with a new phase description."""
        self._ai_status_base = status
        self._ai_thinking_dots = 0
        self._ai_tab_animate_thinking()

    def ai_tab_on_tool_start(self, tool_name, description):
        """Tool call started - update status text to show what's being executed."""
        self._ai_status_base = description
        self._ai_thinking_dots = 0
        self._ai_tab_animate_thinking()

        # Track tool call for AI log
        self._current_ai_tool_calls.append({'name': tool_name, 'args': description, 'result': ''})

    def ai_tab_on_tool_result(self, tool_name, result):
        """Tool call finished - start a new AI block for the response."""
        if getattr(self, '_ai_chat_cleared', False):
            return

        # Update the latest tool call with its result
        if self._current_ai_tool_calls:
            self._current_ai_tool_calls[-1]['result'] = result[:1000]

        # The caret belongs to the block that just ended; drop it before the
        # next block re-anchors _ai_msg_cell

        # Start new AI block (shows Thinking... while API processes tool results)
        self._ai_tab_start_ai_block()

    def ai_tab_on_sources(self, sources):
        """Store sources dict emitted by AiChatThread."""
        self._ai_sources = sources

    def _ai_muted_color(self):
        """Grey used for meta lines (tool trace / sources / timing)."""
        return '#6B7A8C' if self.dark_mode else '#94A3B8'

    # Tool name -> Chinese label shown in the trace
    _TOOL_LABELS = {
        'run_command': '执行命令',
        'query_job_history': '查询历史作业',
        'query_license_info': '查询 License',
        'trace_process': '追踪作业进程',
    }

    def _ai_tool_label(self, name):
        """Human-readable label for a tool name."""
        return self._TOOL_LABELS.get(name, name)

    def _ai_render_trace_toggle(self):
        """Insert the collapsible 'thinking' toggle above the answer.

        Tools run before the answer is written, so the toggle belongs above
        it. It is inserted at the turn's first block, which is where the
        answer starts once the intermediate blocks have been flushed.

        Each turn gets its own href and its own state entry, so clicking an
        older toggle expands/collapses that turn instead of the newest one.
        """
        calls = getattr(self, '_current_ai_tool_calls', []) or []

        if not calls:
            return

        muted = self._ai_muted_color()
        self._ai_trace_seq = getattr(self, '_ai_trace_seq', 0) + 1
        turn_id = str(self._ai_trace_seq)
        toggle = (
            f'<a href="ai-trace-toggle:{turn_id}" style="color:{muted}; text-decoration:none;">'
            f'▾ 思考过程（{len(calls)} 步）</a>'
        )

        start = getattr(self, '_ai_turn_start_pos', -1)
        doc_length = self.ai_tab_chat_text.document().characterCount()

        if start < 0 or start >= doc_length:
            return

        cursor = self.ai_tab_chat_text.textCursor()
        cursor.setPosition(start)
        cursor.insertHtml(f'<span style="color:{muted}; font-size:11px;">{toggle}</span>')
        cursor.insertBlock(QTextBlockFormat())

        # Everything after this point is the answer; remember it as the anchor
        # the detail block expands from
        self._ai_turn_start_pos = start
        self._ai_traces[turn_id] = {
            'detail': self._build_trace_detail(calls),
            'anchor': cursor.position(),
            'expanded': False,
            'block_start': -1,
            'block_end': -1,
        }

    def _ai_render_sources(self, skills):
        """Append the sources line under the answer."""
        if not skills:
            return

        muted = self._ai_muted_color()
        line = html.escape('Sources: ' + ' · '.join(skills))

        cursor = self.ai_tab_chat_text.textCursor()
        cursor.movePosition(cursor.End)
        cursor.insertBlock(QTextBlockFormat())
        cursor.insertHtml(f'<span style="color:{muted}; font-size:11px;">{line}</span>')
        self.ai_tab_chat_text.setTextCursor(cursor)

    def _build_trace_detail(self, calls):
        """Build the collapsible detail text for one turn's tool calls."""
        if not calls:
            return ''

        lines = []

        for index, call in enumerate(calls, 1):
            label = self._ai_tool_label(call.get('name', ''))
            args = (call.get('args') or '').strip().replace('\n', ' ')
            result = (call.get('result') or '').strip()

            lines.append(f'{index}. {label}：{args}')

            if result:
                summary = result.split('\n')[0][:120]
                lines.append(f'   → {summary}')

        return '\n'.join(lines)

    def _chat_mouse_release_event(self, event):
        """Toggle the tool-trace block when its link is clicked.

        QTextEdit lacks anchorClicked, so the anchor under the mouse is read
        from the character format at the release position.
        """
        cursor = self.ai_tab_chat_text.cursorForPosition(event.pos())
        fmt = cursor.charFormat()
        href = fmt.anchorHref() if fmt.isAnchor() else ''

        if event.button() == Qt.LeftButton and href.startswith('ai-trace-toggle:'):
            turn_id = href.split(':', 1)[1]
            state = self._ai_traces.get(turn_id)

            if state:
                if state['expanded']:
                    self._remove_trace_block(turn_id)
                else:
                    self._insert_trace_block(turn_id)

                return

        # Preserve the normal selection / cursor behaviour for other clicks
        QTextEdit.mouseReleaseEvent(self.ai_tab_chat_text, event)

    def _shift_trace_anchors(self, from_pos, delta, skip_turn=None):
        """Move every later turn's anchor by delta after an insert/remove."""
        for turn_id, state in self._ai_traces.items():
            if turn_id == skip_turn:
                continue

            if state['anchor'] > from_pos:
                state['anchor'] += delta

    def _insert_trace_block(self, turn_id):
        """Expand the detail directly under the toggle, above the answer."""
        state = self._ai_traces.get(turn_id)
        detail = state['detail'] if state else ''

        if not detail:
            return

        anchor = state['anchor']
        doc_length = self.ai_tab_chat_text.document().characterCount()

        if anchor < 0 or anchor > doc_length:
            return

        muted = self._ai_muted_color()
        cursor = self.ai_tab_chat_text.textCursor()
        cursor.setPosition(anchor)
        start = cursor.position()

        # Insert a block per detail line, then one more so the answer keeps
        # its own paragraph instead of running on from the last detail line
        for line in detail.split('\n'):
            cursor.insertBlock(QTextBlockFormat())
            cursor.insertHtml(f'<span style="color:{muted}; font-size:11px; font-family:monospace;">{html.escape(line)}</span>')

        cursor.insertBlock(QTextBlockFormat())

        state['block_start'] = start
        state['block_end'] = cursor.position()
        inserted = state['block_end'] - start

        # The answer shifted down by the inserted lines; move the anchor so a
        # collapse followed by another expand still inserts in the right place
        state['anchor'] = state['block_end']
        state['expanded'] = True
        self._shift_trace_anchors(start, inserted, skip_turn=turn_id)

        self.ai_tab_chat_text.setTextCursor(cursor)
        self.ai_tab_chat_text.ensureCursorVisible()

    def _remove_trace_block(self, turn_id):
        """Collapse the detail again."""
        state = self._ai_traces.get(turn_id)

        if not state:
            return

        start = state['block_start']
        end = state['block_end']

        if start >= 0 and end > start:
            doc_length = self.ai_tab_chat_text.document().characterCount()

            if end < doc_length:
                cursor = self.ai_tab_chat_text.textCursor()
                cursor.setPosition(start)
                cursor.setPosition(end, cursor.KeepAnchor)
                cursor.removeSelectedText()

                # The answer moved back up; keep the expand anchor in step
                state['anchor'] = start
                self._shift_trace_anchors(start, -(end - start), skip_turn=turn_id)

        state['expanded'] = False
        state['block_start'] = -1
        state['block_end'] = -1

    def _markdown_to_html(self, markdown_text):
        """Render markdown to an HTML fragment for QTextEdit.

        QTextDocument.setMarkdown handles bold/italic/lists/tables/quotes but
        drops fenced code blocks down to plain paragraphs, so those are split
        off first and re-wrapped as <pre> after the rest is rendered.
        """
        fenced_re = re.compile(r'```([A-Za-z0-9_+-]*)\n(.*?)```', re.S)
        # MarkdownNoHTML stops HTML syntax but not the ![alt](src) syntax,
        # which still creates an <img> and lets a file:// src load a local
        # file. Stash those and render the raw text instead.
        image_re = re.compile(r'!\[([^\]]*)\]\(([^)\s]*)\)')
        placeholders = {}

        def _stash(match):
            # Use a plain-ASCII marker: NUL bytes are dropped by setMarkdown
            key = f'QCODEBLOCK{len(placeholders)}X'
            placeholders[key] = (match.group(1), match.group(2))
            return key

        text, _count = fenced_re.subn(_stash, markdown_text)
        text, _image_count = image_re.subn(lambda match: match.group(0).replace('![', '!\\['), text)

        doc = QTextDocument()
        # MarkdownNoHTML: inline HTML in the answer must not be parsed. Without
        # it a placeholder like <jobid> is swallowed by setMarkdown and an
        # <img src="file:///..."> from the model would be loaded.
        doc.setMarkdown(text, QTextDocument.MarkdownFeature(
            QTextDocument.MarkdownDialectGitHub | QTextDocument.MarkdownNoHTML))

        html_out = doc.toHtml()
        body_start = html_out.find('<body')

        if body_start >= 0:
            html_out = html_out[html_out.find('>', body_start) + 1:html_out.rfind('</body>')]

        for key, (lang, code) in placeholders.items():
            escaped = html.escape(code.rstrip('\n'))
            pre = (
                f'<table width="100%" cellspacing="0" cellpadding="0" style="background-color:{self._code_block_bg}; '
                f'border:1px solid {self._code_block_border}; border-radius:6px; margin-top:6px; margin-bottom:6px;"><tr><td style="padding:8px 10px;">'
                f'<pre style="color:{self._code_block_text}; font-family:\'JetBrains Mono\', Consolas, monospace; font-size:12px;">{escaped}</pre>'
                f'</td></tr></table>'
            )
            # The marker may end up wrapped in <p>..</p>; strip that wrapper so
            # the <table> is a block of its own
            html_out = html_out.replace(f'<p>{key}</p>', pre)
            html_out = html_out.replace(key, pre)

        # Wrap so every block inherits the welcome page's 13px size and a
        # comfortable line height
        return f'<div style="font-size:13px; line-height:150%;">{html_out}</div>'

    def _rerender_current_block_as_markdown(self):
        """Replace the streamed plain text of the current AI block with its
        Markdown rendering (called once the answer is final)."""
        text = ''.join(getattr(self, '_ai_streamed_text', []))

        if not text.strip() or not hasattr(self, '_ai_msg_cell') or not self._ai_msg_cell:
            return

        # Clear the cell, then insert the rendered HTML at its start
        cell = self._ai_msg_cell
        start = cell.firstCursorPosition().position()
        end = cell.lastCursorPosition().position()

        cursor = self.ai_tab_chat_text.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, cursor.KeepAnchor)
        cursor.removeSelectedText()

        cursor.setPosition(start)
        rendered = self._markdown_to_html(text)

        # insertHtml appends after the current block; the empty cell block is
        # reused, so the table structure stays intact
        cursor.insertHtml(rendered)
        self.ai_tab_chat_text.setTextCursor(cursor)

    def ai_tab_on_finished(self):
        """Called when AI response is complete."""
        if getattr(self, '_ai_chat_cleared', False):
            return

        self._set_busy_state(False)

        if hasattr(self, '_ai_thinking_timer'):
            self._ai_thinking_timer.stop()

        # Re-render the final answer as Markdown first: the flush below relies
        # on block positions, and it must run on the final layout
        if not getattr(self, '_ai_turn_had_error', False):
            self._rerender_current_block_as_markdown()

        # The final answer is in: flush the intermediate blocks (reasoning
        # streamed between tool calls) so only the final block remains
        self._ai_tab_flush_intermediate_blocks()

        # Thinking happened before the answer: put its toggle above, and keep
        # the sources note below
        if not getattr(self, '_ai_turn_had_error', False):
            self._ai_render_trace_toggle()

        skills = self._ai_sources.get('skills', []) if self._ai_sources else []
        self._ai_render_sources(skills)

        # Append total elapsed time
        if hasattr(self, '_ai_send_time') and self._ai_send_time:
            elapsed = time.time() - self._ai_send_time
            time_text = f'耗时 {elapsed:.1f}s'

            # Always append LLM performance metrics
            if self.ai_thread and hasattr(self.ai_thread, '_timing_stats'):
                stats = self.ai_thread._timing_stats
                first_token_max = stats.get('llm_first_token_max', 0)
                output_tokens = stats.get('output_tokens', 0)

                first_token_slow = first_token_max > 10

                if first_token_slow:
                    first_token_html = f'<span style="color: #CC0000;">最慢首token {first_token_max:.1f}s [慢]</span>'
                else:
                    first_token_html = f'最慢首token {first_token_max:.1f}s'

                tpm_html = ''

                if output_tokens > 0:
                    generation_time = stats.get('llm_generation_total', 0)
                    tpm = (generation_time / output_tokens) * 1000 if generation_time > 0 else 0

                    if tpm > 100:
                        tpm_html = f'<span style="color: #CC0000;">平均生成 {tpm:.0f}ms/token [慢]</span>'
                    else:
                        tpm_html = f'平均生成 {tpm:.0f}ms/token'

                if tpm_html:
                    time_text += f'（{first_token_html}，{tpm_html}）'
                else:
                    time_text += f'（{first_token_html}）'

            cursor = self.ai_tab_chat_text.textCursor()
            cursor.movePosition(cursor.End)
            cursor.insertBlock(QTextBlockFormat())
            cursor.insertHtml(f'<span style="color:{self._ai_muted_color()}; font-size:11px;">{time_text}</span>')
            self.ai_tab_chat_text.setTextCursor(cursor)

        # Add a blank separator line
        cursor = self.ai_tab_chat_text.textCursor()
        cursor.movePosition(cursor.End)
        cursor.insertBlock(QTextBlockFormat())
        self.ai_tab_chat_text.setTextCursor(cursor)
        self.ai_tab_chat_text.ensureCursorVisible()

    def ai_tab_on_error(self, error_msg, is_abort=False):
        """Show error in chat.

        is_abort marks a user-requested stop: it is rendered neutrally
        instead of as a red failure, and the streamed blocks are flushed so
        the partial answer is tidied rather than kept as error evidence.
        """
        if getattr(self, '_ai_chat_cleared', False):
            return

        self._set_busy_state(False)

        # Flag the turn as failed: its streamed blocks stay as troubleshooting
        # evidence instead of being flushed by the trailing on_finished
        self._ai_turn_had_error = not is_abort
        self._ai_tab_remove_thinking()

        if hasattr(self, '_ai_thinking_timer'):
            self._ai_thinking_timer.stop()

        cursor = self.ai_tab_chat_text.textCursor()
        cursor.movePosition(cursor.End)

        block_fmt = QTextBlockFormat()
        block_fmt.setLeftMargin(4)
        block_fmt.setRightMargin(4)
        block_fmt.setTopMargin(4)
        block_fmt.setBottomMargin(4)

        char_fmt = QTextCharFormat()

        if is_abort:
            char_fmt.setForeground(QColor(self._ai_muted_color()))
            char_fmt.setFontItalic(True)
        else:
            block_fmt.setBackground(QColor('#F8D7DA'))
            char_fmt.setForeground(QColor('#721C24'))
            char_fmt.setFontWeight(QFont.Bold)

        cursor.insertBlock(block_fmt)
        cursor.insertText(error_msg if is_abort else 'Error: ', char_fmt)

        if not is_abort:
            char_fmt.setFontWeight(QFont.Normal)
            cursor.insertText(error_msg, char_fmt)

        self.ai_tab_chat_text.setTextCursor(cursor)

    def ai_tab_clear_chat(self):
        """Clear chat history."""
        # Stop any running AI thread first. stop() only sets a flag; the thread
        # may be blocked inside an LLM API call for many seconds, so wait() can
        # time out. We must NEVER drop the last Python reference to a still-
        # running QThread (that raises "QThread: Destroyed while thread is
        # still running" and crashes the app), and its queued signals must not
        # fire into the cleared QTextEdit afterward
        self._release_ai_thread(clear_ui_state=True)
        self._set_busy_state(False)

        self.ai_tab_chat_text.clear()
        self.ai_messages = [{"role": "system", "content": common_ai.SYSTEM_PROMPT + f"\n\nCurrent user: {USER}"}]

        # clear() drops every document resource, including the avatar pixmaps
        # registered by _create_chat_avatars; re-register them or later bubbles
        # render broken images
        self._create_chat_avatars()

        if self.ai_configured:
            self.ai_tab_chat_text.setHtml(self._welcome_html())

    def _release_ai_thread(self, clear_ui_state=False):
        """Safely stop and release the running AI thread.

        If the thread stops within a short wait, drop the reference. If it is
        still running (blocked in an LLM API call), disconnect its signals so
        late emissions can't touch the UI, and park the reference on a pending
        list until the thread actually exits — only then is the QThread safe to
        destroy. This is used by Clear (clear_ui_state=True to also reset the
        streaming-cell state the animation writes into).
        """
        thread = getattr(self, 'ai_thread', None)

        if thread is None:
            if clear_ui_state:
                self._reset_ai_streaming_state()

            return

        if not thread.isRunning():
            self.ai_thread = None

            if clear_ui_state:
                self._reset_ai_streaming_state()

            return

        thread.stop()

        # Gave it a moment to notice the flag and exit between tool calls /
        # stream chunks. A full LLM call can take far longer, so don't block
        # the UI — handle the still-running case below
        if thread.wait(500):
            self.ai_thread = None

            if clear_ui_state:
                self._reset_ai_streaming_state()

            return

        # Still running (blocked in IO). Disconnect all signals so its queued
        # emissions can't reach slots that would write into the cleared chat
        # widget. (Queued events already posted before disconnect still run, so
        # the slots must also be defensive — see _reset_ai_streaming_state.)
        for sig in (thread.token_received, thread.tool_call_start,
                    thread.tool_call_result, thread.finished_signal,
                    thread.error_signal, thread.confirm_requested,
                    thread.status_signal, thread.sources_signal):
            try:
                sig.disconnect()
            except (TypeError, RuntimeError):
                pass

        # Park the reference until the thread truly exits; dropping it now
        # would destroy a running QThread and crash. Reclaim on finished
        if not hasattr(self, '_ai_pending_threads'):
            self._ai_pending_threads = []

        self._ai_pending_threads.append(thread)

        try:
            thread.finished_signal.connect(self._ai_reclaim_pending_thread)
        except (TypeError, RuntimeError):
            pass

        self.ai_thread = None

        if clear_ui_state:
            self._reset_ai_streaming_state()

    def _ai_reclaim_pending_thread(self):
        """Drop references to AI threads that have now finished (parked by
        _release_ai_thread when they wouldn't stop in time)."""
        pending = getattr(self, '_ai_pending_threads', None)

        if not pending:
            return

        self._ai_pending_threads = [t for t in pending if t.isRunning()]

    def _init_streaming_state(self):
        """Set the per-turn streaming state to its idle values.

        Called from build_ai_tab so the attributes exist before the first
        message, and from _reset_ai_streaming_state after a Clear.
        """
        self._ai_msg_cell = None
        self._ai_first_token = False
        self._ai_streamed_text = []
        self._ai_turn_start_pos = -1
        self._ai_last_block_start_pos = -1
        self._ai_turn_had_error = False
        self._ai_traces = {}

    def _reset_ai_streaming_state(self):
        """Reset the per-message streaming state used by the token/thinking
        animation, so late callbacks don't touch a cell we just cleared."""
        if hasattr(self, '_ai_thinking_timer'):
            self._ai_thinking_timer.stop()

        # Invalidate the old message-cell reference — the QTextTable it points
        # into was destroyed by chat_text.clear(), and reusing its cursor would
        # segfault. ai_tab_on_token falls back to the document cursor when this
        # is None
        self._ai_msg_cell = None
        self._ai_first_token = False
        self._ai_streamed_text = []

        # Queued signals already posted before the clear must not write into
        # the cleared chat; the next send resets this flag
        self._ai_chat_cleared = True
        self._ai_send_time = 0

        # Late on_finished callbacks from a cleared chat must not flush
        # stale positions into the new document
        self._ai_turn_start_pos = -1
        self._ai_last_block_start_pos = -1
        self._ai_traces = {}

    def ai_handle_confirm_request(self, command):
        """Show a themed dialog to confirm dangerous command execution.

        Uses a custom QDialog styled with the app QSS (theme.py palette) instead
        of QMessageBox.question, which renders as an unstyled native system
        dialog that clashes with the AntD-ish UI.
        """
        from gui import theme

        thread = self.ai_thread

        if thread is None or not thread.isRunning():
            return

        dialog = QDialog(self)
        dialog.setWindowTitle('AI 危险命令确认')
        dialog.setModal(True)

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        # Title row: warning icon (red dot) + title text
        title_row = QHBoxLayout()
        title_row.setSpacing(8)

        dot = QLabel('●')
        dot.setStyleSheet(f'color: {theme.STATUS_EXIT}; font-size: 16px;')
        title_row.addWidget(dot)

        title = QLabel('AI 请求执行以下命令')
        title.setStyleSheet(f'color: {theme.TEXT_PRIMARY}; font-size: {theme.FONT_SIZE + 1}px; font-weight: 600;')
        title_row.addWidget(title)

        title_row.addStretch()
        layout.addLayout(title_row)

        # Hint line
        hint = QLabel('该命令会改变集群状态，请确认是否允许执行：')
        hint.setStyleSheet(f'color: {theme.TEXT_SECONDARY}; font-size: {theme.FONT_SIZE}px;')
        layout.addWidget(hint)

        # Command display (monospace, in a bordered box)
        cmd_label = QLabel(command)
        cmd_label.setWordWrap(True)
        cmd_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cmd_label.setStyleSheet(
            f'background: {theme.BG_TABLE_ALT}; '
            f'border: 1px solid {theme.BORDER_STRONG}; '
            f'border-radius: 6px; '
            f'padding: 10px 12px; '
            f'color: {theme.TEXT_PRIMARY}; '
            f'font-family: "JetBrains Mono", "Consolas", "Courier New", monospace; '
            f'font-size: {theme.FONT_SIZE}px;'
        )
        layout.addWidget(cmd_label)

        # Button row: Reject (default) + Allow
        btn_row = QHBoxLayout()
        btn_row.addStretch()

        reject_btn = QPushButton('拒绝')
        reject_btn.setCursor(Qt.PointingHandCursor)
        reject_btn.setStyleSheet(
            f'QPushButton {{ background: {theme.BG_WHITE}; color: {theme.TEXT_REGULAR}; '
            f'border: 1px solid {theme.BORDER_STRONG}; border-radius: 5px; padding: 6px 18px; }}'
            f'QPushButton:hover {{ background: {theme.BG_TABLE_HOVER}; }}'
        )

        allow_btn = QPushButton('允许执行')
        allow_btn.setCursor(Qt.PointingHandCursor)
        allow_btn.setStyleSheet(
            f'QPushButton {{ background: {theme.STATUS_EXIT}; color: {theme.TEXT_INVERSE}; '
            f'border: none; border-radius: 5px; padding: 6px 18px; font-weight: 600; }}'
            f'QPushButton:hover {{ background: #B91C1C; }}'
        )

        btn_row.addWidget(reject_btn)
        btn_row.addSpacing(8)
        btn_row.addWidget(allow_btn)
        layout.addLayout(btn_row)

        def _reject():
            dialog.done(0)

        def _allow():
            dialog.done(1)

        reject_btn.clicked.connect(_reject)
        allow_btn.clicked.connect(_allow)

        thread.set_confirm_result(dialog.exec_() == 1)

    # ---- For AI TAB (end) ----

    def analyze_job(self, job_id):
        """Switch to ANALYZE/JOB, prefill the job id and start the analysis.

        Used by the LSF JOB page "Analyze" button, the JOBS Status column and
        the Function menu, replacing the old local check_issue_reason popup.
        Returns False when ANALYZE/JOB is not built (should not happen: the
        tab is built in __init__).
        """
        job_id = str(job_id or '').strip()
        view = self._analyze_views.get('job')

        if not job_id or view is None:
            return False

        self.main_tab.setCurrentWidget(self.analyze_tab)
        self.analyze_subtabs.setCurrentWidget(view['tab'])

        if view['input'] is not None:
            view['input'].setText(job_id)

        self._start_analyze('job')

        return True

    def _start_analyze(self, kind):
        """Trigger an analyze report of the given kind (job/user/queue/cluster).

        For kind in (job/user/queue), the input may contain multiple targets
        (space/comma separated); each target launches its own analyze thread
        concurrently.
        """
        if not self._check_lsf_ready():
            return

        if not self.ai_configured:
            QMessageBox.warning(self, 'Warning', 'AI is not configured. Cannot generate analyze report.')
            return

        cfg = _ANALYZE_TAB_CONFIG_DICT[kind]

        # Resolve the target (cluster from context, others from the sub-tab input)
        view = self._analyze_views.get(kind)

        if kind == 'cluster':
            targets = [self.context.cluster or 'unknown']
        else:
            raw = view['input'].text().strip() if view and view['input'] else ''

            # job/user/queue all support multiple targets (space/comma/newline
            # separated); each target launches its own analyze thread
            targets = [t.strip() for t in re.split(r'[\s,]+', raw) if t.strip()]

        if not any(targets):
            QMessageBox.warning(self, 'Warning', cfg.get('no_target', '请输入要分析的目标。'))
            return

        # Launch each target as its own analyze (concurrent for multiple jobs)
        for target in targets:
            if not target:
                continue

            key = (kind, target)
            thread = self._analyze_threads.get(key)

            # Guard against re-entry of the SAME target
            if thread is not None and thread.isRunning():
                QMessageBox.information(self, cfg['dialog'], f'目标 "{target}" 的分析报告正在生成中，请稍候 ...')
                continue

            self._launch_single_analyze(kind, target, cfg, view)

    def _job_status_suffix(self, target):
        """Quick bjobs query to get a job's status, return '_<STAT>' for the filename.

        For an array job "5822397[5]", bjobs prints JOBID as "5822397" (the
        parent id), NOT "5822397[5]" — so a naive fields[0]==target check fails.
        Match by the parent jobid, and if an index [N] is present prefer the
        row whose JOB_NAME ends with [N].
        """
        try:
            rc, out, err = common.run_command(f'bjobs {shlex.quote(str(target))} 2>/dev/null')
            lines = out.decode('utf-8', 'ignore').strip().split('\n') if out else []

            parent_id = re.sub(r'\[.*$', '', str(target))
            index_match = re.search(r'\[(\d+)\]', str(target))
            wanted_index = index_match.group(1) if index_match else None

            if len(lines) >= 2:
                chosen_fields = None

                for line in lines[1:]:
                    fields = line.split()

                    if len(fields) < 3 or fields[0] != parent_id:
                        continue

                    if wanted_index:
                        job_name = fields[6] if len(fields) >= 7 else ''

                        if job_name.endswith(f'[{wanted_index}]'):
                            chosen_fields = fields

                            break
                    elif chosen_fields is None:
                        chosen_fields = fields

                if chosen_fields is not None:
                    return f'_{chosen_fields[2]}'
        except Exception:
            pass

        return ''

    def _launch_single_analyze(self, kind, target, cfg, view):
        """Launch ONE analyze thread for a single target (job/user/queue/cluster).

        Thread/msgbox/canceled/start are tracked by (kind, target) so multiple
        jobs can run concurrently without clobbering each other's state.
        """
        # Output path: <ai_db_path>/ai_report/<owner>/<kind>/<target>[_<status>]_<timestamp>.html
        report_dir = common_ai.resolve_report_dir(kind, cluster=self.context.cluster or '')
        safe_target = re.sub(r'\[(\d+)\]', r'_\1', str(target))
        safe_target = re.sub(r'[^A-Za-z0-9._-]', '_', safe_target)
        safe_target = re.sub(r'_+', '_', safe_target).strip('_')

        name_suffix = self._job_status_suffix(target) if kind == 'job' else ''

        output_file = os.path.join(report_dir, f'{safe_target}{name_suffix}_' + datetime.datetime.now().strftime('%Y%m%d_%H%M%S') + '.html')

        lmstat_path = config_license.lmstat_path if hasattr(config_license, 'lmstat_path') else 'lmstat'
        lmstat_bsub_command = config_license.lmstat_bsub_command if hasattr(config_license, 'lmstat_bsub_command') else ''
        thread = common_ai.AnalyzeReportThread(
            report_type=kind,
            target=target,
            output_file=output_file,
            api_base_url=config_ai.ai_api_base_url,
            api_key=config_ai.ai_api_key,
            model_name=config_ai.ai_model_name,
            tool=self.context.tool,
            db_path=self.context.cluster_db_path,
            lmstat_path=lmstat_path,
            lmstat_bsub_command=lmstat_bsub_command,
            cluster=self.context.cluster,
            debug=False,
        )

        key = (kind, target)
        self._analyze_threads[key] = thread
        self._analyze_canceled[key] = False
        self._analyze_starts[key] = time.time()
        thread.finished_signal.connect(lambda out, k=kind, t=target: self._analyze_finished(k, t, out))
        thread.error_signal.connect(lambda msg, k=kind, t=target: self._analyze_error(k, t, msg))
        thread.start()

        # Switch to the sub-tab so the input/spinner is visible while running
        if HAS_WEBENGINE:
            self.main_tab.setCurrentWidget(self.analyze_tab)
            self.analyze_subtabs.setCurrentWidget(view['tab'])

        # Non-modal progress card with Cancel (one per target)
        msgbox = ProgressCardDialog(
            self, cfg['dialog'],
            cfg['working'].format(target=target) + '\n'
            '（耗时通常数十秒到数分钟，完成后会在 ANALYZE 页面展示报告）\n\n'
            '可点击 Cancel 中止本次分析。')
        msgbox.canceled.connect(lambda k=kind, t=target: self._analyze_cancel(k, t))
        self._analyze_msgboxes[key] = msgbox
        msgbox.show()

    def _analyze_close_msgbox(self, kind, target):
        """Close the analyze progress dialog for the given (kind, target) if any."""
        key = (kind, target)
        msgbox = self._analyze_msgboxes.get(key)

        if msgbox is not None:
            msgbox.close()
            self._analyze_msgboxes.pop(key, None)

    def _analyze_cancel(self, kind, target):
        """User canceled: stop the thread and suppress the pending result."""
        key = (kind, target)
        self._analyze_canceled[key] = True

        thread = self._analyze_threads.get(key)

        if thread is not None:
            thread.stop()

        self._analyze_close_msgbox(kind, target)

    def _analyze_finished(self, kind, target, output_file):
        """Called when an analyze report generation is complete."""
        key = (kind, target)
        self._analyze_close_msgbox(kind, target)

        if self._analyze_canceled.get(key, False):
            # Cleanup tracking state; don't show a result
            self._analyze_threads.pop(key, None)
            self._analyze_canceled.pop(key, None)
            self._analyze_starts.pop(key, None)

            return

        cfg = _ANALYZE_TAB_CONFIG_DICT[kind]

        # Refresh the ANALYZE tab history list so the new report appears; inline
        # mode auto-selects row 0 and renders it in the QWebEngineView
        self.load_analyze_reports()

        if HAS_WEBENGINE:
            self.main_tab.setCurrentWidget(self.analyze_tab)
            self.analyze_subtabs.setCurrentWidget(self._analyze_views[kind]['tab'])
            elapsed = time.time() - self._analyze_starts.get(key, time.time())
            text = cfg['done_prefix'] + f'，报告已在 ANALYZE 页面展示。\n\n耗时：{elapsed:.1f} 秒\n\n报告路径：\n{output_file}'
            QMessageBox.information(self, cfg['dialog'], text)
        else:
            # Fallback: open in external browser
            opened = self._open_in_browser(output_file)

            if opened:
                text = cfg['done_prefix'] + f'，报告已在浏览器中打开。\n\n报告路径：\n{output_file}'
            else:
                text = cfg['done_prefix'] + f'，但无法自动打开浏览器，请手动打开：\n\n{output_file}'

            QMessageBox.information(self, cfg['dialog'], text)

        # Cleanup tracking state for this (kind, target)
        self._analyze_threads.pop(key, None)
        self._analyze_canceled.pop(key, None)
        self._analyze_starts.pop(key, None)

    @staticmethod
    def _open_in_browser(output_file):
        """Open a local HTML report in the system browser. Returns True on success.

        The bmonitor launcher prepends $LSFMONITOR_INSTALL_PATH/lib (which ships
        a custom libsqlite3.so.0) to LD_LIBRARY_PATH. A browser spawned by this
        process inherits that and loads the wrong libsqlite3, dying silently with
        no window and no error. So spawn the browser with that lib dir stripped
        from LD_LIBRARY_PATH, via subprocess (QDesktopServices/webbrowser can't
        take a custom env).
        """
        import shutil
        import subprocess

        url = QUrl.fromLocalFile(output_file).toString()

        env = os.environ.copy()
        install_lib = os.path.join(os.environ.get('LSFMONITOR_INSTALL_PATH', ''), 'lib')
        ld_path = env.get('LD_LIBRARY_PATH', '')

        if ld_path and install_lib:
            kept = [p for p in ld_path.split(':') if p and os.path.normpath(p) != os.path.normpath(install_lib)]

            if kept:
                env['LD_LIBRARY_PATH'] = ':'.join(kept)
            else:
                env.pop('LD_LIBRARY_PATH', None)

        candidates = []
        xdg_open = shutil.which('xdg-open')

        if xdg_open:
            candidates.append([xdg_open, url])

        for browser in (os.environ.get('BROWSER'), 'firefox', 'google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
            if browser:
                browser_path = shutil.which(browser)

                if browser_path:
                    candidates.append([browser_path, url])

        for command in candidates:
            try:
                subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return True
            except Exception:
                continue

        return False

    def _analyze_error(self, kind, target, error_msg):
        """Called when an analyze report generation fails."""
        key = (kind, target)
        self._analyze_close_msgbox(kind, target)

        if self._analyze_canceled.get(key, False):
            self._analyze_threads.pop(key, None)
            self._analyze_canceled.pop(key, None)
            self._analyze_starts.pop(key, None)

            return

        QMessageBox.warning(self, 'Error', f'Failed to generate {kind} analyze report for "{target}":\n{error_msg}')

        # Cleanup tracking state for this (kind, target)
        self._analyze_threads.pop(key, None)
        self._analyze_canceled.pop(key, None)
        self._analyze_starts.pop(key, None)


class AiInputBox(QTextEdit):
    """
    Multi-line input box for AI tab.
    Enter sends message, Shift+Enter inserts newline.
    Height grows with content from min_h up to max_h, then scrolls.
    """
    send_requested = pyqtSignal()

    MIN_HEIGHT = 54
    MAX_HEIGHT = 180

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.MIN_HEIGHT)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.textChanged.connect(self._adjust_height)

    def _adjust_height(self):
        # Document height + frame; the scrollbar only appears once max_h is hit
        margins = self.contentsMargins()
        doc_height = int(self.document().size().height()) + margins.top() + margins.bottom() + 8
        self.setFixedHeight(max(self.MIN_HEIGHT, min(doc_height, self.MAX_HEIGHT)))

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
            self.send_requested.emit()
        else:
            super().keyPressEvent(event)
