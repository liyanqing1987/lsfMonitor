# -*- coding: utf-8 -*-
################################
# File Name   : test_rootcause.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : Root cause analysis: locale-independent timestamps, flow-scoped
#               rebuilds, snapshot evidence kinds, recovery aggregation and
#               vendor error patterns.
################################

import datetime
import os
import re
import shutil
import sys
import tempfile
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import mine, profile, recovery, rootcause, storage  # noqa: E402


class RecoveryTests(unittest.TestCase):
    def test_english_timestamp_ignores_locale(self):
        parsed = recovery.parse_time('Mon Oct 20 10:00:00', 2026)
        self.assertIsNotNone(parsed)
        self.assertEqual((parsed.year, parsed.month, parsed.day, parsed.hour), (2026, 10, 20, 10))

    def test_empty_window_keeps_existing_rows(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        connections_list = storage.open_store(base, 'C')

        try:
            connections_list[0].execute(
                "INSERT INTO failure_recovery VALUES"
                " ('flow_a','sig','retry','',5,3,0.5,'','')")
            storage.commit_with_retry(connections_list[0])
        finally:
            for connection in connections_list:
                connection.close()

        # No L0 rows -> empty aggregate; flow_a must survive.
        recovery.rebuild(base, 'C', window_days=1)
        connection = storage.connect_ro(os.path.join(storage.store_dir(base, 'C'), 'flow.db'))

        try:
            total = connection.execute('SELECT COUNT(*) FROM failure_recovery').fetchone()[0]
        finally:
            connection.close()

        self.assertEqual(total, 1)


class RootCauseScopeTests(unittest.TestCase):
    def test_filtered_rebuild_keeps_other_flows(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        flow_conn, _global_conn, case_conn = storage.open_store(base, 'C')
        day_conn = storage.open_trace_day(base, 'C', '20261025')

        try:
            for job, flow_key, outcome, exit_code in (
                    ('1', 'flow_a', 'tool_error', '2'),
                    ('2', 'flow_b', 'infra_oom', '137')):
                day_conn.execute(
                    "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                    " term_signal, outcome) VALUES (?, 'C', '20261025', ?, 'q', 'make run', ?, '', ?)",
                    (job, flow_key, exit_code, outcome))

            day_conn.commit()
        finally:
            for connection in (flow_conn, _global_conn, case_conn, day_conn):
                connection.close()

        rootcause.rebuild(base, 'C', window_days=30, end_date='20261025')
        rootcause.rebuild(base, 'C', window_days=30, end_date='20261025', flow_filter='flow_a')
        connection = storage.connect_ro(os.path.join(storage.store_dir(base, 'C'), 'case.db'))

        try:
            flows = {row[0] for row in connection.execute('SELECT DISTINCT flow_key FROM root_cause')}
        finally:
            connection.close()

        self.assertEqual(flows, {'flow_a', 'flow_b'})

    def test_noise_flows_never_reach_root_cause(self):
        # Mining never builds a flow for noise/gen/junk, so they cannot appear
        # in failure_case either. Root cause must agree: a wrapper command that
        # fails thousands of times would otherwise dominate the 'unknown'
        # bucket and tell the user nothing (production: noise:lmstat was 60%
        # of it).
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        flow_conn, _global_conn, case_conn = storage.open_store(base, 'C')
        day_conn = storage.open_trace_day(base, 'C', '20261025')

        try:
            for job, flow_key in (('1', 'cmd:real_tool'), ('2', 'noise:lmstat'),
                                  ('3', 'junk:tmp_script'), ('4', 'gen:launch_108')):
                day_conn.execute(
                    "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                    " term_signal, outcome) VALUES (?, 'C', '20261025', ?, 'q', 'run', '2', '',"
                    " 'tool_error')", (job, flow_key))

            day_conn.commit()
        finally:
            for connection in (flow_conn, _global_conn, case_conn, day_conn):
                connection.close()

        rootcause.rebuild(base, 'C', window_days=30, end_date='20261025')
        connection = storage.connect_ro(os.path.join(storage.store_dir(base, 'C'), 'case.db'))

        try:
            flows = {row[0] for row in connection.execute('SELECT DISTINCT flow_key FROM root_cause')}
            jobs = connection.execute('SELECT SUM(jobs) FROM root_cause').fetchone()[0]
        finally:
            connection.close()

        self.assertEqual(flows, {'cmd:real_tool'})
        self.assertEqual(jobs, 1)


class SnapshotEvidenceKindTests(unittest.TestCase):
    def test_cwd_log_named_kinds_are_visible(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        day_conn = storage.open_trace_day(base, 'C', '20261025')

        try:
            for job, kind in (('1', 'output'), ('1', 'cwd_log:sim.log'), ('2', 'session:flow.json')):
                day_conn.execute(
                    "INSERT INTO snapshot (job, kind, src_path, dst_path, status)"
                    " VALUES (?, ?, 'src', 'dst', 'ok')", (job, kind))

            day_conn.commit()
        finally:
            day_conn.close()

        paths_dict = rootcause.snapshot_paths(base, 'C', '20261025', '20261025')

        self.assertEqual(sorted(paths_dict['1']), ['dst', 'dst'])
        self.assertNotIn('2', paths_dict)


class RebuildEpisodeEdgesRecoveryTests(unittest.TestCase):
    """mine.rebuild_episode_edges delegates failure_recovery to recovery.rebuild:
    a narrow window must keep out-of-window flow knowledge (the old inline
    version wiped the whole table), and in-window actions get the fine-grained
    classification (script_change) with Laplace-smoothed confidence."""

    def test_narrow_window_keeps_out_of_window_flow_and_classifies(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        flow_conn, _global_conn, case_conn = storage.open_store(base, 'C')
        day_conn = storage.open_trace_day(base, 'C', '20261102')

        try:
            # Out-of-window knowledge that must survive the 7-day rebuild
            flow_conn.execute(
                "INSERT INTO failure_recovery VALUES"
                " ('flow_old','sig','retry','',12,5,0.417,'','')")

            # In-window episode: failed job -> successful retry, structure_hash
            # changed (h1 -> h2) so the fine-grained classifier tags script_change
            day_conn.execute(
                "INSERT INTO job (job, cluster, date, queue, command, exit_code,"
                " term_signal, outcome, flow_key, structure_hash, started_time)"
                " VALUES ('101','C','20261102','q','make run','1','',"
                " 'tool_error','flow_new','h1','Mon Nov 02 10:00:00')")
            day_conn.execute(
                "INSERT INTO job (job, cluster, date, queue, command, exit_code,"
                " term_signal, outcome, flow_key, structure_hash, started_time)"
                " VALUES ('102','C','20261102','q','make run','0','',"
                " 'success','flow_new','h2','Mon Nov 02 10:01:00')")
            flow_conn.execute(
                "INSERT INTO episode (episode_id, cluster, date, jobs)"
                " VALUES ('e1','C','20261102',2)")
            flow_conn.execute(
                "INSERT INTO episode_job (episode_id, job, seq, date, flow_key)"
                " VALUES ('e1','101',0,'20261102','flow_new')")
            flow_conn.execute(
                "INSERT INTO episode_job (episode_id, job, seq, date, flow_key)"
                " VALUES ('e1','102',1,'20261102','flow_new')")
            storage.commit_with_retry(flow_conn)
            storage.commit_with_retry(day_conn)
        finally:
            for connection in (flow_conn, _global_conn, case_conn, day_conn):
                connection.close()

        result_dict = mine.rebuild_episode_edges(base, 'C', window_days=7, end_date='20261102')

        self.assertEqual(result_dict['episodes'], 1)
        self.assertEqual(result_dict['edges'], 1)

        connection = storage.connect_ro(os.path.join(storage.store_dir(base, 'C'), 'flow.db'))

        try:
            old_rows = connection.execute(
                "SELECT attempts, successes FROM failure_recovery WHERE flow_key = 'flow_old'"
            ).fetchall()
            new_rows = connection.execute(
                "SELECT action_type, attempts, successes, confidence"
                " FROM failure_recovery WHERE flow_key = 'flow_new'").fetchall()
        finally:
            connection.close()

        # Out-of-window knowledge survived the narrow-window rebuild
        self.assertEqual(old_rows, [(12, 5)])

        # In-window action: script_change classification + Laplace smoothing
        # ((1+1)/(1+2) = 0.667) instead of the raw successes/attempts (1.0)
        self.assertEqual(new_rows, [('script_change', 1, 1, 0.667)])


class ParseTimeLocaleTests(unittest.TestCase):
    """parse_time must parse English LSF timestamps regardless of LC_TIME.

    strptime %a/%b follows the process locale: under a non-English locale
    every English timestamp silently fails to parse and walltime jobs get
    misclassified as infra_kill.
    """

    def test_english_timestamp_parses_under_non_english_locale(self):
        import locale

        original = locale.setlocale(locale.LC_TIME)

        try:
            locale.setlocale(locale.LC_TIME, 'zh_CN.utf8')
        except locale.Error:
            self.skipTest('zh_CN.utf8 locale unavailable')

        try:
            self.assertEqual(rootcause.parse_time('Oct 29 14:23:45', 2026),
                             datetime.datetime(2026, 10, 29, 14, 23, 45))

            record = {'term_signal': 'TERM', 'exit_code': '137', 'run_limit': '60',
                      'started_time': 'Oct 29 14:23:45',
                      'finished_time': 'Oct 29 15:24:45', 'date': '20261029'}

            result = rootcause.classify(record)
            self.assertEqual(result.get('category'), 'walltime')
        finally:
            locale.setlocale(locale.LC_TIME, original)

    def test_english_month_fallback_is_locale_independent(self):
        # 'Xyz' is not a weekday in any locale, so this input always reaches
        # the explicit English-month fallback instead of strptime: the
        # fallback stays covered even without a non-English locale installed.
        self.assertEqual(rootcause.parse_time('Xyz Oct 29 14:23:45', 2026),
                         datetime.datetime(2026, 10, 29, 14, 23, 45))

    def test_numeric_and_invalid_forms(self):
        self.assertEqual(rootcause.parse_time('2026-10-29T14:23:45', 2026),
                         datetime.datetime(2026, 10, 29, 14, 23, 45))
        self.assertEqual(rootcause.parse_time('20261029142345', 2026),
                         datetime.datetime(2026, 10, 29, 14, 23, 45))
        self.assertIsNone(rootcause.parse_time('not a time', 2026))
        self.assertIsNone(rootcause.parse_time('', 2026))


class VendorErrorPatternTests(unittest.TestCase):
    def test_regex_prefix_matches_vendor_code_format(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'innovus.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('info line\n')
                handle.write('**ERROR: (CHKCTS-10): Route type has no NDR\n')

            config = profile.Profile({'tool_error_patterns': {
                'innovus': ['re:\\*\\*ERROR: \\([A-Z]{2,10}-\\d+\\):']}})

            found = rootcause.log_excerpt(path, rootcause.tool_error_patterns(config))

            self.assertIsNotNone(found)
            self.assertEqual(found[0], 'tool_error')
            self.assertIn('CHKCTS-10', found[1])

    def test_configured_prefix_becomes_tool_error_evidence(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'xrun.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('compiling ...\n')
                handle.write('xmvlog: *E,NOTIND: unable to access -INCDIR /x\n')
                handle.write('done\n')

            config = profile.Profile({'tool_error_patterns': {'xrun': ['xmvlog: *E,']}})

            found = rootcause.log_excerpt(path, rootcause.tool_error_patterns(config))

            self.assertIsNotNone(found)
            self.assertEqual(found[0], 'tool_error')
            self.assertIn('NOTIND', found[1])

    def test_vendor_pattern_outranks_earlier_generic_error_noise(self):
        """A banner line must not permanently block the real vendor diagnostic.

        'Using error checking mode' matches the generic \\bERROR\\b pattern on
        an early line. Because tool_error used to be first-wins, the real
        'Error-[TFAFTC]' further down could never be recorded.
        """

        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'vcs.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('Chronologic VCS simulator\n')
                handle.write('Using error checking mode: enabled\n')
                handle.write('Parsing design files...\n')
                handle.write('Error-[TFAFTC] Argument error in task/func call\n')

            config = profile.Profile({'tool_error_patterns': {
                'vcs': ['re:^\\s*Error-\\[[A-Za-z0-9_-]+\\]']}})

            found = rootcause.log_excerpt(path, rootcause.tool_error_patterns(config))

            self.assertIsNotNone(found)
            self.assertEqual(found[0], 'tool_error')
            self.assertIn('TFAFTC', found[1])
            self.assertNotIn('error checking mode', found[1])

    def test_vendor_pattern_still_falls_back_to_generic_error(self):
        """When no vendor line is present the generic ERROR must still work."""

        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'unknown.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('some output\n')
                handle.write('ERROR: something broke\n')

            config = profile.Profile({'tool_error_patterns': {
                'vcs': ['re:^\\s*Error-\\[[A-Za-z0-9_-]+\\]']}})

            found = rootcause.log_excerpt(path, rootcause.tool_error_patterns(config))

            self.assertIsNotNone(found)
            self.assertEqual(found[0], 'tool_error')
            self.assertIn('something broke', found[1])


class WarningLevelNoiseTests(unittest.TestCase):
    """A warning notice that happens to contain 'error' is not a failure."""

    def _excerpt(self, line):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'x.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('tool output header\n' + line + '\n')

            return rootcause.log_excerpt(path)

    def test_tat_report_warning_is_not_tool_error(self):
        self.assertIsNone(self._excerpt(
            'POST_SESSION - WARNING - Issue while generating TAT report b"VSIF processing '
            'error: failed to parse value \'/ic/proj/orca/jtv_vdm/vmgr_db_profile_o'))

    def test_license_expiry_warning_is_not_license_root_cause(self):
        self.assertIsNone(self._excerpt(
            'Warning : License for product VCS-BASE-COMPILE will expire within 4 days, '
            'on: 25-dec-2026.'))

    def test_vendor_warning_token_is_not_command_error(self):
        self.assertIsNone(self._excerpt(
            'xmvlog: *W,NOTIND: unable to access -INCDIR /x (No such file or directory).'))

    def test_warning_line_with_nonzero_error_count_stays_evidence(self):
        found = self._excerpt('WARNING: 3 errors detected: Error-[TFAFTC] Argument error')

        self.assertIsNotNone(found)
        self.assertEqual(found[0], 'tool_error')

    def test_warning_line_with_hard_failure_phrase_stays_evidence(self):
        found = self._excerpt('xmsim: *W,NOLICI: License initialization failed.')

        self.assertIsNotNone(found)
        self.assertEqual(found[0], 'license')

    def test_license_expiry_phrasings_are_not_evidence(self):
        for line in ('Your license will expire in 3 days!',
                     'WARNING<LIC.102> License will expire in 2 day(s).  Contact ANSYS, Inc.',
                     'AVERY_LIC: Warning, license avyucie will expire within 4 days.'):
            self.assertIsNone(self._excerpt(line), line)

    def test_warnning_typo_warning_is_not_evidence(self):
        self.assertIsNone(self._excerpt(
            'Warnning: The feature name "zNetgen_LargeLUTs" in smart_metric.info '
            'does not match with expection, might cause error.'))

    def test_warning_line_with_error_channel_stays_evidence(self):
        for line, expected in (
                ('Warning: FATAL: simulation aborted', 'tool_error'),
                ('Error: warning threshold exceeded, aborting', 'tool_error'),
                ('WARNING: Time limit exceeded for this job', 'walltime'),
                ('Warning: assertion failed in tb_top', 'test_failure')):
            found = self._excerpt(line)

            self.assertIsNotNone(found, line)
            self.assertEqual(found[0], expected, line)

    def test_real_error_line_after_warning_is_found(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'x.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('POST_SESSION - WARNING - Issue while generating TAT report b"'
                             'VSIF processing error: failed to parse value\n')
                handle.write('Error-[TFAFTC] Argument error in task/func call\n')

            found = rootcause.log_excerpt(path)

            self.assertIsNotNone(found)
            self.assertEqual(found[0], 'tool_error')
            self.assertIn('TFAFTC', found[1])


class SnapshotTokenAccuracyTests(unittest.TestCase):
    """Snapshot sniff tokens must not fire on benign text.

    `snapshot_error_patterns` decides two things: which log files count as
    error-bearing, and which lines go into the stored snippet. A token that
    also matches a banner ("Using error checking mode") or a Tcl variable
    ("catch {...} error") makes the whole root-cause chain report the wrong
    thing — the snippet is frozen at the noise line and the real diagnostic
    further down is never read.
    """

    def _profile(self):
        # The shipped profile.json is what production runs with; an empty
        # Profile would fall back to the code defaults and miss the config.
        return profile.Profile.load()

    def test_benign_error_words_do_not_count_as_evidence(self):
        from engine import snapshot

        benign_lines = [
            'Using error checking mode: enabled',
            '# Writing log to error.log',
            'set error_count 0',
            'if {[catch {source setup.tcl} error]} { puts "retry" }',
            'Synthesis done. 0 error(s).',
        ]

        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'benign.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('\n'.join(benign_lines) + '\n')

            status, snippet = snapshot.extract_error_snippet(path, self._profile())

            self.assertEqual(status, 'no_error',
                             '无错误的 banner/变量名不应被存成错误片段：%r' % snippet)

    def test_real_count_next_to_zero_count_keeps_the_line(self):
        # "Errors: 5, Warnings: 0" carries a real failure count; the benign
        # zero on Warnings must not discard the whole line.
        from engine import snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for line in ('Errors: 5, Warnings: 0',
                     'Error: 1, Warning: 0',
                     'Fatal: 2, Warnings: 0',
                     'ERROR: 0x8000',
                     'assertion failed: count == 0'):
            self.assertTrue(snapshot._line_has_error(line, pattern_list),
                            '真错误计数不应被同行的零计数项掩盖：%s' % line)

    def test_negated_and_zero_counts_are_not_evidence(self):
        # Saying "nothing went wrong" is the opposite of evidence, however
        # it is phrased. A zero that counts something else ("0 device(s)")
        # is a real failure.
        from engine import snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for line in ('no errors detected',
                     '0 errors detected',
                     '0 errors found',
                     'no fatal occurred',
                     'no error while running',
                     'error-free run completed',
                     'completed without errors',
                     'Errors: 0',
                     'Fatal: 0',
                     'Errors detected: 0',
                     'Total errors: 0',
                     'Error: none',
                     'error: N/A',
                     'errors: 0x1234'):
            self.assertFalse(snapshot._line_has_error(line, pattern_list),
                             '零/否定计数不应成为错误证据：%s' % line)

    def test_reported_counts_are_judged_by_the_number(self):
        # A count beats the keyword: the same word is benign at 0 and a
        # failure at 5, and one zero must not wipe the rest of the line.
        from engine import snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for line in ('Errors: 5, Warnings: 0',
                     'Error: 1, Warning: 0',
                     'Total errors: 3',
                     '3 errors detected in module top',
                     'WARNING: 3 errors',
                     '0 errors, then ERROR: boom',
                     'Errors: 0.5x margin exceeded',
                     # lowercase plural diagnostics the pre-check admits
                     'errors: 3 in module top',
                     'failure: cannot open file input.v',
                     'errors encountered: 5'):
            self.assertTrue(snapshot._line_has_error(line, pattern_list),
                            '非零错误计数是真错误：%s' % line)

    def test_fatal_with_zero_device_count_is_still_evidence(self):
        # "Fatal: 0 device(s) responded" — the 0 counts devices, the line is a
        # real fatal.
        from engine import snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for line in ('Fatal: 0 device(s) responded', 'CRITICAL: 0 files corrupted'):
            self.assertTrue(snapshot._line_has_error(line, pattern_list),
                            '零计数属于别的量而非错误数时仍是真错误：%s' % line)

    def test_lowercase_vendor_phrasings_are_evidence(self):
        # Vendors write lowercase diagnostics without the punctuation the
        # token list keys on; dropping the bare 'error' token must not lose
        # them.
        from engine import snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for line in ('3 errors detected in module top',
                     'internal error detected',
                     'error detected on port',
                     'error {VERI-2912 cannot assign type}',
                     'critical: too many iterations',
                     'fatal error: cannot open file'):
            self.assertTrue(snapshot._line_has_error(line, pattern_list),
                            '小写厂商错误格式不应漏检：%s' % line)

    def test_hex_code_diagnostics_survive_the_count_exemption(self):
        # "errors: 0x1234" is a code, but "Error: 0x8000" is a diagnostic
        # rootcause still classifies — the exemption must only cover the
        # lowercase count-label spelling, or the analyzer loses the log.
        from engine import rootcause, snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for line in ('Error: 0x8000: invalid argument',
                     'error: 0x1 occurred in parser',
                     'Error: 0x2100 cannot open file'):
            self.assertTrue(snapshot._line_has_error(line, pattern_list),
                            'hex 错误码诊断行不应被计数豁免吞掉：%s' % line)

            with tempfile.TemporaryDirectory() as base:
                path = os.path.join(base, 'x.log')

                with open(path, 'w', encoding='utf-8') as handle:
                    handle.write('tool output header\n' + line + '\n')

                self.assertEqual(snapshot.extract_error_snippet(path, profile.Profile.load())[0], 'ok',
                                 '端到端：hex 错误码日志必须被存证：%s' % line)
                self.assertIsNotNone(rootcause.log_excerpt(path, rootcause.tool_error_patterns(profile.Profile.load())),
                                     'rootcause 必须能分类该类日志：%s' % line)

    def test_snapshot_covers_every_rootcause_signal(self):
        """Snapshot is the cheap superset of root-cause evidence: a line the
        analyzer can classify must still be captured before the log is gone
        (30 days), whatever wording it uses."""
        from engine import rootcause, snapshot

        config = profile.Profile.load()
        pattern_list = tuple(config.snapshot_error_patterns)

        for line in ('Unhandled exception at line 5',
                     'test failed: tb.v',
                     'simulation failed',
                     'permission denied',
                     'time limit exceeded',
                     'memory limit exceeded',
                     'cannot allocate memory',
                     'unbound variable x',
                     'invalid command name "foo"',
                     "bash: line 3: syntax error near unexpected token",
                     'License error: checkout failed',
                     'fatal error mismatch detected'):
            self.assertTrue(snapshot._line_has_error(line, pattern_list),
                            'snapshot 必须捕获 rootcause 可识别的形态：%s' % line)

            with tempfile.TemporaryDirectory() as base:
                path = os.path.join(base, 'x.log')

                with open(path, 'w', encoding='utf-8') as handle:
                    handle.write(line + '\n')

                self.assertEqual(snapshot.extract_error_snippet(path, config)[0], 'ok',
                                 '端到端：该类日志必须被存证：%s' % line)
                self.assertIsNotNone(rootcause.log_excerpt(path, rootcause.tool_error_patterns(config)),
                                     'rootcause 必须能分类该类日志：%s' % line)

    def test_log_file_names_are_not_evidence(self):
        # "Writing log to error.log" names a file; it is not a failure.
        from engine import snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for line in ('Writing log to error.log',
                     'tee error.log',
                     'cat error.log',
                     '# Writing log to error.log'):
            self.assertFalse(snapshot._line_has_error(line, pattern_list),
                             'error.log 是文件名，不是错误证据：%s' % line)

    def test_prefilter_is_a_superset_of_line_judgment(self):
        """The cheap block pre-check must never skip a chunk the line pass
        would have accepted — otherwise a file whose only evidence is a
        count line ("Total errors: 3") is silently dropped."""
        from engine import snapshot

        pattern_list = tuple(profile.Profile.load().snapshot_error_patterns)

        for text in ('Run complete\nTotal errors: 3\nexit\n',
                     '3 errors\n',
                     'FAILURES: 2\n',
                     'all good\nnothing\n',
                     'Using error checking mode: enabled\n',
                     'run.sh: line 3: syntax error near unexpected token\n',
                     'Errors: 0\n'):
            line_verdict = any(snapshot._line_has_error(line, pattern_list)
                              for line in text.splitlines())

            self.assertEqual(snapshot._has_error_token(text, pattern_list), line_verdict,
                             '预筛必须与逐行判定等价：%r' % text)

    def test_benign_schedule_banners_do_not_stop_the_descent(self):
        # Wrapper banners ("Total walltime: 300s", flexlm up) live at the cwd
        # root while the real error sits in a deeper dir; find_error_logs
        # stops at the first error-bearing level, so a bare banner token
        # would permanently hide the real log.
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            work_dir = os.path.join(base, 'work')
            os.makedirs(work_dir)
            banner_path = os.path.join(base, 'run.log')
            error_path = os.path.join(work_dir, 'innovus.log')

            with open(banner_path, 'w', encoding='utf-8') as handle:
                handle.write('LSF wrapper started\n')
                handle.write('Total walltime: 300s / CPU time used: 120s\n')
                handle.write('flexlm license server is up\n')

            with open(error_path, 'w', encoding='utf-8') as handle:
                handle.write('Cadence Innovus log\n')
                handle.write('Error-[TFAFTC] Argument error in task/func call\n')

            found_list = snapshot.find_error_logs(base, profile.Profile.load(), {})

            self.assertIn(error_path, found_list,
                          '浅层调度横幅不得拦停对深层真错误的下钻')

    def test_real_error_beyond_benign_banner_is_reached(self):
        from engine import snapshot

        # Small chunks so the banner and the real error land in different
        # chunks; the sniff must not stop on the banner.
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'vcs.log')
            filler = 'normal compile line ' + 'x' * 40 + '\n'

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('Using error checking mode: enabled\n')
                handle.write('Writing log to error.log\n')
                handle.write(filler * 60)
                handle.write('Error-[TFAFTC] Argument error in task/func call\n')

            # Start from the shipped profile — the regression is the shipped
            # token list early-exiting on a banner — and only shrink the
            # scan budgets.
            sniff_profile = profile.Profile(dict(
                profile.Profile.load().data,
                snapshot_scan_chunk_bytes=1024,
                snapshot_scan_full_bytes=1024 * 1024,
                snapshot_context_lines=1,
                snapshot_head_lines=3,
                snapshot_tail_lines=2,
            ))
            status, snippet = snapshot.extract_error_snippet(path, sniff_profile)

            self.assertEqual(status, 'ok')
            self.assertIn('TFAFTC', snippet,
                          '首块的无害 banner 不应让扫描提前收工，真错误在后续块')


class ReportFilesNotTreatedAsLogsTests(unittest.TestCase):
    """A timing/QoR report is not a log: its "Errors: 0 / Fatal: 0" summary
    rows must not become root-cause evidence for a failed job."""

    def test_report_summary_does_not_become_evidence(self):
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'report_qor.rpt')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('  Timing Report\n')
                handle.write('  Critical Path Slack: -0.123\n')
                handle.write('  Total messages: 54861\n')
                handle.write('  Errors: 0, Warnings: 54861, Fatal: 0\n')

            status, snippet = snapshot.extract_error_snippet(path, profile.Profile.load())

            self.assertEqual(status, 'no_error',
                             'QoR 报告的统计摘要行不应被当作错误证据：%r' % snippet)

    def test_find_error_logs_skips_report_files(self):
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            report_path = os.path.join(base, 'report_qor.rpt')

            with open(report_path, 'w', encoding='utf-8') as handle:
                handle.write('  Critical Path Slack: -0.123\n')
                handle.write('  Errors: 0, Warnings: 54861, Fatal: 0\n')

            config = profile.Profile.load()

            # Belt and braces: the shipped profile must not list *.rpt at all,
            # AND even if a site adds it the zero-count/critical-path guards
            # must keep the report out of the evidence set.
            self.assertFalse([g for g in config.snapshot_log_globs if g.startswith('*.rpt')],
                             '报告文件不应出现在随包日志 globs 中')
            self.assertEqual(snapshot.find_error_logs(base, config, {}), [],
                             '报告文件不应被当作 error-bearing 日志')

            # And prove the guard, not just the config: force the glob back on.
            forced = profile.Profile(dict(config.data,
                                          snapshot_log_globs=list(config.snapshot_log_globs) + ['*.rpt']))
            self.assertEqual(snapshot.find_error_logs(base, forced, {}), [],
                             '即使站点把 *.rpt 加回 globs，零计数/关键路径行也不得成为证据')


class ScriptFilesDoNotOutrankLogsTests(unittest.TestCase):
    """`<tool>.cmd` is a Tcl input script; its `catch {...} error` must not
    be preferred over the real failure in `<tool>.log`."""

    def test_log_wins_over_script(self):
        from engine import snapshot

        with tempfile.TemporaryDirectory() as base:
            # A *.cmd is a command/script log; its own copy of an error line
            # must not outrank the tool's real log ('c' < 'l' on the alphabet).
            with open(os.path.join(base, 'innovus.cmd'), 'w', encoding='utf-8') as handle:
                handle.write('# command log\n')
                handle.write('**ERROR: replayed from the script\n')

            with open(os.path.join(base, 'innovus.log'), 'w', encoding='utf-8') as handle:
                handle.write('Cadence Innovus\n')
                handle.write('**ERROR: (LIC-3): License checkout failed\n')

            # The shipped globs no longer list *.cmd, so a site that adds it
            # back is exactly the case this ordering has to survive.
            config = profile.Profile(dict(
                profile.Profile.load().data,
                snapshot_log_globs=list(profile.Profile.load().snapshot_log_globs) + ['*.cmd']))
            found_list = snapshot.find_error_logs(base, config, {})
            self.assertEqual(os.path.basename(found_list[0]), 'innovus.log',
                             '真日志必须排在 .cmd 前面（classify 取第一个有证据的）')
            record = {'job': '1', 'exit_code': '1', 'term_signal': '', 'command': 'innovus -batch'}

            result = rootcause.classify(record, log_paths=found_list, profile=config)

            self.assertEqual(result['category'], 'license',
                             '应识别出 license 失败，而不是 .cmd 里的 Tcl 变量名：%r' % result)
            self.assertEqual(result['confidence'], 'high')


class LogExcerptCacheTests(unittest.TestCase):
    """Caching must not change what log_excerpt reports."""

    def setUp(self):
        rootcause._LOG_EXCERPT_CACHE.clear()
        self.addCleanup(rootcause._LOG_EXCERPT_CACHE.clear)

    def _write(self, text):
        handle, path = tempfile.mkstemp(suffix='.log')

        with os.fdopen(handle, 'w', encoding='utf-8') as stream:
            stream.write(text)

        self.addCleanup(os.unlink, path)
        return path

    def test_generator_patterns_are_consumed_once(self):
        path = self._write('Using error checking mode\nMYVENDOR-777 diagnostic\n')
        patterns = (re.compile(r'MYVENDOR-777'),)

        expected = rootcause.log_excerpt(path, patterns)

        rootcause._LOG_EXCERPT_CACHE.clear()
        found = rootcause.log_excerpt(path, (p for p in patterns))

        self.assertEqual(expected, found)
        self.assertIn('MYVENDOR-777', found[1])

    def test_cache_is_bounded_lru(self):
        old_limit = rootcause._LOG_EXCERPT_CACHE_LIMIT
        rootcause._LOG_EXCERPT_CACHE_LIMIT = 2
        self.addCleanup(setattr, rootcause, '_LOG_EXCERPT_CACHE_LIMIT', old_limit)

        first = self._write('license: cannot checkout\n')
        second = self._write('Error-[ABC] boom\n')
        third = self._write('out of memory\n')

        for path in (first, second, third):
            rootcause.log_excerpt(path)

        self.assertEqual(len(rootcause._LOG_EXCERPT_CACHE), 2)
        self.assertNotIn(first, [k[0] for k in rootcause._LOG_EXCERPT_CACHE])

        # The oldest entry was evicted, not the whole cache.
        self.assertIn(second, [k[0] for k in rootcause._LOG_EXCERPT_CACHE])
        self.assertIn(third, [k[0] for k in rootcause._LOG_EXCERPT_CACHE])

    def test_cached_result_matches_fresh_read(self):
        path = self._write('Error-[TFAFTC] Argument error\n')
        fresh = rootcause.log_excerpt(path)
        cached = rootcause.log_excerpt(path)

        self.assertEqual(fresh, cached)
        self.assertEqual(cached[0], 'tool_error')


class LogExcerptCacheLimitGuardTests(unittest.TestCase):
    """A non-positive limit must degrade to no caching, never raise."""

    def setUp(self):
        rootcause._LOG_EXCERPT_CACHE.clear()
        self.addCleanup(rootcause._LOG_EXCERPT_CACHE.clear)

    def test_zero_limit_does_not_raise(self):
        old_limit = rootcause._LOG_EXCERPT_CACHE_LIMIT
        rootcause._LOG_EXCERPT_CACHE_LIMIT = 0
        self.addCleanup(setattr, rootcause, '_LOG_EXCERPT_CACHE_LIMIT', old_limit)

        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, 'x.log')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('Error: boom\n')

            found = rootcause.log_excerpt(path)

        self.assertIsNotNone(found)
        self.assertEqual(found[0], 'tool_error')


if __name__ == '__main__':
    unittest.main()
