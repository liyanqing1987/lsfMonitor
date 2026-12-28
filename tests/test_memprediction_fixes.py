# -*- coding: utf-8 -*-
################################
# File Name   : test_memprediction_fixes.py
# Author      : liyanqing.1987
# Created On  : 2026-11-04
# Description : Regression tests for memPrediction fixes (2026-11-03).
################################

import ast
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRAIN_PY = os.path.join(REPO_ROOT, 'memPrediction', 'bin', 'train.py')
UPDATE_PY = os.path.join(REPO_ROOT, 'memPrediction', 'tools', 'update.py')
MEMORY_WEB_PY = os.path.join(REPO_ROOT, 'memPrediction', 'web_app', 'backend', 'memory_web.py')
MEMPRED_INSTALL_PY = os.path.join(REPO_ROOT, 'memPrediction', 'install.py')


def parse_module(path):
    with open(path, encoding='utf-8') as handle:
        return ast.parse(handle.read())


class TrainDropNullIndexTests(unittest.TestCase):
    """F1038: dropna must reset the index or later rows pair with wrong vectors."""

    def _drop_node(self):
        tree = parse_module(TRAIN_PY)

        return next(node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == 'drop_null_result')

    def test_drop_null_result_resets_index(self):
        node = self._drop_node()
        calls = [item for item in ast.walk(node)
                 if isinstance(item, ast.Call)
                 and isinstance(item.func, ast.Attribute)
                 and item.func.attr == 'reset_index']

        self.assertTrue(calls, 'drop_null_result must reset the index after dropna')

        keywords = {keyword.arg: keyword.value for keyword in calls[0].keywords}

        self.assertIn('drop', keywords)
        self.assertIsInstance(keywords['drop'], ast.Constant)
        self.assertTrue(keywords['drop'].value)

    def test_stale_index_misaligns_embeddings(self):
        # Documents why the reset is required: the embedding tables are built
        # with a fresh RangeIndex, so a stale index yields ghost rows and
        # shifts every row after the first dropped one
        source = pd.DataFrame({'max_mem': [10.0, None, 30.0, 40.0]})
        embeddings = pd.DataFrame({'text_0': [0, 1, 2]})
        dropped = source.dropna(subset=['max_mem'])

        self.assertEqual(len(pd.concat([dropped, embeddings], axis=1)), 4)

        aligned = dropped.reset_index(drop=True)

        self.assertEqual(len(pd.concat([aligned, embeddings], axis=1)), 3)


class TrainStatusFilterTests(unittest.TestCase):
    """F68: status filtering must happen before the column trim."""

    def _merge_data_node(self):
        tree = parse_module(TRAIN_PY)

        return next(node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == 'merge_data')

    def test_filter_runs_before_column_trim(self):
        merge_node = self._merge_data_node()
        filter_line = None
        trim_line = None

        for node in ast.walk(merge_node):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == 'filter_done_jobs':
                filter_line = node.lineno if filter_line is None else min(filter_line, node.lineno)

            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Subscript):
                target = node.value.value

                if isinstance(target, ast.Name) and target.id == 'df' \
                        and isinstance(node.value.slice, ast.Name) \
                        and node.value.slice.id == 'original_column_list':
                    trim_line = node.lineno if trim_line is None else min(trim_line, node.lineno)

        self.assertIsNotNone(filter_line, 'merge_data must call filter_done_jobs()')
        self.assertIsNotNone(trim_line, 'merge_data column trim not found')
        self.assertLess(filter_line, trim_line,
                        'status filter must run before df = df[original_column_list]')

    def test_filter_done_jobs_removes_exit_rows(self):
        tree = parse_module(TRAIN_PY)
        function_node = next((node for node in tree.body
                              if isinstance(node, ast.FunctionDef)
                              and node.name == 'filter_done_jobs'), None)

        self.assertIsNotNone(function_node, 'train.py must define filter_done_jobs()')

        namespace = {'pd': pd}
        exec(compile(ast.Module(body=[function_node], type_ignores=[]),
                     '<filter_done_jobs>', 'exec'), namespace)

        data_frame = pd.DataFrame({'job_id': ['1', '2', '3'],
                                   'status': ['DONE', 'EXIT', 'DONE'],
                                   'max_mem': [1, 2, 3]})
        filtered = namespace['filter_done_jobs'](data_frame)

        self.assertEqual(list(filtered['job_id']), ['1', '3'])

        without_status = pd.DataFrame({'job_id': ['1', '2'], 'max_mem': [1, 2]})
        self.assertEqual(len(namespace['filter_done_jobs'](without_status)), 2)


class UpdateRmseGateTests(unittest.TestCase):
    """F75: publish only after the gate passes; compare against the live model."""

    def _run_update(self, prefix):
        env = dict(os.environ)
        env['MEM_PREDICTION_INSTALL_PATH'] = prefix
        # update.py resolves `from common import common` to memPrediction's own
        # common namespace package (which provides get_logger). Do NOT append the
        # inherited PYTHONPATH: the lsfMonitor regular `common` package would
        # win over a namespace package and lack get_logger.
        env['PYTHONPATH'] = os.path.join(REPO_ROOT, 'memPrediction')

        return subprocess.run([sys.executable, UPDATE_PY], env=env,
                              capture_output=True, text=True, timeout=60)

    def _write_model(self, model_db, name, rmse_text, with_config=True, config_content=None):
        model_dir = os.path.join(model_db, name)
        os.makedirs(os.path.join(model_dir, 'rpt'))

        with open(os.path.join(model_dir, 'rpt', 'rpt'), 'w', encoding='utf-8') as handle:
            handle.write(rmse_text)

        if with_config:
            os.makedirs(os.path.join(model_dir, 'config'))

            with open(os.path.join(model_dir, 'config', 'config'), 'w', encoding='utf-8') as handle:
                handle.write(config_content if config_content is not None
                             else 'model_file: model/xgb_reg.model\n')

        return model_dir

    def _make_prefix(self, old_rmse, new_rmse_text, with_old=True, with_latest=True,
                     pin_config=False, with_predict_model_line=True,
                     new_with_config=True, config_suffix='', latest_model_rmse=None,
                     config_value_override=None, new_config_content=None):
        prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, prefix, ignore_errors=True)
        os.makedirs(os.path.join(prefix, 'config'))
        model_db = os.path.join(prefix, 'db', 'model_db')
        os.makedirs(model_db)
        latest = os.path.join(model_db, 'latest')
        new_model = self._write_model(model_db, '2026_03_01_00_00',
                                      new_rmse_text, with_config=new_with_config,
                                      config_content=new_config_content)
        old_model = ''
        config_value = latest

        if with_old:
            old_model = self._write_model(model_db, '2026_01_01_00_00',
                                          'The RMSE is %.4f\n' % old_rmse)

            if with_latest:
                if latest_model_rmse is None:
                    os.symlink(old_model, latest)
                else:
                    # latest points at a different model than config pins
                    latest_model = self._write_model(
                        model_db, '2026_02_01_00_00',
                        'The RMSE is %.4f\n' % latest_model_rmse)
                    os.symlink(latest_model, latest)

            if pin_config:
                config_value = old_model

        config_path = os.path.join(prefix, 'config', 'config.py')
        content = ''

        if with_predict_model_line:
            if config_value_override is not None:
                content = 'predict_model = "%s"%s\n' % (config_value_override, config_suffix)
            else:
                content = 'predict_model = "%s"%s\n' % (config_value, config_suffix)

        with open(config_path, 'w', encoding='utf-8') as handle:
            handle.write(content)

        os.chmod(config_path, 0o777)

        return prefix, old_model, new_model, latest, config_path

    def test_worse_model_is_rejected_and_latest_untouched(self):
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 2.0000\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_slightly_worse_model_is_published(self):
        # 1.1 vs 1.0 = +10%, within the 30% tolerance -> published
        prefix, _old_model, new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 1.1000\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(new_model))

    def test_better_model_is_published(self):
        prefix, _old_model, new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 0.5000\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(new_model))

    def test_first_model_is_published_without_previous(self):
        prefix, _old_model, new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 2.0000\n', with_old=False)

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(new_model))

    def test_scientific_notation_rmse_is_parsed(self):
        prefix, _old_model, new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 1.500000e-05\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(new_model))

    def test_missing_rmse_exits_and_latest_untouched(self):
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'no rmse here\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_config_mode_is_preserved(self):
        prefix, _old_model, _new_model, _latest, config_path = self._make_prefix(
            1.0, 'The RMSE is 0.5000\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(config_path).st_mode), 0o777)

    def test_pinned_config_is_the_baseline(self):
        # config pins a much better model (0.1) while latest points at 1.0; a
        # new model at 1.0 is 10x worse than what predict actually loads -> reject
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            0.1, 'The RMSE is 1.0000\n', pin_config=True, latest_model_rmse=1.0)

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        # latest must stay untouched (still the 1.0 model, not the rejected one)
        self.assertNotEqual(os.path.realpath(latest), os.path.realpath(
            os.path.join(prefix, 'db', 'model_db', '2026_03_01_00_00')))
        self.assertTrue(os.path.realpath(latest).endswith('2026_02_01_00_00'))

    def test_partial_model_is_skipped(self):
        # newest directory has rpt but no config/config -> must not be published
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 0.0001\n', new_with_config=False)

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_missing_predict_model_line_exits(self):
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 0.5000\n', with_predict_model_line=False)

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_zero_old_rmse_is_not_comparable(self):
        prefix, _old_model, new_model, latest, _config_path = self._make_prefix(
            0.0, 'The RMSE is 0.5000\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(new_model))

    def test_inline_comment_in_config_is_parsed(self):
        # config pins old (RMSE 1.0) with a trailing comment; a WORSE new model
        # must be rejected. If the comment leaked into the path, it would look
        # like a missing baseline / first publication and be published instead.
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 2.0000\n', with_latest=False,
            pin_config=True, config_suffix='  # pinned')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(os.path.exists(latest))

    def test_relative_predict_model_fails_closed(self):
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 99.0000\n', config_value_override='db/model_db/latest')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_empty_model_config_is_skipped(self):
        # a 0-byte config/config means the training run was interrupted
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 0.0001\n', new_config_content='')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_hash_in_quoted_config_path_is_parsed(self):
        # A '#' inside the quoted path must not be treated as a comment
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            0.1, 'The RMSE is 1.0000\n', with_latest=False)

        hash_model = os.path.join(prefix, 'db', 'model_db', '2026_01_05_00_00#pin')
        os.makedirs(os.path.join(hash_model, 'rpt'))

        with open(os.path.join(hash_model, 'rpt', 'rpt'), 'w', encoding='utf-8') as handle:
            handle.write('The RMSE is 0.1000\n')

        with open(_config_path, 'w', encoding='utf-8') as handle:
            handle.write('predict_model = "%s"\n' % hash_model)

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(os.path.exists(latest))

    @unittest.skipIf(os.geteuid() == 0,
                     'permission-based failure injection does not work as root')
    def test_config_write_failure_rolls_back_latest(self):
        prefix, old_model, _new_model, latest, config_path = self._make_prefix(
            1.0, 'The RMSE is 0.5000\n')
        config_dir = os.path.dirname(config_path)
        original_mode = stat.S_IMODE(os.stat(config_dir).st_mode)

        try:
            os.chmod(config_dir, 0o555)
            result = self._run_update(prefix)
        finally:
            os.chmod(config_dir, original_mode)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_baseline_rpt_missing_is_rejected(self):
        # The live model dir exists but its rpt is gone: that is a broken
        # baseline, not a first publication -> fail closed
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            0.1, 'The RMSE is 99.0000\n')
        os.unlink(os.path.join(old_model, 'rpt', 'rpt'))

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))

    def test_update_lock_file_is_world_writable(self):
        prefix, _old_model, _new_model, _latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 0.5000\n')

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 0, result.stderr)
        lock_path = os.path.join(prefix, 'db', 'model_db', '.update.lock')
        self.assertTrue(os.path.exists(lock_path))
        self.assertEqual(stat.S_IMODE(os.stat(lock_path).st_mode), 0o666)

    @unittest.skipIf(os.geteuid() == 0,
                     'permission-based failure injection does not work as root')
    def test_no_temp_config_left_after_write_failure(self):
        prefix, _old_model, _new_model, _latest, config_path = self._make_prefix(
            1.0, 'The RMSE is 0.5000\n')
        config_dir = os.path.dirname(config_path)
        original_mode = stat.S_IMODE(os.stat(config_dir).st_mode)

        try:
            os.chmod(config_dir, 0o555)
            result = self._run_update(prefix)
        finally:
            os.chmod(config_dir, original_mode)

        self.assertEqual(result.returncode, 1, result.stderr)
        leftovers = [name for name in os.listdir(config_dir) if '.tmp.' in name]
        self.assertEqual(leftovers, [])

    @unittest.skipIf(os.geteuid() == 0,
                     'permission-based failure injection does not work as root')
    def test_lock_failure_exits_and_does_not_publish(self):
        prefix, old_model, _new_model, latest, _config_path = self._make_prefix(
            1.0, 'The RMSE is 0.5000\n')
        lock_path = os.path.join(prefix, 'db', 'model_db', '.update.lock')

        with open(lock_path, 'w'):
            pass

        os.chmod(lock_path, 0o444)

        result = self._run_update(prefix)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('Could not lock', result.stderr)
        self.assertEqual(os.path.realpath(latest), os.path.realpath(old_model))


class UpdateLockWaitTests(unittest.TestCase):
    """F111: a second update must give up after a bounded wait, not hang."""

    def _make_prefix(self):
        prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, prefix, ignore_errors=True)
        os.makedirs(os.path.join(prefix, 'config'))

        with open(os.path.join(prefix, 'config', 'config.py'), 'w', encoding='utf-8') as handle:
            handle.write('predict_model = "placeholder"\n')

        # The lock is taken before any RMSE logic, so one empty model dir is
        # enough to reach it
        model_db = os.path.join(prefix, 'db', 'model_db')
        os.makedirs(os.path.join(model_db, '2026_03_01_00_00'))

        return prefix, model_db

    def test_locked_update_times_out_instead_of_hanging(self):
        prefix, model_db = self._make_prefix()
        lock_path = os.path.join(model_db, '.update.lock')

        # Hold an exclusive flock, like another account's train.sh/update
        holder = subprocess.Popen(
            [sys.executable, '-c',
             'import fcntl, sys, time\n'
             'f = open(sys.argv[1], "a+")\n'
             'fcntl.flock(f, fcntl.LOCK_EX)\n'
             'print("locked", flush=True)\n'
             'time.sleep(60)', lock_path],
            stdout=subprocess.PIPE, text=True)

        try:
            self.assertEqual(holder.stdout.readline().strip(), 'locked')

            env = dict(os.environ)
            env['MEM_PREDICTION_INSTALL_PATH'] = prefix
            env['PYTHONPATH'] = os.path.join(REPO_ROOT, 'memPrediction')
            env['MEM_PREDICTION_UPDATE_LOCK_TIMEOUT'] = '4'

            # Before the fix, update blocks forever on flock(LOCK_EX) and this
            # raises TimeoutExpired instead of returning
            result = subprocess.run([sys.executable, UPDATE_PY], env=env,
                                    capture_output=True, text=True, timeout=30)
        finally:
            holder.terminate()
            holder.wait()
            holder.stdout.close()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('Could not lock', result.stderr)


class MemoryWebRunFlaskTests(unittest.TestCase):
    """F80: setup.py --backend calls memory_web.run_flask."""

    def test_run_flask_is_defined(self):
        tree = parse_module(MEMORY_WEB_PY)
        function_node = next((node for node in tree.body
                              if isinstance(node, ast.FunctionDef)
                              and node.name == 'run_flask'), None)

        self.assertIsNotNone(function_node, 'memory_web.py must define run_flask(host, port)')

        argument_names = [argument.arg for argument in function_node.args.args]
        self.assertIn('host', argument_names)
        self.assertIn('port', argument_names)


class EsubExecutableTests(unittest.TestCase):
    """F119: the generated esub.mem_predict wrapper must be executable."""

    def test_esub_mem_predict_is_executable(self):
        with tempfile.TemporaryDirectory(prefix='f119_') as temp_dir:
            old_cwd = os.getcwd()
            os.chdir(temp_dir)

            try:
                os.makedirs(os.path.join(temp_dir, 'tools'))

                for template in ('predict_gconf.py.template', 'esub.mem_predict.template'):
                    shutil.copy(os.path.join(REPO_ROOT, 'memPrediction', 'tools', template),
                                os.path.join(temp_dir, 'tools', template))

                spec = importlib.util.spec_from_file_location('f119_installer', MEMPRED_INSTALL_PY)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                installer = module.Installation(False, False)
                installer.replace_key_word(ip='127.0.0.1', port='12345')

                esub_path = os.path.join(temp_dir, 'tools', 'esub.mem_predict')
                self.assertTrue(os.path.isfile(esub_path))

                mode = stat.S_IMODE(os.stat(esub_path).st_mode)
                self.assertEqual(mode, 0o755, 'esub.mem_predict must be executable (manual usage: bsub -a mem_predict)')
            finally:
                os.chdir(old_cwd)


class TrainLogPermissionTests(unittest.TestCase):
    """F104: the train log holds every user's job command/cwd lines.

    It must not be world readable (0600), and a pre-planted symlink at the
    predictable /tmp path must be refused instead of followed.
    """

    def setUp(self):
        # Isolated per-test log path via MEM_PREDICTION_TRAIN_LOG: the fixed
        # global /tmp path races with real training runs and parallel test
        # sessions (F190/F172).
        log_dir = tempfile.mkdtemp(prefix='f190_log_')
        self.addCleanup(shutil.rmtree, log_dir, ignore_errors=True)
        self.log_path = os.path.join(log_dir, 'train.log')

    def _run_train(self):
        prefix = tempfile.mkdtemp(prefix='f104_')
        self.addCleanup(shutil.rmtree, prefix, ignore_errors=True)
        os.makedirs(os.path.join(prefix, 'config'))

        with open(os.path.join(prefix, 'config', 'config.py'), 'w', encoding='utf-8') as handle:
            handle.write('predict_model = ""\ndb_path = ""\njob_format = "csv"\n'
                         'max_training_lines = 1000000\ntraining_config_yaml = ""\n'
                         'model_db_path = ""\n')

        env = dict(os.environ)
        env['MEM_PREDICTION_INSTALL_PATH'] = prefix
        env['MEM_PREDICTION_TRAIN_LOG'] = self.log_path
        env['PYTHONPATH'] = os.path.join(REPO_ROOT, 'memPrediction')

        return subprocess.run([sys.executable, TRAIN_PY, '--help'], env=env,
                               capture_output=True, text=True, timeout=120)

    def test_train_log_is_owner_only(self):
        result = self._run_train()

        self.assertEqual(result.returncode, 0, result.stderr)

        mode = stat.S_IMODE(os.stat(self.log_path).st_mode)
        self.assertEqual(mode, 0o600)

    def test_train_log_symlink_is_refused(self):
        victim_dir = tempfile.mkdtemp(prefix='f104_victim_')
        self.addCleanup(shutil.rmtree, victim_dir, ignore_errors=True)
        victim = os.path.join(victim_dir, 'victim.log')
        os.symlink(victim, self.log_path)

        result = self._run_train()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(victim), 'train must not write through the symlink')


if __name__ == '__main__':
    unittest.main()
