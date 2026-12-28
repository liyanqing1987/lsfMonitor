# -*- coding: utf-8 -*-
################################
# File Name   : panel_base.py
# Author      : liyanqing.1987
# Created On  : 2026-08-24
# Description : Panel abstract base. Each tool panel owns an inner QTabWidget
#               and registers menubar actions onto MainWindow. Supports lazy
#               construction of inner tabs and a one-time on_first_show
################################

from PyQt5.QtWidgets import QWidget, QTabWidget, QGridLayout, QLabel
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor, QPalette
from common import common, common_pyqt5
from gui.theme import PRIMARY_LIGHT


class PanelBase(QWidget):
    """Base class for tool panels embedded in the unified MainWindow.

    Subclasses register heavy tabs via _register_lazy_tab so gen_*_tab() runs
    only when the user first clicks that tab."""

    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        self._panel_activated = False
        self._lazy_inner_tabs = {}
        self._inner_tabs_built = set()

        self.main_tab = QTabWidget(self)
        # BoldAwareTabBar sizes tabs to their bold (selected) width so the
        # font-weight:600 selected label isn't clipped
        _main_tab_bar = common_pyqt5.BoldAwareTabBar()
        _main_tab_bar.setExpanding(True)
        self.main_tab.setTabBar(_main_tab_bar)
        # objectName so QSS targets panel-level styling without leaking into
        # nested QTabWidgets; fill the tab-strip area with PRIMARY_LIGHT
        self.main_tab.setObjectName('mainTab')
        self.main_tab.setAutoFillBackground(True)
        _main_palette = self.main_tab.palette()
        _main_palette.setColor(QPalette.Window, QColor(PRIMARY_LIGHT))
        self.main_tab.setPalette(_main_palette)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.main_tab)
        self.main_tab.currentChanged.connect(self._on_inner_tab_changed)

    def _make_empty_hint(self, layout, row, col, row_span=1, col_span=1, message=''):
        """Create a mouse-transparent empty-state hint label in a grid cell,
        overlaying the data widget. Caller hides it via hide_empty_hint."""
        hint = QLabel(message)
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        hint.setStyleSheet('QLabel { color: #888; font-size: 14px; background: transparent; }')
        hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(hint, row, col, row_span, col_span)

        return hint

    def hide_empty_hint(self, hint):
        """Hide an empty-state hint created by _make_empty_hint."""
        if hint is not None:
            hint.hide()

    def _register_lazy_tab(self, tab_widget, build_callable):
        """Register an inner tab to be built lazily on first activation."""
        self._lazy_inner_tabs[tab_widget] = build_callable

    def _ensure_inner_tab_built(self, tab_widget):
        """Force-build a lazy tab if not built yet. Call before accessing its
        widgets from outside the currentChanged slot.

        The builder runs inside Qt slots (currentChanged / switch_tab), where
        an unhandled exception aborts the whole process — so a failing build
        must roll back the built marker (so a later activation can retry) and
        show an error message on the tab instead of propagating.
        """
        if tab_widget in self._lazy_inner_tabs and tab_widget not in self._inner_tabs_built:
            # Drop a previous attempt's leftover error label before retrying:
            # a successful retry would otherwise keep the stale message, and
            # repeated failures would stack labels (a partially-run builder
            # that already setLayout'ed keeps its layout; its widgets stay and
            # the retry adds on top — acceptable next to the old abort).
            for child in tab_widget.findChildren(QLabel):
                if child.objectName() == 'tab_build_error_label':
                    child.deleteLater()

            self._inner_tabs_built.add(tab_widget)

            try:
                self._lazy_inner_tabs[tab_widget]()
            except Exception as error:
                self._inner_tabs_built.discard(tab_widget)
                common.bprint(f'Failed on building inner tab: {error}',
                              date_format='%Y-%m-%d %H:%M:%S', level='Error')

                label = QLabel(f'Failed to build this tab: {error}')
                label.setObjectName('tab_build_error_label')

                layout = tab_widget.layout()

                if layout is not None:
                    layout.addWidget(label)
                else:
                    label.setParent(tab_widget)
                    label.show()

    def _on_inner_tab_changed(self, index):
        """Slot connected to main_tab.currentChanged; triggers lazy build."""
        if index < 0 or index >= self.main_tab.count():
            return

        w = self.main_tab.widget(index)
        self._ensure_inner_tab_built(w)

    def on_first_show(self):
        """Called once by MainWindow when the panel is first shown."""
        return

    def register_menubar_actions(self, menubar, shared_menus=None):
        """Register this panel's actions onto the host menubar. Override if needed."""
        return

    def switch_tab(self, tab_name):
        """Switch to an inner tab by name (case-insensitive).

        Generic implementation matching main_tab tabText(); subclasses with
        conditional or aliased tabs (LICENSE admin tabs, LSF lazy tabs) keep
        their own override. Unknown names are ignored so a typo in --tab never
        raises.
        """
        if not tab_name:
            return

        wanted = str(tab_name).strip().upper()

        for index in range(self.main_tab.count()):
            if self.main_tab.tabText(index).strip().upper() != wanted:
                continue

            widget = self.main_tab.widget(index)
            # Lazy tabs are built on demand; no-op for eagerly built ones
            self._ensure_inner_tab_built(widget)
            self.main_tab.setCurrentWidget(widget)

            return

    def apply_entry_args(self, args):
        """Apply entry args shared by every panel: --tab selects the inner tab.

        Subclasses override this to pre-fill their filters; those must call
        super().apply_entry_args(args) to keep --tab working.
        """
        tab_name = getattr(args, 'tab', '') if args is not None else ''

        if tab_name:
            self.switch_tab(tab_name)

    def cleanup(self):
        """Stop background threads on exit. Override if the panel owns threads."""
        return

    @staticmethod
    def _apply_splitter_ratio(splitter, left_pct):
        """Set a QSplitter's left:right ratio (left_pct = left widget width %).

        setSizes takes pixel widths and needs a visible splitter; lazy-built
        tabs may not be visible yet, so poll until width > 0 then set.
        """
        splitter.setStretchFactor(0, left_pct)
        splitter.setStretchFactor(1, 100 - left_pct)

        def _set_sizes():
            if splitter.width() > 0:
                total = splitter.width()
                left = total * left_pct // 100
                splitter.setSizes([left, total - left])
            else:
                QTimer.singleShot(50, _set_sizes)

        QTimer.singleShot(0, _set_sizes)
