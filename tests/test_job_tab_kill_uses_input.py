# -*- coding: utf-8 -*-
################################
# File Name   : test_job_tab_kill_uses_input.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : JOB tab Kill must target the jobid currently shown in the
#               input line, not the id cached by the last Check (F4001).
################################

import os
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)

sys.path.insert(0, TESTS_DIR)
sys.path.insert(0, REPO_ROOT)

from support import make_install_tree  # noqa: E402

_install_root = tempfile.mkdtemp(prefix='lsfmon_job_tab_kill_')
INSTALL_DIR, _, _ = make_install_tree(_install_root)
sys.path.insert(0, INSTALL_DIR)
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from PyQt5.QtWidgets import QApplication  # noqa: E402

from gui import lsf_panel  # noqa: E402

APP = QApplication.instance() or QApplication(sys.argv[:1])


class FakeLsfPanel:
    """Minimal stand-in for LsfPanel exposing only what Kill touches."""

    def __init__(self, checked_job, typed_job):
        self.job_tab_current_job = checked_job
        self.killed = []

        class Line:

            def __init__(self, text):
                self._text = text

            def text(self):
                return self._text

        self.job_tab_job_line = Line(typed_job)

    def kill_job(self, jobid=None):
        self.killed.append(jobid)

        if getattr(self, 'kill_rc', 0) == 0:
            return 0, 'Job <%s> is being terminated' % jobid

        return self.kill_rc, 'Job <%s>: Not found.' % jobid

    def gui_warning(self, message):
        self.warnings = getattr(self, 'warnings', []) + [message]

    def _schedule_job_kill_report(self, jobid, detail):
        self.reported.append(jobid)

    def refresh_job_after_kill(self, jobid, elapsed):
        self.refreshed.append(jobid)


class KillUsesInputLineTests(unittest.TestCase):
    def _make_panel(self, checked_job, typed_job, kill_rc=0):
        panel = FakeLsfPanel(checked_job, typed_job)
        panel.kill_rc = kill_rc
        panel.reported = []
        panel.refreshed = []
        # kill_job_on_job_tab pops a QMessageBox on a rejected bkill; stub it
        lsf_panel.QMessageBox.warning = staticmethod(lambda *args, **kwargs: None)

        return panel

    def test_kill_targets_typed_job_after_check_of_another(self):
        panel = self._make_panel('123', '456')
        lsf_panel.LsfPanel.kill_job_on_job_tab(panel)

        self.assertEqual(panel.killed, ['456'])

    def test_kill_without_prior_check_targets_typed_job(self):
        panel = self._make_panel('', '456')
        lsf_panel.LsfPanel.kill_job_on_job_tab(panel)

        self.assertEqual(panel.killed, ['456'])
        # The post-kill report/refresh guards compare against this cache;
        # it must be in sync after the kill
        self.assertEqual(panel.job_tab_current_job, '456')

    def test_kill_invalid_typed_job_is_rejected(self):
        panel = self._make_panel('123', 'rm -rf /')
        lsf_panel.LsfPanel.kill_job_on_job_tab(panel)

        self.assertEqual(panel.killed, [])
        self.assertTrue(panel.warnings)

    def test_rejected_kill_does_not_poll_or_report(self):
        # bkill REJECTED the id (bad jobid / no permission): polling bjobs
        # would end in "left bjobs" and render a bogus KILLED state that
        # contradicts the failure dialog - no refresh, no report
        panel = self._make_panel('123', '999999', kill_rc=255)
        lsf_panel.LsfPanel.kill_job_on_job_tab(panel)

        self.assertEqual(panel.killed, ['999999'])
        self.assertEqual(panel.reported, [])
        self.assertEqual(panel.refreshed, [])


if __name__ == '__main__':
    unittest.main()
