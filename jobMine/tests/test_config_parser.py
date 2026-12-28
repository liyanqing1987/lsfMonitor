# -*- coding: utf-8 -*-
################################
# File Name   : test_config_parser.py
# Author      : liyanqing.1987
# Created On  : 2026-11-19
# Description : Built-in config parsers: .cfg must extract filelist refs and
#               defines; unregistered extensions stay unparsed.
################################

import os
import shutil
import sys
import tempfile
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import config_parser  # noqa: E402


class CfgParserTests(unittest.TestCase):
    def _parse_text(self, text):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        path = os.path.join(base, 'options.cfg')

        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)

        return config_parser.parse(path, 524288, 4)

    def test_cfg_extracts_files_and_defines(self):
        parsed = self._parse_text(
            '# comment\n'
            'AddOptions("rtl_filelist" ,"-f $home_dir/filelist/rtl.f");\n'
            'AddOptions("compile", "+define+CFG_TRACE +define+CFG_DEBUG");\n'
            '-f tb_top.f \\\n'
            '  -f common.f\n')

        self.assertEqual(parsed['kind'], 'cfg')
        self.assertEqual(parsed['files'],
                         ['$home_dir/filelist/rtl.f', 'tb_top.f', 'common.f'])
        self.assertEqual(parsed['defines'], ['CFG_DEBUG', 'CFG_TRACE'])
        self.assertEqual(parsed['lines'], 5)

    def test_cfg_extracts_uppercase_keys(self):
        parsed = self._parse_text(
            '# TimeVision config\n'
            'TAG = aiu_default_test\n'
            'NETLIST = { \\\n'
            '  list.v }\n'
            'TOP_SDC: /path/top.sdc\n')

        self.assertEqual(parsed['keys'], ['NETLIST', 'TAG', 'TOP_SDC'])

    def test_cfg_extracts_perl_hash_keys(self):
        parsed = self._parse_text(
            '$gen_filelist = 0;\n'
            "$opt_cfg{'use_common_filelist'} = 1;\n"
            "$opt_cfg{'use_common_compile_cfg'} = 1;\n")

        self.assertEqual(parsed['keys'],
                         ['use_common_compile_cfg', 'use_common_filelist'])

    def test_cfg_keys_do_not_match_command_lines(self):
        parsed = self._parse_text(
            'xrun -64bit top.sv\n'
            './simv -l sim.log\n'
            'cd /ic/proj\n')

        self.assertEqual(parsed['keys'], [])
        self.assertEqual(parsed['files'], [])
        self.assertEqual(parsed['defines'], [])

    def test_cfg_comments_and_continuation(self):
        parsed = self._parse_text('// slash comment\n# hash comment\nplain line\n')

        self.assertEqual(parsed['kind'], 'cfg')
        self.assertEqual(parsed['files'], [])
        self.assertEqual(parsed['defines'], [])
        self.assertEqual(parsed['keys'], [])

    def test_real_cfg_sample_parses(self):
        sample = ('# linkdma DUT RTL: hand-maintained static list.\n'
                  'AddOptions("rtl_filelist" ,"-f $home_dir/filelist/rtl.f");\n'
                  'AddOptions("tb_filelist" ,"-f $home_dir/filelist/tb.lst");\n'
                  'AddOptions("compile", "+define+LINKDMA_ECC");\n')

        parsed = self._parse_text(sample)

        self.assertEqual(parsed['files'],
                         ['$home_dir/filelist/rtl.f', '$home_dir/filelist/tb.lst'])
        self.assertEqual(parsed['defines'], ['LINKDMA_ECC'])
        self.assertEqual(parsed['keys'], [])

    def test_unregistered_extension_returns_none(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        path = os.path.join(base, 'data.sdc')

        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('create_clock -name clk\n')

        self.assertIsNone(config_parser.parse(path, 524288, 4))

    def test_builtin_parsers_still_registered(self):
        self.assertIn('.tcl', config_parser.PARSERS)
        self.assertIn('.f', config_parser.PARSERS)
        self.assertIn('.scs', config_parser.PARSERS)
        self.assertIn('.cfg', config_parser.PARSERS)


if __name__ == '__main__':
    unittest.main()
