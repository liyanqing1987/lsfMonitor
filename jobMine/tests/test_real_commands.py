# -*- coding: utf-8 -*-
################################
# File Name   : test_real_commands.py
# Author      : liyanqing.1987
# Created On  : 2026-12-24
# Description : Golden regression over real production command shapes.
#               Every command.py / profile.json parser change must keep these
#               classifications unchanged; a diff here is a flow-identity
#               change and needs an explicit decision, never a silent one.
################################

import json
import os
import sys
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import command, profile  # noqa: E402
from engine.profile import Profile  # noqa: E402

FIXTURE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'fixtures', 'real_commands.json')


class RealCommandRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE_PATH, encoding='utf-8') as handle:
            cls.cases = json.load(handle)['cases']

        # The fixture pins the built-in defaults only: a site layer may add
        # script suffixes or noise commands, which would legitimately change
        # these classifications and fail the regression on a valid install.
        no_site = os.path.join(JOBMINE_ROOT, 'config', '__no_site__.json')

        with mock.patch.object(profile, 'SITE_PATH', no_site):
            cls.profile = Profile.load()

    def test_every_real_command_keeps_its_classification(self):
        changed = {text: (expected, command.skeleton(text, self.profile))
                   for text, expected in self.cases.items()
                   if command.skeleton(text, self.profile) != expected}

        self.assertFalse(
            changed,
            '真实命令分类发生变化（每条都是 flow 身份变更，需明确决策）:\n'
            + '\n'.join(f'  {text!r}: {expected!r} -> {actual!r}'
                        for text, (expected, actual) in changed.items()))

    def test_real_eda_tools_are_known(self):
        heads = ('xrun', 'vlogan', 'pt_shell', 'innovus', 'vcs', 'calibre',
                 'verdi', 'tessent', 'vivado', 'spectre', 'jg', 'jaspergold',
                 'fm_shell', 'lc_shell', 'quantus', 'virtuoso', 'primetime',
                 'dc_shell', 'genus', 'simv', 'verisium', 'indago', 'imc',
                 'xa', 'urg', 'ralgen')

        unknown = [head for head in heads if not self.profile.is_known_tool(head)]
        self.assertEqual(unknown, [])

    def test_non_tools_are_not_known(self):
        # Environment packages and desktop tools must stay out of the tool set,
        # or a recipe line like `print hello` is recorded as an EDA tool.
        for name in ('git', 'gcc', 'anaconda3', 'byobu', 'print', 'clean',
                     'config', 'ctest', 'sqlite3', 'bsub', 'qsub'):
            self.assertFalse(self.profile.is_known_tool(name), name)

    def test_shell_fragments_stay_out_of_flow_space(self):
        for text in ('bash', 'sh', 'csh', 'env', 'export', 'umask', 'source',
                     'module', 'echo', 'ls', 'cd', 'cp', 'mkdir', 'sleep'):
            self.assertFalse(command.skeleton(text, self.profile).startswith('cmd:'),
                             f'{text!r} 不应成为 cmd: flow')


if __name__ == '__main__':
    unittest.main()
