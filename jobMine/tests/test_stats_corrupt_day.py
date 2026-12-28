# -*- coding: utf-8 -*-
################################
# File Name   : test_stats_corrupt_day.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : One corrupt day database must not abort the whole knowledge
#               rebuild.
################################

import collections
import contextlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import mine, profile, recovery, rootcause, snapshot, source, stats, storage, tune  # noqa: E402


def write_day(root, date, rows_list, outcome='success'):
    """Create one healthy trace day database holding ``rows_list``."""

    day_conn = storage.open_trace_day(root, 'C', date)
    day_conn.executemany(
        "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
        " exit_code, rusage_mem, max_mem, cpu_seconds, started_time, finished_time,"
        " outcome) VALUES (?, 'C', ?, 'u', 'p', 'q', ?, '/x', ?, '1000', '500', '10',"
        " 'Mon Oct 25 10:00:00', 'Mon Oct 25 10:01:00', ?)",
        [(job, date, command, exit_code, outcome)
         for job, command, exit_code in rows_list])
    day_conn.commit()
    day_conn.close()


def corrupt_day(root, date):
    """Overwrite one day database with non-SQLite bytes."""

    path = storage.trace_day_path(root, 'C', date)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    with open(path, 'wb') as handle:
        handle.write(b'this is not a sqlite database\n' * 16)


def write_sampling_db(root, date):
    """Create the upstream sampling db the build reads before it opens trace.

    The build front end short-circuits when the sampling db is missing, so a
    test that wants to exercise the trace-day open path must provide it.
    """

    import sqlite3 as sqlite3_module

    path = os.path.join(root, 'C', 'job', f'{date}.db')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    connection = sqlite3_module.connect(path)
    connection.execute(f'CREATE TABLE job ({", ".join(source.JOB_COLUMNS)})')
    connection.commit()
    connection.close()


class CorruptDayDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name

    def tearDown(self):
        pass

    def test_corrupt_day_skipped_and_healthy_day_survives(self):
        write_day(self.root, '20261024', [('1', 'make all', '')])
        corrupt_day(self.root, '20261025')
        write_day(self.root, '20261026', [('2', 'make all', '')])

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            result = stats.rebuild(self.root, 'C', profile.Profile.load(),
                                   window_days=30, end_date='20261026')

        self.assertEqual(result['end'], '20261026')
        self.assertIn('20261025', stderr.getvalue())
        self.assertIn('*Warning*', stderr.getvalue())

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            dates_set = {row[0] for row in flow_conn.execute('SELECT DISTINCT date FROM flow_day')}
        finally:
            flow_conn.close()

        self.assertIn('20261024', dates_set)
        self.assertIn('20261026', dates_set)
        self.assertNotIn('20261025', dates_set)

    def test_skipped_days_old_flow_day_rows_removed(self):
        """A skipped day must not keep stale flow_day rows.

        Every other stats table (flow_outcome, flow_param, ...) is rebuilt
        from the healthy days only. If flow_day keeps the skipped day's old
        rows, one report mixes two different date domains (F9600).
        """

        # First run: both days healthy, flow_day gets rows for both.
        write_day(self.root, '20261024', [('1', 'make all', '')])
        write_day(self.root, '20261025', [('2', 'make all', '2')])
        stats.rebuild(self.root, 'C', profile.Profile.load(),
                      window_days=30, end_date='20261025')

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            before = {row[0] for row in flow_conn.execute('SELECT DISTINCT date FROM flow_day')}
        finally:
            flow_conn.close()

        self.assertEqual(before, {'20261024', '20261025'})

        # Second run: day 20261025 goes corrupt; its old flow_day rows must
        # go away together with the full-window rebuild of the other tables.
        corrupt_day(self.root, '20261025')

        with contextlib.redirect_stderr(io.StringIO()):
            stats.rebuild(self.root, 'C', profile.Profile.load(),
                          window_days=30, end_date='20261025')

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            after = {row[0] for row in flow_conn.execute('SELECT DISTINCT date FROM flow_day')}
        finally:
            flow_conn.close()

        self.assertEqual(after, {'20261024'})

    def test_rebuild_completes_when_every_day_is_corrupt(self):
        corrupt_day(self.root, '20261025')

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            result = stats.rebuild(self.root, 'C', profile.Profile.load(),
                                   window_days=30, end_date='20261025')

        self.assertEqual(result['end'], '20261025')
        self.assertIn('*Warning*', stderr.getvalue())

    def test_healthy_days_stay_silent(self):
        write_day(self.root, '20261025', [('1', 'make all', '')])

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            stats.rebuild(self.root, 'C', profile.Profile.load(),
                          window_days=30, end_date='20261025')

        self.assertEqual(stderr.getvalue(), '')

    def test_rootcause_skips_corrupt_day(self):
        write_day(self.root, '20261024', [('1', 'make all', '2')], outcome='tool_error')
        corrupt_day(self.root, '20261025')

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            result = rootcause.rebuild(self.root, 'C', window_days=30,
                                       end_date='20261025', profile=profile.Profile.load())

        self.assertIn('20261025', stderr.getvalue())
        self.assertIn('*Warning*', stderr.getvalue())
        self.assertIsInstance(result, dict)

        # The healthy day must still contribute evidence: skipping one day
        # must not silently discard the rest of the window.
        self.assertGreater(result['jobs'], 0)

    def test_tune_skips_corrupt_day(self):
        write_day(self.root, '20261024', [('1', 'make all', '')])
        corrupt_day(self.root, '20261025')

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            tune.tune_cluster(self.root, 'C', profile.Profile.load())

        self.assertIn('20261025', stderr.getvalue())
        self.assertIn('*Warning*', stderr.getvalue())

    def test_tune_corrupt_auto_does_not_claim_applied(self):
        # A corrupt profile_auto.json makes tune skip the write; the report
        # must not claim the generated patterns were applied (F21203).
        day_conn = storage.open_trace_day(self.root, 'C', '20261025')
        day_conn.executemany(
            "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
            " exit_code, rusage_mem, max_mem, cpu_seconds, started_time, finished_time,"
            " outcome) VALUES (?, 'C', '20261025', 'u', 'p', 'q', ?, '/x', 0, '1000',"
            " '500', '10', 'Mon Oct 25 10:00:00', 'Mon Oct 25 10:01:00', 'success')",
            [(str(index + 1), f'run_{index}_abcde.sh') for index in range(60)])
        day_conn.commit()
        day_conn.close()

        base = storage.store_dir(self.root, 'C')
        os.makedirs(base, exist_ok=True)
        auto_path = os.path.join(base, 'profile_auto.json')

        with open(auto_path, 'w', encoding='utf-8') as handle:
            handle.write('{bad json')

        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            report = tune.tune_cluster(self.root, 'C', profile.Profile.load())

        self.assertEqual(report.get('auto_applied'), [])
        self.assertEqual(report.get('generated_patterns_applied'), [])
        self.assertFalse(report.get('auto_persisted'))
        self.assertTrue(report.get('auto_blocked'))

        with open(auto_path, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '{bad json')

    def test_episode_stamp_skips_corrupt_day(self):
        corrupt_day(self.root, '20261025')

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            stamp = mine.episode_edge_stamp(self.root, 'C', '20261025')

        self.assertEqual(stamp, '')
        self.assertIn('*Warning*', stderr.getvalue())

    def test_episode_worker_failure_keeps_edges_and_stamp(self):
        """A failed episode worker must not delete the day's edges or cache its stamp.

        The worker returns (date, None, None) on an unreadable day db; if the
        caller treated it as "no edges" it would DELETE the day's episode_edge
        rows and then cache the stamp, so incremental rebuilds would never
        restore them (F9601).
        """

        # Build one day with two jobs forming one episode so an edge exists.
        day_conn = storage.open_trace_day(self.root, 'C', '20261025')
        day_conn.executemany(
            "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
            " exit_code, rusage_mem, max_mem, cpu_seconds, started_time, finished_time,"
            " outcome, flow_key) VALUES (?, 'C', '20261025', 'u', 'p', 'q', ?, '/x',"
            " '', '1000', '500', '10', 'Mon Oct 25 10:00:00', 'Mon Oct 25 10:01:00',"
            " 'tool_error', ?)",
            [('1', 'make all', 'make all'), ('2', 'make all -j8', 'make all')])
        day_conn.commit()
        day_conn.close()

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            flow_conn.execute(
                "INSERT INTO episode (episode_id, date, user, project, cwd)"
                " VALUES (1, '20261025', 'u', 'p', '/x')")
            flow_conn.executemany(
                "INSERT INTO episode_job (episode_id, job, seq, flow_key)"
                " VALUES (1, ?, ?, 'make all')", [('1', 1), ('2', 2)])
            flow_conn.execute(
                "INSERT INTO episode_edge (episode_id, from_job, to_job, relation, detail)"
                " VALUES (1, '1', '2', 'param_change', 'x')")
            flow_conn.commit()
        finally:
            flow_conn.close()

        # Corrupt the day db: the stamp probe (aggregate COUNT queries) would
        # also fail on the day db, so force the stamp to succeed by mocking it
        # — the point is the worker path, which reads the job rows.
        corrupt_day(self.root, '20261025')

        with unittest.mock.patch.object(mine, 'episode_edge_stamp', return_value='stamp-1'):
            with contextlib.redirect_stderr(io.StringIO()):
                result = mine.rebuild_episode_edges(self.root, 'C', window_days=30,
                                                    end_date='20261025', incremental=False)

        # The rebuild completes (no exception). The worker runs in a
        # subprocess and its stderr warning goes to the real stderr, so the
        # assertion is on the durable state below, not the warning text.
        self.assertIsInstance(result, dict)

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            edges = flow_conn.execute('SELECT COUNT(*) FROM episode_edge').fetchone()[0]
            stamp = flow_conn.execute(
                "SELECT value FROM meta WHERE key = 'episode_edge_stamp_20261025'").fetchone()
        finally:
            flow_conn.close()

        # The stored edge must survive: worker failure must not delete it.
        self.assertGreaterEqual(edges, 1)

        # The stamp must not be cached: an unreadable day must be retried by
        # the next incremental rebuild instead of being marked done.
        self.assertIsNone(stamp)

    def test_recovery_skips_corrupt_day(self):
        write_day(self.root, '20261024', [('1', 'make all', '')])
        corrupt_day(self.root, '20261025')

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            result = recovery.rebuild(self.root, 'C', window_days=30, end_date='20261025')

        self.assertIn('20261025', stderr.getvalue())
        self.assertIn('*Warning*', stderr.getvalue())
        self.assertIsInstance(result, dict)

    def test_snapshot_write_path_skips_corrupt_day(self):
        """The build front end opens the day db read-write; a bad file must not abort it."""

        write_sampling_db(self.root, '20261025')
        corrupt_day(self.root, '20261025')

        stats_dict = snapshot.snapshot_cluster(self.root, 'C', '20261025',
                                               profile.Profile.load(), failures_only=True)

        # The error key marks the day incomplete so the caller keeps the
        # snapshot_done stamp away and retries (F9607).
        self.assertEqual(dict(stats_dict), {'error': 1})

    def test_mine_write_path_skips_corrupt_day(self):
        """mine_dates opens the day db read-write; a bad file must only skip that day."""

        write_sampling_db(self.root, '20261025')
        corrupt_day(self.root, '20261025')
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            result = mine.mine_dates(self.root, 'C', ['20261025'], profile.Profile.load())

        # The build must complete (no exception escaping) and report the skip
        # through skipped_dates: the caller must not stamp the day as mined
        # (F9606).
        self.assertIsNotNone(result)
        self.assertEqual(result.get('skipped_dates'), ['20261025'])

    def test_skipped_dates_do_not_leak_across_clusters(self):
        """skipped_dates is per-cluster: a clean cluster must not inherit it.

        run_mine passes one shared Counter through every cluster's
        mine_dates; a conditional write would keep cluster A's skipped date
        in the dict while cluster B is mined, wrongly excluding B's stamp
        (F9606).
        """

        write_sampling_db(self.root, '20261025')
        corrupt_day(self.root, '20261025')

        shared_dict = collections.Counter()

        with contextlib.redirect_stderr(io.StringIO()):
            mine.mine_dates(self.root, 'C', ['20261025'], profile.Profile.load(),
                            stats_dict=shared_dict)
            # A second, healthy cluster-day on the same shared dict.
            mine.mine_dates(self.root, 'C2', ['20261026'],
                            profile.Profile.load(), stats_dict=shared_dict)

        # After the clean cluster ran, skipped_dates must be empty again.
        self.assertEqual(shared_dict.get('skipped_dates'), [])

    def test_retired_config_keys_warn(self):
        """A deployed config still carrying retired keys must warn on load.

        Retired keys are silently ignored, so a site that tuned one of them
        keeps running on the built-in default without noticing (F9604/F9605).
        """

        import types

        from engine import jobmine_core

        config = types.SimpleNamespace(stats_window_days=90, revision_keep=50,
                                       db_path='', ai_review=True)
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            jobmine_core.warn_retired_keys(config)

        warnings_text = stderr.getvalue()
        self.assertIn('stats_window_days', warnings_text)
        self.assertIn('revision_keep', warnings_text)

        # Active keys must not warn.
        self.assertNotIn('ai_review =', warnings_text)

    def test_connect_failure_is_skipped(self):
        """An unreadable day file fails at connect time, not at execute time."""

        import sqlite3 as sqlite3_module

        write_day(self.root, '20261024', [('1', 'make all', '')])
        write_day(self.root, '20261025', [('2', 'make all', '')])

        real_connect_ro = storage.connect_ro

        def flaky_connect_ro(path, timeout=30):
            if '20261025' in str(path):
                raise sqlite3_module.OperationalError('unable to open database file')

            return real_connect_ro(path, timeout=timeout)

        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            with unittest.mock.patch.object(storage, 'connect_ro', flaky_connect_ro):
                result = stats.rebuild(self.root, 'C', profile.Profile.load(),
                                       window_days=30, end_date='20261025')

        self.assertEqual(result['end'], '20261025')
        self.assertIn('unable to open database file', stderr.getvalue())


class FlowDayNoiseContractTests(unittest.TestCase):
    """不变量：flow_day / flow_day_user 只记真实 flow，噪声前缀不进底表。

    mine.write_flows 已按 valid_items（排除 noise:/gen:/junk:）写这两张表，
    但 stats.rebuild 会把全部 L0 行按日期重写进去，导致同一张表口径在两次
    写者之间翻转 —— report.py 的失败趋势图（SUM(jobs) GROUP BY date）随之跳变。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name

    def test_noise_flows_absent_from_flow_day(self):
        write_day(self.root, '20261025',
                  [('1', 'make all', '0'), ('2', 'lmstat -a -i', '0')])

        stats.rebuild(self.root, 'C', profile.Profile.load(),
                      window_days=30, end_date='20261025')

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            day_keys = {row[0] for row in flow_conn.execute(
                'SELECT flow_key FROM flow_day')}
            user_keys = {row[0] for row in flow_conn.execute(
                'SELECT flow_key FROM flow_day_user')}
        finally:
            flow_conn.close()

        self.assertFalse([k for k in day_keys if k.startswith(('noise:', 'gen:', 'junk:'))],
                         f'flow_day 不应含噪声 flow，实际: {sorted(day_keys)}')
        self.assertFalse([k for k in user_keys if k.startswith(('noise:', 'gen:', 'junk:'))],
                         f'flow_day_user 不应含噪声 flow，实际: {sorted(user_keys)}')

    def test_noise_only_date_still_purges_stale_flow_day_rows(self):
        """噪声过滤不能连日期清理一起收缩。

        若某日期全是噪声作业，它就不在 day_dict 里；清理集合若从 day_dict
        派生，该日期修复前写入的旧 flow_day 行（噪声行或 scope 漂移的旧 key）
        永远删不掉，report.py 的日趋势在这些日期上仍被污染。
        """
        write_day(self.root, '20261025', [('1', 'make all', '0')])

        stats.rebuild(self.root, 'C', profile.Profile.load(),
                      window_days=30, end_date='20261025')

        # 制造存量污染：直接写入一条该日期的噪声行（模拟修复前/旧版本残留）
        flow_conn, _, _ = storage.open_store(self.root, 'C')
        flow_conn.execute(
            "INSERT OR REPLACE INTO flow_day (flow_key, date, jobs, users, fails)"
            " VALUES ('noise:lmstat', '20261025', 99, 1, 0)")
        flow_conn.commit()
        flow_conn.close()

        # 该日期此后再无 jobs（全部消失），但仍在窗口内被 rebuild 扫到
        day_conn = storage.open_trace_day(self.root, 'C', '20261025')
        day_conn.execute('DELETE FROM job')
        day_conn.commit()
        day_conn.close()

        stats.rebuild(self.root, 'C', profile.Profile.load(),
                      window_days=30, end_date='20261026')

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            stale = flow_conn.execute(
                "SELECT jobs FROM flow_day WHERE flow_key = 'noise:lmstat'"
                " AND date = '20261025'").fetchone()
        finally:
            flow_conn.close()

        self.assertIsNone(stale, '噪声-only 日期的旧 flow_day 行必须被清除')

    def test_queue_and_runtime_still_count_noise_jobs(self):
        """过滤只能包住 day_dict/day_user_set：队列与 runtime 两张表必须仍是全量。"""
        write_day(self.root, '20261025',
                  [('1', 'make all', '0'), ('2', 'lmstat -a -i', '0')])

        stats.rebuild(self.root, 'C', profile.Profile.load(),
                      window_days=30, end_date='20261025')

        flow_conn, _, _ = storage.open_store(self.root, 'C')

        try:
            total_queue_jobs = sum(row[0] for row in flow_conn.execute(
                'SELECT jobs FROM queue_stat'))
            total_runtime = sum(row[0] for row in flow_conn.execute(
                'SELECT jobs FROM runtime_bucket'))
        finally:
            flow_conn.close()

        self.assertEqual(total_queue_jobs, 2, '队列统计必须包含噪声作业（全量口径）')
        self.assertEqual(total_runtime, 2, 'runtime 分布必须包含噪声作业（全量口径）')


if __name__ == '__main__':
    unittest.main()
