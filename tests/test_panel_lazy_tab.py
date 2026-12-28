# -*- coding: utf-8 -*-
################################
# File Name   : test_panel_lazy_tab.py
# Author      : liyanqing.1987
# Created On  : 2026-11-22
# Description : Lazy inner-tab build failure must leave one visible error label,
#               and a successful retry must clear it.
################################

import os
import sys
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget  # noqa: E402

from gui.panel_base import PanelBase  # noqa: E402


class _Context:
    pass


class LazyTabErrorLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _panel_with_tab(self):
        panel = PanelBase(_Context())
        tab = QWidget()
        tab.setLayout(QVBoxLayout())
        panel.main_tab.addTab(tab, 'LAZY')

        return panel, tab

    def _error_labels(self, tab):
        return [child for child in tab.findChildren(QLabel)
                if child.objectName() == 'tab_build_error_label']

    def _flush_deletes(self):
        # deleteLater only destroys on a later event-loop turn
        self.app.processEvents()

        from PyQt5.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def test_successful_retry_clears_the_previous_error_label(self):
        panel, tab = self._panel_with_tab()
        state = {'fail': True}

        def build():
            if state['fail']:
                raise RuntimeError('transient build failure')

        panel._register_lazy_tab(tab, build)

        panel._ensure_inner_tab_built(tab)
        self.assertEqual(len(self._error_labels(tab)), 1)

        # The failing builder is retryable; this time it succeeds
        state['fail'] = False
        panel._ensure_inner_tab_built(tab)

        self._flush_deletes()

        self.assertEqual(self._error_labels(tab), [])
        self.assertIn(tab, panel._inner_tabs_built)

    def test_repeated_failures_do_not_stack_labels(self):
        panel, tab = self._panel_with_tab()

        def build():
            raise RuntimeError('always broken')

        panel._register_lazy_tab(tab, build)

        for _ in range(3):
            panel._ensure_inner_tab_built(tab)

        self._flush_deletes()

        self.assertEqual(len(self._error_labels(tab)), 1)


if __name__ == '__main__':
    unittest.main()
