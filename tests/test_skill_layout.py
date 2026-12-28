# -*- coding: utf-8 -*-
################################
# File Name   : test_skill_layout.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Checks for the merged diagnosis skill and its single-source
#               contract.
################################

import os
import unittest

from support import REPO_ROOT, repo_path

OLD_SKILLS = ('lsf_job_pend', 'lsf_job_slow', 'lsf_job_fail')
SKILL_FILE = repo_path('skills', 'lsf_job_diagnosis', 'SKILL.md')


class SkillLayoutTest(unittest.TestCase):
    def test_merged_skill_exists_and_old_ones_removed(self):
        self.assertTrue(os.path.isfile(SKILL_FILE))

        for name in OLD_SKILLS:
            self.assertFalse(os.path.isdir(repo_path('skills', name)))

    def test_old_names_not_referenced_by_consumers(self):
        # install.py / tools/patch.py intentionally keep the names in
        # retired_skill_list; every other shipped file must point at the merged
        # skill instead
        roots = ['skills', 'docs', 'common', 'bin']
        files = [repo_path('README.md'), repo_path('CLAUDE.md')]

        for root in roots:
            for dirpath, dirnames, filenames in os.walk(repo_path(root)):
                dirnames[:] = [name for name in dirnames if name != '__pycache__']

                files.extend(os.path.join(dirpath, name) for name in filenames
                             if name.endswith(('.md', '.py', '.yaml')))

        offenders = []

        for path in files:
            try:
                with open(path, encoding='utf-8') as handle:
                    text = handle.read()
            except (OSError, UnicodeDecodeError):
                continue

            for name in OLD_SKILLS:
                if name in text:
                    offenders.append(f'{os.path.relpath(path, REPO_ROOT)}: {name}')

        self.assertEqual(offenders, [])

    def test_shared_semantics_block_is_complete(self):
        with open(SKILL_FILE, encoding='utf-8') as handle:
            text = handle.read()

        self.assertIn('<!-- SHARED_SEMANTICS_BEGIN -->', text)
        self.assertIn('<!-- SHARED_SEMANTICS_END -->', text)

        for keyword in ('closed_Busy', 'idle_factor', 'TERM_', 'available'):
            self.assertIn(keyword, text)

    def test_common_ai_loads_the_same_semantics(self):
        from common import common_ai

        shared = common_ai.diagnosis_shared_semantics()

        self.assertIn('closed_Busy', shared)
        self.assertIn('idle_factor', shared)
        self.assertIn('LSF_UNIT_FOR_LIMITS', shared)
        self.assertIn('最终输出', shared)

    def test_frontmatter_covers_all_branches(self):
        with open(SKILL_FILE, encoding='utf-8') as handle:
            text = handle.read()

        for tag in ('pending', 'slow', 'fail', 'oom', 'exit code'):
            self.assertIn(tag, text)


if __name__ == '__main__':
    unittest.main()
