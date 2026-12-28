# -*- coding: utf-8 -*-
################################
# File Name   : loading_card.py
# Author      : liyanqing.1987
# Created On  : 2026-11-27
# Description : Shared "loading card" widgets: a white rounded card with a
#               large spinner glyph, a bold title, a hint line and an
#               indeterminate progress bar. Used by in-process overlays
#               (license panel, usage dashboard) and by the AI analyze
#               progress dialog so every busy prompt looks the same.
#               Kept to PyQt5 + gui.theme only (no matplotlib) so importing
#               it from a lightweight dialog stays cheap.
################################

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar,
                             QPushButton, QVBoxLayout)

from gui import theme

# Icon presets: loading shows a spinner glyph; result prompts show a
# check / cross / info glyph in the matching status color.
# Soft sky-blue accent matching the main window's light-blue tone (the theme's
# saturated PRIMARY reads too dark inside a modal card)
ACCENT = '#60A5FA'

_ICON_GLYPH = {
    'ok': ('✓', theme.STATUS_RUN),
    'fail': ('✕', theme.STATUS_EXIT),
    'info': ('ℹ', ACCENT),
}
_SPINNER_GLYPH = ('⏳', ACCENT)

# The hourglass glyph is drawn by the emoji font as a full, rounded shape
# instead of the thin outline most text fonts ship. Noto Emoji is the
# monochrome face, so the accent colour above still applies; a host without
# it falls back to whatever covers U+23F3.
SPINNER_FONT_QSS = ' font-family: "Noto Emoji", "Segoe UI Emoji", "Apple Color Emoji";'

# Titles used only as a window-chrome placeholder carry no information
PLACEHOLDER_TITLES = {'', 'info'}

# Match the main window's progress-bar styling (thin track + accent chunk)
BAR_QSS = (
    f'QProgressBar {{ border: none; border-radius: 3px; background: {theme.BG_DISABLED}; }}'
    f'QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}')


def _card_frame():
    """White rounded card frame shared by every variant."""
    card = QFrame()
    card.setStyleSheet(
        f'QFrame {{ background: {theme.BG_WHITE};'
        f' border: 1px solid {theme.BORDER}; border-radius: 12px; }}')

    return card


def build_loading_card(title, hint='', spinner=True, indeterminate=True, icon=''):
    """Build one loading/result card (returns the white QFrame).

    spinner / indeterminate: loading variant (hourglass + busy bar).
    icon: 'ok' / 'fail' / 'info' for a result variant (glyph + status color,
          no progress bar). When icon is set it wins over spinner.
    """
    card = _card_frame()
    card.setMinimumWidth(400)
    card.setMaximumWidth(520)

    inner = QVBoxLayout(card)
    inner.setContentsMargins(30, 26, 30, 26)
    inner.setSpacing(12)

    if icon:
        (glyph, color) = _ICON_GLYPH.get(icon, _ICON_GLYPH['info'])
        show_spinner = False
    elif spinner:
        (glyph, color) = _SPINNER_GLYPH
        show_spinner = True
    else:
        glyph = ''
        color = ACCENT
        show_spinner = False

    if glyph:
        icon_label = QLabel(glyph)
        icon_label.setAlignment(Qt.AlignCenter)
        icon_label.setStyleSheet(
            f'color: {color}; font-size: 34px;'
            + (SPINNER_FONT_QSS if show_spinner else '')
            + ' background: transparent; border: none;')
        inner.addWidget(icon_label)

    show_title = bool(title) and title.strip().lower() not in PLACEHOLDER_TITLES

    if show_title:
        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignCenter)
        title_label.setWordWrap(True)
        title_label.setStyleSheet(
            f'color: {theme.TEXT_PRIMARY}; font-size: {theme.FONT_SIZE + 3}px;'
            f' font-weight: 700; font-family: {theme.FONT_FAMILY};'
            ' background: transparent; border: none;')
        inner.addWidget(title_label)

    # With no real title the hint becomes the primary line (bigger/darker);
    # with a title it stays a secondary detail.
    if hint:
        hint_label = QLabel(hint)
        hint_label.setAlignment(Qt.AlignCenter)
        hint_label.setWordWrap(True)

        if show_title:
            hint_label.setStyleSheet(
                f'color: {theme.TEXT_SECONDARY}; font-size: {theme.FONT_SIZE}px;'
                f' font-family: {theme.FONT_FAMILY}; background: transparent; border: none;')
        else:
            hint_label.setStyleSheet(
                f'color: {theme.TEXT_PRIMARY}; font-size: {theme.FONT_SIZE + 2}px;'
                f' font-weight: 600; font-family: {theme.FONT_FAMILY};'
                ' background: transparent; border: none;')

        inner.addWidget(hint_label)

    if show_spinner and indeterminate:
        bar = QProgressBar()
        bar.setRange(0, 0)          # 0/0 = indeterminate busy bar
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(BAR_QSS)
        inner.addWidget(bar)

    return card


class LoadingOverlay(QFrame):
    """Full-parent translucent overlay holding a centered loading card.

    Covers the parent widget's whole area with a dimmed page background and
    floats the card in the middle, so "still loading" is unmistakable over
    empty tables. Call resize_to_parent() from the parent's resizeEvent.
    """

    def __init__(self, parent, title, hint='', icon=''):
        super().__init__(parent)
        self.setObjectName('loadingOverlay')
        self.setStyleSheet(
            'QFrame#loadingOverlay {'
            ' background: rgba(241, 245, 249, 235);'   # theme.BG_PAGE, dimmed
            f' border: 1px solid {theme.BORDER}; border-radius: 10px; }}')

        outer = QVBoxLayout(self)
        outer.setContentsMargins(40, 40, 40, 40)
        outer.addWidget(build_loading_card(title, hint, icon=icon), 0, Qt.AlignCenter)

        self.hide()

    def resize_to_parent(self):
        """Match the parent's full size (call on parent resize/show)."""
        parent = self.parentWidget()

        if parent is None:
            return

        self.setGeometry(0, 0, parent.width(), parent.height())
        self.raise_()


class ProgressCardDialog(QDialog):
    """Modal-ish progress card with a Cancel button.

    Drop-in for the QMessageBox progress dialogs: show()/close() keep working
    and the cancel path now emits ``canceled`` instead of buttonClicked.
    """

    canceled = pyqtSignal()

    def __init__(self, parent, title, message):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.setStyleSheet(f'QDialog {{ background: {theme.BG_PAGE}; }}')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)

        layout.addWidget(build_loading_card(title, message))

        button_row = QHBoxLayout()
        button_row.addStretch(1)

        cancel_button = QPushButton('Cancel')
        cancel_button.clicked.connect(self._on_cancel)
        button_row.addWidget(cancel_button)

        layout.addLayout(button_row)

    def keyPressEvent(self, event):
        """Esc cancels, matching the old QMessageBox(Cancel) behaviour.

        Not wired via self.rejected: Qt emits rejected() for a programmatic
        close() too, and callers close this dialog when the task finishes
        (_analyze_finished) — that must not be mistaken for a user cancel.
        """
        if event.key() == Qt.Key_Escape:
            self._on_cancel()

            return

        super().keyPressEvent(event)

    def _on_cancel(self):
        self.canceled.emit()
        self.close()
