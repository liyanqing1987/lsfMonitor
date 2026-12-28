# -*- coding: utf-8 -*-
################################
# File Name   : test_common_app_log.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : App log db must fall back to ~/.lsfMonitor when the shared dir
#               is read-only.
################################

import os
import tempfile
import unittest
from unittest import mock

from common import common_app_log, common_db_path


class AppLogFallbackTests(unittest.TestCase):
    def test_unwritable_shared_dir_creates_the_fallback_dir(self):
        with tempfile.TemporaryDirectory() as base:
            shared = os.path.join(base, 'shared', 'log')
            home = os.path.join(base, 'home')
            os.makedirs(shared)
            os.makedirs(home)
            os.chmod(shared, 0o555)

            with mock.patch.dict(os.environ, {'HOME': home}), \
                 mock.patch.object(common_db_path, 'resolve_db_path', return_value=shared):
                db_file = common_app_log.init_app_log_db()

            self.assertEqual(os.path.dirname(db_file),
                             os.path.join(home, '.lsfMonitor', 'db', 'log'))
            self.assertTrue(os.path.isdir(os.path.dirname(db_file)))


if __name__ == '__main__':
    unittest.main()
