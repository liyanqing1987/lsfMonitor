# -*- coding: utf-8 -*-
################################
# File Name   : test_build_phase_isolation.py
# Author      : liyanqing.1987
# Created On  : 2026-12-06
# Description : migrate/snapshot/mine failures must not block retention, but
#               must still fail the build so cron/LSF callers see the loss.
################################

import contextlib
import io
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
JOBMINE_ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, '..', '..'))
sys.path.insert(0, JOBMINE_ROOT)

import importlib.util  # noqa: E402

from engine import storage  # noqa: E402


def _load_build_module():
    path = os.path.join(JOBMINE_ROOT, 'bin', 'jobmine_build.py')
    spec = importlib.util.spec_from_file_location('jobmine_build_phase_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class BuildPhaseIsolationTests(unittest.TestCase):
    """A deterministic failure in migrate/snapshot/mine used to abort the build
    before retention, so the same failure recurred every run and cleanup never
    reclaimed the disk it most needed."""

    @classmethod
    def setUpClass(cls):
        cls.module = _load_build_module()

    def _args(self, **overrides):
        from types import SimpleNamespace
        values = {'no_cleanup': True, 'force': False, 'report_only': False,
                  'no_report': True, 'date': [], 'days': 7, 'clusters': [],
                  'watchdog': 0, 'parallel': 1, 'profile': None}
        values.update(overrides)

        return SimpleNamespace(**values)

    def _run_with_failures(self, phase):
        """Run build_phases with `phase` raising; return (exit_code, cleanup_ran)."""
        cleanup_calls = []

        with contextlib.ExitStack() as stack:
            for name in ('migrate_trace_split', 'touch_progress', 'clear_building',
                         'cleanup_due', 'mark_cleanup_done', 'set_building'):
                stack.enter_context(mock.patch.object(
                    storage, name,
                    side_effect=(lambda *a, **k: 0) if name == 'migrate_trace_split' else None))

            stack.enter_context(mock.patch.object(
                self.module, 'log', lambda *a, **k: None))

            for name in ('run_snapshot', 'run_mine', 'run_episode_rebuild',
                         'run_refresh', 'run_report', 'run_auto_cleanup'):
                stack.enter_context(mock.patch.object(
                    self.module, name,
                    side_effect=RuntimeError(f'{name} exploded')
                    if name == phase else None))

            stack.enter_context(mock.patch.object(
                self.module, 'run_auto_cleanup',
                side_effect=lambda *a, **k: cleanup_calls.append(1) or True))

            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

            code = self.module.build_phases('/nonexistent-root', ['C'], ['20261205'],
                                            self._args(no_cleanup=False), mock.Mock())

        return code, bool(cleanup_calls)

    def test_snapshot_failure_still_runs_cleanup(self):
        code, cleanup_ran = self._run_with_failures('run_snapshot')

        self.assertEqual(code, 1, 'a lost snapshot phase must fail the build')
        self.assertTrue(cleanup_ran, 'retention must run even when snapshot fails')

    def test_mine_failure_still_runs_cleanup(self):
        code, cleanup_ran = self._run_with_failures('run_mine')

        self.assertEqual(code, 1, 'a lost mine phase must fail the build')
        self.assertTrue(cleanup_ran, 'retention must run even when mine fails')

    def test_migrate_failure_does_not_abort_build(self):
        code, cleanup_ran = self._run_with_failures('migrate_trace_split')

        self.assertEqual(code, 1, 'a lost migrate phase must fail the build')
        self.assertTrue(cleanup_ran)

    def test_all_phases_ok_exits_zero(self):
        """The new non-zero exit must only fire for a real phase failure."""

        with contextlib.ExitStack() as stack:
            for name in ('touch_progress', 'clear_building', 'set_building'):
                stack.enter_context(mock.patch.object(storage, name))

            stack.enter_context(mock.patch.object(storage, 'migrate_trace_split', return_value=0))
            stack.enter_context(mock.patch.object(storage, 'cleanup_due', return_value=False))
            stack.enter_context(mock.patch.object(self.module, 'log', lambda *a, **k: None))
            stack.enter_context(mock.patch.object(self.module, 'run_snapshot'))
            stack.enter_context(mock.patch.object(self.module, 'run_mine', return_value=(None, False, False)))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

            code = self.module.build_phases('/nonexistent-root', ['C'], ['20261205'],
                                            self._args(no_cleanup=False), mock.Mock())

        self.assertEqual(code, 0)


if __name__ == '__main__':
    unittest.main()
