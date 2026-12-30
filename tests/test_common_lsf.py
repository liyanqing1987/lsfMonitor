# -*- coding: utf-8 -*-
################################
# File Name   : test_common_lsf.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Parser tests for common_lsf, driven by deterministic command
#               fixtures.
################################

import os
import tempfile
import unittest
from unittest.mock import patch

from common import common, common_lsf
from support import (BHOSTS_L, BHOSTS_L_TWO, BHOSTS_W, BJOBUS_UF_LSF,
                     BJOBUS_UF_OPENLAVA, BJOBUS_W, BMGROUP, BQUEUES_W, BUSERS,
                     LSID, LSID_OPENLAVA, LSID_VOLCLAVA, LSHOSTS, LSLOAD)


class LsfParserTests(unittest.TestCase):
    def parse(self, function, text, *args, **kwargs):
        with patch.object(common, 'run_command', return_value=(0, text.encode(), b'')):
            return function(*args, **kwargs)

    def test_decode_output_replaces_invalid_utf8(self):
        self.assertEqual(common_lsf.decode_output(b'job\xffname'), 'job�name')

    def test_command_dict_tolerates_invalid_utf8(self):
        with patch.object(common, 'run_command', return_value=(0, b'A 1\nB \xff2\n', b'')):
            result = common_lsf.get_command_dict('dummy')

        self.assertIn('A', result)

    def test_bqueues(self):
        result = self.parse(common_lsf.get_bqueues_info, BQUEUES_W)
        self.assertIn('QUEUE_NAME', result)
        self.assertEqual(result['QUEUE_NAME'], ['normal'])

    def test_bhosts(self):
        result = self.parse(common_lsf.get_bhosts_info, BHOSTS_W)
        self.assertEqual(result['HOST_NAME'], ['cmp01', 'cmp02'])
        self.assertEqual(result['STATUS'], ['ok', 'closed_Full'])

    def test_bjobs(self):
        result = self.parse(common_lsf.get_bjobs_info, BJOBUS_W)
        self.assertEqual(result['JOBID'], ['101', '102'])
        self.assertEqual(result['STAT'][0], 'RUN')
        self.assertEqual(result['EXEC_HOST'][0], '2*cmp01')

    def test_busers(self):
        result = self.parse(common_lsf.get_busers_info, BUSERS)
        self.assertEqual(result['USER/GROUP'], ['alice', 'bob'])

    def test_lsid(self):
        result = self.parse(common_lsf.get_lsid_info, LSID)
        self.assertEqual(result[0], 'LSF')
        self.assertEqual(result[2], 'DEMO_CLUSTER')
        self.assertEqual(result[3], 'demo-master')

    def test_lsid_volclava(self):
        result = self.parse(common_lsf.get_lsid_info, LSID_VOLCLAVA)
        self.assertEqual(result[0], 'volclava')
        self.assertEqual(result[1], '1.0.0')

    def test_lsid_openlava(self):
        result = self.parse(common_lsf.get_lsid_info, LSID_OPENLAVA)
        self.assertEqual(result[0], 'openlava')
        self.assertEqual(result[1], '3.3.1')

    def test_unit_from_badmin(self):
        result = self.parse(common_lsf.get_lsf_unit_for_limits,
                            'LSF_UNIT_FOR_LIMITS = GB\n')
        self.assertEqual(result, 'GB')

    def test_unit_normalizes_single_letter_unit(self):
        # volclava returns "LSF_UNIT_FOR_LIMITS = M"; it must normalize to MB.
        result = self.parse(common_lsf.get_lsf_unit_for_limits,
                            '\tLSF_UNIT_FOR_LIMITS = M\n')
        self.assertEqual(result, 'MB')

    def test_unit_command_is_portable_for_volclava(self):
        # volclava's badmin rejects "showconf mbd all" and prints usage, so
        # the probe must use the plain "showconf mbd" form.
        commands = []

        def record(command, timeout=None):
            commands.append(command)

            return 0, b'', b''

        with patch.object(common, 'run_command', side_effect=record), \
             patch.dict(os.environ, {'LSF_ENVDIR': '/nonexistent',
                                     'LSF_CONFDIR': '/nonexistent'}), \
             patch.object(common_lsf, 'get_lsid_info',
                          return_value=('volclava', '', '', '')):
            common_lsf.get_lsf_unit_for_limits()

        self.assertEqual(commands[0], 'badmin showconf mbd')

    def test_unit_default_lsf_is_mb(self):
        with patch.object(common, 'run_command', return_value=(0, b'', b'')), \
             patch.dict(os.environ, {'LSF_ENVDIR': '/nonexistent',
                                     'LSF_CONFDIR': '/nonexistent'}), \
             patch.object(common_lsf, 'get_lsid_info',
                          return_value=('LSF', '', '', '')):
            self.assertEqual(common_lsf.get_lsf_unit_for_limits(), 'MB')

    def test_unit_default_openlava_is_kb(self):
        with patch.object(common, 'run_command', return_value=(0, b'', b'')), \
             patch.dict(os.environ, {'LSF_ENVDIR': '/nonexistent',
                                     'LSF_CONFDIR': '/nonexistent'}), \
             patch.object(common_lsf, 'get_lsid_info',
                          return_value=('openlava', '', '', '')):
            self.assertEqual(common_lsf.get_lsf_unit_for_limits(), 'KB')

    def test_unit_default_volclava_is_mb(self):
        with patch.object(common, 'run_command', return_value=(0, b'', b'')), \
             patch.dict(os.environ, {'LSF_ENVDIR': '/nonexistent',
                                     'LSF_CONFDIR': '/nonexistent'}), \
             patch.object(common_lsf, 'get_lsid_info',
                          return_value=('volclava', '', '', '')):
            self.assertEqual(common_lsf.get_lsf_unit_for_limits(), 'MB')

    def test_unit_default_unknown_scheduler_is_mb(self):
        # lsid failed (empty tool): the scheduler is unusable, so fall back to
        # MB (the LSF/volclava default) instead of guessing KB.
        with patch.object(common, 'run_command', return_value=(0, b'', b'')), \
             patch.dict(os.environ, {'LSF_ENVDIR': '/nonexistent',
                                     'LSF_CONFDIR': '/nonexistent'}), \
             patch.object(common_lsf, 'get_lsid_info',
                          return_value=('', '', '', '')):
            self.assertEqual(common_lsf.get_lsf_unit_for_limits(), 'MB')

    def test_uf_dispatch_lsf_family(self):
        for tool in ('LSF', 'volclava'):
            with patch.object(common_lsf, 'get_lsid_info',
                              return_value=(tool, '', '', '')), \
                 patch.object(common_lsf, 'get_lsf_bjobs_uf_info',
                              return_value={'tool': tool}) as lsf_fn, \
                 patch.object(common_lsf, 'get_openlava_bjobs_uf_info') as open_fn:
                self.assertEqual(common_lsf.get_bjobs_uf_info('bjobs -UF'),
                                 {'tool': tool})
                lsf_fn.assert_called_once_with('bjobs -UF', pre_stdout=None, stream=False, timeout=None, strict=False)
                open_fn.assert_not_called()

    def test_uf_dispatch_openlava(self):
        with patch.object(common_lsf, 'get_lsid_info',
                          return_value=('openlava', '', '', '')), \
             patch.object(common_lsf, 'get_lsf_bjobs_uf_info') as lsf_fn, \
             patch.object(common_lsf, 'get_openlava_bjobs_uf_info',
                          return_value={'tool': 'openlava'}) as open_fn:
            self.assertEqual(common_lsf.get_bjobs_uf_info('bjobs -UF'),
                             {'tool': 'openlava'})
            open_fn.assert_called_once_with('bjobs -UF', pre_stdout=None, stream=False, timeout=None, strict=False)
            lsf_fn.assert_not_called()

    def test_lsf_bjobs_uf(self):
        with patch.object(common, 'run_command',
                          return_value=(0, BJOBUS_UF_LSF.encode(), b'')), \
             patch.object(common_lsf, 'get_lsf_unit_for_limits',
                          return_value='MB'):
            result = common_lsf.get_lsf_bjobs_uf_info('bjobs -UF')

        self.assertIn('101', result)
        self.assertEqual(result['101']['user'], 'alice')
        self.assertEqual(result['101']['queue'], 'normal')
        self.assertEqual(result['101']['rusage_mem'], 123.0)

    def test_lsf_bjobs_uf_keeps_select_comparison_operators(self):
        # select[mem>20000] contains '>' inside the brackets; the resource string
        # must not be cut at that '>' (F3034).
        text = (
            'Job <90001>, Job Name <j1>, User <alice>, Project <default>, Status <RUN>, '
            'Queue <normal>, Command <job.csh>\n'
            'Tue Jun  2 14:18:37: Submitted from host <n01>, CWD </w>, 1 Task(s), '
            'Requested Resources <select[mem>20000]rusage[mem=10000]>;\n'
        )

        with patch.object(common, 'run_command', return_value=(0, text.encode(), b'')), \
             patch.object(common_lsf, 'get_lsf_unit_for_limits', return_value='MB'):
            result = common_lsf.get_lsf_bjobs_uf_info('bjobs -UF')

        self.assertEqual(result['90001']['requested_resources'],
                         'select[mem>20000]rusage[mem=10000]')

    def test_lsf_bjobs_uf_stops_at_next_field(self):
        # The resource string ends at its own '>' even when another field follows
        text = (
            'Job <90002>, Job Name <j2>, User <alice>, Project <default>, Status <RUN>, '
            'Queue <normal>, Command <job.csh>\n'
            'Tue Jun  2 14:18:37: Submitted from host <n01>, CWD </w>, 1 Task(s), '
            'Requested Resources <select[cs] rusage[mem=8192]>, Specified Hosts <hostA>;\n'
        )

        with patch.object(common, 'run_command', return_value=(0, text.encode(), b'')), \
             patch.object(common_lsf, 'get_lsf_unit_for_limits', return_value='MB'):
            result = common_lsf.get_lsf_bjobs_uf_info('bjobs -UF')

        self.assertEqual(result['90002']['requested_resources'],
                         'select[cs] rusage[mem=8192]')

    def test_openlava_bjobs_uf_keeps_select_comparison_operators(self):
        text = (
            'Job <90003>, User <alice>, Project <default>, Status <RUN>, Queue <normal>, '
            'Command <job.csh>\n'
            'Tue Jun  2 14:18:37: Submitted from host <n01>, CWD </w>, 1 Task(s), '
            'Requested Resources <select[mem>20000]>;\n'
        )

        result = common_lsf.get_openlava_bjobs_uf_info(
            'bjobs -UF', pre_stdout=text.encode())

        self.assertEqual(result['90003']['requested_resources'], 'select[mem>20000]')

    def test_lsf_bjobs_uf_reuses_pre_stdout_without_rerunning(self):
        # pre_stdout must be reused as-is; run_command must NOT be called again
        # (the ANALYZE user report passes an already-fetched bytes blob to avoid
        # running bjobs -UF twice). If run_command is invoked, the side_effect
        # raises and the test fails.
        def _no_run(_cmd):
            raise AssertionError('run_command must not be called when pre_stdout is given')

        with patch.object(common, 'run_command', side_effect=_no_run), \
             patch.object(common_lsf, 'get_lsf_unit_for_limits',
                          return_value='MB'):
            result = common_lsf.get_lsf_bjobs_uf_info(
                'bjobs -UF', pre_stdout=BJOBUS_UF_LSF.encode())

        self.assertIn('101', result)
        self.assertEqual(result['101']['user'], 'alice')

    def test_not_found_line_is_skipped(self):
        with patch.object(common_lsf, 'get_lsf_unit_for_limits', return_value='MB'):
            result = common_lsf.get_lsf_bjobs_uf_info(
                'bjobs -UF 999999', pre_stdout=b'Job <999999> is not found\n')

        self.assertNotIn('999999', result)

    def test_lsf_bjobs_uf_stream_matches_buffered(self):
        # Run the real stream helper (subprocess, line iteration, trailing
        # empty line) so this test would catch a regression inside it
        with tempfile.NamedTemporaryFile('w', delete=False, encoding='utf-8') as handle:
            handle.write(BJOBUS_UF_LSF)
            fixture_file = handle.name

        try:
            with patch.object(common_lsf, 'get_lsf_unit_for_limits',
                              return_value='MB'):
                streamed = common_lsf.get_lsf_bjobs_uf_info(f'cat {fixture_file}', stream=True)
                buffered = common_lsf.get_lsf_bjobs_uf_info('bjobs -UF', pre_stdout=BJOBUS_UF_LSF.encode())
        finally:
            os.unlink(fixture_file)

        self.assertEqual(streamed, buffered)

    def test_openlava_bjobs_uf(self):
        with patch.object(common, 'run_command',
                          return_value=(0, BJOBUS_UF_OPENLAVA.encode(), b'')), \
             patch.object(common_lsf, 'get_lsf_unit_for_limits',
                          return_value='MB'):
            result = common_lsf.get_openlava_bjobs_uf_info('bjobs -UF')

        self.assertIn('305', result)
        self.assertEqual(result['305']['user'], 'alice')
        self.assertEqual(result['305']['queue'], 'normal')
        self.assertEqual(result['305']['rusage_mem'], 123.0)

    def test_openlava_bjobs_uf_stream_matches_buffered(self):
        with tempfile.NamedTemporaryFile('w', delete=False, encoding='utf-8') as handle:
            handle.write(BJOBUS_UF_OPENLAVA)
            fixture_file = handle.name

        try:
            with patch.object(common_lsf, 'get_lsf_unit_for_limits',
                              return_value='MB'):
                streamed = common_lsf.get_openlava_bjobs_uf_info(f'cat {fixture_file}', stream=True)
                buffered = common_lsf.get_openlava_bjobs_uf_info('bjobs -UF', pre_stdout=BJOBUS_UF_OPENLAVA.encode())
        finally:
            os.unlink(fixture_file)

        self.assertEqual(streamed, buffered)

    def test_bmgroup(self):
        result = self.parse(common_lsf.get_bmgroup_info, BMGROUP)
        self.assertEqual(result['pd'], ['cmp01', 'cmp02'])

    def test_lsload(self):
        result = self.parse(common_lsf.get_lsload_info, LSLOAD)
        self.assertEqual(result['HOST_NAME'], ['cmp01', 'cmp02'])

    def test_bhosts_load(self):
        result = self.parse(common_lsf.get_bhosts_load_info, BHOSTS_L)
        self.assertIn('cmp01', result)
        self.assertEqual(result['cmp01']['Total']['ut'], '2%')

    def test_bhosts_load_falls_back_per_host(self):
        lsload_dic = self.parse(common_lsf.get_lsload_info, LSLOAD)

        with patch.object(common, 'run_command',
                          return_value=(0, BHOSTS_L_TWO.encode(), b'')), \
             patch.object(common_lsf, 'get_lsload_info',
                          return_value=lsload_dic):
            result = common_lsf.get_bhosts_load_info()

        self.assertNotIn('Fallback', result['cmp01'])
        self.assertEqual(result['cmp01']['Total']['ut'], '2%')
        self.assertTrue(result['cmp02']['Fallback'])
        self.assertEqual(result['cmp02']['Total']['ut'], '1')

    def test_bhosts_load_double_failure_is_marked(self):
        # bhosts -l failed and lsload failed too: returning a plain empty dict
        # would render every host as saMem=0 and flag them all red (what this
        # function's own comment says it exists to prevent). The failure marker
        # lets the GUI keep its previous cache instead.
        with patch.object(common, 'run_command',
                          return_value=(1, b'', b'Cannot connect to LIM')), \
             patch.object(common_lsf, 'get_lsload_info', return_value={}):
            result = common_lsf.get_bhosts_load_info()

        self.assertTrue(result.get('_fetch_failed'))

    def test_bhosts_load_lsload_without_hostname_is_marked(self):
        # The guard is "lsload empty OR lacks HOST_NAME": a non-empty lsload
        # payload that still has no host column must be treated as a failure
        # too, not fed into the patch helper as if it were usable.
        with patch.object(common, 'run_command',
                          return_value=(1, b'', b'Cannot connect to LIM')), \
             patch.object(common_lsf, 'get_lsload_info', return_value={'OTHER': ['x']}):
            result = common_lsf.get_bhosts_load_info()

        self.assertTrue(result.get('_fetch_failed'))

    def test_bhosts_load_per_host_failure_stays_empty(self):
        # fallback=False (the per-host detail query) must keep returning {} so
        # the CLI reports "no detail" instead of a failure marker.
        with patch.object(common, 'run_command',
                          return_value=(1, b'', b'Unknown host')):
            result = common_lsf.get_bhosts_load_info('bhosts -l nope', fallback=False)

        self.assertEqual(result, {})

    def test_uf_command_with_redirect(self):
        text = ('Job <201>, Job Name <x>, User <u>, Project <p>, Status <RUN>,'
                ' Queue <normal>, Command <sh -c "a > b">, Share group charged </u>')

        with patch.object(common, 'run_command',
                          return_value=(0, text.encode(), b'')), \
             patch.object(common_lsf, 'get_lsf_unit_for_limits',
                          return_value='MB'):
            result = common_lsf.get_lsf_bjobs_uf_info('bjobs -UF')

        self.assertEqual(result['201']['command'], 'sh -c "a > b"')

    def test_lshosts(self):
        result = self.parse(common_lsf.get_lshosts_info, LSHOSTS)
        self.assertEqual(result['HOST_NAME'], ['cmp01', 'cmp02'])

    def test_lshosts_keeps_spaced_resources_column_whole(self):
        # RESOURCES is the last column and real clusters print values such as
        # "(M1T volcengine rocky)"; a plain split() truncates it to "(M1T"
        text = ('HOST_NAME                       type   model  cpuf ncpus maxmem maxswp server RESOURCES\n'
                'n249-073-006                  X86_64 Intel_P8362  28.0    60 992.1G 127.9G    Yes (M1T volcengine rocky)\n'
                'ic-lsf-main-m1                X86_64 Intel_Platinum  15.0    32 123.9G      -    Yes (mg)\n')

        result = self.parse(common_lsf.get_lshosts_info, text)

        self.assertEqual(result['RESOURCES'],
                         ['(M1T volcengine rocky)', '(mg)'])
        # Every preceding column must still line up
        self.assertEqual(result['maxmem'], ['992.1G', '123.9G'])
        self.assertEqual(result['server'], ['Yes', 'Yes'])

    def test_exec_host_list(self):
        self.assertEqual(common_lsf.get_exec_host_list('2*cmp01:cmp02'),
                         ['cmp01', 'cmp02'])
        self.assertEqual(common_lsf.get_exec_host_list(''), [])

    def test_host_list(self):
        self.assertEqual(self.parse(common_lsf.get_host_list, BHOSTS_W), ['cmp01', 'cmp02'])


class InteractiveModeTests(unittest.TestCase):

    def _parse(self, text):
        with patch.object(common_lsf, 'get_lsf_unit_for_limits', return_value='MB'):
            return common_lsf.get_lsf_bjobs_uf_info('bjobs -UF', pre_stdout=text.encode())

    def test_plain_interactive_mode_is_true(self):
        text = BJOBUS_UF_LSF.replace('Queue <normal>, Command',
                                     'Queue <normal>, Interactive mode, Command')
        self.assertEqual(self._parse(text)['101']['interactive_mode'], 'True')

    def test_pseudo_terminal_interactive_mode_is_true(self):
        text = BJOBUS_UF_LSF.replace(
            'Queue <normal>, Command',
            'Queue <normal>, Interactive pseudo-terminal shell mode, Command')
        self.assertEqual(self._parse(text)['101']['interactive_mode'], 'True')

    def test_pseudo_terminal_mode_without_shell_is_true(self):
        text = BJOBUS_UF_LSF.replace(
            'Queue <normal>, Command',
            'Queue <normal>, Interactive pseudo-terminal mode, Command')
        self.assertEqual(self._parse(text)['101']['interactive_mode'], 'True')

    def test_non_interactive_stays_false(self):
        self.assertEqual(self._parse(BJOBUS_UF_LSF)['101']['interactive_mode'], 'False')

    def test_interactive_text_in_command_not_matched(self):
        text = BJOBUS_UF_LSF.replace('Command <make run>',
                                     'Command <echo Interactive mode>')
        self.assertEqual(self._parse(text)['101']['interactive_mode'], 'False')


class QueueHostDedupTests(unittest.TestCase):

    def test_overlapping_host_groups_are_deduplicated(self):
        text = 'QUEUE: q1\nHOSTS: public+1 groupA/ groupB/\n'
        groups = {'public': ['h1', 'h2', 'h3'],
                  'groupA': ['h2', 'h3', 'h4'],
                  'groupB': ['h3', 'h5']}

        with patch.object(common_lsf.common, 'run_command',
                          return_value=(0, text.encode(), b'')), \
             patch.object(common_lsf, 'get_bmgroup_info', return_value=groups):
            result = common_lsf.get_queue_host_info()

        self.assertEqual(result['q1'], ['h1', 'h2', 'h3', 'h4', 'h5'])

    def test_hosts_all_bhosts_failure_raises_in_strict_mode(self):
        # 'HOSTS: all' resolves host members via get_host_list; a bhosts
        # failure there must honor strict=True instead of silently mapping
        # the queue to an empty host list. bmgroup and bqueues succeed so
        # only the nested get_host_list path can produce the failure.
        text = 'QUEUE: q1\nHOSTS: all\n'

        def fake_run_command(command, timeout=None):
            if 'bqueues' in command:
                return (0, text.encode(), b'')

            if 'bmgroup' in command:
                return (0, b'', b'')

            return (1, b'', b'bhosts failed')

        with patch.object(common_lsf.common, 'run_command',
                          side_effect=fake_run_command):
            with self.assertRaises(common_lsf.LsfCommandError):
                common_lsf.get_queue_host_info(strict=True)

    def test_hosts_all_bhosts_failure_returns_empty_in_lenient_mode(self):
        text = 'QUEUE: q1\nHOSTS: all\n'

        def fake_run_command(command, timeout=None):
            if 'bqueues' in command:
                return (0, text.encode(), b'')

            if 'bmgroup' in command:
                return (0, b'', b'')

            return (1, b'', b'bhosts failed')

        with patch.object(common_lsf.common, 'run_command',
                          side_effect=fake_run_command):
            result = common_lsf.get_queue_host_info()

        self.assertEqual(result, {'q1': []})


class BhistWrapTests(unittest.TestCase):
    def test_exec_command_on_wrapped_event_line_keeps_header_command(self):
        # A job with -E/-Ep prints both exec commands on the "Submitted" event
        # line; when the 79-column wrap lands between "Pre-execution" and
        # "Command" the joiner cannot restore that space, yielding
        # "Pre-executionCommand <...>" which defeats the lookbehind. The header
        # guard must keep the real command from the "Job <...>" line.
        raw = ('Job <46866542>, Job Name <pregtest>, User <alice>, Project <default>, \n'
               '                     Command <sleep 2>, Job Description <demo>\n'
               'Wed Nov 18 09:01:50: Submitted from host <cmp01>, to Queue <normal>, \n'
               '                     Requested Resources <rusage[mem=61]>, Pre-execution\n'
               '                      Command </bin/echo PREEXEC_RAN>, Post-execution Command <\n'
               '                     /bin/echo POSTEXEC_RAN>;\n')

        with patch.object(common, 'run_command', return_value=(0, raw.encode(), b'')):
            result = common_lsf.get_bhist_info('bhist -l 46866542')

        self.assertEqual(result['command'], 'sleep 2')

    def test_description_text_containing_command_marker_keeps_real_command(self):
        # Field text after the real command must not override it.
        raw = ('Job <1>, User <alice>, Queue <normal>, Command <sleep 2>, '
               'Job Description <echo "Command <x>">\n'
               'Mon Nov  2 12:19:23: Submitted from host <cmp01>;\n')

        with patch.object(common, 'run_command', return_value=(0, raw.encode(), b'')):
            result = common_lsf.get_bhist_info('bhist -l 1')

        self.assertEqual(result['command'], 'sleep 2')

    def test_job_name_text_containing_command_marker_keeps_real_command(self):
        # Field text before the real command must not shadow it either; a
        # job name is free-form, so "Command <" can appear inside it.
        raw = ('Job <1>, Job Name <run Command <x>>, User <alice>, Queue <normal>, '
               'Command <sleep 2>\n'
               'Mon Nov  2 12:19:23: Submitted from host <cmp01>;\n')

        with patch.object(common, 'run_command', return_value=(0, raw.encode(), b'')):
            result = common_lsf.get_bhist_info('bhist -l 1')

        self.assertEqual(result['command'], 'sleep 2')

    def test_command_split_at_field_boundary_is_parsed(self):
        # bhist wraps at column 79; the space between "Command" and "<..." lands
        # on the continuation line and the joiner strips it.
        raw = ('Job <123>, Job Name <sim>, User <alice>, Project <demo>, '
               'Interactive mode, Command\n'
               '                      </ic/bin/run -a 1>\n'
               'Thu Nov 12 06:41:14: Submitted from host <cmp01>, to Queue <normal>;\n')

        with patch.object(common, 'run_command', return_value=(0, raw.encode(), b'')):
            result = common_lsf.get_bhist_info('bhist -l 123')

        self.assertEqual(result['command'], '/ic/bin/run -a 1')
        self.assertEqual(result['user'], 'alice')
        self.assertEqual(result['queue'], 'normal')

    def test_space_pushed_to_continuation_is_kept(self):
        # 22 leading spaces = 21 indent + the real space after "-port"
        raw = ('Job <125>, User <alice>, Command </bin/run -host 10.1.1.1 -port\n'
               + ' ' * 22 + '45881 -id abc>\n')

        with patch.object(common, 'run_command', return_value=(0, raw.encode(), b'')):
            result = common_lsf.get_bhist_info('bhist -l 125')

        self.assertEqual(result['command'], '/bin/run -host 10.1.1.1 -port 45881 -id abc')

    def test_fields_split_at_boundary_are_parsed(self):
        raw = ('Job <124>, Job Name <sim>, User\n'
               '                      <bob>, Project <demo>, Queue\n'
               '                      <normal>, Command <make run>\n')

        with patch.object(common, 'run_command', return_value=(0, raw.encode(), b'')):
            result = common_lsf.get_bhist_info('bhist -l 124')

        self.assertEqual(result['user'], 'bob')
        self.assertEqual(result['queue'], 'normal')
        self.assertEqual(result['command'], 'make run')


class BhistTrailingBlockTests(unittest.TestCase):
    """Trailing report blocks must not be appended to the last event."""

    RAW = """Job <123>, Job Name <sim>, User <alice>, Project <default>, Queue <normal>, Command <make run>
Mon Nov  2 12:19:23: Submitted from host <cmp01>, to Queue <normal>, CWD <$HOME/run>;
Mon Nov  2 12:19:24: Dispatched 1 task(s) on Host(s) <cmp01>, Execution Home </home/alice>;
Mon Nov  2 12:20:00: Done successfully. The CPU time used is 1.0 seconds.
MEMORY USAGE:
MAX MEM: 1.0 Gbytes;  AVG MEM: 0.5 Gbytes
PENDING TIME DETAILS:
Eligible pending time (seconds): 0
Summary of time in seconds spent in various states by Mon Nov  2 12:20:00
PEND     PSUSP    RUN      USUSP    SSUSP    UNKWN    TOTAL
0        0        31       0        0        0        31
"""

    def test_last_event_has_no_trailing_block(self):
        with patch.object(common, 'run_command',
                          return_value=(0, self.RAW.encode('utf-8'), b'')):
            result = common_lsf.get_bhist_info('bhist -l 123')

        self.assertNotIn('error', result)
        self.assertTrue(result['events'])
        self.assertEqual(result['events'][-1]['event'],
                         'Done successfully. The CPU time used is 1.0 seconds.')


class BhistTerminationTests(unittest.TestCase):
    """Signal-terminated jobs must still yield finished_time/status."""

    HEADER = ('Job <123>, Job Name <sim>, User <alice>, Project <default>, Queue <normal>,'
              ' Command <make run>\n'
              'Mon Nov  2 12:19:23: Submitted from host <cmp01>, to Queue <normal>,'
              ' CWD <$HOME/run>;\n')

    def _parse(self, tail):
        with patch.object(common, 'run_command',
                          return_value=(0, (self.HEADER + tail).encode('utf-8'), b'')):
            return common_lsf.get_bhist_info('bhist -l 123')

    def test_lsf_signal_termination_parsed(self):
        result = self._parse('Mon Nov  9 00:21:59: Exited by LSF signal TERM_EXTERNAL_SIGNAL.'
                             ' The CPU time used is 229.0 seconds;\n')
        self.assertEqual(result['finished_time'], 'Mon Nov  9 00:21:59')
        self.assertEqual(result['status'], 'Exited by LSF signal TERM_EXTERNAL_SIGNAL')

    def test_plain_exit_parsed(self):
        result = self._parse('Mon Nov  9 00:04:43: Exited. The CPU time used is unknown;\n')
        self.assertEqual(result['status'], 'Exited')

    def test_signal_number_parsed(self):
        result = self._parse('Mon Nov  9 00:05:00: Exited by signal 9.\n')
        self.assertEqual(result['status'], 'Exited by signal 9')

    def test_exit_code_still_parsed(self):
        result = self._parse('Mon Nov  2 12:20:00: Exited with exit code 137.'
                             ' The CPU time used is 1.0 seconds.\n')
        self.assertEqual(result['status'], 'Exited with exit code 137')
        self.assertEqual(result['exit_code'], '137')


class LsfFactCacheTests(unittest.TestCase):
    """lsid / LSF_UNIT_FOR_LIMITS are cluster-static and cached per process.

    The cache key includes the run_command callable, so a patched test fixture
    gets its own entry and cannot leak into another case.
    """

    def setUp(self):
        common_lsf.clear_lsf_fact_cache()
        self.addCleanup(common_lsf.clear_lsf_fact_cache)

    def _patched(self, return_value):
        return patch.object(common, 'run_command', return_value=return_value)

    def test_lsid_is_probed_once_then_cached(self):
        with self._patched((0, LSID.encode(), b'')) as mock_run:
            first = common_lsf.get_lsid_info()
            second = common_lsf.get_lsid_info()

        self.assertEqual(first, ('LSF', '10.1.0.12', 'DEMO_CLUSTER', 'demo-master'))
        self.assertEqual(first, second)
        self.assertEqual(mock_run.call_count, 1)

    def test_lsid_failure_is_not_cached(self):
        with self._patched((1, b'', b'lsid failed')) as mock_run:
            common_lsf.get_lsid_info()
            common_lsf.get_lsid_info()

        self.assertEqual(mock_run.call_count, 2)

    def test_unit_is_probed_once_then_cached(self):
        with self._patched((0, b'LSF_UNIT_FOR_LIMITS = GB\n', b'')) as mock_run:
            first = common_lsf.get_lsf_unit_for_limits()
            second = common_lsf.get_lsf_unit_for_limits()

        self.assertEqual(first, 'GB')
        self.assertEqual(second, 'GB')
        self.assertEqual(mock_run.call_count, 1)

    def test_clear_cache_forces_reprobe(self):
        with self._patched((0, LSID.encode(), b'')) as mock_run:
            common_lsf.get_lsid_info()
            common_lsf.get_lsid_info()
            common_lsf.clear_lsf_fact_cache()
            common_lsf.get_lsid_info()

        self.assertEqual(mock_run.call_count, 2)

    def test_cache_key_separates_fixtures(self):
        with self._patched((0, LSID.encode(), b'')):
            first = common_lsf.get_lsid_info()

        with self._patched((0, LSID_VOLCLAVA.encode(), b'')):
            second = common_lsf.get_lsid_info()

        self.assertEqual(first[0], 'LSF')
        self.assertEqual(second[0], 'volclava')


if __name__ == '__main__':
    unittest.main()
