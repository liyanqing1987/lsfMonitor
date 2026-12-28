# -*- coding: utf-8 -*-
################################
# File Name   : test_corrupt_db.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : A corrupt knowledge database must read as empty, never as a
#               traceback.
################################

import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)
sys.path.insert(0, os.path.join(JOBMINE_ROOT, 'bin'))

from engine import briefing, source  # noqa: E402


def corrupt_store(base):
    """Create a store root whose flow.db holds non-SQLite content."""

    root = os.path.join(base, 'lsf')
    flow_db = os.path.join(root, 'C', 'jobmine', 'flow.db')
    os.makedirs(os.path.dirname(flow_db), exist_ok=True)

    with open(flow_db, 'wb') as handle:
        handle.write(b'this is not a sqlite database\n' * 16)

    return root, flow_db


class ReadRowsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(briefing.close_connections)
        self.root, self.flow_db = corrupt_store(self.temp_dir.name)

    def test_corrupt_database_reads_as_empty(self):
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            rows = briefing.read_rows(self.flow_db, 'SELECT * FROM flow')

        self.assertEqual(rows, [])
        self.assertIn('cannot read knowledge database', stderr.getvalue())

    def test_warning_is_emitted_once_per_bad_database(self):
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            for _ in range(3):
                self.assertEqual(briefing.read_rows(self.flow_db, 'SELECT * FROM flow'), [])

        self.assertEqual(stderr.getvalue().count('cannot read knowledge database'), 1)

    def test_missing_database_stays_silent(self):
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            rows = briefing.read_rows(os.path.join(self.root, 'C', 'jobmine', 'case.db'),
                                      'SELECT * FROM failure_case')

        self.assertEqual(rows, [])
        self.assertEqual(stderr.getvalue(), '')


class ListCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(briefing.close_connections)
        self.root, _ = corrupt_store(self.temp_dir.name)
        self.patcher = mock.patch.object(source, 'current_cluster', return_value='C')
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def _list(self, keyword='', json_output=False):
        import jobmine_view

        argv = ['--db-root', self.root]

        if json_output:
            argv.append('--json')

        argv.append('list')

        if keyword:
            argv.append(keyword)

        args = jobmine_view.parse_args(argv)
        config = type('Config', (), {'profile': ''})()
        args = jobmine_view.base_namespace(args, config)
        output, error = io.StringIO(), io.StringIO()

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            return_code = jobmine_view.cmd_list(args, None, config, self.root)

        return return_code, output.getvalue(), error.getvalue()

    def test_list_json_returns_empty_array(self):
        return_code, output, _ = self._list(json_output=True)

        self.assertEqual(return_code, 0)
        self.assertEqual(output.strip().splitlines()[-1], '[]')

    def test_list_text_reports_no_matches(self):
        return_code, output, _ = self._list()

        self.assertEqual(return_code, 0)
        self.assertIn('No matching flows.', output)

    def test_list_never_raises(self):
        for keyword, json_output in (('', False), ('', True), ('sim', False)):
            with self.subTest(keyword=keyword, json_output=json_output):
                return_code, _, _ = self._list(keyword=keyword, json_output=json_output)
                self.assertEqual(return_code, 0)


if __name__ == '__main__':
    unittest.main()
