# -*- coding: utf-8 -*-
################################
# File Name   : test_common_pyqt5.py
# Author      : liyanqing.1987
# Created On  : 2026-11-03
# Description : Hover-tooltip regression for NavigationToolbar2QT.
################################

import os
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import matplotlib  # noqa: E402

matplotlib.use('Agg')

import matplotlib.dates as mdates  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from common import common_pyqt5  # noqa: E402


class NavigationToolbarHoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _make_toolbar(self, line_specs):
        figure = Figure()
        axes = figure.add_subplot(111)

        for (x_list, y_list, label) in line_specs:
            axes.plot(x_list, y_list, label=label)

        figure.canvas.draw()

        return common_pyqt5.NavigationToolbar2QT(figure.canvas, None), axes

    def test_hover_beyond_shorter_line_shows_na(self):
        # Real shape: per-queue curves with their own date lists of different
        # lengths, hovered past the end of the shorter one
        toolbar, axes = self._make_toolbar([
            ([datetime(2026, 11, i + 1) for i in range(5)], [1, 2, 3, 4, 5], 'queueA'),
            ([datetime(2026, 11, 1), datetime(2026, 11, 2)], [7, 8], 'queueB'),
        ])

        xdata = mdates.date2num(datetime(2026, 11, 4))
        message = toolbar._mouse_event_to_message(SimpleNamespace(inaxes=axes, xdata=xdata))

        self.assertIn('queueA=4', message)
        self.assertIn('queueB=N/A', message)

    def test_hover_within_all_lines_unchanged(self):
        toolbar, axes = self._make_toolbar([
            ([datetime(2026, 11, 1), datetime(2026, 11, 2), datetime(2026, 11, 3)], [1, 2, 3], 'queueA'),
            ([datetime(2026, 11, 1), datetime(2026, 11, 2), datetime(2026, 11, 3)], [7, 8, 9], 'queueB'),
        ])

        xdata = mdates.date2num(datetime(2026, 11, 2))
        message = toolbar._mouse_event_to_message(SimpleNamespace(inaxes=axes, xdata=xdata))

        self.assertIn('queueA=2', message)
        self.assertIn('queueB=8', message)

    def test_bisection_two_points_picks_nearest(self):
        # A 2-point curve (e.g. a host with only two sampled days) hovered
        # between the points must snap to the NEAREST point — the len<=2
        # special case used to force the lower point even when hovering
        # exactly on the second point
        bisection = common_pyqt5.NavigationToolbar2QT.bisection

        self.assertEqual(bisection(9, [0, 10]), (10, 1))
        self.assertEqual(bisection(10, [0, 10]), (10, 1))
        self.assertEqual(bisection(1, [0, 10]), (0, 0))
        self.assertEqual(bisection(5, [0, 10]), (0, 0))


class MultiValueCompleterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _completer_with_line_edit(self):
        from PyQt5.QtWidgets import QLineEdit

        line_edit = QLineEdit()
        completer = common_pyqt5.MultiValueCompleter(['verdi', 'vmanager'])

        # Bind exactly the way production does (line.setCompleter): that wiring
        # is what establishes the "activated fires before QLineEdit replaces
        # the text" order _on_activated relies on. Calling _on_activated
        # directly would bypass the very assumption the fix depends on.
        line_edit.setCompleter(completer)

        return completer, line_edit

    def _activate(self, completer, item):
        completer.activated[str].emit(item)

        # _on_activated defers the setText to the next event-loop turn
        self.__class__.app.processEvents()

    def test_stale_prefix_not_restored_after_clear_and_retype(self):
        # Clearing the box and retyping a single value must not write an old
        # prefix back: type "pd group", clear, type "ver", activate "verdi" —
        # the final text must be "verdi", not "pd verdi".
        completer, line_edit = self._completer_with_line_edit()

        for text in ('pd group', '', 'ver'):
            line_edit.setText(text)

        self._activate(completer, 'verdi')

        self.assertEqual(line_edit.text(), 'verdi')

    def test_multi_value_prefix_still_restored(self):
        # The original design goal must keep working: typing "pd " and then
        # activating a suggestion keeps the "pd" prefix.
        completer, line_edit = self._completer_with_line_edit()

        line_edit.setText('pd ')
        self._activate(completer, 'verdi')

        self.assertEqual(line_edit.text(), 'pd verdi')

    def test_partial_segment_prefix_still_restored(self):
        # The common real interaction: type "pd ver", activate "verdi" → the
        # kept prefix is "pd", the half-typed segment is replaced.
        completer, line_edit = self._completer_with_line_edit()

        line_edit.setText('pd ver')
        self._activate(completer, 'verdi')

        self.assertEqual(line_edit.text(), 'pd verdi')


if __name__ == '__main__':
    unittest.main()
