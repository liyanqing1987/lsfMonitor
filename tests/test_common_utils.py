# -*- coding: utf-8 -*-
################################
# File Name   : test_common_utils.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : common.py utility tests: memory unit conversion, logger reuse,
#               timer and log formatters.
################################

import contextlib
import io
import logging
import os
import tempfile
import unittest

from common import common


class MemoryUnitTests(unittest.TestCase):
    def test_memory_unit_to_gb(self):
        self.assertEqual(common.memory_unit_to_gb(1024 * 1024, 'KB'), 1)
        self.assertEqual(common.memory_unit_to_gb(1024, 'MB'), 1)
        self.assertEqual(common.memory_unit_to_gb(5, 'GB'), 5)
        self.assertEqual(common.memory_unit_to_gb(2, 'TB'), 2048)
        self.assertEqual(common.memory_unit_to_gb(1024 ** 3, 'B'), 1)
        self.assertEqual(common.memory_unit_to_gb(1024 ** 3, 'UNKNOWN'), 1)

    def test_memory_unit_from_gb_other(self):
        self.assertEqual(common.memory_unit_from_gb_other(2048, 'TB'), 2.0)
        self.assertEqual(common.memory_unit_from_gb_other(7, 'GB'), 7)
        self.assertEqual(common.memory_unit_from_gb_other(2, 'MB'), 2048)
        self.assertEqual(common.memory_unit_from_gb_other(1, 'KB'), 1024 * 1024)
        self.assertEqual(common.memory_unit_from_gb_other(1, 'B'), 1024 ** 3)
        self.assertEqual(common.memory_unit_from_gb_other(1, 'UNKNOWN'), 1024 ** 3)


class LoggerTests(unittest.TestCase):
    def setUp(self):
        self.logger_name = f'lsfmonitor_test_{id(self)}'
        self.logger = logging.getLogger(self.logger_name)
        self.logger.handlers[:] = []

    def tearDown(self):
        for handler in list(self.logger.handlers):
            handler.close()

        self.logger.handlers[:] = []

    def test_repeated_get_logger_does_not_duplicate_handlers(self):
        first = common.get_logger(name=self.logger_name)
        handler_count = len(first.handlers)
        second = common.get_logger(name=self.logger_name)

        self.assertIs(first, second)
        self.assertEqual(len(second.handlers), handler_count)
        self.assertEqual(handler_count, 1)

    def test_file_handler_added_only_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_file = os.path.join(temp_dir, 'test.log')

            first = common.get_logger(save_log=True, log_path=log_file,
                                      name=self.logger_name)
            handler_count = len(first.handlers)
            second = common.get_logger(save_log=True, log_path=log_file,
                                       name=self.logger_name)

            self.assertEqual(handler_count, 2)
            self.assertEqual(len(second.handlers), handler_count)


class TimerTests(unittest.TestCase):
    def test_timer_returns_wrapped_result(self):
        @common.timer
        def add(a, b):
            return a + b

        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = add(2, 3)

        self.assertEqual(result, 5)
        self.assertIn('add cost time', output.getvalue())


class FormatterTests(unittest.TestCase):
    LEVELS = (logging.DEBUG, logging.INFO, logging.WARNING,
              logging.ERROR, logging.CRITICAL)

    def _record(self, level):
        return logging.LogRecord(
            name='formatter_test', level=level, pathname=__file__, lineno=1,
            msg='message at %s', args=(logging.getLevelName(level),),
            exc_info=None)

    def _assert_level_prefixes(self, formatter):
        expected = {logging.INFO: '*Info*', logging.WARNING: '*Warning*',
                    logging.ERROR: '*Error*'}

        for level in self.LEVELS:
            with self.subTest(level=logging.getLevelName(level)):
                text = formatter.format(self._record(level))

                if level in expected:
                    self.assertIn(expected[level], text)
                else:
                    self.assertNotIn('*Info*', text)
                    self.assertNotIn('*Warning*', text)
                    self.assertNotIn('*Error*', text)

    def test_print_formatter_handles_all_levels(self):
        self._assert_level_prefixes(common.CustomPrintFormatter())

    def test_file_formatter_handles_all_levels(self):
        self._assert_level_prefixes(common.CustomFileFormatter())


if __name__ == '__main__':
    unittest.main()
