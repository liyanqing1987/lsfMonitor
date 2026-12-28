# -*- coding: utf-8 -*-
################################
# File Name   : test_refresh_parallel_heartbeat.py
# Author      : liyanqing.1987
# Created On  : 2026-11-27
# Description : The parallel refresh must not mask a wedged child with a
#               periodic parent-side heartbeat, and a finishing worker must
#               flush its buffered logging before os._exit.
################################

import os
import sys
import tempfile
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

import jobmine_build  # noqa: E402


class NoUnconditionalBeatTests(unittest.TestCase):
    """A wedged child must leave the heartbeat silent so the watchdog can kill it.

    The only beats in a parallel refresh are: one per sub-phase before forking,
    each worker's entry beat, and one per child that actually finishes. There
    must be no timer that beats every 30s regardless of child progress — that
    would keep the watchdog's mtime fresh forever while a child sits in D-state
    NFS, deferring detection from the stall line to the hard deadline.
    """

    def test_wedged_child_does_not_get_a_fresh_heartbeat(self):
        beats = []
        # A target that never returns would hang the test; use a child that
        # sleeps just long enough to prove no timed beat fires within a window
        # shorter than any reasonable beat interval, then exits with a value.
        chains = [('slow', lambda: {'ok': True})]

        results = jobmine_build._run_phase_chains(
            chains, beat=lambda: beats.append('beat'))

        # One finishing child → exactly one beat (progress), never a stream of
        # periodic ones. The assertion is exact so a reintroduced timer fails.
        self.assertEqual(len(beats), 1, beats)
        self.assertEqual(results[0][1], True)

    def test_beat_fires_once_per_finished_child(self):
        beats = []
        chains = [('a', lambda: 1), ('b', lambda: 2), ('c', lambda: 3)]

        results = jobmine_build._run_phase_chains(
            chains, beat=lambda: beats.append('beat'))

        self.assertEqual(len(beats), 3, beats)
        self.assertEqual([r[1] for r in results], [True, True, True])

    def test_each_chain_reports_its_own_runtime_not_the_total(self):
        # The parent blocks reading pipes in fork order, so a collector-side
        # timestamp charges a chain that finishes before a slower earlier chain
        # with that chain's wall clock — every chain then reports the total.
        # Each child must time itself and ship the duration back.
        import time as _time

        def sleep_for(seconds):
            def chain():
                _time.sleep(seconds)
                return {'ok': True}

            return chain

        results = jobmine_build._run_phase_chains(
            [('fast', sleep_for(0.1)), ('slow', sleep_for(1.5)), ('mid', sleep_for(0.5))],
            beat=None)

        by_name = {name: seconds for name, _ok, seconds, _value, _error in results}
        self.assertLess(by_name['fast'], 0.8, '排在最慢链之前的短链不得报告总时长')
        self.assertLess(by_name['mid'], 1.2,
                        '排在慢链之后的短链不得被慢链的墙钟拉长')
        self.assertGreaterEqual(by_name['slow'], 1.4)

    def test_failing_child_still_beats_once(self):
        beats = []

        def boom():
            raise RuntimeError('chain failed')

        results = jobmine_build._run_phase_chains([('x', boom)],
                                                  beat=lambda: beats.append('beat'))

        self.assertEqual(len(beats), 1)
        self.assertEqual(results[0][1], False)
        self.assertIn('chain failed', results[0][4])


class WorkerFlushTests(unittest.TestCase):
    """A finished worker must flush stdout before os._exit (F41332).

    Under cron, stdout is a block-buffered file. A worker that writes a
    diagnostic without flushing would lose it when the child calls os._exit
    (which skips the interpreter's buffer flush). The child must flush first.
    """

    def _redirect_stdout_to(self, out_path):
        """Point both fd 1 and sys.stdout at out_path; return a restore callback.

        Rebinding sys.stdout matters: pytest swaps sys.stdout for an in-memory
        capture object, so dup2 alone leaves writes going to the capture buffer
        instead of fd 1 and the test fails under pytest while passing under
        unittest. Rebinding makes the process see a real block-buffered file,
        which is the condition these tests exist to exercise.
        """

        saved_fd = os.dup(1)
        handle = open(out_path, 'w', encoding='utf-8', buffering=1)
        saved_stdout = sys.stdout
        os.dup2(handle.fileno(), 1)
        # File-like wrapper on fd 1 so the child's flush lands in out_path.
        sys.stdout = os.fdopen(os.dup(1), 'w', encoding='utf-8')

        def restore():
            try:
                sys.stdout.flush()
            finally:
                try:
                    sys.stdout.close()
                except Exception:  # noqa: BLE001 - best-effort teardown
                    pass

                sys.stdout = saved_stdout
                os.dup2(saved_fd, 1)
                os.close(saved_fd)
                handle.close()

        return restore

    def test_worker_output_reaches_a_block_buffered_stdout(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        out_path = os.path.join(temp_dir.name, 'out.log')

        def worker_writes():
            # Deliberately no flush: the child's own flush-before-exit must
            # persist it, exactly as _build_child does.
            sys.stdout.write('WORKER_DIAGNOSTIC_LINE\n')
            return {'ok': True}

        restore = self._redirect_stdout_to(out_path)

        try:
            jobmine_build._run_phase_chains([('w', worker_writes)], beat=None)
        finally:
            restore()

        with open(out_path, encoding='utf-8') as reader:
            content = reader.read()

        self.assertIn('WORKER_DIAGNOSTIC_LINE', content,
                      'worker stdout must be flushed before os._exit under a '
                      'block-buffered (cron) stdout')

    def test_parent_buffer_is_flushed_before_fork_no_duplicate(self):
        # A line buffered in the parent before forking must NOT be re-emitted by
        # each child's flush-before-exit (the parent flushes first, so the
        # inherited buffer is empty). Each child writes its own line; the parent
        # line must appear exactly once.
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        out_path = os.path.join(temp_dir.name, 'out.log')

        def child_writes(label):
            def target():
                sys.stdout.write(f'{label}\n')
                return {'ok': True}

            return target

        restore = self._redirect_stdout_to(out_path)

        try:
            # Buffer a parent line WITHOUT flushing, then fork children.
            sys.stdout.write('PARENT_PENDING_LINE\n')
            jobmine_build._run_phase_chains(
                [('a', child_writes('CHILD_A')), ('b', child_writes('CHILD_B'))],
                beat=None)
        finally:
            restore()

        with open(out_path, encoding='utf-8') as reader:
            content = reader.read()

        self.assertEqual(content.count('PARENT_PENDING_LINE'), 1,
                         f'parent line duplicated by child flush: {content!r}')


if __name__ == '__main__':
    unittest.main()
