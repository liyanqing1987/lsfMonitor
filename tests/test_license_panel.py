# -*- coding: utf-8 -*-
################################
# File Name   : test_license_panel.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : CURVE summary must be computed after all license servers are
#               merged.
################################

import atexit
import os
import shutil
import sys
import tempfile
import unittest

from support import make_install_tree

_TEMP_ROOT = tempfile.mkdtemp()
atexit.register(shutil.rmtree, _TEMP_ROOT, True)
_INSTALL_DIR, _, _ = make_install_tree(_TEMP_ROOT)
_OLD_INSTALL_ENV = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = _INSTALL_DIR
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from gui.license_panel import LicensePanel  # noqa: E402

# Leave the process-wide env as we found it and drop the temp config modules,
# so other test modules (e.g. the GUI smoke test) load their own install tree.
if _OLD_INSTALL_ENV is None:
    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
else:
    os.environ['LSFMONITOR_INSTALL_PATH'] = _OLD_INSTALL_ENV

for _module_name in [name for name in sys.modules if name == 'config' or name.startswith('config.')]:
    sys.modules.pop(_module_name, None)


class CurveSummaryTests(unittest.TestCase):
    def test_summary_covers_every_sample(self):
        curve = {'F': {'cdslmd': {'sample_data': {'t1': {'issued': 10, 'in_use': 3},
                                                  't2': {'issued': 20, 'in_use': 5}},
                                  'summary': {}}}}

        result = LicensePanel.summarize_curve(curve)

        self.assertEqual(result['F']['cdslmd']['summary'],
                         {'avg_issued': 15.0, 'avg_in_use': 4.0, 'peak_in_use': 5})

    def test_uncounted_issued_is_preserved(self):
        curve = {'F': {'cdslmd': {'sample_data': {'t1': {'issued': 'Uncounted', 'in_use': 2}},
                                  'summary': {}}}}

        result = LicensePanel.summarize_curve(curve)

        self.assertEqual(result['F']['cdslmd']['summary']['avg_issued'], 'Uncounted')
        self.assertEqual(result['F']['cdslmd']['summary']['peak_in_use'], 2)


_QT_APP = None  # 保持引用，否则 QApplication 被 GC 后 QWidget 构造即 abort


def _ensure_qt_app():
    global _QT_APP
    from PyQt5.QtWidgets import QApplication

    _QT_APP = QApplication.instance() or QApplication([])

    return _QT_APP


class ExportWriteFailureTests(unittest.TestCase):
    """F10151: a CSV write failure inside the Export QAction must not abort
    the GUI — it must be caught and shown as a warning."""

    def test_export_table_catches_write_error(self):
        from unittest import mock

        from PyQt5.QtWidgets import QTableWidget, QTableWidgetItem

        _ensure_qt_app()
        panel = LicensePanel.__new__(LicensePanel)
        panel.license_tab_table_title_list = None

        table = QTableWidget(1, 2)
        table.setItem(0, 0, QTableWidgetItem('a'))
        table.setItem(0, 1, QTableWidgetItem('b'))

        write_calls = []

        def boom(*args, **kwargs):
            write_calls.append(True)
            raise PermissionError(13, 'Permission denied')

        with mock.patch('gui.license_panel.QFileDialog.getSaveFileName',
                        return_value=('/readonly/out.csv', 'CSV')), \
                mock.patch('gui.license_panel.common.write_csv', side_effect=boom), \
                mock.patch('gui.license_panel.QMessageBox.warning') as warning_mock:
            # Should NOT raise (would abort GUI in a real QAction slot)
            panel.export_table('server', table, ['F1', 'F2'])

        self.assertEqual(write_calls, [True], 'write_csv 应被调用一次')
        self.assertTrue(warning_mock.called, '写失败必须弹 warning 而非抛出')


if __name__ == '__main__':
    unittest.main()
