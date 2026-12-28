# -*- coding: utf-8 -*-
################################
# File Name   : test_installers.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Installer tests: install writes into the current directory;
#               --clean is file-only.
################################

import contextlib
import importlib.util
import io
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

from support import repo_path

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_installer():
    """Load the top-level install.py without colliding with sub-installers."""

    path = repo_path('install.py')
    spec = importlib.util.spec_from_file_location('lsfmonitor_installer', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def ensure_repo_importable():
    """Make the repo root importable so tools/patch.py can resolve `common`.

    Under `python -m unittest` the repo root is already sys.path[0], but bare
    `pytest tests/test_installers.py` only adds the tests directory; without
    this, loading tools/patch.py fails with ModuleNotFoundError: common.
    """

    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cwd = os.path.join(self.temp_dir.name, 'installed')
        os.makedirs(self.cwd)
        self.old_cwd = os.getcwd()
        os.chdir(self.cwd)

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temp_dir.cleanup()

    def test_install_writes_into_cwd(self):
        module = load_installer()
        installer = module.Installation(False, False)

        installer.gen_shell_tools()
        installer.ensure_db_root()
        installer.gen_default_config_file()
        installer.gen_lsf_config_file()
        installer.gen_license_config_file()
        installer.gen_run_config_file()
        installer.gen_ai_config_file()
        installer.gen_license_config_files()

        self.assertTrue(os.path.isfile(os.path.join(self.cwd, 'bin', 'bmonitor')))
        self.assertTrue(os.path.isfile(os.path.join(self.cwd, 'config', 'config.py')))
        self.assertTrue(os.path.isfile(os.path.join(self.cwd, 'config', 'config_lsf.py')))

        with open(os.path.join(self.cwd, 'bin', 'bmonitor'), encoding='utf-8') as handle:
            self.assertIn(self.cwd, handle.read())

        ai_mode = stat.S_IMODE(os.stat(os.path.join(self.cwd, 'config', 'config_ai.py')).st_mode)
        self.assertEqual(ai_mode, 0o755)

    def test_clean_removes_tools_and_keeps_directories(self):
        module = load_installer()
        installer = module.Installation(True, False)
        os.makedirs(os.path.join(self.cwd, 'bin'))
        os.makedirs(os.path.join(self.cwd, 'keepdir'))

        source_probe = os.path.join(self.cwd, 'source_probe.py')
        wrapper = os.path.join(self.cwd, 'bin', 'bmonitor')
        keepdir = os.path.join(self.cwd, 'keepdir')

        for path in (source_probe, wrapper):
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('probe\n')

        # keepdir is a directory that must survive cleanup, so it is NOT in
        # tool_list (cleanup only removes files; the real tool_list is all files)
        installer.tool_list = ['bin/bmonitor']

        # cleanup() no longer sys.exits — it returns the failed-removal count
        # so run() can continue and reinstall after a -c/--clean.
        exit_code = installer.cleanup()
        self.assertEqual(exit_code, 0)

        self.assertTrue(os.path.isfile(source_probe))
        self.assertTrue(os.path.isdir(keepdir))
        self.assertFalse(os.path.isfile(wrapper))


class RetiredToolTests(unittest.TestCase):
    """Wrappers removed in a later release are deleted on install/upgrade."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cwd = os.path.join(self.temp_dir.name, 'installed')
        os.makedirs(self.cwd)
        self.old_cwd = os.getcwd()
        os.chdir(self.cwd)

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temp_dir.cleanup()

    def test_check_issue_reason_is_retired_not_installed(self):
        module = load_installer()
        installer = module.Installation(False, False)

        self.assertIn('tools/check_issue_reason', installer.retired_tool_list)
        self.assertNotIn('tools/check_issue_reason', installer.tool_list)

    def test_license_index_is_retired_not_installed(self):
        # license_index was removed: license_sample's self-heal indexes new and
        # pre-existing usage.db tables on its own, so the bulk tool is retired.
        # It must stay in retired_tool_list so an upgrade deletes the stale
        # wrapper instead of leaving it pointing at a now-missing .py.
        module = load_installer()
        installer = module.Installation(False, False)

        self.assertIn('tools/license_index', installer.retired_tool_list)
        self.assertNotIn('tools/license_index', installer.tool_list)

    def test_remove_retired_tools_deletes_wrapper(self):
        module = load_installer()
        installer = module.Installation(False, False)

        wrapper = os.path.join(self.cwd, 'tools', 'check_issue_reason')
        os.makedirs(os.path.dirname(wrapper))

        with open(wrapper, 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\n')

        installer.remove_retired_tools()

        self.assertFalse(os.path.exists(wrapper))


class GenSkillsTests(unittest.TestCase):
    """gen_skills appends a marker-delimited install-info block, idempotently."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cwd = os.path.join(self.temp_dir.name, 'installed')
        os.makedirs(self.cwd)
        self.old_cwd = os.getcwd()
        os.chdir(self.cwd)

        self.skill_file = os.path.join(self.cwd, 'skills', 'demo_skill', 'SKILL.md')
        os.makedirs(os.path.dirname(self.skill_file))

        with open(self.skill_file, 'w', encoding='utf-8') as handle:
            handle.write('# Demo skill\n\nbody\n')

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temp_dir.cleanup()

    def _read_skill(self):
        with open(self.skill_file, encoding='utf-8') as handle:
            return handle.read()

    def test_appends_block_with_existing_paths_only(self):
        module = load_installer()
        installer = module.Installation(False, False)

        # bin/bmonitor_cli is not generated here (no gen_shell_tools), so the
        # bmonitor_cli line must be omitted while the root path line stays.
        installer.gen_skills()

        text = self._read_skill()
        self.assertIn(module.SKILL_INFO_BEGIN, text)
        self.assertIn(module.SKILL_INFO_END, text)
        self.assertIn(f'安装根路径：`{self.cwd}`', text)
        self.assertNotIn('bmonitor_cli` 绝对路径', text)

    def test_bmonitor_cli_line_present_when_wrapper_exists(self):
        module = load_installer()
        installer = module.Installation(False, False)
        os.makedirs(os.path.join(self.cwd, 'bin'))

        with open(os.path.join(self.cwd, 'bin', 'bmonitor_cli'), 'w', encoding='utf-8') as handle:
            handle.write('#!/bin/bash\n')

        installer.gen_skills()

        text = self._read_skill()
        self.assertIn(os.path.join(self.cwd, 'bin', 'bmonitor_cli'), text)

    def test_reinstall_is_idempotent(self):
        module = load_installer()
        installer = module.Installation(False, False)

        installer.gen_skills()
        first = self._read_skill()

        installer.gen_skills()
        second = self._read_skill()

        self.assertEqual(first, second)
        self.assertEqual(second.count(module.SKILL_INFO_BEGIN), 1)
        self.assertIn('# Demo skill\n\nbody\n\n' + module.SKILL_INFO_BEGIN, second)

    def test_stale_block_is_replaced(self):
        module = load_installer()
        installer = module.Installation(False, False)

        with open(self.skill_file, 'w', encoding='utf-8') as handle:
            handle.write(f'# Demo skill\n\n{module.SKILL_INFO_BEGIN}\nold path\n{module.SKILL_INFO_END}\n')

        installer.gen_skills()

        text = self._read_skill()
        self.assertNotIn('old path', text)
        self.assertEqual(text.count(module.SKILL_INFO_BEGIN), 1)

    def test_missing_skills_dir_is_skipped(self):
        module = load_installer()
        installer = module.Installation(False, False)

        # No failure on a tree without skills/ (sub-project-less installs).
        os.rename(self.skill_file, self.skill_file + '.bak')
        installer.gen_skills()

    def test_strip_removes_block_and_trailing_space(self):
        module = load_installer()
        text = f'head\n\n{module.SKILL_INFO_BEGIN}\nblock\n{module.SKILL_INFO_END}\n\ntail\n'

        self.assertEqual(module.strip_skill_install_info(text), 'head\n\n\ntail')

    def test_symlinked_skill_is_not_written_through(self):
        module = load_installer()
        installer = module.Installation(False, False)

        # A SKILL.md symlinked into this tree (e.g. a shared source checkout)
        # must never be written through — the block would inject this tree's
        # paths into the link target.
        outside_dir = os.path.join(self.temp_dir.name, 'outside')
        os.makedirs(outside_dir)

        with open(os.path.join(outside_dir, 'SKILL.md'), 'w', encoding='utf-8') as handle:
            handle.write('# Outside skill\n')

        os.remove(self.skill_file)
        os.symlink(os.path.join(outside_dir, 'SKILL.md'), self.skill_file)

        installer.gen_skills()

        with open(os.path.join(outside_dir, 'SKILL.md'), encoding='utf-8') as handle:
            self.assertNotIn(module.SKILL_INFO_BEGIN, handle.read())


def load_patch_module():
    """Load tools/patch.py as an isolated module (top-level patch wrapper)."""

    ensure_repo_importable()
    path = repo_path('tools', 'patch.py')
    spec = importlib.util.spec_from_file_location('lsfmonitor_patch', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class ConfigMigrationTests(unittest.TestCase):
    """patch.migrate_config must never touch an existing config.

    An existing config is the site's own settings: overwriting or "merging"
    it risks dropping import/if statements and has no way to carry template
    additions. Only a missing config gets the template copy.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        # Patch takes install_path from $LSFMONITOR_INSTALL_PATH and only the
        # patch_path as an argument; use the same basename on both so
        # check_path_name does not prompt.
        base_name = 'lsfMonitor_tree'
        self.install_path = os.path.join(self.temp_dir.name, base_name)
        self.patch_path = os.path.join(self.temp_dir.name, 'patch', base_name)
        self.config_rel = 'config/config_lsf.py'
        os.makedirs(os.path.join(self.install_path, 'config'))
        os.makedirs(os.path.join(self.patch_path, 'config'))

        self._orig_env = os.environ.get('LSFMONITOR_INSTALL_PATH')
        os.environ['LSFMONITOR_INSTALL_PATH'] = self.install_path
        self.patch = load_patch_module().Patch(self.patch_path)

    def tearDown(self):
        if self._orig_env is not None:
            os.environ['LSFMONITOR_INSTALL_PATH'] = self._orig_env
        else:
            os.environ.pop('LSFMONITOR_INSTALL_PATH', None)

        self.temp_dir.cleanup()

    def _old_path(self):
        return os.path.join(self.install_path, self.config_rel)

    def _new_path(self):
        return os.path.join(self.patch_path, self.config_rel)

    def _write(self, path, text):
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)

    def _migrated_text(self):
        with open(self._old_path(), encoding='utf-8') as handle:
            return handle.read()

    def test_existing_config_is_kept_verbatim(self):
        user_config = 'import os\n\ndb_path = os.environ.get("LSF_DB", "/my/db")\n\nmy_custom = 1\n'
        self._write(self._old_path(), user_config)
        self._write(self._new_path(), 'db_path = ""\ncleanup_expire_days = {"job": 30}\nnew_key = 1\n')

        mtime_before = os.path.getmtime(self._old_path())
        self.patch._migrate_single_config(self.config_rel)

        with open(self._old_path(), encoding='utf-8') as handle:
            self.assertEqual(handle.read(), user_config)

        self.assertEqual(os.path.getmtime(self._old_path()), mtime_before)

    def test_broken_old_config_is_still_kept(self):
        broken = 'cluster = "demo"\nthis is not valid python\n'
        self._write(self._old_path(), broken)
        self._write(self._new_path(), 'cluster = "demo"\ndb_path = ""\n')

        self.patch._migrate_single_config(self.config_rel)

        with open(self._old_path(), encoding='utf-8') as handle:
            self.assertEqual(handle.read(), broken)

    def test_missing_config_gets_template_copy(self):
        self._write(self._new_path(), 'db_path = "/from/template"\n')

        self.patch._migrate_single_config(self.config_rel)

        self.assertTrue(os.path.isfile(self._old_path()))

        with open(self._old_path(), encoding='utf-8') as handle:
            self.assertEqual(handle.read(), 'db_path = "/from/template"\n')

    def test_jobmine_generated_wrappers_are_protected(self):
        wrappers_list = ('jobMine/bin/jobmine_build', 'jobMine/bin/jobmine_view',
                         'jobMine/bin/jobmine_mcp')

        for rel_path in wrappers_list:
            path = os.path.join(self.install_path, rel_path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self._write(path, '#!/bin/bash\n')

        install_files_set = set(self.patch.get_file_list(self.install_path))

        for rel_path in wrappers_list:
            self.assertNotIn(rel_path, install_files_set)

    def test_unchanged_config_is_not_rewritten(self):
        text = 'cluster = "demo"\ndb_path = ""\n'
        self._write(self._old_path(), text)
        self._write(self._new_path(), text)

        mtime_before = os.path.getmtime(self._old_path())
        self.patch._migrate_single_config(self.config_rel)
        mtime_after = os.path.getmtime(self._old_path())

        self.assertEqual(mtime_before, mtime_after)


class RuleFileTests(unittest.TestCase):
    def test_diagnosis_rule_files_are_shipped(self):
        for name in ('exit_code.yaml', 'term_signal.yaml', 'pend.yaml', 'fail.yaml', 'slow.yaml'):
            self.assertTrue(os.path.isfile(repo_path(os.path.join('config', 'lsf', name))), name)

    def test_missing_rule_file_is_reported(self):
        module = load_installer()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        installer = module.Installation(False, False)
        installer.prefix = temp_dir.name
        installer.lsf_config_file = os.path.join(temp_dir.name, 'config', 'config_lsf.py')
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            installer.gen_lsf_config_file()

        self.assertIn('pend.yaml', output.getvalue())
        self.assertIn('missing', output.getvalue())


class InstallationSmokeTests(unittest.TestCase):
    """Full run()/cleanup() smoke without invoking the sub-project installers."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cwd = os.path.join(self.temp_dir.name, 'installed')
        os.makedirs(self.cwd)
        self.old_cwd = os.getcwd()
        os.chdir(self.cwd)

        skill_file = os.path.join(self.cwd, 'skills', 'demo_skill', 'SKILL.md')
        os.makedirs(os.path.dirname(skill_file))

        with open(skill_file, 'w', encoding='utf-8') as handle:
            handle.write('# Demo skill\n')

        self.skill_file = skill_file

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temp_dir.cleanup()

    def test_run_generates_then_cleanup_removes_files_only(self):
        module = load_installer()
        installer = module.Installation(False, False)

        with mock.patch.object(installer, 'install_jobMine_tool'), \
                mock.patch.object(installer, 'install_memPrediction_tool'):
            installer.run()

        for rel_path in ('bin/bmonitor', 'bin/bmonitor_cli', 'bin/bmonitor_mcp',
                         'bin/bsample',
                         'tools/seedb', 'config/config.py',
                         'config/config_lsf.py', 'config/config_license.py',
                         'config/config_run.py', 'config/config_ai.py'):
            self.assertTrue(os.path.isfile(os.path.join(self.cwd, rel_path)),
                            f'{rel_path} was not generated')

        self.assertTrue(os.path.isdir(os.path.join(self.cwd, 'db')))

        with open(self.skill_file, encoding='utf-8') as handle:
            self.assertIn(module.SKILL_INFO_BEGIN, handle.read())

        cleaner = module.Installation(True, False)
        exit_code = cleaner.cleanup()

        self.assertEqual(exit_code, 0)

        for rel_path in ('bin/bmonitor', 'tools/seedb', 'config/config.py',
                         'config/config_lsf.py'):
            self.assertFalse(os.path.isfile(os.path.join(self.cwd, rel_path)),
                             f'{rel_path} was not removed')

        for rel_dir in ('bin', 'tools', 'config', 'skills', 'db'):
            self.assertTrue(os.path.isdir(os.path.join(self.cwd, rel_dir)),
                            f'{rel_dir}/ must survive cleanup')

    def test_low_python_without_force_exits(self):
        module = load_installer()

        with mock.patch.object(module.sys, 'version_info', (3, 8, 0)):
            with self.assertRaises(SystemExit):
                module.Installation(False, False).check_python_version()

            # force=True only warns instead of exiting
            module.Installation(False, True).check_python_version()

    def test_install_and_patch_agree_on_retired_tools(self):
        installer = load_installer().Installation(False, False)

        patch_root = os.path.join(self.temp_dir.name, 'patchroot')
        os.makedirs(patch_root, exist_ok=True)

        # patch.py reads LSFMONITOR_INSTALL_PATH at import time
        with mock.patch.dict(os.environ, {'LSFMONITOR_INSTALL_PATH': patch_root}):
            patch_module = load_patch_module()

            with mock.patch.object(patch_module.common, 'bprint'), \
                    mock.patch('builtins.input', return_value='y'):
                patcher = patch_module.Patch(patch_path=patch_root)

        # install and patch must agree on the generated wrapper set and on the
        # retired list, or an upgrade leaves a wrapper the other side still
        # generates (or deletes one the other still needs)
        self.assertEqual(sorted(installer.tool_list), sorted(patcher.tool_list))
        self.assertIn('tools/license_index', installer.retired_tool_list)
        self.assertIn('tools/license_index', patcher.retired_tool_list)
        self.assertIn('lsf_job_pend', installer.retired_skill_list)
        self.assertEqual(installer.retired_skill_list, patcher.retired_skill_list)

    def test_remove_retired_skills(self):
        module = load_installer()
        installer = module.Installation(False, False)
        installer.prefix = self.cwd

        for name in installer.retired_skill_list:
            os.makedirs(os.path.join(self.cwd, 'skills', name), exist_ok=True)

        installer.remove_retired_skills()

        for name in installer.retired_skill_list:
            self.assertFalse(os.path.isdir(os.path.join(self.cwd, 'skills', name)))


class PatchSymlinkTests(unittest.TestCase):
    """tools/patch must preserve symlinks when syncing: copy2 dereferences
    them, so a changed symlinked file (e.g. memPrediction/common/common.py
    reusing the top-level common) would silently flatten into a standalone
    copy and the dedup would be undone on every patched install."""

    def _make_tree(self):
        import tempfile

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.base = self.temp_dir.name

        # The patch tree: common/common.py + common/common_lsf.py, the latter
        # a relative symlink to the former
        patch_root = os.path.join(self.base, 'patch', 'lsfMonitor.install')
        os.makedirs(os.path.join(patch_root, 'common'), exist_ok=True)

        with open(os.path.join(patch_root, 'common', 'common.py'), 'w') as handle:
            handle.write('NEW CONTENT\n')

        os.symlink('common.py', os.path.join(patch_root, 'common', 'common_lsf.py'))

        # The install tree: an older standalone common_lsf.py that differs
        install_root = os.path.join(self.base, 'install', 'lsfMonitor.install')
        os.makedirs(os.path.join(install_root, 'common'), exist_ok=True)

        with open(os.path.join(install_root, 'common', 'common.py'), 'w') as handle:
            handle.write('OLD CONTENT\n')

        with open(os.path.join(install_root, 'common', 'common_lsf.py'), 'w') as handle:
            handle.write('OLD STANDALONE\n')

        return patch_root, install_root

    def test_changed_symlinked_file_stays_symlink_after_patch(self):
        import importlib.util
        from unittest import mock

        patch_root, install_root = self._make_tree()
        # patch.py does sys.path.insert(0, LSFMONITOR_INSTALL_PATH) to find
        # the common package, and __init__ resolves install_path from the env
        # too: a bare tree cannot serve as install root, so point the env at
        # the real repo (module load) and pass install_path explicitly
        os.environ['LSFMONITOR_INSTALL_PATH'] = repo_path()

        spec = importlib.util.spec_from_file_location('patch_tool', repo_path('tools', 'patch.py'))
        patch_tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(patch_tool)

        # Patch trees are named lsfMonitor.install like the install root
        # (Patch.check_path_name interactively warns and asks on a mismatch)
        with mock.patch('builtins.input', return_value='y'):
            updater = patch_tool.Patch(patch_path=os.path.join(self.base, 'patch'))

        updater.install_path = os.path.join(self.base, 'install')

        with mock.patch.object(patch_tool.common, 'bprint'):
            updater.sync_files(
                new_files=[], modified_files=['lsfMonitor.install/common/common.py',
                                             'lsfMonitor.install/common/common_lsf.py'],
                deleted_files=[])

        target = os.path.join(install_root, 'common', 'common_lsf.py')

        self.assertTrue(os.path.islink(target), 'symlink was flattened by the sync')
        self.assertEqual(os.readlink(target), 'common.py')

        with open(target) as handle:
            self.assertEqual(handle.read(), 'NEW CONTENT\n')


if __name__ == '__main__':
    unittest.main()
