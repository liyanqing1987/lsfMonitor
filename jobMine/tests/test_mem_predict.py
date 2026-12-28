# -*- coding: utf-8 -*-
################################
# File Name   : test_mem_predict.py
# Author      : liyanqing.1987
# Created On  : 2026-11-12
# Description : The memPrediction bridge must not report the 1024 MB sentinel
#               as GB.
################################

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import mem_predict  # noqa: E402


class PredictBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = self.temp_dir.name
        os.makedirs(os.path.join(root, 'bin'))
        os.makedirs(os.path.join(root, 'db', 'model_db', 'latest', 'config'))

        for path in (os.path.join(root, 'bin', 'predict.py'),
                     os.path.join(root, 'db', 'model_db', 'latest', 'config', 'config')):
            with open(path, 'w', encoding='utf-8'):
                pass

        self.job = {'job_name': 'n', 'cwd': '/p', 'command': 'make', 'project': 'p',
                    'queue': 'q', 'user': 'u', 'started_time': 'Mon Nov 10 10:00:00'}

    def _predict(self, job, stdout, stderr=''):
        completed = mock.Mock(returncode=0, stdout=stdout, stderr=stderr)

        with mock.patch.dict(os.environ, {'MEM_PREDICTION_INSTALL_PATH': self.temp_dir.name}), \
             mock.patch.object(mem_predict.subprocess, 'run', return_value=completed) as run, \
             mock.patch.object(mem_predict, 'lsf_unit', return_value='MB'):
            result = mem_predict.predict(job)

        return result, run

    def test_install_root_resolves_sibling_under_lsfmonitor_install_path(self):
        """真实布局：<LSFMONITOR_INSTALL_PATH>/memPrediction。"""
        parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, parent, True)
        install_dir = os.path.join(parent, 'lsfMonitor')
        root = os.path.join(install_dir, 'memPrediction')
        os.makedirs(os.path.join(root, 'bin'))

        with open(os.path.join(root, 'bin', 'predict.py'), 'w', encoding='utf-8'):
            pass

        env = {'LSFMONITOR_INSTALL_PATH': install_dir}

        with mock.patch.dict(os.environ, env):
            os.environ.pop('MEM_PREDICTION_INSTALL_PATH', None)
            os.environ.pop('MEMPREDICTION_INSTALL_PATH', None)

            self.assertEqual(mem_predict.install_root(), root)

    def test_install_root_accepts_official_env_name(self):
        with mock.patch.dict(os.environ, {'MEM_PREDICTION_INSTALL_PATH': self.temp_dir.name}):
            os.environ.pop('MEMPREDICTION_INSTALL_PATH', None)

            self.assertEqual(mem_predict.install_root(), self.temp_dir.name)

    def test_predictor_child_receives_install_path_env(self):
        _result, run = self._predict(self.job, '1024\n')

        self.assertEqual(run.call_args.kwargs['env']['MEM_PREDICTION_INSTALL_PATH'],
                         self.temp_dir.name)

    def test_missing_started_time_is_not_predicted(self):
        job = dict(self.job)
        job.pop('started_time')

        result, run = self._predict(job, '1024\n')

        self.assertIsNone(result)
        run.assert_not_called()

    def test_model_output_is_converted_from_lsf_unit_to_gb(self):
        result, run = self._predict(self.job, '1024\n')

        self.assertEqual(result, 1.0)
        command = run.call_args[0][0]
        self.assertIn('--started_time', command)
        self.assertIn(os.path.join(self.temp_dir.name, 'db', 'model_db', 'latest', 'config', 'config'),
                      command)

    def test_missing_model_config_is_not_predicted(self):
        os.remove(os.path.join(self.temp_dir.name, 'db', 'model_db', 'latest', 'config', 'config'))

        result, run = self._predict(self.job, '1024\n')

        self.assertIsNone(result)
        run.assert_not_called()

    def test_predictor_crash_path_logs_recognizable_marker(self):
        # mem_predict tells a real prediction from the 1 GB crash sentinel by
        # this marker on stderr; predict.py's main() fallback must keep
        # printing it, or the sentinel silently becomes a prediction (F10235).
        install_root = os.path.dirname(JOBMINE_ROOT)
        source_path = os.path.join(install_root, 'memPrediction', 'bin', 'predict.py')

        with open(source_path, encoding='utf-8') as handle:
            source = handle.read()

        fallback = source[source.index('def main():'):]
        self.assertIn('Could not predict', fallback)

    def test_predictor_error_sentinel_is_not_a_prediction(self):
        result, _run = self._predict(self.job, '1024\n',
                                     'Could not find config: /x, please check!')

        self.assertIsNone(result)

    def test_internal_predict_error_is_not_a_prediction(self):
        result, _run = self._predict(
            self.job, '1024\n',
            'Could not predict memory for this job, please check!\nError: model file missing')

        self.assertIsNone(result)

    def test_unit_falls_back_to_mb_without_a_scheduler(self):
        # predict.py prints MB here; asking common_lsf directly would give KB
        mem_predict._LSF_UNIT = ''
        self.addCleanup(setattr, mem_predict, '_LSF_UNIT', '')

        with mock.patch('common.common_lsf.get_lsid_info', return_value=('', '', '', '')), \
             mock.patch('common.common_lsf.get_lsf_unit_for_limits', return_value='KB'):
            self.assertEqual(mem_predict.lsf_unit(), 'MB')


if __name__ == '__main__':
    unittest.main()
