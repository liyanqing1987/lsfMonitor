# -*- coding: utf-8 -*-
################################
# File Name   : test_snapshot_nfs.py
# Author      : liyanqing.1987
# Created On  : 2026-11-06
# Description : Snapshot NFS isolation: a stalled hard-mounted export must not
#               freeze the pass; each group runs in a child with a timeout;
#               per-row OSError (getsize/stat) must not abort the pass
################################

import os
import signal
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import profile, rootcause, snapshot  # noqa: E402

# The shipped vocabulary, loaded from the real config so a regression in
# profile.json (not just in code) fails this test.
_SHIPPED_PROFILE = profile.Profile.load(
    path=os.path.join(JOBMINE_ROOT, 'config', 'profile.json'))
PROFILE_PATTERNS = _SHIPPED_PROFILE.tool_error_patterns
PROFILE_GLOBS = _SHIPPED_PROFILE.snapshot_log_globs
PROFILE_TOKENS = _SHIPPED_PROFILE.snapshot_error_patterns


class _FakeEntry:
    """One os.scandir entry with a pinned name and type."""

    def __init__(self, path, name, is_file):
        self.path = path
        self.name = name
        self._is_file = is_file

    def is_dir(self, follow_symlinks=False):
        return not self._is_file

    def is_file(self, follow_symlinks=False):
        return self._is_file


class _FakeScan:
    """A context manager yielding the pinned entries, like os.scandir."""

    def __init__(self, entries):
        self._entries = list(entries)

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, *exc_info):
        return False


class _FailAfter:
    """An iterator that yields `count` entries then raises OSError.

    Models a readdir that dies part-way through: the listing is neither empty
    nor complete, which is exactly the case the caller must not mistake for a
    finished walk.
    """

    def __init__(self, entries, count):
        self._entries = list(entries)
        self._count = count

    def __iter__(self):
        for index, entry in enumerate(self._entries):
            if index >= self._count:
                raise OSError(5, 'Input/output error')

            yield entry


def make_profile(**overrides):
    """A minimal profile covering every attribute snapshot touches."""

    defaults = dict(session_markers=('flow.json.gz',),
                    max_snapshot_bytes=64 * 1024 * 1024,
                    snapshot_log_globs=[],
                    snapshot_find_depth=4,
                    snapshot_find_max_files=5,
                    snapshot_scan_files_per_level=50,
                    snapshot_scan_chunk_bytes=1024 * 1024,
                    snapshot_scan_full_bytes=8 * 1024 * 1024,
                    snapshot_error_patterns=[],
                    snapshot_cwd_timeout=60,
                    snapshot_skip_paths=[])

    defaults.update(overrides)

    return type('Profile', (), defaults)()


def make_store(base, jobs):
    """Create a sampling db (job table) plus the jobmine store skeleton.

    jobs: list of dicts with keys job, cwd, exit_code and optional job_info.
    """

    root = os.path.join(base, 'lsf')
    job_dir = os.path.join(root, 'C', 'job')
    os.makedirs(job_dir, exist_ok=True)
    db_path = os.path.join(job_dir, '20261105.db')

    columns = ('job', 'job_name', 'user', 'cwd', 'exit_code', 'job_info')
    connection = sqlite3.connect(db_path)

    try:
        connection.execute('CREATE TABLE job (' + ', '.join(columns) + ')')
        connection.executemany(
            f'INSERT INTO job ({", ".join(columns)}) VALUES (?, ?, ?, ?, ?, ?)',
            [(job['job'], 'run', job.get('user', 'tester'), job['cwd'],
              job['exit_code'], job.get('job_info') or '') for job in jobs])
        connection.commit()
    finally:
        connection.close()

    return root


def snapshot_rows(root):
    """Read (job, kind, dst_path, status) rows from the day trace database."""

    day_path = os.path.join(root, 'C', 'jobmine', 'trace', '20261105.db')
    connection = sqlite3.connect(day_path)

    try:
        return connection.execute(
            'SELECT job, kind, dst_path, status FROM snapshot ORDER BY job, kind').fetchall()
    finally:
        connection.close()


class SnapshotNfsIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def _workspace(self, jobs):
        root = make_store(self.temp_dir.name, jobs)

        for job in jobs:
            if job['cwd']:
                os.makedirs(job['cwd'], exist_ok=True)

        return root

    def test_failure_jobs_are_snapshotted_end_to_end(self):
        good_cwd = os.path.join(self.temp_dir.name, 'good')

        root = self._workspace([
            {'job': '111', 'cwd': good_cwd, 'exit_code': '1'},
            {'job': '222', 'cwd': good_cwd, 'exit_code': '0'},
        ])

        with open(os.path.join(good_cwd, 'run.log'), 'w', encoding='utf-8') as handle:
            handle.write('start\nError: sync failed at 0x1000\nend\n')

        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        rows = snapshot_rows(root)
        jobs = {row[0] for row in rows}

        self.assertEqual(jobs, {'111'})
        self.assertGreater(stats.get('ok', 0), 0)

        ok_rows = [row for row in rows if row[3] == 'ok']
        self.assertTrue(ok_rows)

        with open(ok_rows[0][2], encoding='utf-8') as handle:
            self.assertIn('sync failed', handle.read())

    def test_hung_cwd_group_times_out_and_pass_continues(self):
        good_cwd = os.path.join(self.temp_dir.name, 'good')
        hung_cwd = os.path.join(self.temp_dir.name, 'hung')

        root = self._workspace([
            {'job': '111', 'cwd': good_cwd, 'exit_code': '1'},
            {'job': '222', 'cwd': hung_cwd, 'exit_code': '1'},
        ])

        with open(os.path.join(good_cwd, 'run.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: real failure\n')

        real_find = snapshot.find_error_logs

        def hanging_find(cwd, profile, scan_cache, walk_state=None):
            # Simulate a stalled hard-mounted NFS export: the child blocks in
            # an IO call that never returns.
            if cwd == hung_cwd:
                time.sleep(30)

                return []

            return real_find(cwd, profile, scan_cache, walk_state)

        profile = make_profile(snapshot_cwd_timeout=1)
        started = time.time()

        with mock.patch.object(snapshot, 'find_error_logs', hanging_find):
            stats = snapshot.snapshot_cluster(root, 'C', '20261105', profile)

        elapsed = time.time() - started

        self.assertLess(elapsed, 20, 'a hung group must not block the pass')
        self.assertEqual(stats.get('timeout'), 1)
        self.assertGreater(stats.get('ok', 0), 0)

        # The healthy group is snapshotted; the hung group leaves no rows.
        jobs = {row[0] for row in snapshot_rows(root)}
        self.assertEqual(jobs, {'111'})

    def test_killed_child_costs_only_its_group(self):
        # A child killed before it can send (OOM killer / kill -9) hits EOF on
        # the pipe: it must cost only its own group like a timeout, not raise
        # EOFError and abort the whole pass.
        def killed_worker(conn, *args):
            os.kill(os.getpid(), signal.SIGKILL)

        applied = []

        with mock.patch.object(snapshot, '_cwd_group_worker', killed_worker):
            snapshot.run_cwd_groups(
                [('dead', [{'job': '1'}], {})], self.temp_dir.name,
                make_profile(), None, None, 5,
                lambda cwd, records, result: applied.append((cwd, result)))

        self.assertEqual(applied, [('dead', None)])

    def test_spawn_failure_costs_only_its_group(self):
        # Pipe()/Process.start() raise OSError when processes or fds run out
        # (EMFILE/EAGAIN on an NPROC-limited host): the failed spawn must cost
        # only its own group like a timeout, never abort the build (an aborting
        # build skips retention cleanup).
        applied = []

        # get_context('fork') returns a module-level singleton: the patched
        # Pipe must be restored or every later test in this module spawns no
        # worker at all.
        context = snapshot.multiprocessing.get_context('fork')
        real_pipe = context.Pipe

        def failing_pipe(duplex=False):
            raise OSError(11, 'Resource temporarily unavailable')

        context.Pipe = failing_pipe

        try:
            snapshot.run_cwd_groups(
                [('nospawn', [{'job': '1'}], {})], self.temp_dir.name,
                make_profile(), None, None, 5,
                lambda cwd, records, result: applied.append((cwd, result)))
        finally:
            context.Pipe = real_pipe

        self.assertEqual(applied, [('nospawn', None)])

    def test_non_utf8_log_name_costs_only_its_row(self):
        # A non-UTF-8 file name (GBK from Windows tooling) decodes to a
        # surrogate-escaped str that SQLite cannot bind: one odd name must
        # cost at most its own row, never crash the whole pass.
        cwd = os.path.join(self.temp_dir.name, 'mixed')
        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])

        log_path = os.path.join(os.fsencode(cwd), '日志.log'.encode('gbk'))

        with open(log_path, 'w', encoding='utf-8') as handle:
            handle.write('Error: bad name\n')

        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertGreater(stats.get('ok', 0), 0)

        rows = snapshot_rows(root)
        self.assertEqual({row[0] for row in rows}, {'111'})

        # The stored kind/src_path survive UTF-8 encoding (no surrogates).
        for row in rows:
            row[1].encode('utf-8')
            row[2].encode('utf-8')

    def test_non_utf8_log_name_first_write_wins(self):
        # The sanitized kind is also the lookup key: a rerun must recognize
        # the row it already stored ('already'), not re-read the odd-named
        # log from scratch every pass.
        cwd = os.path.join(self.temp_dir.name, 'mixed')
        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])

        log_path = os.path.join(os.fsencode(cwd), '日志.log'.encode('gbk'))

        with open(log_path, 'w', encoding='utf-8') as handle:
            handle.write('Error: bad name\n')

        snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())
        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertGreaterEqual(stats.get('already', 0), 1)

    def test_skip_paths_skips_whole_jobs(self):
        bad_cwd = os.path.join(self.temp_dir.name, 'scratch', 'bad')
        root = self._workspace([
            {'job': '111', 'cwd': bad_cwd, 'exit_code': '1'},
        ])

        stats = snapshot.snapshot_cluster(
            root, 'C', '20261105',
            make_profile(snapshot_skip_paths=[os.path.join(self.temp_dir.name, 'scratch')]))

        self.assertEqual(stats.get('skipped_path'), 1)
        self.assertEqual(snapshot_rows(root), [])

    def test_find_budget_truncates_a_huge_flat_pool(self):
        from engine import snapshot

        # A memory-compiler pool: thousands of entries one level down and no
        # log among them. The walk must stop at the budget instead of walking
        # the whole pool, and must report the truncation to the caller.
        base = os.path.join(self.temp_dir.name, 'pool')
        os.makedirs(base)

        for index in range(500):
            os.makedirs(os.path.join(base, f'd{index}'))

        walk_state = {}
        profile = make_profile(snapshot_scan_max_entries=100)
        started = time.time()
        error_list = snapshot.find_error_logs(base, profile, {}, walk_state)

        self.assertEqual(error_list, [])
        self.assertIn('truncated', walk_state)
        self.assertLess(time.time() - started, 10, 'the budget must stop the walk')

    def test_find_budget_keeps_logs_already_found(self):
        from engine import snapshot

        # The log must be enumerated before the budget runs out, and the
        # budget only runs out on the pool in the same directory — so the
        # order is pinned instead of trusting readdir (ext4 dir_index returns
        # name hashes, XFS returns creation order: the test would be
        # machine-dependent either way).
        base = os.path.join(self.temp_dir.name, 'pool_with_log')
        os.makedirs(base)
        log_path = os.path.join(base, 'run.log')

        with open(log_path, 'w', encoding='utf-8') as handle:
            handle.write('Error: real failure\n')

        scan_entries = [_FakeEntry(log_path, 'run.log', is_file=True)]
        scan_entries += [_FakeEntry(os.path.join(base, f'd{index}'), f'd{index}',
                                    is_file=False) for index in range(500)]

        walk_state = {}
        profile = make_profile(snapshot_scan_max_entries=100)

        with mock.patch.object(snapshot.os, 'scandir',
                               return_value=_FakeScan(scan_entries)):
            error_list = snapshot.find_error_logs(base, profile, {}, walk_state)

        self.assertEqual(error_list, [log_path])
        self.assertIn('truncated', walk_state)

    def test_find_budget_ignores_a_negative_configuration(self):
        from engine import snapshot

        # A mistyped negative budget must fall back to the default, not clamp
        # to 1: clamping to 1 truncates every real cwd at its second entry and
        # persists the empty found list. The extra subdirectory is what makes
        # this test able to tell the two apart — with a single entry, seen=1
        # never exceeds a budget of 1 and both implementations pass.
        base = os.path.join(self.temp_dir.name, 'negative')
        os.makedirs(os.path.join(base, 'sub'))

        with open(os.path.join(base, 'run.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: real failure\n')

        walk_state = {}
        error_list = snapshot.find_error_logs(
            base, make_profile(snapshot_scan_max_entries=-5), {}, walk_state)

        self.assertEqual(error_list, [os.path.join(base, 'run.log')])
        self.assertNotIn('truncated', walk_state)

    def test_partial_listing_keeps_what_it_found(self):
        from engine import snapshot

        # A readdir that dies mid-way yields a partial listing: the logs found
        # before the failure are still evidence, and the cause is static, so
        # the walk records it as unreadable and keeps going.
        base = os.path.join(self.temp_dir.name, 'partial')
        os.makedirs(base)
        log_path = os.path.join(base, 'run.log')

        with open(log_path, 'w', encoding='utf-8') as handle:
            handle.write('Error: real failure\n')

        entries = [_FakeEntry(log_path, 'run.log', is_file=True),
                   _FakeEntry(os.path.join(base, 'never'), 'never', is_file=True)]

        class _FailingScan(_FakeScan):
            def __enter__(self):
                return _FailAfter(self._entries, 1)

        walk_state = {}

        with mock.patch.object(snapshot.os, 'scandir',
                               return_value=_FailingScan(entries)):
            error_list = snapshot.find_error_logs(base, make_profile(), {}, walk_state)

        self.assertEqual(error_list, [log_path])
        self.assertEqual(walk_state.get('unreadable'), base)

    def test_find_budget_does_not_truncate_a_normal_tree(self):
        from engine import snapshot

        base = os.path.join(self.temp_dir.name, 'normal')
        os.makedirs(os.path.join(base, 'sub'))

        with open(os.path.join(base, 'sub', 'deep.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: deep failure\n')

        walk_state = {}
        error_list = snapshot.find_error_logs(base, make_profile(), {}, walk_state)

        self.assertEqual(error_list, [os.path.join(base, 'sub', 'deep.log')])
        self.assertNotIn('truncated', walk_state)

    def test_group_without_cwd_is_not_counted_as_find_reused(self):
        # A group whose records have no cwd (or a missing directory) never
        # walked, so it must not be reported as a found-list reuse (F21201).
        root = self._workspace([{'job': '111', 'cwd': '', 'exit_code': '1'}])
        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertEqual(stats.get('find_reused', 0), 0)

    def test_find_truncation_survives_the_stamp_and_skips_the_rerun(self):
        from engine import snapshot

        # A truncated walk persists its partial found list like any other
        # walk, so a second pass with the unchanged stamp never walks again —
        # this is what stops a big pool from costing its timeout every run.
        cwd = os.path.join(self.temp_dir.name, 'big')
        os.makedirs(cwd)

        with open(os.path.join(cwd, 'run.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: real failure\n')

        for index in range(500):
            os.makedirs(os.path.join(cwd, f'd{index}'))

        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])
        profile = make_profile(snapshot_scan_max_entries=100)

        with mock.patch.object(snapshot, 'find_stamp', return_value='fixed'):
            stats = snapshot.snapshot_cluster(root, 'C', '20261105', profile)
            self.assertGreater(stats.get('find_saved', 0), 0)

            with mock.patch.object(snapshot, 'find_error_logs',
                                   side_effect=AssertionError('walk must be skipped')):
                stats = snapshot.snapshot_cluster(root, 'C', '20261105', profile)

        self.assertGreater(stats.get('find_reused', 0), 0)
        self.assertGreater(stats.get('already', 0), 0)

    def test_truncated_cwd_does_not_block_the_day_done_marker(self):
        from engine import snapshot

        # too_big is a deterministic give-up, not a transient fault: the day
        # must still be marked done or every later build replays it forever.
        cwd = os.path.join(self.temp_dir.name, 'big')
        os.makedirs(cwd)

        for index in range(500):
            os.makedirs(os.path.join(cwd, f'd{index}'))

        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])
        stats = snapshot.snapshot_cluster(
            root, 'C', '20261105', make_profile(snapshot_scan_max_entries=100))

        self.assertGreater(stats.get('too_big', 0), 0)
        self.assertEqual(stats.get('timeout'), None)

    def test_unreadable_log_keeps_the_logs_already_found(self):
        from engine import snapshot

        # One unreadable log must not throw away the logs this cwd did yield,
        # nor block the day: the evidence is already in hand, and a permission
        # is static so retrying it tomorrow changes nothing.
        cwd = os.path.join(self.temp_dir.name, 'mixed')
        os.makedirs(cwd)

        with open(os.path.join(cwd, 'a.log'), 'w', encoding='utf-8') as handle:
            handle.write('start\nError: sync failed at 0x1000\nend\n')

        locked = os.path.join(cwd, 'b.log')

        with open(locked, 'w', encoding='utf-8') as handle:
            handle.write('Error: unreadable\n')

        os.chmod(locked, 0o000)
        self.addCleanup(os.chmod, locked, 0o644)

        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])
        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertEqual(stats.get('find_failed'), None)
        self.assertGreater(stats.get('ok', 0), 0)

        rows = snapshot_rows(root)
        ok_rows = [row for row in rows if row[3] == 'ok']

        self.assertTrue(any('a.log' in row[1] for row in ok_rows))

    def test_cwd_with_no_readable_log_counts_unreadable_not_incomplete(self):
        from engine import snapshot

        # A log the walker cannot open is a static cause, not a transient
        # fault: the (empty) found list persists like any other, so the day is
        # done and no later run re-walks it for nothing.
        cwd = os.path.join(self.temp_dir.name, 'nothing')
        os.makedirs(cwd)

        locked = os.path.join(cwd, 'b.log')

        with open(locked, 'w', encoding='utf-8') as handle:
            handle.write('Error: unreadable\n')

        os.chmod(locked, 0o000)
        self.addCleanup(os.chmod, locked, 0o644)

        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])
        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertEqual(stats.get('find_failed'), None)
        self.assertEqual(stats.get('find_saved', 0), 1)

    def test_unreadable_directory_counts_unreadable_and_marks_done(self):
        from engine import snapshot

        # A directory scandir cannot open (another user's 0700 dir) sets
        # walk_state['unreadable'], which counts apart from the walk budget
        # and still lets the day have its done marker.
        cwd = os.path.join(self.temp_dir.name, 'locked-dir')
        private = os.path.join(cwd, 'private')
        os.makedirs(private)

        with open(os.path.join(private, 'secret.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: invisible\n')

        os.chmod(private, 0o000)
        self.addCleanup(os.chmod, private, 0o755)

        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])
        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertEqual(stats.get('find_failed'), None)
        self.assertGreater(stats.get('unreadable', 0), 0)
        self.assertEqual(stats.get('too_big'), None)

        # The (empty) found list is persisted, so the day is done and no later
        # run re-walks this cwd for nothing.
        self.assertEqual(stats.get('find_saved', 0), 1)

    def test_unreadable_candidate_log_is_counted(self):
        from engine import snapshot

        # A candidate log that cannot be opened at all is counted, so a
        # permission change on the tree does not vanish from the summary.
        cwd = os.path.join(self.temp_dir.name, 'one-log')
        os.makedirs(cwd)

        locked = os.path.join(cwd, 'run.log')

        with open(locked, 'w', encoding='utf-8') as handle:
            handle.write('Error: unreadable\n')

        os.chmod(locked, 0o000)
        self.addCleanup(os.chmod, locked, 0o644)

        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1'}])
        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertEqual(stats.get('unreadable_log', 0), 1)
        self.assertEqual(stats.get('timeout'), None)
        self.assertEqual(stats.get('error'), None)

    def test_unreadable_lsf_output_file_is_static_not_incomplete(self):
        from engine import snapshot

        # Another user's 0600 LSF output file is a permanent permission
        # problem: it must count as unreadable, not as a transient error that
        # keeps the day from ever getting its done marker.
        cwd = os.path.join(self.temp_dir.name, 'out-file')
        os.makedirs(cwd)

        locked = os.path.join(cwd, 'job.out')

        with open(locked, 'w', encoding='utf-8') as handle:
            handle.write('Error: unreadable output\n')

        os.chmod(locked, 0o000)
        self.addCleanup(os.chmod, locked, 0o644)

        job_info = f'Output File <{locked}>\n'
        root = self._workspace([{'job': '111', 'cwd': cwd, 'exit_code': '1', 'job_info': job_info}])
        stats = snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        self.assertEqual(stats.get('error'), None)
        self.assertGreaterEqual(stats.get('unreadable_log'), 1)

    def test_find_stops_descending_at_first_error_level(self):
        from engine import snapshot

        base = os.path.join(self.temp_dir.name, 'levels')
        os.makedirs(os.path.join(base, 'sub'), exist_ok=True)

        # Level 0 has no logs; level 1 (sub) carries the error.
        with open(os.path.join(base, 'sub', 'deep.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: deep failure\n')

        error_list = snapshot.find_error_logs(base, make_profile(), {})

        self.assertEqual(error_list, [os.path.join(base, 'sub', 'deep.log')])

    def test_find_sniffs_all_sibling_dirs_at_the_first_error_level(self):
        from engine import snapshot

        # Three sibling subdirectories at the same level each carry an error
        # log; the base level has none. A level-by-level walk must sniff every
        # sibling of the first error-bearing level, not stop at the first one.
        base = os.path.join(self.temp_dir.name, 'siblings')
        log_paths = []

        for name in ('a_step', 'b_step', 'c_step'):
            sub = os.path.join(base, name)
            os.makedirs(sub)
            log_path = os.path.join(sub, 'run.log')

            with open(log_path, 'w', encoding='utf-8') as handle:
                handle.write(f'Error: failure in {name}\n')

            log_paths.append(log_path)

        error_list = snapshot.find_error_logs(base, make_profile(), {})

        self.assertEqual(sorted(error_list), sorted(log_paths))

    def test_find_stops_at_level_zero_error_and_skips_deeper_logs(self):
        from engine import snapshot

        base = os.path.join(self.temp_dir.name, 'stop')
        os.makedirs(os.path.join(base, 'sub'), exist_ok=True)

        with open(os.path.join(base, 'top.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: top failure\n')

        with open(os.path.join(base, 'sub', 'deep.log'), 'w', encoding='utf-8') as handle:
            handle.write('Error: never visited\n')

        error_list = snapshot.find_error_logs(base, make_profile(), {})

        # The level-0 error stops the descent: the deeper log is never sniffed.
        self.assertEqual(error_list, [os.path.join(base, 'top.log')])

    def test_extract_snippet_stops_scanning_at_first_error_chunk(self):
        from engine import snapshot

        base = os.path.join(self.temp_dir.name, 'chunks')
        os.makedirs(base, exist_ok=True)
        src_path = os.path.join(base, 'huge.log')
        filler = 'filler line ' * 40 + '\n'   # ~0.5KB per line

        with open(src_path, 'w', encoding='utf-8') as handle:
            handle.write(filler * 1000)       # ~0.5MB of filler
            handle.write('Error: buried deep\n')
            handle.write(filler * 1000)

        # 64KB chunks, 512KB give-up cap: the match sits beyond the first
        # chunk but well within the cap — scanning must stop there and never
        # read to the end.
        profile = make_profile(snapshot_scan_chunk_bytes=64 * 1024,
                                snapshot_scan_full_bytes=512 * 1024)
        status, snippet = snapshot.extract_error_snippet(src_path, profile)

        self.assertEqual(status, 'ok')
        self.assertIn('Error: buried deep', snippet)
        self.assertIn('[head', snippet)
        self.assertIn('[tail', snippet)

    def test_iter_jobs_failures_only_matches_is_failure(self):
        from engine import source

        base = os.path.join(self.temp_dir.name, 'filter')
        os.makedirs(os.path.join(base, 'C', 'job'), exist_ok=True)
        db_path = os.path.join(base, 'C', 'job', '20261105.db')

        # Every success spelling must stay out; every failure must come through.
        exit_codes = ('', '0', '-', '<empty>', ' 0 ', '1', '241', ' 1 ', '137')

        connection = sqlite3.connect(db_path)

        try:
            connection.execute('CREATE TABLE job (job TEXT, exit_code TEXT, job_info TEXT)')
            connection.executemany(
                'INSERT INTO job VALUES (?, ?, ?)',
                [(str(index), code, 'x' * 1000) for index, code in enumerate(exit_codes)]
                + [(str(len(exit_codes)), None, 'x' * 1000)])
            connection.commit()
        finally:
            connection.close()

        sql_failures = {record['exit_code']

                        for record in source.iter_jobs(db_path, ('job', 'exit_code'),
                                                        failures_only=True)}

        connection = sqlite3.connect(db_path)

        try:
            python_failures = {row[0] for row in connection.execute('SELECT exit_code FROM job')
                               if source.is_failure({'exit_code': row[0]})}
        finally:
            connection.close()

        self.assertEqual(sql_failures, python_failures)
        self.assertEqual(sql_failures, {'1', '241', ' 1 ', '137'})

    def test_session_marker_copies_shared_between_jobs_of_one_cwd(self):
        cwd = os.path.join(self.temp_dir.name, 'array')
        os.makedirs(cwd, exist_ok=True)

        with open(os.path.join(cwd, 'flow.json.gz'), 'wb') as handle:
            handle.write(b'{"flow": "demo"}')

        root = self._workspace([
            {'job': '111[1]', 'cwd': cwd, 'exit_code': '1'},
            {'job': '111[2]', 'cwd': cwd, 'exit_code': '1'},
        ])

        snapshot.snapshot_cluster(root, 'C', '20261105', make_profile())

        rows = [row for row in snapshot_rows(root) if row[1] == 'session:flow.json.gz']
        dst_set = {row[2] for row in rows}

        # Two rows (one per job) but exactly one physical copy on disk.
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(dst_set), 1)
        self.assertTrue(os.path.isfile(next(iter(dst_set))))

    def test_session_getsize_oserror_still_writes_row(self):
        conn = mock.Mock()
        args = dict(store_conn=conn, job='1', marker='flow.json', src_path='/src/flow.json',
                    snapshot_dir='/snap', profile=make_profile(max_snapshot_bytes=1024),
                    stats_dict={'ok': 0, 'already': 0}, existing_map={},
                    mtime='', copy_cache=None)

        with mock.patch.object(snapshot, 'existing_snapshot', return_value=('missing', None)), \
             mock.patch.object(snapshot, 'copy_artifact', return_value='ok'), \
             mock.patch.object(snapshot.os.path, 'getsize', side_effect=OSError('ESTALE')):
            snapshot.snapshot_session(**args)

        executed = conn.execute.call_args
        self.assertIsNotNone(executed, 'snapshot_session 必须在 getsize 失败后仍然写入行')
        params = executed.args[1]
        self.assertIsNone(params[4], 'getsize 失败时 size 必须为 NULL 而不是抛异常')


class VendorLogDiscoveryTests(unittest.TestCase):
    """End-to-end: a real cwd tree must be discovered by snapshot and then
    classified by rootcause. Both stages keep their OWN vocabulary
    (snapshot_error_patterns vs tool_error_patterns), so a format added to one
    is invisible to the other until both are updated - which is exactly how
    HSPICE '**error**' and JasperGold 'error {VERI-...' used to be dropped."""

    # (tool, file name, log body, keyword that must end up as evidence)
    CASES = (
        ('vcs', 'vcs.log',
         'Chronologic VCS\nUsing error checking mode: enabled\n'
         'Error-[TFAFTC] Argument error in task/func call\n', 'TFAFTC'),
        ('hspice', 'output.lis',
         '**info** dc convergence achieved\n'
         '**error** subcircuit definition missing\n', 'subcircuit'),
        ('calibre', 'transcript',
         'Reading rule file\nERROR: Error DFM599 on layer M1\n', 'DFM599'),
        ('innovus', 'innovus.log2',
         'Loading design\nERROR: (IMPDBPE-104) Cannot open database\n', 'IMPDBPE'),
        ('jg', 'jg.log',
         'warning {VERI-100 {{minor}}\nerror {VERI-2912 {{cannot assign type\n',
         'VERI-2912'),
        ('vcs', 'vcs.log',
         'Chronologic VCS runtime\n**Error: scsim,12: Internal Error\n', 'scsim,12'),
        ('genus', 'genus.log',
         'Starting synthesis\nError: ANALYSIS-5 Cannot resolve reference\n', 'ANALYSIS-5'),
        ('tempus', 'tempus.log',
         'INFO (DSTA-1025): sourcing\nERROR (DMMMC-001): resource monitoring\n',
         'DMMMC-001'),
        ('dc_shell', 'dc_shell.log',
         'Reading design\nError: ELAB-3 Cannot resolve reference\n', 'ELAB-3'),
        ('starrc', 'starrc.log',
         'Parsing netlist\nERROR: EX-5 net failed\n', 'EX-5'),
        ('quantus', 'quantus.log',
         'Running extraction\nERROR (EXTGRMP-101): banner\n', 'EXTGRMP-101'),
    )

    def test_vendor_logs_survive_snapshot_then_rootcause(self):
        with tempfile.TemporaryDirectory() as base:
            config = profile.Profile({'tool_error_patterns': PROFILE_PATTERNS,
                                      'snapshot_log_globs': PROFILE_GLOBS,
                                      'snapshot_error_patterns': PROFILE_TOKENS})

            for index, (tool, file_name, body, keyword) in enumerate(self.CASES):
                # One cwd per case: the same tool appears twice (compile-time
                # vs runtime VCS format) and must not share a directory.
                cwd = os.path.join(base, f'{index:02d}_{tool}')
                os.makedirs(cwd)
                path = os.path.join(cwd, file_name)

                with open(path, 'w', encoding='utf-8') as handle:
                    handle.write(body)

                discovered = snapshot.find_error_logs(cwd, config, {})
                self.assertIn(path, discovered, f'snapshot missed {tool}/{file_name}')

                found = rootcause.log_excerpt(path, rootcause.tool_error_patterns(config))
                self.assertIsNotNone(found, f'rootcause found nothing in {tool}/{file_name}')
                self.assertEqual(found[0], 'tool_error')
                self.assertIn(keyword, found[1])


if __name__ == '__main__':
    unittest.main()
