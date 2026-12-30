# -*- coding: utf-8 -*-
################################
# File Name   : test_core.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Dependency-free regression tests for jobMine core logic:
#               command parsing, makefile parsing, stages, storage/recovery,
#               failure semantics
################################

import contextlib
import datetime
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import (aggregate, command, config_parser, deconstruct, makefile, mine,  # noqa: E402
                    recovery, rootcause, source, stats, storage, tune)
from engine.profile import Profile  # noqa: E402


class CommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = Profile.load()

    def test_make_target_options_and_redirection(self):
        cases = {
            'make run': 'run',
            'make -f Makefile.x run': 'run',
            'make -k -j32 run': 'run',
            'make --file Makefile.x run': 'run',
            'make run >& log': 'run',
            'make run 2>&1': 'run',
            'make 2>&1 run': 'run',
            'make -l 2.5 run': 'run',
        }

        for text, expected in cases.items():
            self.assertEqual(command.make_target(text, self.profile), expected, text)

    def test_make_directory_option_is_not_the_cwd_makefile(self):
        # -C/--directory runs another directory's Makefile, which the
        # deconstructor never reads: naming its target here would parse the
        # job cwd's Makefile instead.
        for text in ('make -C dir run', 'make -Cdir run', 'make --directory=dir run',
                     'make --directory dir run'):
            self.assertIsNone(command.make_target(text, self.profile), text)
            self.assertFalse(command.is_make_head(text, self.profile), text)

    def test_make_pipeline_option_is_not_a_make_option(self):
        # A -C after the pipe belongs to the other command, not to make.
        self.assertEqual(command.make_target('make all 2>&1 | grep -C 5 ERROR', self.profile), 'all')
        self.assertTrue(command.is_make_head('make all | tee -C log', self.profile))

    def test_make_target_redirect_without_target(self):
        self.assertIsNone(command.make_target('make >& log', self.profile))

    def test_make_target_pipe_is_not_a_target(self):
        self.assertIsNone(command.make_target('make -j8 2>&1 | tee build.log'))

    def test_make_target_before_pipe_is_kept(self):
        self.assertEqual(command.make_target('make all | tee build.log'), 'all')

    def test_wrapper_prefix_does_not_swallow_and_chain(self):
        # "cd X && tool; cleanup" must keep tool as the payload; consuming the
        # '&&' separator keeps a bare '&&' out of the stripped text.
        cases = {
            'cd /proj && make all': 'make all',
            'cd /p/a && ./run.sh; rm -rf t': 'script:run.sh',
            'export A=1 && make all': 'make all',
            'source env.csh && run.sh': 'script:run.sh',
            'cd /proj && cd /proj/x && innovus -f a.tcl': 'cmd:innovus',
            'cd /p/a; ./run.sh': 'script:run.sh',
            'export A=1; make all': 'make all',
        }

        for text, expected in cases.items():
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

    def test_normalized_digit_suffix_stays_real_flow(self):
        # Only an explicit generated_head_pattern may classify a flow as gen:;
        # a normalized "<N>" suffix alone must not swallow real tools.
        self.assertEqual(command.skeleton('calibre_2024 -drc top', self.profile),
                         'cmd:calibre_<N>')
        self.assertEqual(command.skeleton('innovus_2023', self.profile), 'cmd:innovus_<N>')
        self.assertEqual(command.skeleton('run1.sh', self.profile), 'script:run_<N>.sh')

    def test_background_segment_keeps_payload(self):
        self.assertEqual(command.main_segment('innovus -f x.tcl & wait', self.profile),
                         'innovus -f x.tcl &')
        self.assertEqual(command.skeleton('innovus -f x.tcl & wait', self.profile),
                         'cmd:innovus')
        self.assertEqual(
            command.skeleton('ls; innovus -f x.tcl & tail -f log', self.profile),
            'cmd:innovus')

    def test_quoted_script_head_is_classified_as_script(self):
        self.assertEqual(command.skeleton('"./run.sh" -f a', self.profile),
                         'script:run.sh')

    def test_executed_heads_descends_into_control_flow(self):
        cases = {
            'if [ -f x ]; then xrun -f a.sv; fi': ['xrun'],
            'for f in a b; do calibre -drc $f; done': ['calibre'],
            'while true; do innovus -f x.tcl; done': ['innovus'],
            'VCS_HOME=/opt/synopsys vcs -f a.f': ['vcs'],
        }

        for text, expected in cases.items():
            self.assertEqual(command.executed_heads(text, self.profile), expected, text)

    def test_submit_command_is_peeled_to_the_payload(self):
        # A script that submits a child job names the flow in the payload:
        # `bsub -q dv xrun -f a.f` runs xrun, and `-q` consumes "dv" so the
        # queue name is never taken for the command.
        cases = {
            'bsub -q dv xrun -f a.f': 'cmd:xrun',
            'bsub -J j1 vcs -f b.f': 'cmd:vcs',
            'bsub -Is -q ph1331 verdi -dbdir x.daidir': 'cmd:verdi',
            'qsub -q dv vcs -f b.f': 'cmd:vcs',
        }

        for text, expected in cases.items():
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

        self.assertEqual(command.executed_heads('bsub -q dv xrun -f a.f', self.profile),
                         ['xrun'])

    def test_submit_option_value_with_spaces_stays_one_token(self):
        # `-R "rusage[mem=4000] span[ptile=1]"` is the standard multi-slot
        # request; the quoted value must not be split into words.
        cases = {
            'bsub -n 8 -R "rusage[mem=4000] span[ptile=1]" -q dv innovus -f x':
                'cmd:innovus',
            'bsub -m "hostA hostB" innovus -f x.tcl': 'cmd:innovus',
        }

        for text, expected in cases.items():
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

        self.assertEqual(
            command.executed_heads(
                'bsub -n 8 -R "rusage[mem=4000] span[ptile=1]" -q dv innovus -f x',
                self.profile),
            ['innovus'])

    def test_submit_log_options_do_not_hide_the_payload(self):
        for text in ('bsub -oo out.log xrun -f a.f', 'bsub -eo err.log vcs -f b.f'):
            self.assertNotIn('log', command.skeleton(text, self.profile), text)

        self.assertEqual(command.executed_heads('bsub -oo out.log xrun -f a.f', self.profile),
                         ['xrun'])

    def test_shell_c_chain_keeps_every_tool(self):
        # Two `bash -c` payloads joined by `&&` are two tools, not one.
        self.assertEqual(
            command.executed_heads(
                'bash -lc "innovus -f a.tcl" && bash -lc "calibre -drc top"', self.profile),
            ['innovus', 'calibre'])

    def test_bare_submit_command_is_noise(self):
        for text in ('bsub', 'qsub', 'sbatch'):
            self.assertTrue(command.skeleton(text, self.profile).startswith('noise:'), text)

    def test_subshell_group_does_not_leak_closing_paren(self):
        # A subshell group `( cd $WS && make -j8 > log )` must resolve to the
        # inner make, not `make )` (the closing paren used to become the target).
        command_text = (
            "( cd $WS && rm -f jcore_tlm_vp && make -j8 > /tmp/s71ad_build.log 2>&1 )"
            ";if [ ! -x $WS/jcore_tlm_vp ]; then echo BUILD-FAILED; fi")
        self.assertEqual(command.skeleton(command_text, self.profile), 'cmd:make')

        # A group followed by a redirect/pipe/background/|| suffix must still
        # resolve to the inner make (the suffix is not part of the target).
        for suffix in ('> /tmp/x.log 2>&1', '&', '| tee log', '|| exit 1'):
            text = '(cd /x && make -j8) ' + suffix
            self.assertEqual(command.skeleton(text, self.profile), 'cmd:make', text)

        # A group inside if/then or for/do keeps its payload too.
        for text in ('if [ -f x ]; then (cd /x && make -j8); fi',
                     'for f in a; do (cd /x && make -j8); done'):
            self.assertEqual(command.skeleton(text, self.profile), 'cmd:make', text)

    def test_group_redirect_suffix_is_not_taken_as_the_payload(self):
        # When every segment inside the group is skipped (here `make clean`),
        # the trailing redirect of the group must not become the payload:
        # it is not a command, so the flow stays classified as make cleanup
        # instead of degrading to `junk:>` (F21260).
        for text in ('( cd /x && make clean ) > build.log 2>&1',
                     '( make clean ) > build.log',
                     'bash -c "( make clean ) > build.log"'):
            self.assertNotEqual(command.skeleton(text, self.profile), 'junk:>', text)
            self.assertFalse(
                command.main_segment(text, self.profile).startswith('>'), text)

    def test_clean_target_only_swallowed_when_it_is_the_whole_target(self):
        # `make clean all` and `make clean && make sim` still run a real build
        # target; they must not be reduced to noise.
        self.assertEqual(command.skeleton('make clean all', self.profile), 'make all')
        self.assertEqual(command.skeleton('make -j8 clean all', self.profile), 'make all')
        self.assertEqual(command.skeleton('make clean && make sim', self.profile),
                         'make sim')
        self.assertEqual(command.skeleton('make clean; make run', self.profile),
                         'make run')

    def test_generated_numbered_probe_and_run_build(self):
        # Underscore-numbered variants (`probe_12.py`, `run_build_12.sh`) are
        # not normalized to <N>; the pattern must still catch them.
        for text, expected in (
                ('python3 probe_12.py', 'gen:probe_12.py'),
                ('python3 probe_1.py', 'gen:probe_1.py'),
                ('bash run_build_12.sh', 'gen:run_build_12.sh'),
                ('bash run_build2.sh', 'gen:run_build_<N>.sh')):
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

    def test_escaped_quote_in_command_substitution_keeps_real_payload(self):
        # `python3 -c "... \\"\\",0 ..."` inside $(...) must not split on the
        # escaped quote; the payload is the later verisium command.
        command_text = (
            "bash -c 'VPORT=$(python3 -c \"import socket; s=socket.socket(); "
            "s.bind((\\\"\\\",0)); print(s.getsockname()[1]); s.close()\"); "
            "echo $HOSTNAME:$VPORT > /x; verisium -port $VPORT -db y'")
        self.assertEqual(command.skeleton(command_text, self.profile), 'cmd:verisium')

    def test_clean_target_is_noise(self):
        for text in ('make clean', 'make distclean', 'make -j8 clean'):
            self.assertTrue(command.skeleton(text, self.profile).startswith('noise:'), text)

        # A real build target that merely starts with clean stays a flow.
        self.assertEqual(command.skeleton('make clean_rom', self.profile), 'make clean_rom')

    def test_true_false_are_not_flows(self):
        for text in ('true', '/bin/true', 'false'):
            self.assertNotIn(command.skeleton(text, self.profile), ('cmd:true', 'cmd:false'),
                             text)

    def test_generated_temp_scripts_are_gen(self):
        for text, expected in (
                ('/bin/sh zSimzilla_test.log_dir/task_17_0_17', 'gen:task_17_0_<N>'),
                ('python3 probe1.py', 'gen:probe_<N>.py'),
                ('/home/weili.lw/.claude_tmp/vdet_build/run_build2.sh',
                 'gen:run_build_<N>.sh')):
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

        # A real reusable probe script stays a flow.
        self.assertEqual(command.skeleton('bash run_probe.sh', self.profile),
                         'script:run_probe.sh')

    def test_submit_stdin_redirect_keeps_the_script_as_payload(self):
        # `bsub < run.lsf` submits the script read from stdin: the script name
        # is the payload, not a redirect to drop (F10216).
        cases = {
            'bsub -q dv < run.lsf': 'cmd:run.lsf',
            'bsub < run.lsf': 'cmd:run.lsf',
            'bsub -q dv < run.lsf > out.log': 'cmd:run.lsf',
            'bsub <run.lsf': 'cmd:run.lsf',
            'bsub -q dv <run.lsf': 'cmd:run.lsf',
        }

        for text, expected in cases.items():
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

    def test_quoted_make_variable_keeps_the_real_target(self):
        # CFLAGS="-I /a -I /b" must stay one token so /a is not taken for the
        # make target and split the flow key (F10217).
        cases = {
            'make CFLAGS="-I /a -I /b" compile': 'make compile',
            'gmake TC="x y z" run': 'make run',
        }

        for text, expected in cases.items():
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

    def test_submit_payload_is_unwrapped_further(self):
        # The submitted command may itself be wrapped: the flow is the script
        # it launches, not the interpreter that launches it.
        cases = {
            'bsub -q dv bash run.sh': 'script:run.sh',
            'bsub -q orca2 -b "$NEXT" bash daily_check.sh': 'script:daily_check.sh',
            'nohup bsub -q dv xrun -f a.f': 'cmd:xrun',
        }

        for text, expected in cases.items():
            self.assertEqual(command.skeleton(text, self.profile), expected, text)

    def test_rusage_literal_stays_out_of_the_param_domain(self):
        # `rusage[mem=4000]` is a reservation, not a parameter the user passed.
        # episode_action still needs the dirty pair, so the default keeps it.
        text = 'bsub -R "rusage[mem=4000] span[ptile=1]" vcs'

        self.assertEqual(command.extract_params(text),
                         {'mem': '4000]', 'ptile': '1]'})
        self.assertEqual(command.extract_params(text, drop_rusage=True), {})
        self.assertEqual(command.extract_params('make TEST=smoke', drop_rusage=True),
                         {'TEST': 'smoke'})

    def test_episode_action_ignores_volatile_params(self):
        previous = {'outcome': 'tool_error', 'queue': 'q', 'flow_key': 'f',
                    'command': 'make SEED=1 run'}
        current = {'outcome': 'success', 'queue': 'q', 'flow_key': 'f',
                   'command': 'make SEED=2 run'}
        self.assertEqual(mine.episode_action(previous, current), ('retry', ''))

    def test_episode_action_detects_rusage_change(self):
        # The classic OOM recovery: same command, only the reservation bumped
        previous = {'outcome': 'tool_error', 'queue': 'q', 'flow_key': 'f',
                    'command': 'make sim', 'rusage_mem': 32000}
        current = {'outcome': 'success', 'queue': 'q', 'flow_key': 'f',
                   'command': 'make sim', 'rusage_mem': 48000}
        self.assertEqual(mine.episode_action(previous, current),
                         ('rusage_change', 'rusage_mem:32000->48000'))

    def test_episode_action_rusage_missing_stays_retry(self):
        previous = {'outcome': 'tool_error', 'queue': 'q', 'flow_key': 'f',
                    'command': 'make sim'}
        current = {'outcome': 'success', 'queue': 'q', 'flow_key': 'f',
                   'command': 'make sim', 'rusage_mem': 0}
        self.assertEqual(mine.episode_action(previous, current), ('retry', ''))

    def test_episode_action_rusage_in_command_not_param_change(self):
        # A literal rusage[mem=N] in the command text parses as a dirty
        # 'mem=N]' KV pair; it belongs to the rusage_change branch, not the
        # param diff
        previous = {'outcome': 'tool_error', 'queue': 'q', 'flow_key': 'f',
                    'command': 'run -R "rusage[mem=32000]" top.v',
                    'rusage_mem': 32000}
        current = {'outcome': 'success', 'queue': 'q', 'flow_key': 'f',
                   'command': 'run -R "rusage[mem=48000]" top.v',
                   'rusage_mem': 48000}
        self.assertEqual(mine.episode_action(previous, current),
                         ('rusage_change', 'rusage_mem:32000->48000'))

    def test_episode_action_rusage_literal_one_sided(self):
        # Adding -R rusage[mem=...] for the first time: only the current
        # command carries the literal, so the param diff must still leave it
        # to the rusage_change branch
        previous = {'outcome': 'tool_error', 'queue': 'q', 'flow_key': 'f',
                    'command': 'make sim', 'rusage_mem': 32000}
        current = {'outcome': 'success', 'queue': 'q', 'flow_key': 'f',
                   'command': 'run -R "rusage[mem=48000]" top.v',
                   'rusage_mem': 48000}
        self.assertEqual(mine.episode_action(previous, current),
                         ('rusage_change', 'rusage_mem:32000->48000'))

    def test_episode_action_detects_queue_and_params(self):
        previous = {'outcome': 'tool_error', 'queue': 'q1', 'flow_key': 'f',
                    'command': 'make A=1 run'}
        queue_change = dict(previous, queue='q2')
        param_change = dict(previous, command='make A=2 run')
        self.assertEqual(mine.episode_action(previous, queue_change)[0], 'queue_change')
        self.assertEqual(mine.episode_action(previous, param_change)[0], 'param_change')


class RedirectGuardTests(unittest.TestCase):
    """A bare redirect token is never the main command, whatever digits it carries."""

    @classmethod
    def setUpClass(cls):
        cls.profile = Profile.load()

    def test_digit_redirect_is_not_a_flow(self):
        self.assertNotEqual(command.skeleton('( ls ) 2>&1', self.profile), 'cmd:2>&1')

    def test_bare_background_is_not_a_flow(self):
        self.assertNotEqual(command.skeleton('( cd /a ; ls ) &', self.profile), 'junk:&')

    def test_comment_with_semicolon_does_not_swallow_payload(self):
        self.assertEqual(command.skeleton('# a;b\nmake run', self.profile), 'make run')


class MainSegmentPayloadTests(unittest.TestCase):
    """A shell_commands wrapper must not hide the make/script it carries."""

    @classmethod
    def setUpClass(cls):
        cls.profile = Profile.load()

    def test_make_payload_is_not_dropped(self):
        self.assertEqual(command.skeleton('make all && echo done', self.profile), 'make all')
        self.assertEqual(command.skeleton('make -f Makefile.x ncrun_l; echo $?', self.profile),
                         'make ncrun_l')

    def test_interpreter_payload_is_unwrapped(self):
        self.assertEqual(command.skeleton('bash run.sh && echo done', self.profile),
                         'script:run.sh')
        self.assertEqual(command.skeleton('python3 flow.py; echo done', self.profile),
                         'script:flow.py')

    def test_action_tool_is_still_skipped(self):
        self.assertEqual(command.skeleton('git clone x && make sim', self.profile), 'make sim')
        self.assertEqual(command.skeleton('tar xf a && make sim', self.profile), 'make sim')

    def test_all_noise_chain_stays_noise(self):
        self.assertEqual(command.skeleton('ls && echo done', self.profile), 'noise:echo')

    def test_bare_make_is_not_noise(self):
        # Bare make (no target) is a real command, not noise; it must agree
        # with gmake (F40378: is_utility_head used to classify make as utility).
        self.assertEqual(command.skeleton('make', self.profile), 'cmd:make')
        self.assertEqual(command.skeleton('gmake', self.profile), 'cmd:gmake')
        self.assertEqual(command.skeleton('tar xf a && make', self.profile), 'cmd:make')


class ScopeNoiseTests(unittest.TestCase):
    """A learned scope pattern must not make one key per timestamped run dir."""

    def test_timestamped_scope_falls_back_to_unscoped_key(self):
        loaded = Profile.load()
        loaded.flow_scope_patterns = ['/(top_[A-Za-z0-9_.-]+)(?:/|$)']

        cwd = ('/scratch/orca2/users/fanhengyue/jenkins/'
               'top_riscv_regr_fhy.orca_jenkins.26_12_22_12_10_18_1658/chain_0')
        key = aggregate.flow_key('vm_remote_job2 -host x', cwd, loaded)

        self.assertEqual(key, 'cmd:vm_remote_job2')

    def test_clean_scope_is_preserved(self):
        loaded = Profile.load()
        loaded.flow_scope_patterns = ['/(top_[A-Za-z0-9_.-]+)(?:/|$)']

        key = aggregate.flow_key('vm_remote_job2 -host x',
                                 '/scratch/x/users/u/top_riscv/tb/x', loaded)

        self.assertEqual(key, 'cmd:vm_remote_job2 @ top_riscv')

    def test_dated_scope_family_normalizes_instead_of_dropping(self):
        loaded = Profile.load()
        loaded.flow_scope_patterns = ['/(tb_[A-Za-z0-9_.-]+)(?:/|$)']

        key = aggregate.flow_key('vm_remote_job2 -host x',
                                 '/scratch/x/users/u/tb_chn_20261030/sim', loaded)

        self.assertEqual(key, 'cmd:vm_remote_job2 @ tb_chn')


class MineEvidenceTests(unittest.TestCase):
    def test_empty_step_chain_has_no_hash(self):
        self.assertEqual(mine.step_chain_hash({'steps': []}), '')
        self.assertEqual(mine.step_chain_hash({}), '')

    def test_interpreter_started_script_is_resolved(self):
        with tempfile.TemporaryDirectory() as cwd:
            script = os.path.join(cwd, 'run.sh')

            with open(script, 'w', encoding='utf-8') as handle:
                handle.write('#!/bin/bash\necho hi\n')

            loaded = Profile.load()
            record = {'command': 'bash run.sh', 'cwd': cwd}

            self.assertTrue(mine.has_structural_evidence('script:run.sh', record, loaded))

    def test_run_id_forms_match(self):
        # Session files use '<test>___<run_id>'; LSF uses '<test>__run_<id>'.
        index = {'one_core_test___baseLibTc': ('tool_error', '1')}

        self.assertEqual(mine.match_session_job(index, 'sess___one_core_test___baseLibTc___1'),
                         ('tool_error', '1'))
        self.assertEqual(mine.match_session_job(index, 'sess___one_core_test___baseLibTc'),
                         ('tool_error', '1'))

    def test_unknown_session_name_returns_empty(self):
        self.assertEqual(mine.match_session_job({}, 'sess___grp___case___1'), ('', ''))

    def test_session_match_honors_custom_separator(self):
        # A site using '__' as the flow-manager separator must match on '__',
        # not the default '___'. This guards against the separator being
        # hardcoded in the session-matching chain while job_parts uses profile.
        index = {'one_core_test__baseLibTc': ('tool_error', '2')}
        self.assertEqual(
            mine.match_session_job(index, 'sess__one_core_test__baseLibTc__1',
                                   separator='__'),
            ('tool_error', '2'))

    def test_empty_separator_does_not_raise(self):
        # An empty separator must not raise ValueError on str.split (profile
        # misconfiguration); it falls back to the default '___'.
        index = {'grp___case': ('ok', '0')}
        self.assertEqual(mine.match_session_job(index, 'sess___grp___case', separator=''),
                         ('ok', '0'))

    def test_session_index_like_escapes_wildcards(self):
        # '__' are LIKE wildcards; the filter must match only real occurrences,
        # not every name of length >= 2.
        import sqlite3
        conn = sqlite3.connect(':memory:')
        conn.execute('CREATE TABLE job (job_name TEXT, outcome TEXT, exit_code TEXT)')
        conn.executemany('INSERT INTO job VALUES (?, ?, ?)',
                         [('sess__grp__case__run_1', 'tool_error', '2'),
                          ('abc', 'ok', '0'), ('xy', 'ok', '0')])
        idx = mine.build_session_job_index(conn, separator='__')
        conn.close()
        # 'abc'/'xy' carry no '__' and must not enter the index
        self.assertNotIn('abc', idx)
        self.assertNotIn('xy', idx)

    def test_outcome_comes_from_failing_jobs(self):
        import collections
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as base:
            case_conn = storage.connect(os.path.join(base, 'case.db'), storage.CASE_SCHEMA)
            trace_conn = storage.connect(os.path.join(base, 'trace.db'),
                                         storage.TRACE_DAY_SCHEMA)

            try:
                cases_dict = {('cmd:xrun', '', ''): {
                    'jobs': 100, 'fails': 10, 'sample_jobs': ['1'], 'mem_list': [1024],
                    'signatures': collections.Counter({'exit=1 term=-': 10}),
                    'outcomes': collections.Counter({'success': 90, 'tool_error': 10}),
                    'fail_outcomes': collections.Counter({'tool_error': 10})}}

                mine.write_cases(case_conn, trace_conn, 'DEMO', '20261106', cases_dict,
                                 None, SimpleNamespace(wrapper_flow_patterns=()))
                row = case_conn.execute('SELECT outcome, fails FROM failure_case').fetchone()
            finally:
                case_conn.close()
                trace_conn.close()

        self.assertEqual(row, ('tool_error', 10))


class ErrorEvidenceTests(unittest.TestCase):
    """The first error line of a log must skip flag echoes and benign weak
    lines, and still find the real error behind them."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def _write(self, text):
        path = os.path.join(self.temp_dir.name, 'run.log')

        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)

        return path

    def test_flag_line_is_not_evidence(self):
        # xrun echoes its flags; -DELAYED_DPI_ERROR must never win.
        path = self._write('xrun -R -64bit -DELAYED_DPI_ERROR\n'
                           'xmvlog: *E,NOUNIT: cannot open run.f\n')

        self.assertEqual(mine.first_error_line(path), 'xmvlog: *E,NOUNIT: cannot open run.f')

    def test_only_flag_echo_yields_empty(self):
        path = self._write('xrun\n\t-R\n\t-DELAYED_DPI_ERROR\n')

        self.assertEqual(mine.first_error_line(path), '')

    def test_uvm_report_summary_is_not_evidence(self):
        path = self._write('Number of demoted UVM_FATAL reports  :    0\n'
                           'xmvlog: *E,NOUNIT: cannot open run.f\n')

        self.assertEqual(mine.first_error_line(path), 'xmvlog: *E,NOUNIT: cannot open run.f')

    def test_benign_weak_line_does_not_win(self):
        # A weak prefix line that carries no error token (a plain source-file
        # header) must be skipped; the real error line behind it wins.
        path = self._write('file: /proj/design/tb_top.sv\n'
                           'file: /proj/design/dut_pkg.sv\n'
                           '**Error: xmvlog.sv(42): syntax error\n')

        self.assertIn('**Error', mine.first_error_line(path))

    def test_weak_line_still_appends_the_real_error(self):
        path = self._write('file: /path/BusErrorUnit.v\n'
                           'xrun: *E,SNGLBNDL: cannot find the bundle\n')

        self.assertIn('xrun: *E,SNGLBNDL', mine.first_error_line(path))


class StageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = Profile.load()

    def test_condition_entries(self):
        text = 'ifeq ($(TOOL),xrun)\nrun:\n\txrun\nelse\nlint:\n\tverilator\nendif\n'
        entries = makefile.condition_entries(text, 'Makefile')
        self.assertEqual([item['target'] for item in entries], ['run', 'lint'])
        self.assertIn('ifeq', entries[0]['condition'])

    def test_target_line_drops_comment_pipe_and_inline_recipe(self):
        # 行内注释、order-only 依赖和内联 recipe 都不是依赖
        text = ('all: sim syn  # build everything\n'
                'sim: prep | common\n'
                'run: all; @echo run\n')
        _variables, targets, _recipes, _includes = makefile.parse_text(text, 'Makefile')

        self.assertEqual(targets['all'], ['sim', 'syn'])
        self.assertEqual(targets['sim'], ['prep'])
        self.assertEqual(targets['run'], ['all'])

    def test_target_specific_variable_is_not_a_rule(self):
        # target-specific 变量行不是规则：既不能变成伪依赖，也不能覆盖已有依赖
        text = ('run: run_pt\n'
                'run_pt: dep_a dep_b\n'
                'run_pt: CFG := /proj/defaults.cfg\n')
        _variables, targets, _recipes, _includes = makefile.parse_text(text, 'Makefile')

        self.assertEqual(targets['run_pt'], ['dep_a', 'dep_b'])
        self.assertEqual([item['name'] for item in _variables], [])

        chain_list, truncated = makefile.expand_chain(targets, 'run', 40)
        self.assertEqual(chain_list, ['dep_a', 'dep_b', 'run_pt', 'run'])
        self.assertFalse(truncated)

    def test_target_specific_variable_keeps_recipe_of_legal_makefile(self):
        # GNU make 允许 recipe 写在 target-specific 变量行之前，recipe 必须保留
        text = ('run_pt: dep\n'
                '\tpt_shell -f $(CFG)\n'
                'run_pt: CFG := /proj/defaults.cfg\n')
        _variables, _targets, recipes, _includes = makefile.parse_text(text, 'Makefile')

        self.assertEqual(recipes, {'run_pt': ['pt_shell -f $(CFG)']})

    def test_target_specific_variable_inside_condition_is_not_a_rule(self):
        # condition_entries 与 parse_text 共用同一 pattern，必须同样排除
        text = 'ifeq ($(CFG),pt)\nrun_pt: CFG := /proj/defaults.cfg\nrun_pt: dep\nendif\n'
        entries = makefile.condition_entries(text, 'Makefile')

        self.assertEqual([item['target'] for item in entries], ['run_pt'])

    def test_target_specific_variable_needs_no_space_before_operator(self):
        # 冒号后直接跟赋值符也是 target-specific 变量，不能进 condition_entries
        text = 'ifeq ($(CFG),pt)\nrun:=/proj/pt.cfg\nrun_pt: dep\nendif\n'
        entries = makefile.condition_entries(text, 'Makefile')

        self.assertEqual([item['target'] for item in entries], ['run_pt'])

    def test_target_specific_variable_with_make_prefixes(self):
        # export/override/private 与 ::=/!= 都是 make 的 target 变量写法
        for line in ('run_pt: export CFG := /x',
                     'run_pt: override CFG ?= /x',
                     'run_pt: private FLAGS ::= -x',
                     'run_pt: LATE != echo hi',
                     'run_pt:: CFG := /x'):
            _variables, targets, _recipes, _includes = makefile.parse_text(line, 'Makefile')

            self.assertEqual(targets, {}, line)

    def test_plain_rule_still_matches_target_pattern(self):
        # 修正则不能误伤合法规则行
        cases = (('run: dep', 'run', ['dep']), ('run:', 'run', []),
                 ('run :dep', 'run', ['dep']), ('run.pt: dep', 'run.pt', ['dep']),
                 ('run-pt: dep', 'run-pt', ['dep']),
                 ('all: sim syn  # build everything', 'all', ['sim', 'syn']))

        for line, target, expected in cases:
            _variables, targets, _recipes, _includes = makefile.parse_text(line, 'Makefile')

            self.assertEqual(targets.get(target), expected, line)

    def test_stage_of_head(self):
        self.assertEqual(mine.stage_of_head('jg_proof', self.profile), 'fv')
        self.assertEqual(mine.stage_of_head('run_calibre', self.profile), 'pv')

    def test_tool_version_keys_reads_the_command_line(self):
        # Version clues come from every job's command text, not from the one
        # job picked as the deconstruction sample.
        self.assertEqual(
            mine.tool_version_keys('module load vcs/X-2025.06-SP1 && vcs -f a.f',
                                   'cmd:vcs', self.profile),
            [('vcs', 'X-2025.06-SP1', 'module')])
        self.assertEqual(mine.tool_version_keys('vcs -f a.f', 'cmd:vcs', self.profile), [])
        self.assertEqual(mine.tool_version_keys('', 'cmd:vcs', self.profile), [])

    def test_tool_version_keys_ignores_other_tools_in_the_command(self):
        # `-loadvpi .../vipcat/11.30.108-12/...` is an argument of xrun, not a
        # tool this flow uses; the clue must not become a flow tool.
        self.assertEqual(
            mine.tool_version_keys(
                'xrun -loadvpi /ic/software/cadence/vipcat/11.30.108-12/x.so',
                'cmd:xrun', self.profile),
            [])

    def test_tool_version_keys_handles_a_scoped_flow_key(self):
        # auto_scope appends " @ scope" to the key; the tool name is still
        # the part after "cmd:".
        command = 'module load xcelium/X-2025.06 && xrun -f a.f'
        self.assertEqual(
            mine.tool_version_keys(command, 'cmd:xrun @ core', self.profile),
            [('xrun', 'X-2025.06', 'module')])

    def test_tool_version_keys_drops_make_flows_option_value(self):
        # A make flow has no tool in its key, so its module lines are real
        # environment evidence; a path that is only an option value is not.
        self.assertEqual(
            mine.tool_version_keys(
                'make sim -loadvpi /ic/software/cadence/vipcat/11.30.108-12/x.so',
                'make sim', self.profile),
            [])
        self.assertEqual(
            mine.tool_version_keys('module load xcelium/25.06.071; make compile_l',
                                   'make compile_l', self.profile),
            [('xcelium', '25.06.071', 'module')])

    def test_ambiguous_short_token_does_not_set_stage(self):
        # `ds` / `lc` / `nt` are also directory and target names, so a head
        # or makefile mentioning them must not be classified by them.
        self.assertEqual(mine.stage_of_head('run_ds_check', self.profile), 'unknown')
        self.assertEqual(mine.stage_of_head('vp_flow', self.profile), 'unknown')

        makefile_text = ['include $(PROJ)/lc/defs.mk',
                         'CFLAGS += -I$(TOOL_HOME)/ds/include',
                         'nt: all']
        self.assertEqual(deconstruct.detect_tools(makefile_text, self.profile), set())

    def test_stage_from_cwds(self):
        self.assertEqual(mine.stage_from_cwds({'/x/syn/a': 100}, self.profile), 'syn')
        self.assertEqual(mine.stage_from_cwds({'/x/syn/a': 10, '/x/pd/b': 10},
                                              self.profile), 'unknown')

    def test_outcome(self):
        self.assertEqual(mine.classify_outcome({'status': 'DONE', 'exit_code': ''}), 'success')
        self.assertEqual(mine.classify_outcome({'status': 'RUN'}), 'incomplete')
        self.assertEqual(mine.classify_outcome({'status': 'EXIT', 'exit_code': '2'}), 'tool_error')
        self.assertEqual(mine.classify_outcome({'status': 'DONE', 'term_signal': 'KILL'}),
                         'infra_kill')


class MakefileIncludeTests(unittest.TestCase):
    def test_sinclude_and_multifile_include(self):
        text = 'include a.mk b.mk\nsinclude c.mk\n-include d.mk\n'
        (_variables, _targets, _recipes, include_list) = makefile.parse_text(text, 'Makefile')

        raws = [entry['raw'] for entry in include_list]
        self.assertEqual(raws, ['a.mk', 'b.mk', 'c.mk', 'd.mk'],
                         'sinclude 与多文件 include 都必须逐个记录')

    def test_inline_comment_is_not_an_include_target(self):
        # GNU make treats '#' as a comment on non-recipe lines, so only e.mk
        # is included; the trailing words must not become fake include targets.
        text = 'include e.mk  # shared rules\n'
        (_variables, _targets, _recipes, include_list) = makefile.parse_text(text, 'Makefile')

        raws = [entry['raw'] for entry in include_list]
        self.assertEqual(raws, ['e.mk'], '行尾 # 注释不得被拆成 include 目标')

    def test_double_colon_rule_prerequisites(self):
        (_variables, targets, _recipes, _includes) = makefile.parse_text('all:: dep1\n', 'Makefile')
        self.assertEqual(targets['all'], ['dep1'], '双冒号规则的第二个冒号不得成为前置')


class ScopeCandidatePatternTests(unittest.TestCase):
    def test_candidate_pattern_admits_uppercase_block_names(self):
        import re
        scan = tune.TuneScan(Profile.load(), set(config_parser.PARSERS))

        for index in range(1200):
            scan.add('make run', f'u{index % 3}', f'/proj/Adam_DUT{index % 100}/run', 10, 'n')

        patterns_list = [item['pattern'] for item in scan.finish()['scope_candidates']]
        self.assertTrue(any(re.search(pattern, '/proj/Adam_DUT/run') for pattern in patterns_list),
                        '含大写块名的 scope 候选正则必须能匹配自身样本')

    def test_tune_scan_derives_skeleton_once_per_command(self):
        scan = tune.TuneScan(Profile.load(), set(config_parser.PARSERS))
        calls_list = []
        original = command.skeleton

        def counting(text, profile):
            calls_list.append(text)

            return original(text, profile)

        with mock.patch.object(tune.command, 'skeleton', side_effect=counting):
            for _ in range(5):
                scan.add('make run', 'u1', '/proj/tb_a', 10, 'n')

            scan.add('make build', 'u1', '/proj/tb_a', 10, 'n')

        self.assertEqual(sorted(calls_list), ['make build', 'make run'])


class StorageAndRecoveryTests(unittest.TestCase):
    def test_schema_creates_current_tables(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            tables = {row[0] for row in flow_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            flow_columns = {row[1] for row in flow_conn.execute('PRAGMA table_info(flow)')}
            self.assertEqual(storage.SCHEMA_VERSION, '8')
            self.assertIn('failure_recovery', tables)
            self.assertIn('flow_entry', tables)
            self.assertIn('flow_session', tables)
            self.assertIn('is_dispatch', flow_columns)
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

    def test_recovery_rebuild(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, _, _ = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', '20261025')
            day_conn.execute(
                "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                " term_signal, outcome) VALUES ('1','C','20261025','f','q','make A=1 run','2','','tool_error')")
            day_conn.execute(
                "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                " term_signal, outcome) VALUES ('2','C','20261025','f','q','make A=2 run','','','success')")
            flow_conn.execute("INSERT INTO episode (episode_id, cluster, user, project, cwd, date,"
                              " jobs) VALUES ('e','C','u','p','/x','20261025',2)")
            flow_conn.executemany("INSERT INTO episode_job (episode_id, job, seq, date, flow_key)"
                                  " VALUES ('e', ?, ?, '20261025', 'f')", [('1', 0), ('2', 1)])
            flow_conn.execute("INSERT INTO episode_edge (episode_id, from_job, to_job, relation,"
                              " detail) VALUES ('e','1','2','param_change','A:1->2')")
            flow_conn.commit()
            day_conn.commit()
            flow_conn.close()
            day_conn.close()

            result = recovery.rebuild(root, 'C', window_days=30, end_date='20261025')
            self.assertEqual(result['actions'], 1)
            flow_conn, _, _ = storage.open_store(root, 'C')
            row = flow_conn.execute("SELECT action_type, attempts, successes, confidence"
                                    " FROM failure_recovery").fetchone()
            # Laplace-smoothed: (1+1)/(1+2), so one lucky attempt cannot
            # outrank well-evidenced actions.
            self.assertEqual(row, ('param_change', 1, 1, 0.667))
            flow_conn.close()

    def _make_episode(self, root, left_sql, right_sql, relation='retry'):
        flow_conn, _, _ = storage.open_store(root, 'C')
        day_conn = storage.open_trace_day(root, 'C', '20261025')
        day_conn.execute(left_sql)
        day_conn.execute(right_sql)
        flow_conn.execute("INSERT INTO episode (episode_id, cluster, user, project, cwd, date,"
                          " jobs) VALUES ('e','C','u','p','/x','20261025',2)")
        flow_conn.executemany("INSERT INTO episode_job (episode_id, job, seq, date, flow_key)"
                              " VALUES ('e', ?, ?, '20261025', 'f')", [('1', 0), ('2', 1)])
        flow_conn.execute("INSERT INTO episode_edge (episode_id, from_job, to_job, relation,"
                          " detail) VALUES ('e','1','2',?,'')", (relation,))
        flow_conn.commit()
        day_conn.commit()
        flow_conn.close()
        day_conn.close()

    def test_recovery_detects_script_change(self):
        with tempfile.TemporaryDirectory() as root:
            self._make_episode(
                root,
                "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                " term_signal, outcome, structure_hash) VALUES"
                " ('1','C','20261025','f','q','make run','2','','tool_error','h1')",
                "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                " term_signal, outcome, structure_hash) VALUES"
                " ('2','C','20261025','f','q','make run','','','success','h2')")
            recovery.rebuild(root, 'C', window_days=30, end_date='20261025')
            flow_conn, _, _ = storage.open_store(root, 'C')
            row = flow_conn.execute("SELECT action_type, attempts, successes"
                                    " FROM failure_recovery").fetchone()
            self.assertEqual(row, ('script_change', 1, 1))
            flow_conn.close()

    def test_recovery_detects_manual_fix(self):
        with tempfile.TemporaryDirectory() as root:
            self._make_episode(
                root,
                "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                " term_signal, outcome, structure_hash, started_time) VALUES"
                " ('1','C','20261025','f','q','make run','2','','tool_error','h1',"
                " 'Mon Oct 26 10:00:00')",
                "INSERT INTO job (job, cluster, date, flow_key, queue, command, exit_code,"
                " term_signal, outcome, structure_hash, started_time) VALUES"
                " ('2','C','20261025','f','q','make run','','','success','h1',"
                " 'Mon Oct 26 10:30:00')")
            recovery.rebuild(root, 'C', window_days=30, end_date='20261025')
            flow_conn, _, _ = storage.open_store(root, 'C')
            row = flow_conn.execute("SELECT action_type, attempts, successes, confidence"
                                    " FROM failure_recovery").fetchone()
            self.assertEqual(row[0], 'manual_fix')
            self.assertLessEqual(row[3], 0.6)
            flow_conn.close()


class FailureSemanticsTests(unittest.TestCase):
    def test_success_exit_codes(self):
        for code in ('', '0', '-', None):
            self.assertFalse(source.is_failure_exit(code), code)

        for code in ('1', '2', '137', '255'):
            self.assertTrue(source.is_failure_exit(code), code)

    def test_failure_rate_ignores_zero(self):
        self.assertEqual(aggregate.failure_rate({'<empty>': 90, '0': 5, '2': 5}), 5.0)

    def test_signal_kill_counts_as_failure(self):
        # LSF reports a MEMLIMIT/RUNLIMIT kill with an empty exit code; the
        # signal and the EXIT status are then the only failure evidence.
        for record in ({'exit_code': '', 'term_signal': 'TERM_MEMLIMIT', 'status': 'EXIT'},
                       {'exit_code': '', 'term_signal': '', 'status': 'ZOMBI'},
                       {'exit_code': '0', 'term_signal': 'KILL', 'status': 'DONE'}):
            self.assertTrue(source.is_failure(record), record)

        self.assertFalse(source.is_failure({'exit_code': '0', 'term_signal': '-',
                                            'status': 'DONE'}))

    def test_iter_jobs_failures_only_keeps_signal_kills(self):
        with tempfile.TemporaryDirectory() as base:
            db_path = os.path.join(base, '20261105.db')
            connection = sqlite3.connect(db_path)
            connection.execute('CREATE TABLE job (job TEXT, exit_code TEXT, term_signal TEXT,'
                               ' status TEXT)')
            connection.executemany('INSERT INTO job VALUES (?, ?, ?, ?)',
                                   [('1', '0', '', 'DONE'), ('2', '', 'TERM_MEMLIMIT', 'EXIT'),
                                    ('3', '2', '', 'EXIT'), ('4', '', '', 'DONE')])
            connection.commit()
            connection.close()

            kept = [row['job'] for row in source.iter_jobs(
                db_path, ('job', 'exit_code', 'term_signal', 'status'), failures_only=True)]
            self.assertEqual(sorted(kept), ['2', '3'])

    def test_iter_jobs_legacy_schema_without_signal_columns(self):
        # An old sampling db has no term_signal/status; asking for them must
        # degrade to the exit-code-only filter instead of raising.
        with tempfile.TemporaryDirectory() as base:
            db_path = os.path.join(base, '20261105.db')
            connection = sqlite3.connect(db_path)
            connection.execute('CREATE TABLE job (job TEXT, exit_code TEXT)')
            connection.executemany('INSERT INTO job VALUES (?, ?)', [('1', '0'), ('2', '3')])
            connection.commit()
            connection.close()

            kept = [row['job'] for row in source.iter_jobs(
                db_path, ('job', 'exit_code', 'term_signal', 'status'), failures_only=True)]
            self.assertEqual(kept, ['2'])
            self.assertNotIn('term_signal', list(source.iter_jobs(db_path, ('job', 'term_signal')))[0])


class StatsTests(unittest.TestCase):
    def test_rebuild_writes_queue_stat_and_closes(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, _, _ = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', '20261025')
            day_conn.executemany(
                "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
                " exit_code, rusage_mem, max_mem, cpu_seconds, started_time, finished_time,"
                " outcome) VALUES (?, 'C', '20261025', 'u', 'p', 'q', 'make run', '/x', ?,"
                " '1000', ?, '10', 'Mon Oct 25 10:00:00', 'Mon Oct 25 10:01:00', ?)",
                [('1', '', '500', 'success'), ('2', '2', '900', 'tool_error')])
            day_conn.commit()
            flow_conn.close()
            day_conn.close()

            result = stats.rebuild(root, 'C', Profile.load(), window_days=30, end_date='20261025')

            self.assertEqual(result['start'], '20260926')

            skipped = stats.rebuild(root, 'C', Profile.load(), window_days=5, end_date='20261025')
            self.assertTrue(skipped['skipped'])

            forced = stats.rebuild(root, 'C', Profile.load(), window_days=5,
                                   end_date='20261025', force=True)
            self.assertFalse(forced.get('skipped', False))
            flow_conn, _, _ = storage.open_store(root, 'C')
            rows = flow_conn.execute('SELECT queue, jobs FROM queue_stat').fetchall()
            self.assertEqual(rows, [('q', 2)])
            flow_conn.close()

    def test_queue_efficiency_is_mean_parallelism_not_ratio_of_percentiles(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, _, _ = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', '20261025')
            # 1000 single-core jobs (cpu == runtime) + 20 sixteen-core jobs:
            # mean parallelism is ~9.2, while cpu_p95/runtime_p95 would be 1.0.
            rows_list = [(str(index), '1', '60', '60') for index in range(1000)]
            rows_list += [(str(1000 + index), '16', '57600', '3600') for index in range(20)]
            day_conn.executemany(
                "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
                " exit_code, rusage_mem, max_mem, cpu_seconds, started_time, finished_time,"
                " outcome) VALUES (?, 'C', '20261025', 'u', 'p', 'q', 'make run', '/x', '',"
                " '1000', '500', ?, ?, ?, 'success')",
                [(job, cpu, 'Mon Oct 25 10:00:00',
                  f'Mon Oct 25 {10 + int(runtime) // 3600:02d}:{int(runtime) % 3600 // 60:02d}:00')
                 for job, _slots, cpu, runtime in rows_list])
            day_conn.commit()
            flow_conn.close()
            day_conn.close()

            stats.rebuild(root, 'C', Profile.load(), window_days=30, end_date='20261025', force=True)
            flow_conn, _, _ = storage.open_store(root, 'C')
            efficiency = flow_conn.execute('SELECT efficiency FROM queue_stat').fetchone()[0]
            flow_conn.close()

        self.assertGreater(efficiency, 5.0)

    def test_flow_key_is_derived_once_per_command_and_cwd(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, _, _ = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', '20261025')
            day_conn.executemany(
                "INSERT INTO job (job, cluster, date, user, project, queue, command, cwd,"
                " exit_code, rusage_mem, max_mem, cpu_seconds, started_time, finished_time,"
                " outcome) VALUES (?, 'C', '20261025', 'u', 'p', 'q', ?, ?, '', '1000',"
                " '500', '10', 'Mon Oct 25 10:00:00', 'Mon Oct 25 10:01:00', 'success')",
                [('1', 'make run', '/x'), ('2', 'make run', '/x'), ('3', 'make build', '/y')])
            day_conn.commit()
            flow_conn.close()
            day_conn.close()

            calls_list = []
            original = stats.aggregate.flow_key

            def counting(command, cwd, profile):
                calls_list.append((command, cwd))

                return original(command, cwd, profile)

            with mock.patch.object(stats.aggregate, 'flow_key', side_effect=counting):
                stats.rebuild(root, 'C', Profile.load(), window_days=30,
                              end_date='20261025', force=True)

        self.assertEqual(sorted(calls_list), [('make build', '/y'), ('make run', '/x')])


class SnapshotCleanupTests(unittest.TestCase):
    def test_old_snapshot_directory_and_day_file_are_removed(self):
        with tempfile.TemporaryDirectory() as root:
            base = storage.store_dir(root, 'C')
            old_dir = os.path.join(base, 'snapshot', '20200101')
            os.makedirs(old_dir)
            old_file = os.path.join(old_dir, '1_out.log')

            with open(old_file, 'w', encoding='utf-8') as handle:
                handle.write('x')

            day_conn = storage.open_trace_day(root, 'C', '20200101')
            day_conn.execute("INSERT INTO snapshot (job, kind, src_path, dst_path, size, mtime,"
                             " taken_at, status) VALUES ('1','output','s',?,1,'','2020-01-01','ok')",
                             (old_file,))
            day_conn.commit()
            day_conn.close()

            targets = storage.cleanup_targets(root, 'C')
            removed = storage.cleanup(targets, {'snapshot': 30, 'job': 30})

            self.assertFalse(os.path.exists(old_dir))
            self.assertFalse(os.path.exists(storage.trace_day_path(root, 'C', '20200101')))
            self.assertEqual(removed.get('job_days'), 1)

    def test_missing_snapshot_clears_completed_day_marker(self):
        with tempfile.TemporaryDirectory() as root:
            base = storage.store_dir(root, 'C')
            date_text = (datetime.date.today() - datetime.timedelta(days=1)).strftime('%Y%m%d')
            date_dir = os.path.join(base, 'snapshot', date_text)
            os.makedirs(date_dir)
            missing_file = os.path.join(date_dir, '1_out.log')

            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', date_text)
            day_conn.execute("INSERT INTO snapshot (job, kind, src_path, dst_path, size, mtime,"
                             " taken_at, status) VALUES ('1','output','s',?,1,'','2020-01-01','ok')",
                             (missing_file,))
            trace_conn.execute("INSERT INTO meta (key, value) VALUES (?, 'stamp')",
                               (f'snapshot_done_{date_text}',))
            trace_conn.commit()
            day_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()
            day_conn.close()

            storage.cleanup(storage.cleanup_targets(root, 'C'), {'snapshot': 30})

            day_check = storage.connect_ro(storage.trace_day_path(root, 'C', date_text))
            marker_check = storage.connect_ro(os.path.join(base, 'trace.db'))

            try:
                status = day_check.execute(
                    "SELECT status FROM snapshot WHERE job = '1'").fetchone()[0]
                marker = marker_check.execute(
                    'SELECT value FROM meta WHERE key = ?',
                    (f'snapshot_done_{date_text}',)).fetchone()
            finally:
                day_check.close()
                marker_check.close()

            self.assertEqual(status, 'missing')
            self.assertIsNone(marker)

    def test_skipped_snapshot_keeps_completed_day_marker(self):
        with tempfile.TemporaryDirectory() as root:
            base = storage.store_dir(root, 'C')
            date_text = (datetime.date.today() - datetime.timedelta(days=1)).strftime('%Y%m%d')
            date_dir = os.path.join(base, 'snapshot', date_text)
            os.makedirs(date_dir)
            missing_file = os.path.join(date_dir, '1_never_created.log')

            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', date_text)
            day_conn.execute("INSERT INTO snapshot (job, kind, src_path, dst_path, size, mtime,"
                             " taken_at, status) VALUES ('1','output','/gone',?,NULL,'','2020-01-01','skipped')",
                             (missing_file,))
            trace_conn.execute("INSERT INTO meta (key, value) VALUES (?, 'stamp')",
                               (f'snapshot_done_{date_text}',))
            trace_conn.commit()
            day_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()
            day_conn.close()

            storage.cleanup(storage.cleanup_targets(root, 'C'), {'snapshot': 30})

            day_check = storage.connect_ro(storage.trace_day_path(root, 'C', date_text))
            marker_check = storage.connect_ro(os.path.join(base, 'trace.db'))

            try:
                status_row = day_check.execute(
                    "SELECT status FROM snapshot WHERE job = '1'").fetchone()
                marker = marker_check.execute(
                    'SELECT value FROM meta WHERE key = ?',
                    (f'snapshot_done_{date_text}',)).fetchone()
            finally:
                day_check.close()
                marker_check.close()

            # Legacy 'skipped' rows (source vanished, no artifact) are deleted
            # outright; the day marker survives because nothing was captured.
            self.assertIsNone(status_row)
            self.assertIsNotNone(marker)


class RootCauseTests(unittest.TestCase):
    def base(self, **overrides):
        record = {'job': '1', 'date': '20261025', 'flow_key': 'make run',
                  'command': 'make run', 'exit_code': '2', 'term_signal': '',
                  'outcome': 'tool_error', 'rusage_mem': '1000', 'max_mem': '100',
                  'run_limit': '', 'started_time': '', 'finished_time': ''}
        record.update(overrides)

        return record

    def test_oom_by_memory_ratio(self):
        # A non-make flow has no exit-code meaning: the memory ratio is the
        # only signal, so it is reported with medium confidence.
        result = rootcause.classify(self.base(max_mem='990', flow_key='vcs', command='vcs -full64'))

        self.assertEqual(result['category'], 'oom')
        self.assertEqual(result['source'], 'resource')
        self.assertEqual(result['confidence'], 'medium')

    def test_make_exit2_beats_memory_ratio(self):
        # F9720: `make` + exit=2 is a recipe failure even when the job also
        # fills its rusage; the ratio must not override the exit semantics.
        result = rootcause.classify(self.base(max_mem='990'))

        self.assertEqual(result['category'], 'make_recipe_failed')

    def test_infra_oom_beats_exit_code(self):
        result = rootcause.classify(self.base(exit_code='137', outcome='infra_oom'))

        self.assertEqual(result['category'], 'oom')

    def test_make_exit2_beats_infra_oom_outcome(self):
        # F10153: outcome=infra_oom 不得在 exit/make 语义之前短路，否则
        # make exit=2 的 recipe 失败会被误判成 oom。
        result = rootcause.classify(self.base(exit_code='2', outcome='infra_oom', max_mem='990'))

        self.assertEqual(result['category'], 'make_recipe_failed')

    def test_infra_oom_outcome_without_sigkill_is_not_oom(self):
        # outcome=infra_oom 但 exit != 137 时不再被提前判 oom。用非 make flow，
        # 避免被 make exit=2 分支截获，才能真实验证「非 137 不走 oom 短路」。
        result = rootcause.classify(self.base(
            flow_key='vcs', command='vcs -full64', exit_code='2',
            outcome='infra_oom', max_mem='100'))

        self.assertNotEqual(result['category'], 'oom')
        self.assertNotIn('outcome=infra_oom', str(result.get('evidence', '')))

    def test_variable_expansion_is_not_unresolved(self):
        result = rootcause.classify(self.base(command='make MOD=${MOD} run', flow_key='make run'))

        self.assertNotEqual(result['category'], 'unresolved_variable')

    def test_lsf_term_signals(self):
        self.assertEqual(rootcause.classify(self.base(term_signal='TERM_RUNLIMIT'))['category'],
                         'walltime')
        self.assertEqual(rootcause.classify(self.base(term_signal='TERM_MEMLIMIT'))['category'],
                         'oom')
        self.assertEqual(rootcause.classify(self.base(term_signal='TERM_OWNER'))['category'],
                         'user_cancelled')
        self.assertEqual(rootcause.classify(self.base(term_signal='TERM_FORCE_ADMIN'))['category'],
                         'admin_cancelled')

    def test_command_and_wrapper_hints(self):
        self.assertEqual(
            rootcause.classify(self.base(command='None -a -i -c 1055@lic',
                                         flow_key='cmd:None'))['category'],
            'unresolved_variable')
        self.assertEqual(
            rootcause.classify(self.base(flow_key='cmd:vm_remote_job2',
                                         command='vm_remote_job2 -id x'),
                               profile=Profile.load())['category'],
            'wrapper_exit')

    def test_log_evidence_skips_license_banner(self):
        with tempfile.NamedTemporaryFile('w', suffix='.log', delete=False) as handle:
            handle.write('Licensed Products in conformity with the License Key\n')
            handle.write('Error: License checkout failed for feature VCS\n')
            path = handle.name

        try:
            result = rootcause.classify(self.base(), [path])
            self.assertEqual(result['category'], 'license')
            self.assertEqual(result['source'], 'log')
        finally:
            os.unlink(path)


class SchemaTableTests(unittest.TestCase):
    def test_schema_has_new_tables(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            day_conn = storage.open_trace_day(root, 'C', '20261025')
            flow_tables = {row[0] for row in flow_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            day_tables = {row[0] for row in day_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            case_tables = {row[0] for row in case_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn('queue_stat', flow_tables)
            self.assertIn('origin_stat', day_tables)
            self.assertIn('host_role', {row[0] for row in trace_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")})
            self.assertIn('root_cause', case_tables)
            flow_conn.close()
            trace_conn.close()
            case_conn.close()
            day_conn.close()


class SchemaVersionDriftTests(unittest.TestCase):
    """A store written by another schema version must be called out.

    Readers used to check only that a version row existed, so an upgrade that
    changed a metric's meaning left old rows silently mixing with new ones.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = self.temp_dir.name
        # Warnings are deduplicated per process, so each case starts clean.
        storage.WARNED_SCHEMA_DRIFT.clear()
        self.addCleanup(storage.WARNED_SCHEMA_DRIFT.clear)

    def _write_version(self, version):
        flow_conn, _, _ = storage.open_store(self.root, 'C')
        storage.set_meta(flow_conn, {'schema_version': version})
        flow_conn.close()

    def _capture_warning(self, migrate):
        # Warnings go to stderr so a --json run keeps stdout pure; capture
        # both to keep the contract honest.
        stdout_buffer = io.StringIO()
        stderr_buffer = io.StringIO()

        with contextlib.redirect_stdout(stdout_buffer), \
                contextlib.redirect_stderr(stderr_buffer):
            storage.ensure_schema(self.root, 'C', migrate=migrate)

        self.assertEqual(stdout_buffer.getvalue(), '')

        return stderr_buffer.getvalue()

    def test_matching_version_is_silent(self):
        self._write_version(storage.SCHEMA_VERSION)

        self.assertEqual(self._capture_warning(migrate=False), '')

    def test_mismatched_version_warns_on_read_path(self):
        self._write_version('1')

        output = self._capture_warning(migrate=False)

        self.assertIn(f'flow.db schema is v1 but this code expects v{storage.SCHEMA_VERSION}',
                      output)
        self.assertIn('--force', output)

    def test_mismatched_version_warns_on_migration_path(self):
        self._write_version('1')

        self.assertIn('expects v', self._capture_warning(migrate=True))

    def test_warning_names_the_drifting_database(self):
        """Three stores are opened on the write path; the warning must say
        which one drifted instead of repeating one message per database."""
        for name, schema in (('flow.db', storage.FLOW_SCHEMA),
                             ('trace.db', storage.TRACE_GLOBAL_SCHEMA),
                             ('case.db', storage.CASE_SCHEMA)):
            connection = storage.connect(
                os.path.join(storage.store_dir(self.root, 'C'), name), schema)
            storage.set_meta(connection, {'schema_version': '1'})
            connection.close()

        output = self._capture_warning(migrate=True)

        self.assertIn('flow.db schema is v1', output)
        self.assertIn('trace.db schema is v1', output)
        self.assertIn('case.db schema is v1', output)
        self.assertEqual(output.count('*Warning*'), 3)

    def test_fresh_store_does_not_warn(self):
        # open_store creates the tables; no version row exists yet, so drift
        # must not be reported for a store that was never written.
        flow_conn, _, _ = storage.open_store(self.root, 'C')
        flow_conn.close()

        self.assertEqual(self._capture_warning(migrate=True), '')

    def test_same_drift_warns_only_once_per_process(self):
        """One command may open the store twice (main + find_flows); the
        operator should see the drift once, not once per open."""
        self._write_version('1')

        first = self._capture_warning(migrate=False)
        second = self._capture_warning(migrate=False)

        self.assertIn('schema is v1', first)
        self.assertEqual(second, '')


class FlowTemplateVarsTests(unittest.TestCase):
    """flow_template 的 required_vars/optional_vars 必须与 briefing 一致地解析成
    原生结构，不能把库里的 JSON 文本原样透传给调用方。"""

    def test_template_vars_are_parsed_lists_not_json_text(self):
        with tempfile.TemporaryDirectory() as root:
            flow_conn, trace_conn, case_conn = storage.open_store(root, 'C')
            flow_conn.execute(
                'INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,'
                ' fail_rate, resolution_status, status, current_revision)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)',
                ('make sim_run', 'make sim_run', 'dv', '', 10, 1, 0.0, 'resolved', 'active'))
            flow_conn.execute(
                'INSERT INTO flow_template (flow_key, revision, template_id, entry_type,'
                ' entry_path, entry_target, required_vars, optional_vars, resources, created)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                ('make sim_run', 1, 't1', 'make', '/ic/proj', 'sim_run',
                 '["DESIGN","TOP"]', '[{"name":"SEED","value":"1"}]', '{}', '2026-01-01'))
            flow_conn.commit()
            flow_conn.close()
            trace_conn.close()
            case_conn.close()

            from engine import jobmine_core

            items = jobmine_core.flow_template(root, ['C'], 'make sim_run')

            self.assertTrue(items)
            template = items[0]['template']
            self.assertEqual(template['required_vars'], ['DESIGN', 'TOP'])
            self.assertEqual(template['optional_vars'], [{'name': 'SEED', 'value': '1'}])


class FlowHistoryGlueTests(unittest.TestCase):
    """flow_history must carry change_origin/jobs/fails/fail_rate and render."""

    def _store(self, root):
        flow_conn = storage.connect(os.path.join(storage.store_dir(root, 'C'), 'flow.db'),
                                    storage.FLOW_SCHEMA)
        flow_conn.execute(
            'INSERT INTO flow (flow_key, entry_command, stage, scope, jobs, users,'
            ' fail_rate, first_seen, last_seen, resolution_status, current_revision,'
            ' cum_jobs, cum_users, last_active, status)'
            " VALUES ('cmd:x','x','dv','project',100,1,0,'20261101','20261105',"
            "'resolved',2,100,1,'20261105','active')")
        flow_conn.executemany(
            'INSERT INTO flow_revision (flow_key, revision, structure_hash, first_seen,'
            ' last_seen, changed_steps, changed_vars, changed_configs, is_current,'
            ' change_origin) VALUES (?,?,?,?,?,?,?,?,?,?)',
            [('cmd:x', 1, 'h1', '20261101', '20261102', 0, 0, 0, 0, 'initial'),
             ('cmd:x', 2, 'h2', '20261103', '20261105', 1, 0, 0, 1, 'file_change')])
        flow_conn.executemany(
            'INSERT INTO flow_day (flow_key, date, jobs, users, fails) VALUES (?,?,?,1,?)',
            [('cmd:x', '20261101', 10, 5), ('cmd:x', '20261103', 40, 2)])
        flow_conn.commit()
        flow_conn.close()

    def test_flow_history_carries_origin_and_impact(self):
        from engine import jobmine_core

        with tempfile.TemporaryDirectory() as root:
            self._store(root)
            items = jobmine_core.flow_history(root, ['C'], 'cmd:x')

        self.assertEqual(len(items), 1)
        revisions = items[0]['revisions']
        self.assertEqual([item['change_origin'] for item in revisions],
                         ['initial', 'file_change'])
        self.assertEqual(revisions[0]['jobs'], 10)
        self.assertEqual(revisions[0]['fails'], 5)
        self.assertEqual(revisions[0]['fail_rate'], 50.0)
        self.assertEqual(revisions[1]['jobs'], 40)
        self.assertEqual(revisions[1]['fail_rate'], 5.0)

    def test_cmd_history_renders_impact_and_origin(self):
        from engine import jobmine_core
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as root:
            self._store(root)
            args = SimpleNamespace(flow='cmd:x', json=False, root=root,
                                   cluster=None, clusters=None)
            buffer = io.StringIO()

            with mock.patch.object(jobmine_core, 'resolve_root', return_value=root), \
                    mock.patch.object(jobmine_core, 'resolve_clusters', return_value=['C']), \
                    contextlib.redirect_stdout(buffer):
                jobmine_core.cmd_history(args, None, None)

        rendered = buffer.getvalue()
        self.assertIn('[initial]', rendered)
        self.assertIn('[file_change]', rendered)
        self.assertIn('失败率 50.0% (5/10)', rendered)


class JobPartsSeparatorTests(unittest.TestCase):
    """空 separator 必须与 match_session_job / deconstruct 一样兜底成 '___'，
    而不是让 str.split('') 抛 ValueError 中断整轮 mine。"""

    def test_empty_separator_falls_back_to_default(self):
        self.assertEqual(mine.job_parts('flow___grp___case', ''),
                         ('flow', 'grp', 'case'))

    def test_none_separator_falls_back_to_default(self):
        self.assertEqual(mine.job_parts('flow___grp___case', None),
                         ('flow', 'grp', 'case'))


if __name__ == '__main__':
    unittest.main()
