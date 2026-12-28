# -*- coding: utf-8 -*-
################################
# File Name   : test_loading_card.py
# Author      : liyanqing.1987
# Created On  : 2026-11-27
# Description : Shared "loading card" style: the in-process widgets
#               (build_loading_card / LoadingOverlay / ProgressCardDialog),
#               the ShowMessage CLI-argument construction (--kind/--icon) and
#               tools/message.py's argument parser.
################################

import os
import sys
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtWidgets import QApplication, QLabel, QProgressBar, QPushButton

_APP = QApplication.instance() or QApplication([])


class BuildLoadingCardTests(unittest.TestCase):
    def test_loading_card_has_spinner_and_busy_bar(self):
        from gui.loading_card import build_loading_card

        card = build_loading_card('正在加载数据', '读取中…')
        bars = card.findChildren(QProgressBar)
        self.assertEqual(len(bars), 1)
        self.assertEqual((bars[0].minimum(), bars[0].maximum()), (0, 0))
        self.assertFalse(bars[0].isTextVisible())

        texts = [label.text() for label in card.findChildren(QLabel)]
        self.assertIn('⏳', texts)
        self.assertIn('正在加载数据', texts)
        self.assertIn('读取中…', texts)

    def test_result_card_has_no_busy_bar(self):
        from gui.loading_card import build_loading_card

        for icon, glyph in (('ok', '✓'), ('fail', '✕'), ('info', 'ℹ')):
            card = build_loading_card('done', 'body', icon=icon)
            self.assertEqual(len(card.findChildren(QProgressBar)), 0)
            self.assertIn(glyph, [label.text() for label in card.findChildren(QLabel)])


class LoadingOverlayTests(unittest.TestCase):
    def test_overlay_fills_parent_and_toggles(self):
        from PyQt5.QtWidgets import QWidget

        from gui.loading_card import LoadingOverlay

        parent = QWidget()
        parent.resize(800, 600)
        overlay = LoadingOverlay(parent, '正在加载', '稍候')
        self.assertFalse(overlay.isVisible())
        overlay.resize_to_parent()
        self.assertEqual(overlay.geometry().getRect(), (0, 0, 800, 600))
        parent.resize(640, 480)
        overlay.resize_to_parent()
        self.assertEqual(overlay.geometry().getRect(), (0, 0, 640, 480))


class ProgressCardDialogTests(unittest.TestCase):
    def test_cancel_button_emits_canceled(self):
        from gui.loading_card import ProgressCardDialog

        dialog = ProgressCardDialog(None, 'Job Analyze', '正在分析…')
        hits = []
        dialog.canceled.connect(lambda: hits.append(1))

        cancel = [button for button in dialog.findChildren(QPushButton)
                  if button.text() == 'Cancel'][0]
        cancel.click()

        self.assertEqual(hits, [1])

    def test_escape_emits_canceled(self):
        """Esc must mean Cancel, as it did with the old QMessageBox(Cancel)."""
        from PyQt5.QtCore import QEvent, Qt
        from PyQt5.QtGui import QKeyEvent

        from gui.loading_card import ProgressCardDialog

        dialog = ProgressCardDialog(None, 'Job Analyze', '正在分析…')
        hits = []
        dialog.canceled.connect(lambda: hits.append(1))
        dialog.show()
        _APP.processEvents()

        QApplication.sendEvent(
            dialog, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        _APP.processEvents()

        self.assertEqual(hits, [1])
        self.assertFalse(dialog.isVisible())

    def test_programmatic_close_is_not_a_cancel(self):
        """close() when the task finishes must not be read as a user cancel."""
        from gui.loading_card import ProgressCardDialog

        dialog = ProgressCardDialog(None, 'Job Analyze', '正在分析…')
        hits = []
        dialog.canceled.connect(lambda: hits.append(1))
        dialog.show()
        _APP.processEvents()

        dialog.close()
        _APP.processEvents()

        self.assertEqual(hits, [])


class ShowMessageCommandTests(unittest.TestCase):
    def _command_for(self, **kwargs):
        from common import common_pyqt5

        captured = {}

        class FakeProc:
            def wait(self):
                return 0

        def fake_popen(command):
            captured['command'] = command
            return FakeProc()

        thread = common_pyqt5.ShowMessage('Info', 'msg', **kwargs)

        with mock.patch.object(common_pyqt5.subprocess, 'Popen', side_effect=fake_popen):
            with mock.patch.dict(os.environ, {'LSFMONITOR_INSTALL_PATH': '/x'}):
                thread.run()

        return captured['command']

    def test_default_is_loading_without_icon(self):
        command = self._command_for()
        self.assertIn('--kind', command)
        self.assertEqual(command[command.index('--kind') + 1], 'loading')
        self.assertNotIn('--icon', command)

    def test_result_icon_adds_icon_argument(self):
        command = self._command_for(persistent=True, kind='result', icon='ok')
        self.assertEqual(command[command.index('--kind') + 1], 'result')
        self.assertEqual(command[command.index('--icon') + 1], 'ok')
        self.assertIn('--no-autoclose', command)


class MessageParserTests(unittest.TestCase):
    def _parse(self, argv):
        import importlib.util

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'tools', 'message.py')
        spec = importlib.util.spec_from_file_location('message_under_test', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with mock.patch.object(sys, 'argv', ['message.py'] + argv):
            return module.read_args()

    def test_defaults_are_loading(self):
        (title, message, kind, icon, no_autoclose) = self._parse(['-m', 'hello'])
        self.assertEqual(kind, 'loading')
        self.assertEqual(icon, '')
        self.assertFalse(no_autoclose)

    def test_result_with_icon_and_no_autoclose(self):
        (title, message, kind, icon, no_autoclose) = self._parse(
            ['--kind', 'result', '--icon', 'fail', '-m', 'boom', '--no-autoclose'])
        self.assertEqual(kind, 'result')
        self.assertEqual(icon, 'fail')
        self.assertTrue(no_autoclose)


if __name__ == '__main__':
    unittest.main()
