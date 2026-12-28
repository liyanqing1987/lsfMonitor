# -*- coding: utf-8 -*-
################################
# File Name   : test_run_panel_dimension_filter.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : RUN panel: Queue/Group mutual exclusion must not clear the
#               user's selection.
################################

import os
import unittest

os.environ.setdefault('LSFMONITOR_INSTALL_PATH',
                      os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from common import common_pyqt5  # noqa: E402
from gui import run_panel  # noqa: E402


def make_combo(text_list):
    combo = common_pyqt5.QComboCheckBox(enableFilter=False)

    for text in text_list:
        combo.addCheckBoxItem(text)

    return combo


def selected(combo):
    return {box.text() for box in combo.checkBoxList if box.isChecked()}


class PanelStub:
    pass


class DimensionFilterTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.panel = PanelStub()
        self.panel._dimension_reset_guard = False
        self.panel._dim_filter_timer = QTimer()
        self.panel.group_combo = make_combo(['ALL', 'g1', 'g2'])
        self.panel.queue_combo = make_combo(['ALL', 'q1', 'q2'])

        for name in ('_combo_has_non_all', '_reset_combo_to_all'):
            setattr(self.panel, name, getattr(run_panel.RunPanel, name))

        for name in ('_enforce_group_all', '_enforce_queue_all', '_enqueue_apply_dimension_filter'):
            setattr(self.panel, name, getattr(run_panel.RunPanel, name).__get__(self.panel))

        for combo, enforce in ((self.panel.group_combo, self.panel._enforce_queue_all),
                               (self.panel.queue_combo, self.panel._enforce_group_all)):
            combo.currentTextChanged.connect(enforce)
            combo.currentTextChanged.connect(self.panel._enqueue_apply_dimension_filter)

    def tick(self, combo, text):
        for box in combo.checkBoxList:
            if box.text() == text:
                box.setChecked(True)

        self.app.processEvents()

    def test_ticking_queue_keeps_queue_selection(self):
        self.tick(self.panel.group_combo, 'g1')
        self.tick(self.panel.group_combo, 'g2')
        self.tick(self.panel.queue_combo, 'q1')

        self.assertEqual(selected(self.panel.queue_combo), {'q1'})
        self.assertEqual(selected(self.panel.group_combo), {'ALL'})

    def test_ticking_group_keeps_group_selection(self):
        self.tick(self.panel.queue_combo, 'q1')
        self.tick(self.panel.group_combo, 'g1')

        self.assertEqual(selected(self.panel.group_combo), {'g1'})
        self.assertEqual(selected(self.panel.queue_combo), {'ALL'})

    def test_switching_back_to_all_works(self):
        self.tick(self.panel.group_combo, 'g1')
        self.tick(self.panel.group_combo, 'ALL')

        self.assertEqual(selected(self.panel.group_combo), {'ALL'})
        self.assertEqual(selected(self.panel.queue_combo), {'ALL'})


if __name__ == '__main__':
    unittest.main()
