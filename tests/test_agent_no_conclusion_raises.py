# -*- coding: utf-8 -*-
################################
# File Name   : test_agent_no_conclusion_raises.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : _run_readonly_agent must raise when the tool-use loop
#               exhausted max_loops without producing any assistant text,
#               instead of returning an empty "success" (F4012).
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

_install_root = tempfile.mkdtemp(prefix='lsfmon_agent_raise_')
INSTALL_DIR, _, _ = make_install_tree(_install_root)
sys.path.insert(0, INSTALL_DIR)
os.environ['LSFMONITOR_INSTALL_PATH'] = INSTALL_DIR

from common import common_ai  # noqa: E402


class FakeThread:
    """Stands in for AiChatThread: loop exhausted, no text, no errors."""

    max_loops = 3
    messages = []


class NoConclusionRaisesTests(unittest.TestCase):
    def test_no_conclusion_raises_runtime_error(self):
        # The chat thread finished its loop without any assistant text and
        # without API errors: this is NOT a success and must raise, or the
        # AnalyzeReportThread renders "done" with only the data dashboard
        thread = FakeThread()
        errors = []

        class FakeErrorSignal:

            def connect(self, fn):
                errors.append(fn)

        def _noop(**_kwargs):
            return thread

        thread.run = lambda: None
        thread.error_signal = FakeErrorSignal()

        original = common_ai.AiChatThread
        common_ai.AiChatThread = _noop

        try:
            with self.assertRaises(RuntimeError) as ctx:
                common_ai._run_readonly_agent([{'role': 'user', 'content': 'q'}],
                                              'http://x', 'k', 'm')
        finally:
            common_ai.AiChatThread = original

        self.assertIn('did not produce a conclusion', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
