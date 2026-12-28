# -*- coding: utf-8 -*-
################################
# File Name   : test_profile.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : Profile loading: invalid regex entries, broken JSON, remove-
#               list semantics, zero-value retention, over-broad pattern
#               filtering and the site-over-auto layer order.
################################

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import command  # noqa: E402
from engine import profile  # noqa: E402
from engine.profile import Profile  # noqa: E402


class ProfileTests(unittest.TestCase):
    def test_invalid_regex_is_skipped(self):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        path = os.path.join(tmp_dir, 'model.json')

        with open(path, 'w', encoding='utf-8') as handle:
            json.dump({'generated_head_patterns': ['^job_(\\d+\\.sh$'],
                       'flow_scope_patterns': ['tb_[a-z']}, handle)

        loaded = profile.Profile.load(path)
        self.assertNotIn('^job_(\\d+\\.sh$', [item.pattern for item in loaded.generated_head_patterns])
        self.assertEqual(loaded.flow_scope_patterns, [])

    def test_broken_json_degrades(self):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        path = os.path.join(tmp_dir, 'model.json')

        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('{"a": [1,2')

        self.assertEqual(profile.read_json(path), {})

    def test_non_utf8_bytes_degrade(self):
        # A GBK-saved or mid-character-truncated profile must not crash every
        # jobMine command with UnicodeDecodeError (F10232).
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        path = os.path.join(tmp_dir, 'model.json')

        with open(path, 'wb') as handle:
            handle.write('{"a": "中'.encode('utf-8')[:-1])

        self.assertEqual(profile.read_json(path), {})
        self.assertIsNone(profile.read_json(path, strict=True))

    def test_broken_json_strict_returns_none(self):
        # A caller about to overwrite the file must tell "absent" from
        # "corrupt": strict returns None on corrupt, {} when the file is
        # simply missing (F10222).
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        path = os.path.join(tmp_dir, 'model.json')

        self.assertEqual(profile.read_json(path, strict=True), {})

        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('{"a": [1,2')

        self.assertIsNone(profile.read_json(path, strict=True))

    def test_remove_retracts_auto_entries(self):
        base = {'generated_head_patterns': ['a', 'b', 'c']}
        profile.merge_profile(base, {'remove_generated_head_patterns': ['b']})
        self.assertEqual(base['generated_head_patterns'], ['a', 'c'])

    def test_rootcause_window_defaults_to_seven(self):
        self.assertEqual(profile.Profile({}).rootcause_window_days, 7)

    def test_rootcause_window_is_configurable(self):
        self.assertEqual(profile.Profile({'rootcause_window_days': 14}).rootcause_window_days,
                         14)
        # An empty string falls back to the default instead of raising.
        self.assertEqual(profile.Profile({'rootcause_window_days': ''}).rootcause_window_days, 7)

    def test_legacy_cluster_keys_are_normalized(self):
        with tempfile.TemporaryDirectory() as root:
            data_dir = os.path.join(root, 'C', 'jobmine')
            os.makedirs(data_dir)
            site_path = os.path.join(root, 'profile.site.json')

            with open(os.path.join(data_dir, 'profile.json'), 'w', encoding='utf-8') as handle:
                json.dump({'scratch_path_tokens': ['/old_scratch']}, handle)

            with open(site_path, 'w', encoding='utf-8') as handle:
                json.dump({}, handle)

            with mock.patch.object(profile, 'SITE_PATH', site_path):
                loaded = profile.Profile.load(root=root, cluster='C')

        self.assertIn('/old_scratch', loaded.scratch_roots)

    def test_site_layer_overrides_auto_layer(self):
        with tempfile.TemporaryDirectory() as root:
            data_dir = os.path.join(root, 'C', 'jobmine')
            os.makedirs(data_dir)
            site_path = os.path.join(root, 'profile.site.json')

            with open(os.path.join(data_dir, 'profile_auto.json'), 'w', encoding='utf-8') as handle:
                json.dump({'job_name_separator': '___auto',
                           'generated_head_patterns': ['^auto$']}, handle)

            with open(site_path, 'w', encoding='utf-8') as handle:
                json.dump({'job_name_separator': '@@@',
                           'remove_generated_head_patterns': ['^auto$']}, handle)

            with mock.patch.object(profile, 'SITE_PATH', site_path):
                loaded = profile.Profile.load(root=root, cluster='C')

        self.assertEqual(loaded.job_name_separator, '@@@')
        self.assertNotIn('^auto$', [item.pattern for item in loaded.generated_head_patterns])

    def test_over_broad_generated_head_patterns_are_filtered_at_load(self):
        # An already-landed over-broad pattern must be dropped by the
        # constructor's read-time filter, keeping only the valid one.
        loaded = Profile({'generated_head_patterns': ['^run_', '^job_\\d+\\.sh$', '^.*$']})

        self.assertEqual([item.pattern for item in loaded.generated_head_patterns],
                         ['^job_\\d+\\.sh$'],
                         '读时过滤必须只保留合法的 generated_head_pattern')


class GeneratedDispatchLauncherTests(unittest.TestCase):
    """A1/A2: personal/CI dispatch launchers must be skeleton class 'gen:' so
    they build no L1 flow row (real EDA flows must still be kept)."""

    @classmethod
    def setUpClass(cls):
        # Load the shipped profile only: point SITE_PATH at a non-existent file
        # so a site layer that retracts these patterns cannot silently make the
        # assertions pass against a different rule set.
        with mock.patch.object(profile, 'SITE_PATH',
                               os.path.join(JOBMINE_ROOT, 'config', '__no_site__.json')):
            cls.profile = Profile.load()

    def _skeleton(self, text):
        return command.skeleton(text, self.profile)

    def test_dispatch_launchers_are_generated(self):
        # Places where these appear as a real command head (after ls; wrapper).
        for text in ('cd /x && Launch_12.sh',
                     '.wuxiaolang_launch_3',
                     '.zhaoshuai.182_launch_1',
                     'bash run_r2.sh'):
            self.assertTrue(self._skeleton(text).startswith('gen:'),
                            f'{text!r} 应归类为 gen:，实际 {self._skeleton(text)!r}')

    def test_real_flows_are_not_generated(self):
        # A real launcher / simulator must stay a flow, not be swallowed.
        for text in ('launch.sh', 'bash launch_fvCompute.sh',
                     'vm_remote_job2 -id x', 'bash run_repro.sh'):
            self.assertFalse(self._skeleton(text).startswith('gen:'),
                             f'{text!r} 不应被误判为 gen:，实际 {self._skeleton(text)!r}')

    def test_known_tools_come_from_stage_tools(self):
        # stage_tools is the only tool vocabulary: no external catalog.
        loaded = Profile.load()

        self.assertTrue(loaded.is_known_tool('vcs'))
        self.assertTrue(loaded.is_known_tool('virtuoso'))
        self.assertFalse(loaded.is_known_tool('xrun_not_a_tool'))

    def test_tool_lookup_is_case_insensitive(self):
        # profile.json lists vendor names (Argus, Vitis_HLS) while the binary
        # a job actually runs is lowercase (argus, vitis_hls); both must hit.
        loaded = Profile.load()

        for name in ('argus', 'Argus', 'vitis_hls', 'Vitis_HLS'):
            self.assertTrue(loaded.is_known_tool(name), name)

        self.assertEqual(loaded.stage_of_tool('argus'), loaded.stage_of_tool('Argus'))


class AdmissionThresholdTests(unittest.TestCase):
    """Flow admission must require a broad, repeatable signal."""

    @classmethod
    def setUpClass(cls):
        no_site = os.path.join(JOBMINE_ROOT, 'config', '__no_site__.json')

        with mock.patch.object(profile, 'SITE_PATH', no_site):
            cls.profile = Profile.load()

    def test_single_user_burst_is_not_admitted(self):
        # One user running a one-off script many times is not a reusable flow.
        self.assertFalse(self.profile.admits_flow(100, 1, 1))

    def test_single_day_second_user_is_not_admitted(self):
        self.assertFalse(self.profile.admits_flow(5, 1, 2))

    def test_multi_user_and_enough_jobs_is_admitted(self):
        self.assertTrue(self.profile.admits_flow(20, 1, 2))

    def test_single_user_many_days_is_admitted(self):
        # Recurring workload over 3+ days with enough jobs is admitted even
        # for one user; a handful of jobs is not.
        self.assertTrue(self.profile.admits_flow(20, 3, 1))
        self.assertFalse(self.profile.admits_flow(3, 3, 1))


class ScriptSuffixConsistencyTests(unittest.TestCase):
    """The three places that decide "script, not a tool" must not drift.

    profile.script_extensions drives skeleton() (flow identity) and
    deconstruct's file lookup; persona keeps a local copy because it is
    vocabulary-free by design. When they disagreed, `.bash` flows were
    classified cmd: while deconstruct still read them as scripts.
    """

    def test_persona_suffixes_match_profile(self):
        from engine import persona

        # Only the built-in defaults: a site layer may extend script_extensions,
        # which must not break this check (persona keeps its own copy of the
        # default table and has no site knowledge).
        no_site = os.path.join(JOBMINE_ROOT, 'config', '__no_site__.json')

        with mock.patch.object(profile, 'SITE_PATH', no_site):
            loaded = Profile.load()

        self.assertEqual(sorted(persona._SCRIPT_SUFFIXES), sorted(loaded.script_extensions))

    def test_common_shell_suffixes_are_all_scripts(self):
        from engine import command

        loaded = Profile.load()

        for suffix in ('.sh', '.bash', '.csh', '.tcsh', '.ksh', '.zsh',
                       '.py', '.pl', '.rb', '.tcl'):
            self.assertIn(suffix, loaded.script_extensions, suffix)
            self.assertTrue(
                command.skeleton(f'run_flow{suffix}', loaded).startswith('script:'),
                f'run_flow{suffix} 应归类为 script:')

    def test_deconstruct_has_no_private_suffix_list(self):
        # deconstruct must read the list from the profile, not carry its own.
        import inspect

        from engine import deconstruct

        source = inspect.getsource(deconstruct)

        self.assertNotIn('METHODOLOGY_SCRIPT_EXTENSIONS', source)


if __name__ == '__main__':
    unittest.main()
