# -*- coding: utf-8 -*-
################################
# File Name   : test_tune_parser_needed.py
# Author      : liyanqing.1987
# Created On  : 2026-11-19
# Description : parser_needed must exclude build artifacts and already
#               configured/script extensions, so the report signals real
#               parser gaps instead of .log/.so noise.
################################

import os
import sys
import unittest

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import config_parser  # noqa: E402
from engine import tune  # noqa: E402
from engine.profile import Profile  # noqa: E402


class ParserNeededFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = Profile.load()

    def test_parser_needed_excludes_artifacts_and_configured(self):
        scan = tune.TuneScan(self.profile, set(config_parser.PARSERS))

        # .log/.so/.lis/.vdb are artifacts; .sh/.py are script_extensions;
        # .sdc is unregistered and must survive as a real gap signal.
        # Each extension needs >= parser_min_refs (100) hits to be counted.
        for command_text in ('run x tool.log',
                             'run x tool.so',
                             'run x job.sh',
                             'run x job.py',
                             'run x sim.lis',
                             'run x cov.vdb',
                             'run x uvm.sv',            # SystemVerilog source
                             'run x top.v',             # Verilog source
                             'run x cmd.sp',            # HSPICE netlist
                             'run x main.cc',           # C++ source
                             'run x /proj/users/syven.wang',  # user-name dir
                             'run x /proj/adam/qiuyu.qy',     # user-name dir
                             'run x top.sdc'):
            for _ in range(120):
                scan.add(command_text, 'user1', '/tmp', 10, 'name')

        scanned = scan.finish()
        parser_needed = scanned['parser_needed']

        self.assertNotIn('.log', parser_needed)
        self.assertNotIn('.so', parser_needed)
        self.assertNotIn('.sh', parser_needed)
        self.assertNotIn('.py', parser_needed)
        self.assertNotIn('.lis', parser_needed)
        self.assertNotIn('.vdb', parser_needed)
        # Source/netlist extensions and user-name directories are never
        # configuration and can never get a parser: they must not be listed.
        self.assertNotIn('.sv', parser_needed)
        self.assertNotIn('.v', parser_needed)
        self.assertNotIn('.sp', parser_needed)
        self.assertNotIn('.cc', parser_needed)
        self.assertNotIn('.wang', parser_needed)
        self.assertNotIn('.qy', parser_needed)
        # A real, unregistered configuration suffix must still surface.
        self.assertIn('.sdc', parser_needed)


if __name__ == '__main__':
    unittest.main()
