# -*- coding: utf-8 -*-
################################
# File Name   : test_seedb.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : seedb: columns given by -k still take effect on an empty table.
################################

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from support import make_install_tree, repo_path


class SeedbEmptyTableTests(unittest.TestCase):
    def test_empty_table_honours_keys(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        (install_dir, _fake_bin, _db_dir) = make_install_tree(temp_dir.name)
        db_file = os.path.join(temp_dir.name, 'empty.db')
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE t (a INTEGER, b TEXT, c TEXT)')
        conn.commit()
        conn.close()

        env = dict(os.environ, LSFMONITOR_INSTALL_PATH=install_dir)
        result = subprocess.run(
            [sys.executable, repo_path('tools', 'seedb.py'), '-d', db_file,
             '-t', 't', '-k', 'b'],
            capture_output=True, text=True, env=env, timeout=60)

        self.assertEqual(result.returncode, 0, result.stderr[:500])
        header = result.stdout.split('========')[1].strip().splitlines()[0].split()
        self.assertEqual(header, ['b'])


if __name__ == '__main__':
    unittest.main()
