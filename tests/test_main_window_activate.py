# -*- coding: utf-8 -*-
################################
# File Name   : test_main_window_activate.py
# Author      : liyanqing.1987
# Created On  : 2026-11-23
# Description : A failing on_first_show() must not propagate out of
#               _activate_panel, which runs inside the currentRowChanged slot
#               where an unhandled exception aborts the whole process.
################################

import os
import sys
import tempfile
import unittest

import support

_TEMP_ROOT = tempfile.mkdtemp()
_INSTALL_DIR, _, _ = support.make_install_tree(_TEMP_ROOT)
_OLD_INSTALL_ENV = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = _INSTALL_DIR
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from gui.main_window import MainWindow  # noqa: E402


class ActivatePanelErrorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _window_with_broken_panel(self):
        window = MainWindow.__new__(MainWindow)
        window.panels = {}
        window._panel_activated = set()

        class BrokenPanel:
            def on_first_show(self):
                raise RuntimeError('transient activation failure')

        window.panels['broken'] = BrokenPanel()
        MainWindow._activate_panel(window, 'broken')

        return window

    def test_on_first_show_exception_does_not_propagate(self):
        # The exception must be caught here; if it propagates, the test errors
        # out the same way the Qt slot would abort the process.
        self._window_with_broken_panel()

    def test_failed_activation_stays_retryable(self):
        window = self._window_with_broken_panel()

        # First attempt failed: the marker must not be set, so a later
        # activation retries on_first_show instead of skipping it forever.
        # The marker lives on the panel instance, not on the window.
        self.assertIs(getattr(window.panels['broken'], '_panel_activated', False), False)


if __name__ == '__main__':
    unittest.main()
