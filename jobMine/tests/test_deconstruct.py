# -*- coding: utf-8 -*-
################################
# File Name   : test_deconstruct.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : Session marker loading must honour max_bytes for gzip files
#               too, degrade gracefully on truncated archives, and collect
#               first-level methodology files.
################################

import gzip
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import deconstruct  # noqa: E402
from engine import profile


class SessionDataSizeTests(unittest.TestCase):
    def _write_gz(self, payload):
        handle = tempfile.NamedTemporaryFile(suffix='.gz', delete=False)
        handle.close()
        self.addCleanup(os.unlink, handle.name)

        with gzip.open(handle.name, 'wt', encoding='utf-8') as stream:
            json.dump(payload, stream)

        return handle.name

    def test_gzip_payload_above_the_limit_is_rejected(self):
        path = self._write_gz({'items': ['x' * 2000]})

        with self.assertRaises(ValueError):
            deconstruct.load_session_data(path, 500)

    def test_gzip_payload_within_the_limit_is_loaded(self):
        path = self._write_gz({'items': ['a', 'b']})

        self.assertEqual(deconstruct.load_session_data(path, 1024), {'items': ['a', 'b']})


class SessionCorruptionTests(unittest.TestCase):
    def test_truncated_gzip_is_reported_not_raised(self):
        # A session file killed mid-write raises EOFError; it must degrade to
        # a partial deconstruction instead of aborting the whole build.
        with tempfile.TemporaryDirectory() as base:
            payload = gzip.compress(b'{"flow": {"fqn": "s"}, "job-definitions": []}')

            with open(os.path.join(base, 'flow.json.gz'), 'wb') as handle:
                handle.write(payload[:-20])

            profile = types.SimpleNamespace(session_markers=['flow.json.gz'], max_symlink_depth=8,
                                            max_file_bytes=1024 * 1024)
            result = {'unresolved': [], 'resolution_status': 'resolved'}
            output = deconstruct.deconstruct_session(base, profile, result)

            self.assertEqual(output['resolution_status'], 'partial')
            self.assertTrue(output['unresolved'])

    def test_launch_sidecar_is_not_a_session_document(self):
        # jobs_manager_launch.json is a dispatch sidecar, not a flow definition;
        # treating it as the session archives an empty "resolved" structure.
        with tempfile.TemporaryDirectory() as base:
            with open(os.path.join(base, 'jobs_manager_launch.json'), 'w', encoding='utf-8') as handle:
                json.dump({'name': 'd', 'dir': base, 'log': 'x.log',
                           'dispatch-params': {}, 'jobs': [], 'drm': 'lsf'}, handle)

            profile = types.SimpleNamespace(session_markers=['jobs_manager_launch.json'],
                                            max_symlink_depth=8, max_file_bytes=1024 * 1024)
            result = {'unresolved': [], 'resolution_status': 'resolved'}
            output = deconstruct.deconstruct_session(base, profile, result)

            self.assertIsNone(output)

    def test_empty_flow_block_is_not_archived_as_resolved(self):
        # A session document whose flow block is present but empty carries no
        # structure at all; archiving it as "resolved" hides the real tool of
        # the job exactly like the sidecar case does.
        for payload in ({'flow': None}, {'flow': {}}, {'flow': {}, 'job-definitions': []}):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as base:
                with open(os.path.join(base, 'flow.json'), 'w', encoding='utf-8') as handle:
                    json.dump(payload, handle)

                profile = types.SimpleNamespace(session_markers=['flow.json'],
                                                max_symlink_depth=8, max_file_bytes=1024 * 1024)
                result = {'unresolved': [], 'resolution_status': 'resolved'}
                output = deconstruct.deconstruct_session(base, profile, result)

                self.assertIsNone(output, payload)

    def test_session_uses_its_own_size_cap(self):
        """A 3MB flow.json.gz decompresses past max_file_bytes (2MB) but must
        still be read: ~85% of real vManager sessions exceed that cap."""
        with tempfile.TemporaryDirectory() as base:
            payload = {'flow': {'fqn': 's', 'number-of-jobs': 1},
                       'job-definitions': [{'cmd-type': 'RUN', 'fqn': 'a___b___c',
                                            'args': ['x' * 3000000]}]}

            with gzip.open(os.path.join(base, 'flow.json.gz'), 'wt', encoding='utf-8') as handle:
                json.dump(payload, handle)

            prof = profile.Profile({'session_markers': ['flow.json.gz'],
                                    'max_symlink_depth': 8,
                                    'max_file_bytes': 1024 * 1024})
            result = {'unresolved': [], 'resolution_status': 'resolved', 'chain': [],
                      'steps': [], 'variables': [], 'configs': {}, 'methodology_files': [],
                      'tool_versions': [], 'env_vars': {}}
            output = deconstruct.deconstruct_session(base, prof, result)

            self.assertEqual(output['resolution_status'], 'resolved')
            self.assertEqual(len(output['steps']), 1)

    def test_sidecar_does_not_capture_direct_tool_call(self):
        # End to end: with only the launch sidecar in cwd, a direct tool call
        # must still be deconstructed from its command line, not archived as an
        # empty session flow.
        with tempfile.TemporaryDirectory() as base:
            with open(os.path.join(base, 'jobs_manager_launch.json'), 'w', encoding='utf-8') as handle:
                json.dump({'name': 'd', 'dir': base, 'log': 'x.log',
                           'dispatch-params': {}, 'jobs': [], 'drm': 'lsf'}, handle)

            prof = profile.Profile.load()
            result = deconstruct.deconstruct({'job': '1', 'command': 'xrun -f a.f',
                                              'cwd': base, 'user': 'u'}, prof)

            self.assertEqual(result['resolution_status'], 'resolved')
            self.assertNotIn(os.path.join(base, 'jobs_manager_launch.json'), result['chain'])
            self.assertTrue(result['tools'])


class MethodologySubdirTests(unittest.TestCase):
    def test_tcl_in_first_level_subdir_is_collected(self):
        with tempfile.TemporaryDirectory() as base:
            os.makedirs(os.path.join(base, 'chain_0'))
            path = os.path.join(base, 'chain_0', 'set_timing.tcl')

            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('create_clock -period 1.0 [get_ports clk]\n')

            profile = types.SimpleNamespace(
                startup_file_names=[], startup_rel_paths=[], max_symlink_depth=8,
                max_file_bytes=1024 * 1024, max_config_bytes=1024 * 1024,
                stage_of_tool=lambda tool: '', max_steps=10,
                project_roots=[], scratch_roots=[])
            result_dict = {'methodology_files': [], 'configs': {}}
            deconstruct.collect_cwd_methodology(base, profile, result_dict)

            paths_list = [os.path.basename(item['path']) for item in result_dict['methodology_files']]
            self.assertIn('set_timing.tcl', paths_list)


class DeconstructTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = profile.Profile.load()

    def test_scope_of_path_infers_personal_from_user(self):
        loaded = profile.Profile({'project_roots': ['/ic/proj'],
                                  'scratch_roots': ['/scratch']})

        personal_paths = (
            '/ic/proj/demo/alice/config.tcl',
            '/ic/proj/demo/users/alice/config.tcl',
            '/scratch/demo/alice/config.tcl',
            '/scratch/demo/users/alice/config.tcl',
            '/ic/data/usr/alice/config.tcl',
        )

        for path in personal_paths:
            self.assertEqual(deconstruct.scope_of_path(path, loaded, 'alice'), 'personal')

        self.assertEqual(deconstruct.scope_of_path(
            '/ic/proj/demo/users/bob/config.tcl', loaded, 'alice'), 'project')
        self.assertEqual(deconstruct.scope_of_path(
            '/scratch/demo/bob/config.tcl', loaded, 'alice'), 'project')
        self.assertEqual(deconstruct.scope_of_path(
            '/ic/proj/demo/public/release/pd/config.tcl', loaded, 'alice'), 'project')
        self.assertEqual(deconstruct.scope_of_path(
            '/ic/data/CAD/flows/config.tcl', loaded, 'alice'), 'company')
        self.assertEqual(deconstruct.scope_of_path('Makefile', loaded, 'alice'), 'project')

    def test_bash_wrapper_reads_payload_script(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        path = os.path.join(base, 'run.sh')

        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('xrun -f a.f\nvcs -f b.f\n')

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'bash run.sh', 'cwd': base, 'user': 'u'}, self.profile)
        self.assertEqual(result['resolution_status'], 'resolved')
        self.assertEqual(len(result['steps']), 2)
        self.assertIn(path, result['chain'])

    def test_bash_suffix_script_is_read(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'vcs_run_pre_layout.bash'), 'w', encoding='utf-8') as handle:
            handle.write('vcs -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '1', 'command': './vcs_run_pre_layout.bash', 'cwd': base, 'user': 'u'},
            self.profile)
        self.assertEqual(result['resolution_status'], 'resolved')
        self.assertEqual([step['tool'] for step in result['steps']], ['vcs'])
        self.assertTrue(result['methodology_files'])

    def test_script_without_known_suffix_is_read_when_it_is_text(self):
        # The suffix list is only a hint: a real text file in cwd is a script
        # whatever it is called, so its steps are still extracted.
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'run_regression'), 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\nxrun -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '1', 'command': './run_regression', 'cwd': base, 'user': 'u'},
            self.profile)
        self.assertEqual(result['resolution_status'], 'resolved')
        self.assertEqual([step['tool'] for step in result['steps']], ['xrun'])

    def test_binary_with_script_suffix_is_not_a_script(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        path = os.path.join(base, 'fake.sh')

        with open(path, 'wb') as handle:
            handle.write(b'\x7fELF\x02\x01\x01\x00' + b'\x00' * 64)

        result = deconstruct.deconstruct(
            {'job': '1', 'command': './fake.sh', 'cwd': base, 'user': 'u'}, self.profile)
        self.assertEqual(result['steps'], [])

    def test_relative_script_needs_a_cwd(self):
        # Without the job's cwd a relative head would resolve against the
        # mining process's own working directory and read the wrong file.
        self.assertEqual(deconstruct.script_path_of('run.sh', '', self.profile), '')

    def test_non_regular_file_is_never_a_script(self):
        self.assertFalse(deconstruct.is_readable_script(''))
        self.assertFalse(deconstruct.is_readable_script('/nonexistent/nope.sh'))
        self.assertFalse(deconstruct.is_readable_script('/dev/null'))
        self.assertFalse(deconstruct.is_readable_script('/'))

    def test_make_file_option(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'Makefile.x'), 'w', encoding='utf-8') as handle:
            handle.write('run:\n\txrun -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'make -f Makefile.x run', 'cwd': base, 'user': 'u'},
            self.profile)
        self.assertEqual(result['resolution_status'], 'resolved')
        self.assertEqual([step['step'] for step in result['steps']], ['run'])

    def test_gnumakefile_is_found(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'GNUmakefile'), 'w', encoding='utf-8') as handle:
            handle.write('run:\n\tvcs -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'make run', 'cwd': base, 'user': 'u'}, self.profile)
        self.assertEqual(result['resolution_status'], 'resolved')

    def test_make_chain_truncation_is_surfaced(self):
        """F21076: a chain cut at MAX_CHAIN_STEPS must be partial + unresolved,
        not a silently complete resolved flow."""
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        # t0 <- t1 <- ... <- t41: the closure exceeds MAX_CHAIN_STEPS (40)
        lines = ['t0:\n\tvcs -f a.f\n']

        for index in range(1, 45):
            lines.append(f't{index}: t{index - 1}\n\tvcs -f a.f\n')

        with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
            handle.write(''.join(lines))

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'make t44', 'cwd': base, 'user': 'u'}, self.profile)
        self.assertEqual(result['resolution_status'], 'partial')
        self.assertTrue(any('truncated' in item for item in result['unresolved']))
        self.assertEqual(len(result['steps']), deconstruct.MAX_CHAIN_STEPS)

    def test_script_truncation_is_surfaced(self):
        """F21077: a script longer than MAX_STEPS must be partial + unresolved,
        not a silently complete resolved flow."""
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'run.sh'), 'w', encoding='utf-8') as handle:
            handle.write(''.join(f'tool{index} -f file{index}\n'
                                 for index in range(deconstruct.MAX_STEPS + 5)))

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'bash run.sh', 'cwd': base, 'user': 'u'}, self.profile)
        self.assertEqual(result['resolution_status'], 'partial')
        self.assertTrue(any('truncated' in item for item in result['unresolved']))
        self.assertEqual(len(result['steps']), deconstruct.MAX_STEPS)

    def test_script_tail_of_comments_only_is_not_truncation(self):
        """F21077 复审修正: a script whose dropped tail is only comments/
        blank lines truncates nothing and stays resolved."""
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'run.sh'), 'w', encoding='utf-8') as handle:
            handle.write('xrun -f a.f\n' * 20)
            handle.write('# comment\n' * 180)
            handle.write('\n' * 50)

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'bash run.sh', 'cwd': base, 'user': 'u'}, self.profile)
        self.assertEqual(result['resolution_status'], 'resolved')
        self.assertFalse(any('truncated' in item for item in result['unresolved']))
        self.assertEqual(len(result['steps']), 20)

    def test_continued_command_is_one_logical_step(self):
        # A submit command wrapped over several lines is one step: split per
        # physical line left the payload alone on its own row.
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'daily.sh'), 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\n'
                         'NEXT=$(date)\n'
                         'bsub -q dv -J daily \\\n'
                         '-o out.log \\\n'
                         'xrun -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '1', 'command': './daily.sh', 'cwd': base, 'user': 'u'}, self.profile)

        self.assertEqual(len(result['steps']), 2)
        continued = result['steps'][1]
        self.assertEqual(continued['source_line'], 3)
        self.assertEqual(continued['tool'], 'xrun')
        self.assertIn('xrun -f a.f', continued['step'])

    def test_join_continuation_lines(self):
        self.assertEqual(
            deconstruct.join_continuation_lines(['bsub -q dv \\', '-J j \\', 'xrun -f a.f']),
            ['bsub -q dv -J j xrun -f a.f'])
        self.assertEqual(deconstruct.join_continuation_lines(['plain line']), ['plain line'])
        self.assertEqual(deconstruct.join_continuation_lines(['dangling \\']), ['dangling'])

    def test_mentioned_tool_is_not_marked_executed(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'run.sh'), 'w', encoding='utf-8') as handle:
            handle.write('cat vcs.log\n')

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'bash run.sh', 'cwd': base, 'user': 'u'}, self.profile)
        sources = {item['tool']: item['source'] for item in result['tool_versions']}

        self.assertNotEqual(sources.get('vcs'), 'exec')

    def test_session_plain_json(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'jobs_manager_launch.json'), 'w', encoding='utf-8') as handle:
            json.dump({'flow': {'fqn': 'tb_x'}, 'job-definitions': []}, handle)

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'vm_remote_job2 -session x', 'cwd': base, 'user': 'u'},
            self.profile)
        self.assertEqual(result['resolution_status'], 'resolved')
        self.assertEqual(result['flow_name'], 'tb_x')

    def test_session_null_flow_does_not_crash(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'flow.json'), 'w', encoding='utf-8') as handle:
            json.dump({'flow': None, 'job-definitions': None}, handle)

        result = deconstruct.deconstruct(
            {'job': '1', 'command': 'vm_remote_job2', 'cwd': base, 'user': 'u'}, self.profile)
        self.assertIsNone(result['flow_name'])
        self.assertEqual(result['resolution_status'], 'resolved')

    def test_bare_make_resolves_default_target(self):
        # "make" without a target runs the Makefile's first target; the chain
        # must be parsed instead of archiving an empty resolved flow.
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
            handle.write('all:\n\tvcs -f a.f\n')

        result = deconstruct.deconstruct({'job': '1', 'command': 'make', 'cwd': base, 'user': 'u'},
                                         self.profile)

        self.assertEqual(result['entry_target'], 'all')
        self.assertEqual(result['resolution_status'], 'resolved')
        self.assertTrue(result['steps'])
        self.assertEqual(result['steps'][0]['tool'], 'vcs')

    def test_bare_make_honours_default_goal_variable(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
            handle.write('.DEFAULT_GOAL := deploy\nbuild:\n\tvcs -f a.f\ndeploy:\n\tinnovus\n')

        result = deconstruct.deconstruct({'job': '1', 'command': 'make', 'cwd': base, 'user': 'u'},
                                         self.profile)

        self.assertEqual(result['entry_target'], 'deploy')
        self.assertEqual(result['steps'][0]['tool'], 'innovus')

    def test_default_goal_last_assignment_and_variable_reference_win(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
            handle.write('GOAL := deploy\n.DEFAULT_GOAL := build\n.DEFAULT_GOAL := $(GOAL)\n'
                         'build:\n\tvcs -f a.f\ndeploy:\n\tinnovus\n')

        result = deconstruct.deconstruct({'job': '1', 'command': 'make', 'cwd': base, 'user': 'u'},
                                         self.profile)

        self.assertEqual(result['entry_target'], 'deploy')
        self.assertEqual(result['steps'][0]['tool'], 'innovus')

    def test_make_information_options_do_not_run_a_target(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)

        with open(os.path.join(base, 'Makefile'), 'w', encoding='utf-8') as handle:
            handle.write('all:\n\tvcs -f a.f\n')

        for command_text in ('make -v', 'make --version', 'make -n',
                             'make -C sub', 'make -Csub', 'make --directory=sub',
                             'make -C sub all'):
            result = deconstruct.deconstruct(
                {'job': '1', 'command': command_text, 'cwd': base, 'user': 'u'}, self.profile)
            self.assertFalse(result['steps'], command_text)

    def test_versioned_scripts_bin_is_not_a_tool_installation(self):
        self.assertFalse(deconstruct.is_tool_installation('/flow/v2.0/scripts/bin/run_flow'))
        self.assertTrue(deconstruct.is_tool_installation('/cadence/jasper/2023.09/bin/jaspergold'))


class ToolVersionCleanTests(unittest.TestCase):
    def test_comment_prose_and_junk_tokens_are_not_tool_versions(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'verdi') else None,
            is_noise=lambda name: name in ('chrome', 'anaconda3'))

        versions = deconstruct.collect_tool_versions([
            '# ---- module load (vcs/verdi/pt require module load first) ----',
            'module load vcs/W-2024.09-SP2 verdi/W-2024.09-SP2 2>/dev/null',
            'module load chrome/135.0.7049.84-1.el8',
            'module load anaconda3/anaconda3-2021.05',
            'module load vcs/${vcs_version}',
        ], prof)

        self.assertEqual(set(versions), {'vcs', 'verdi'})
        self.assertEqual(versions['vcs']['version'], 'W-2024.09-SP2')

        for item in versions.values():
            self.assertRegex(item['version'], r'^[A-Za-z0-9][A-Za-z0-9_.+\-]*$')

    def test_inline_comment_and_quoted_module_text_are_ignored(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'verdi') else None,
            is_noise=lambda name: False)

        # The commented/quoted tools carry legal-looking version tokens, so a
        # regression that stops stripping comments/quotes would record them.
        versions = deconstruct.collect_tool_versions([
            'xrun -f a.f  # module load verdi/W-2024.09-SP2',
            'echo "module load verdi/W-2024.09-SP2"',
            'module load "vcs/W-2024.09-SP2"',
            'module load vcs/${vcs_version}',
        ], prof)

        self.assertEqual(set(versions), {'vcs'})
        self.assertEqual(versions['vcs']['version'], 'W-2024.09-SP2')

    def test_placeholder_module_version_is_not_recorded(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs',) else None,
            is_noise=lambda name: False, module_tool_alias={})

        versions = deconstruct.collect_tool_versions(
            ['module load vcs/${vcs_version}'], prof, executed_tools={'vcs'})

        self.assertEqual(versions, {})

    def test_environment_packages_are_not_recorded_as_tools(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'xrun') else None,
            is_noise=lambda name: False, module_tool_alias={})

        versions = deconstruct.collect_tool_versions(
            ['module load orca/2.4; module load cad; module load lic/lic; render -n'],
            prof, executed_tools={'xrun'})

        self.assertEqual(versions, {})

    def test_module_package_alias_binds_to_executed_tool(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'xrun') else None,
            is_noise=lambda name: False,
            module_tool_alias={'xcelium': ['xrun', 'xmsim']})

        versions = deconstruct.collect_tool_versions(
            ['module load xcelium/26.05.081; xrun -f a.f'], prof,
            executed_tools={'xrun'})

        self.assertEqual(versions, {'xrun': {'version': '26.05.081', 'source': 'module'}})

    def test_version_clue_not_bound_when_tool_did_not_run(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'verdi') else None,
            is_noise=lambda name: False, module_tool_alias={})

        versions = deconstruct.collect_tool_versions(
            ['module load vcs/W-2024.09-SP2'], prof, executed_tools={'verdi'})

        self.assertEqual(versions, {})

    def test_shell_wrapper_and_shebang_lines_yield_version_clues(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'virtuoso') else None,
            is_noise=lambda name: False, module_tool_alias={})

        self.assertEqual(
            deconstruct.collect_version_hints(
                ['bash -lc "module load vcs/Y-2026.03 2>/dev/null; cd /x && vcs -f f.f"'],
                prof)['vcs']['version'],
            'Y-2026.03')

        self.assertEqual(
            deconstruct.collect_version_hints(
                ['#!/bin/bash;#BSUB -q orca2;module load virtuoso/IC231_ISR13;'
                 'cd /d;virtuoso -nograph'],
                prof)['virtuoso']['version'],
            'IC231_ISR13')

    def test_unversioned_executed_tool_is_kept(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'xrun') else None,
            is_noise=lambda name: False, module_tool_alias={})

        versions, _ = deconstruct.collect_environment(
            ['xrun -f a.f'], prof, executed_tools={'xrun'})

        self.assertEqual(versions, {'xrun': {'version': '', 'source': 'exec'}})

    def test_module_alias_binds_version_to_executed_tool(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('vcs', 'xrun') else None,
            is_noise=lambda name: False,
            module_tool_alias={'xcelium': ('xrun',)})

        versions = deconstruct.collect_tool_versions(
            ['module load xcelium/26.05.081'], prof, executed_tools={'xrun'})

        self.assertEqual(versions, {'xrun': {'version': '26.05.081', 'source': 'module'}})

    def test_collect_environment_routes_through_executed_tools(self):
        prof = types.SimpleNamespace(
            stage_of_tool=lambda name: 'dv' if name in ('xrun',) else None,
            is_noise=lambda name: False, module_tool_alias={})

        versions, envs = deconstruct.collect_environment(
            ['module load xcelium/26.05.081', 'export SIM=xrun'],
            prof, executed_tools={'xrun'})

        self.assertEqual(versions, {'xrun': {'version': '', 'source': 'exec'}})
        self.assertEqual(envs, {'SIM': 'xrun'})

    def test_tool_of_recipe_keeps_env_prefixed_and_control_flow_commands(self):
        prof = profile.Profile.load()

        self.assertEqual(
            deconstruct.tool_of_recipe(['VCS_HOME=/opt/synopsys vcs -f a.f'], prof)[0], 'vcs')
        self.assertEqual(
            deconstruct.tool_of_recipe(['if [ -f a.f ]; then vcs -f a.f; fi'], prof)[0], 'vcs')
        self.assertEqual(deconstruct.tool_of_recipe(['BASE = foo'], prof)[0], '')

    def test_missing_script_is_unresolved_not_direct_tool(self):
        # `bash run.sh` whose script is gone must stay 'partial': it is an
        # unreadable script, not a tool the user typed directly.
        prof = profile.Profile.load()
        result = deconstruct.deconstruct(
            {'job': '1', 'user': 'u', 'cwd': tempfile.mkdtemp(),
             'command': 'bash nosuchscript.sh'}, prof)

        self.assertEqual(result['resolution_status'], 'partial')
        self.assertTrue(any('nosuchscript' in item for item in result['unresolved']))

    def test_make_flow_binds_versions_for_variable_called_tools(self):
        # A tool reached through a make variable (`SIM := vcs`) still carries
        # the module version of its environment.
        prof = profile.Profile.load()
        cwd = tempfile.mkdtemp()

        with open(os.path.join(cwd, 'Makefile'), 'w') as handle:
            handle.write('SIM := vcs\nrun:\n\tmodule load vcs/2023.12\n\t$(SIM) -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '2', 'user': 'u', 'cwd': cwd, 'command': 'make run'}, prof)

        versions = {item['tool']: item for item in result['tool_versions']}

        self.assertEqual(versions['vcs']['version'], '2023.12')

    def test_make_tool_only_mentioned_is_not_executed(self):
        # A variable assignment names vcs but the recipe only runs xrun, so
        # vcs must not be recorded as an executed tool.
        prof = profile.Profile.load()
        cwd = tempfile.mkdtemp()

        with open(os.path.join(cwd, 'Makefile'), 'w') as handle:
            handle.write('SIM := vcs\nrun:\n\txrun -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '3', 'user': 'u', 'cwd': cwd, 'command': 'make run'}, prof)

        self.assertEqual([item['tool'] for item in result['tool_versions']], ['xrun'])

    def test_make_variable_forms_and_uncalled_targets(self):
        # `$(SIM)` and `${SIM}` both name the tool that runs; a target this
        # job never called does not contribute an executed tool.
        prof = profile.Profile.load()
        cases = {
            'SIM := vcs\nrun:\n\t${SIM} -f a.f\n': ['vcs'],
            'B := vcs\nA := $(B)\nrun:\n\t$(A) -f a.f\n': ['vcs'],
            'run:\n\txrun -f a.f\n\ndebug:\n\tverdi -f b.f\n': ['xrun'],
        }

        for makefile_text, expected in cases.items():
            cwd = tempfile.mkdtemp()

            with open(os.path.join(cwd, 'Makefile'), 'w') as handle:
                handle.write(makefile_text)

            result = deconstruct.deconstruct(
                {'job': '4', 'user': 'u', 'cwd': cwd, 'command': 'make run'}, prof)

            self.assertEqual([item['tool'] for item in result['tool_versions']],
                             expected, makefile_text)

    def test_make_step_carries_the_variable_called_tool(self):
        # The step itself names the tool, not just the version table.
        prof = profile.Profile.load()
        cwd = tempfile.mkdtemp()

        with open(os.path.join(cwd, 'Makefile'), 'w') as handle:
            handle.write('SIM := vcs\nrun:\n\t$(SIM) -f a.f\n')

        result = deconstruct.deconstruct(
            {'job': '5', 'user': 'u', 'cwd': cwd, 'command': 'make run'}, prof)

        self.assertEqual([step['tool'] for step in result['steps']], ['vcs'])


if __name__ == '__main__':
    unittest.main()
