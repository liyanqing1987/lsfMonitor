# -*- coding: utf-8 -*-
################################
# File Name   : test_process_trace.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : Trace -> AI Analyze migration.
################################

import json
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

from support import REPO_ROOT

sys.path.insert(0, os.path.join(REPO_ROOT, 'tools'))

import process_tracer  # noqa: E402

from common import common_ai  # noqa: E402


class ProcessTracerCliTests(unittest.TestCase):
    def test_read_args_json_and_text_are_exclusive(self):
        args = process_tracer.read_args(['-j', '123', '--json'])
        self.assertEqual(args, ('123', '', 'json'))

        args = process_tracer.read_args(['-p', '456', '--text'])
        self.assertEqual(args, ('', '456', 'text'))

        args = process_tracer.read_args(['-j', '123'])
        self.assertEqual(args, ('123', '', ''))

        with self.assertRaises(SystemExit):
            process_tracer.read_args(['-j', '123', '--json', '--text'])

    def test_trace_once_success(self):
        with mock.patch.object(process_tracer, 'resolve_pid_list',
                               return_value=({'123': {'queue': 'normal'}}, ['11', '12'])), \
             mock.patch.object(process_tracer, 'collect_process_info', return_value=(
                 {'user': ['alice', 'alice'], 'pid': ['11', '12'], 'cpu': ['10.0', '0.0'],
                  'mem': ['1.0', '0.5'], 'stat': ['R', 'S'], 'started': ['10:00', '10:01'],
                  'command': ['innovus', 'sleep 10']}, '', 'Warning')):
            snapshot = process_tracer.trace_once(job='123')

        self.assertTrue(snapshot['ok'])
        self.assertEqual(snapshot['job'], '123')
        self.assertEqual([p['stat'] for p in snapshot['processes']], ['R', 'S'])
        self.assertEqual(snapshot['processes'][0]['command'], 'innovus')

    def test_trace_once_failure(self):
        with mock.patch.object(process_tracer, 'resolve_pid_list',
                               side_effect=process_tracer.ProcessTraceError('Job "9" is not found.')):
            snapshot = process_tracer.trace_once(job='9')

        self.assertFalse(snapshot['ok'])
        self.assertEqual(snapshot['error'], 'Job "9" is not found.')
        self.assertEqual(snapshot['processes'], [])

    def test_collect_process_info_survives_non_utf8_output(self):
        # ps COMMAND can carry non-UTF-8 bytes (external file names). Strict
        # utf-8 decoding would raise UnicodeDecodeError and abort the whole
        # trace; the scheduler-output decoder must replace them instead.
        raw = b'alice 11 10.0 1.0 R 10:00:00 innovus\xff\xfe_bad\n'

        with mock.patch.object(process_tracer.common, 'run_command',
                               return_value=(0, raw, b'')):
            process_dic, _error, _level = process_tracer.collect_process_info(
                '', '11', {}, ['11'])

        self.assertEqual(process_dic['user'], ['alice'])
        self.assertEqual(process_dic['pid'], ['11'])
        self.assertIn('innovus', process_dic['command'][0])

    def test_format_text(self):
        snapshot = {'ok': True, 'job': '123', 'pid': '', 'error': '',
                    'processes': [{'user': 'alice', 'pid': '11', 'cpu': '10.0',
                                   'mem': '1.0', 'stat': 'R', 'started': '10:00',
                                   'command': 'innovus'}]}
        text = process_tracer.format_trace_text(snapshot)

        self.assertIn('Job: 123', text)
        self.assertIn('USER\tPID\t%CPU\t%MEM\tSTAT\tSTARTED\tCOMMAND', text)
        self.assertIn('alice\t11\t10.0\t1.0\tR\t10:00\tinnovus', text)

    def test_format_text_error(self):
        text = process_tracer.format_trace_text(
            {'ok': False, 'job': '9', 'pid': '', 'error': 'not found', 'processes': []})

        self.assertIn('Job: 9', text)
        self.assertIn('Error: not found', text)


class CommonAiTraceToolTests(unittest.TestCase):
    def test_tool_registered_in_both_formats(self):
        openai_names = [t['function']['name'] for t in common_ai.TOOLS_OPENAI]
        anthropic_names = [t['name'] for t in common_ai.TOOLS_ANTHROPIC]

        self.assertIn('trace_process', openai_names)
        self.assertIn('trace_process', anthropic_names)

        schema = next(t for t in common_ai.TOOLS_OPENAI
                      if t['function']['name'] == 'trace_process')
        self.assertEqual(schema['function']['parameters']['required'], ['job_id'])

    def test_empty_job_id(self):
        self.assertIn('job_id is required', common_ai.execute_process_trace(''))

    def test_missing_tracer(self):
        with mock.patch.dict(os.environ, {'LSFMONITOR_INSTALL_PATH': '/nonexistent-root'}), \
             mock.patch.object(common_ai, '_process_tracer_command', return_value=''):
            self.assertIn('not found', common_ai.execute_process_trace('123'))

    def test_snapshot_rendered(self):
        payload = {'ok': True, 'job': '123', 'pid': '', 'error': '',
                   'processes': [{'user': 'alice', 'pid': '11', 'cpu': '10.0',
                                  'mem': '1.0', 'stat': 'R', 'started': '10:00',
                                  'command': 'innovus'}]}

        with mock.patch.object(common_ai, '_process_tracer_command', return_value='tracer'), \
             mock.patch.object(common_ai.common, 'run_command',
                               return_value=(0, json.dumps(payload).encode(), b'')):
            output = common_ai.execute_process_trace('123')

        self.assertIn('Job: 123', output)
        self.assertIn('alice\t11\t10.0\t1.0\tR\t10:00\tinnovus', output)

    def test_failed_snapshot(self):
        payload = {'ok': False, 'job': '9', 'pid': '', 'processes': [], 'error': 'not found'}

        with mock.patch.object(common_ai, '_process_tracer_command', return_value='tracer'), \
             mock.patch.object(common_ai.common, 'run_command',
                               return_value=(1, json.dumps(payload).encode(), b'')):
            output = common_ai.execute_process_trace('9')

        self.assertIn('Error: not found', output)

    def test_non_json_fallback(self):
        with mock.patch.object(common_ai, '_process_tracer_command', return_value='tracer'), \
             mock.patch.object(common_ai.common, 'run_command',
                               return_value=(1, b'', b'boom')):
            self.assertEqual(common_ai.execute_process_trace('9'), 'boom')

    def test_rows_are_capped(self):
        payload = {'ok': True, 'job': '1', 'pid': '', 'error': '',
                   'processes': [{'user': 'u', 'pid': str(i), 'cpu': '0', 'mem': '0',
                                  'stat': 'S', 'started': '10:00',
                                  'command': 'x' * 10} for i in range(100)]}

        with mock.patch.object(common_ai, '_process_tracer_command', return_value='tracer'), \
             mock.patch.object(common_ai.common, 'run_command',
                               return_value=(0, json.dumps(payload).encode(), b'')):
            output = common_ai.execute_process_trace('1')

        self.assertIn('more processes omitted', output)

    def test_output_is_truncated(self):
        payload = {'ok': True, 'job': '1', 'pid': '', 'error': '',
                   'processes': [{'user': 'u', 'pid': str(i), 'cpu': '0', 'mem': '0',
                                  'stat': 'S', 'started': '10:00',
                                  'command': 'x' * 400} for i in range(60)]}

        with mock.patch.object(common_ai, '_process_tracer_command', return_value='tracer'), \
             mock.patch.object(common_ai.common, 'run_command',
                               return_value=(0, json.dumps(payload).encode(), b'')):
            output = common_ai.execute_process_trace('1')

        self.assertLessEqual(len(output), common_ai.MAX_OUTPUT_LENGTH)

    def test_execute_tool_dispatch(self):
        fake_self = types.SimpleNamespace()

        with mock.patch.object(common_ai, 'execute_process_trace', return_value='SNAP') as trace:
            result = common_ai.AiChatThread._execute_tool(
                fake_self, 'trace_process', {'job_id': '123'})

        self.assertEqual(result, 'SNAP')
        trace.assert_called_once_with(job_id='123')

    def test_tool_description(self):
        self.assertIn('123', common_ai.AiChatThread._tool_description(
            'trace_process', {'job_id': '123'}))


class _FakeTabWidget:
    def __init__(self):
        self.current = None

    def setCurrentWidget(self, widget):
        self.current = widget


class AnalyzeJumpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile

        from support import make_install_tree

        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key)
                          for key in ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')}
        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def test_ai_panel_analyze_job_prefills_and_starts(self):
        from gui.ai_panel import AiPanel

        calls = []
        input_widget = mock.Mock()
        view = {'tab': object(), 'input': input_widget}
        fake_self = SimpleNamespace(
            main_tab=_FakeTabWidget(),
            analyze_tab=object(),
            analyze_subtabs=_FakeTabWidget(),
            _analyze_views={'job': view},
            _start_analyze=lambda kind: calls.append(kind),
        )

        self.assertTrue(AiPanel.analyze_job(fake_self, '12345'))
        input_widget.setText.assert_called_once_with('12345')
        self.assertEqual(calls, ['job'])
        self.assertIs(fake_self.main_tab.current, fake_self.analyze_tab)
        self.assertIs(fake_self.analyze_subtabs.current, view['tab'])

    def test_ai_panel_analyze_job_empty(self):
        from gui.ai_panel import AiPanel

        fake_self = SimpleNamespace(_analyze_views={'job': {'input': mock.Mock()}})
        self.assertFalse(AiPanel.analyze_job(fake_self, ''))

    def test_lsf_panel_jumps_to_ai_and_starts(self):
        from gui.lsf_panel import LsfPanel

        jumps = []
        analyzed = []
        ai_panel = SimpleNamespace(analyze_job=lambda job: analyzed.append(job))
        fake_self = SimpleNamespace(
            job_tab_current_job='12345',
            context=SimpleNamespace(ai_panel=ai_panel,
                                    show_panel=lambda name: jumps.append(name)),
        )

        LsfPanel.analyze_job_with_ai(fake_self)

        self.assertEqual(jumps, ['ai'])
        self.assertEqual(analyzed, ['12345'])

    def test_lsf_panel_without_selected_job(self):
        from gui.lsf_panel import LsfPanel

        fake_self = SimpleNamespace(job_tab_current_job='',
                                    context=SimpleNamespace(ai_panel=None, show_panel=None))

        with mock.patch('gui.lsf_panel.common.bprint') as bprint:
            LsfPanel.analyze_job_with_ai(fake_self)

        bprint.assert_called_once()
        self.assertIn('No job is selected', bprint.call_args[0][0])

    def test_menu_entry_before_job_tab_is_built(self):
        """Function-menu entry must not crash when the lazy JOB tab is unbuilt.

        QAction.triggered passes checked=False as jobid; the fallback then
        reads job_tab_current_job, which only exists after gen_job_tab() runs
        (lazy-built inner tab). Before the fix this raised AttributeError
        inside the slot, aborting the whole process.
        """
        from gui.lsf_panel import LsfPanel

        # Startup state: JOB tab never opened, no job_tab_current_job attribute
        fake_self = SimpleNamespace(context=SimpleNamespace(ai_panel=None, show_panel=None))

        with mock.patch('gui.lsf_panel.common.bprint') as bprint:
            LsfPanel.analyze_job_with_ai(fake_self)

        bprint.assert_called_once()
        self.assertIn('No job is selected', bprint.call_args[0][0])

    def test_main_window_show_panel(self):
        from gui.main_window import MainWindow

        activated = []

        class FakeNav:
            def __init__(self):
                self.row = 0

            def currentRow(self):
                return self.row

            def setCurrentRow(self, row):
                self.row = row

        fake_self = SimpleNamespace(
            _panel_meta=[('lsf', 'LSF', 'lsf', None),
                         ('license', 'LICENSE', 'license', None),
                         ('run', 'RUN', 'run', None),
                         ('ai', 'AI', 'ai', None)],
            nav_list=FakeNav(),
            _ensure_panel_created=lambda name: None,
            _activate_panel=lambda name: activated.append(name),
        )

        self.assertTrue(MainWindow.show_panel(fake_self, 'ai'))
        self.assertEqual(fake_self.nav_list.currentRow(), 3)
        self.assertFalse(MainWindow.show_panel(fake_self, 'nope'))

        # Already on the target row: the change signal would not fire, so the
        # panel is activated explicitly
        MainWindow.show_panel(fake_self, 'ai')
        self.assertEqual(activated, ['ai'])


if __name__ == '__main__':
    unittest.main()
