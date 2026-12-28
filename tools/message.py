# -*- coding: utf-8 -*-
################################
# File Name   : message.py
# Author      : liyanqing.1987
# Created On  : 2026-09-02
# Description : Standalone loading-prompt window, spawned as a subprocess so the
#               caller's GUI thread stays responsive while it blocks.
#               Renders the shared "loading card" look (white rounded card,
#               large glyph, bold title, hint line, indeterminate progress
#               bar) — kept self-contained so it stays a light, isolated
#               subprocess; the palette values mirror gui/theme.py.
################################

import os
import sys
import argparse
from PyQt5.QtWidgets import (QApplication, QWidget, QVBoxLayout, QFrame,
                             QLabel, QProgressBar)
from PyQt5.QtCore import Qt, QTimer

os.environ['PYTHONUNBUFFERED'] = '1'

# Design tokens in sync with gui/theme.py (kept as literals to avoid importing
# gui/* into this isolated subprocess)
TEXT_PRIMARY = '#0F172A'
TEXT_SECONDARY = '#4B5563'
PRIMARY = '#60A5FA'          # soft sky blue, matches the main window's light-blue tone
BORDER = '#DCE3ED'
BG_PAGE = '#F1F5F9'
BG_WHITE = '#FFFFFF'
BG_TRACK = '#E2E8F0'
STATUS_RUN = '#16A34A'
STATUS_EXIT = '#DC2626'
FONT_FAMILY = '"PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Helvetica Neue", Arial, sans-serif'

# Titles used only as a window-chrome placeholder carry no information; the
# real message is what matters, so they are hidden from the card body.
PLACEHOLDER_TITLES = {'', 'info'}

BAR_QSS = (
    f'QProgressBar {{ border: none; border-radius: 3px; background: {BG_TRACK}; }}'
    f'QProgressBar::chunk {{ background: {PRIMARY}; border-radius: 3px; }}')

# Glyph + color per result icon; loading uses the hourglass spinner.
ICON_GLYPH = {
    'ok': ('✓', STATUS_RUN),
    'fail': ('✕', STATUS_EXIT),
    'info': ('ℹ', PRIMARY),
}
SPINNER_GLYPH = ('⏳', PRIMARY)

# The hourglass glyph is drawn by the emoji font as a full, rounded shape
# instead of the thin outline most text fonts ship. Noto Emoji is the
# monochrome face, so the accent colour above still applies; a host without
# it falls back to whatever covers U+23F3. Kept in sync with loading_card.py.
SPINNER_FONT_QSS = ' font-family: "Noto Emoji", "Segoe UI Emoji", "Apple Color Emoji";'


def read_args():
    """Read in arguments."""
    parser = argparse.ArgumentParser(
        description="""
message — 加载提示弹窗工具

显示非阻塞的卡片式加载提示窗口（白色圆角卡 + 大图标 + 粗体标题 + 说明 + 不定长进度条），
5 秒后自动关闭，也可由调用方手动关闭。
仅供进度/加载提示使用；需要用户确认的警告/错误请使用 QMessageBox。

选项：
  --kind         loading（默认，spinner + 进度条）或 result（图标 + 文字，无进度条）
  --icon         result 图标：ok / fail / info
  --no-autoclose 保持显示，直到调用方关闭（用于耗时操作）
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument('-t', '--title',
                        nargs='+',
                        default=['Info', ],
                        help='指定消息标题，默认为 "Info"')
    parser.add_argument('-m', '--message',
                        required=True,
                        nargs='+',
                        help='必选参数，指定消息内容（文本）')
    parser.add_argument('--kind',
                        choices=['loading', 'result'],
                        default='loading',
                        help='提示类型：loading（默认）/ result')
    parser.add_argument('--icon',
                        choices=['', 'ok', 'fail', 'info'],
                        default='',
                        help='result 图标：ok / fail / info（loading 忽略）')
    parser.add_argument('--no-autoclose',
                        action='store_true',
                        default=False,
                        help='不自动关闭（5 秒后），保持显示直到调用方关闭')

    args = parser.parse_args()
    title_string = ' '.join(args.title)
    message_string = ' '.join(args.message)

    return title_string, message_string, args.kind, args.icon, args.no_autoclose


class MessageDialog(QWidget):
    """Loading/result card with a system title bar and centered content."""

    def __init__(self, title, message, kind='loading', icon='', no_autoclose=False):
        super().__init__()
        self.no_autoclose = no_autoclose

        # The window title bar shows the title; the card body only repeats it
        # when it is meaningful (e.g. a host name), never the "Info" placeholder.
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)

        is_result = (kind == 'result')
        show_title = title.strip().lower() not in PLACEHOLDER_TITLES

        # Dimmed page background with the white card floating on it, matching
        # the main window's "paper on a desk" layering.
        self.setStyleSheet(f'MessageDialog {{ background: {BG_PAGE}; }}')

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)

        card = QFrame(self)
        card.setStyleSheet(
            f'QFrame {{ background: {BG_WHITE};'
            f' border: 1px solid {BORDER}; border-radius: 12px; }}')
        card.setMinimumWidth(400)
        card.setMaximumWidth(520)

        inner = QVBoxLayout(card)
        inner.setContentsMargins(30, 26, 30, 26)
        inner.setSpacing(12)

        if is_result:
            (glyph, color) = ICON_GLYPH.get(icon, ICON_GLYPH['info'])
        else:
            (glyph, color) = SPINNER_GLYPH

        icon_label = QLabel(glyph, card)
        icon_label.setAlignment(Qt.AlignCenter)
        icon_label.setStyleSheet(
            f'color: {color}; font-size: 34px;'
            + ('' if is_result else SPINNER_FONT_QSS)
            + ' background: transparent; border: none;')
        inner.addWidget(icon_label)

        if show_title:
            title_label = QLabel(title, card)
            title_label.setAlignment(Qt.AlignCenter)
            title_label.setWordWrap(True)
            title_label.setStyleSheet(
                f'color: {TEXT_PRIMARY}; font-size: 16px; font-weight: 700;'
                f' font-family: {FONT_FAMILY}; background: transparent; border: none;')
            inner.addWidget(title_label)

            # With a real title the message reads as a secondary detail
            message_label = QLabel(message, card)
            message_label.setAlignment(Qt.AlignCenter)
            message_label.setWordWrap(True)
            message_label.setStyleSheet(
                f'color: {TEXT_SECONDARY}; font-size: 13px;'
                f' font-family: {FONT_FAMILY}; background: transparent; border: none;')
        else:
            # No title: promote the message to the primary line
            message_label = QLabel(message, card)
            message_label.setAlignment(Qt.AlignCenter)
            message_label.setWordWrap(True)
            message_label.setStyleSheet(
                f'color: {TEXT_PRIMARY}; font-size: 15px; font-weight: 600;'
                f' font-family: {FONT_FAMILY}; background: transparent; border: none;')

        inner.addWidget(message_label)

        # Loading variant only: the indeterminate busy bar
        if not is_result:
            bar = QProgressBar(card)
            bar.setRange(0, 0)
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setStyleSheet(BAR_QSS)
            inner.addWidget(bar)

        outer.addWidget(card)

        self.adjustSize()
        self._center()

        if not self.no_autoclose:
            QTimer.singleShot(5000, self.close)

    def _center(self):
        primary_screen = QApplication.primaryScreen()

        if primary_screen is None:
            return

        screen = primary_screen.geometry()
        x = (screen.width() - self.width()) // 2
        y = (screen.height() - self.height()) // 2
        self.move(x, y)


################
# Main Process #
################
def main():
    (title, message, kind, icon, no_autoclose) = read_args()
    app = QApplication(sys.argv)
    dialog = MessageDialog(title, message, kind=kind, icon=icon,
                           no_autoclose=no_autoclose)
    dialog.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
