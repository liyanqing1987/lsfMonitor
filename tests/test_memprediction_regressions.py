# -*- coding: utf-8 -*-
################################
# File Name   : test_memprediction_regressions.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : Regression tests for the memPrediction install/setup/esub
#               fixes.
################################

import ast
import importlib.util
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_PY = os.path.join(REPO_ROOT, 'memPrediction', 'install.py')
SETUP_PY = os.path.join(REPO_ROOT, 'memPrediction', 'web_app', 'setup.py')
REPORT_PY = os.path.join(REPO_ROOT, 'memPrediction', 'bin', 'report.py')
PREDICT_WEB_PY = os.path.join(REPO_ROOT, 'memPrediction', 'tools', 'predict_web.py')
ESUB_TEMPLATE = os.path.join(REPO_ROOT, 'memPrediction', 'tools',
                             'esub.mem_predict.template')


def read_text(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


class InstallCleanupListTests(unittest.TestCase):
    def _tool_list_node(self):
        tree = ast.parse(read_text(INSTALL_PY))

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and target.attr == 'tool_list':
                        return node.value

        self.fail('tool_list assignment not found')

    def test_tool_list_has_no_implicit_string_concatenation(self):
        node = self._tool_list_node()

        self.assertIsInstance(node, ast.List)
        values = [ast.literal_eval(element) for element in node.elts]

        self.assertIn('db/model_db/latest', values)
        self.assertIn('tools/predict_web.service', values)
        self.assertEqual(len(values), len(set(values)), 'duplicate cleanup entries')
        self.assertTrue(all('/' in value for value in values))


class ElasticsearchSetupScriptTests(unittest.TestCase):
    def test_download_url_uses_the_interpolated_version(self):
        source = read_text(SETUP_PY)

        self.assertNotIn('elasticsearch-${version}', source)
        self.assertIn('elasticsearch-{version}-linux-x86_64.tar.gz', source)
        self.assertIn('curl -L -o {web_app_path}/elasticsearch-{version}-linux-x86_64.tar.gz',
                      source)


class AllocMemoryPrefixTests(unittest.TestCase):
    def _get_mem_predict_value(self):
        tree = ast.parse(read_text(REPORT_PY))

        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == 'get_mem_predict_value':
                module = ast.Module(body=[node], type_ignores=[])
                namespace = {'re': re}
                exec(compile(module, REPORT_PY, 'exec'), namespace)

                return namespace['get_mem_predict_value']

        self.fail('get_mem_predict_value not found')

    def test_both_alloc_memory_prefixes_are_accepted(self):
        get_value = self._get_mem_predict_value()

        self.assertEqual(
            get_value('<ALLOC_MEMORY_USER=memPrediction(reset=120768MB)>'), 120768)
        self.assertEqual(
            get_value('<ALLOC_MEMORY_USER=memoryPrediction(reset=512MB)>'), 512)
        self.assertEqual(get_value('<ALLOC_MEMORY_USER=other(reset=1MB)>'), 0)


class EsubTemplateTests(unittest.TestCase):
    def test_job_name_is_sent_instead_of_project_name(self):
        source = read_text(ESUB_TEMPLATE)

        self.assertIn('--data-urlencode job_name="$LSB_SUB_JOB_NAME"', source)
        self.assertNotIn('--data-urlencode job_name="$LSB_SUB_PROJECT_NAME"', source)


class SqliteTimeFormatTests(unittest.TestCase):
    """report -c must parse lsfMonitor's space-separated timestamps."""

    def _load_report(self):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, True)
        os.makedirs(os.path.join(tmp_dir, 'config'))
        open(os.path.join(tmp_dir, 'config', '__init__.py'), 'w').close()

        with open(os.path.join(tmp_dir, 'config', 'config.py'), 'w', encoding='utf-8') as handle:
            handle.write("job_format='sqlite'\nreport_path=''\ndb_path=''\n"
                         "model_db_path=''\npredict_model=''\n")

        path_snapshot = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), path_snapshot))

        mempred_path = os.path.join(REPO_ROOT, 'memPrediction')
        sys.path.insert(0, mempred_path)
        sys.path.insert(0, tmp_dir)

        # Other tests may have imported the installer's `config` module.
        cached_config = {name: module for name, module in sys.modules.items()
                         if name == 'config' or name.startswith('config.')}

        for name in cached_config:
            del sys.modules[name]

        def restore_modules():
            for name in list(sys.modules):
                if (name == 'config' or name.startswith('config.')) and name not in cached_config:
                    sys.modules.pop(name, None)

            sys.modules.update(cached_config)

        self.addCleanup(restore_modules)

        # report.py calls common.get_logger() on the root logger.
        logger = logging.getLogger()
        logger_state = (logger.level, logger.propagate, list(logger.handlers))

        def restore_logger():
            for handler in list(logger.handlers):
                if handler not in logger_state[2]:
                    handler.close()

            logger.setLevel(logger_state[0])
            logger.propagate = logger_state[1]
            logger.handlers[:] = logger_state[2]

        self.addCleanup(restore_logger)

        env_backup = os.environ.get('MEM_PREDICTION_INSTALL_PATH')
        os.environ['MEM_PREDICTION_INSTALL_PATH'] = tmp_dir
        self.addCleanup(lambda: os.environ.__setitem__('MEM_PREDICTION_INSTALL_PATH', env_backup)
                        if env_backup is not None else os.environ.pop('MEM_PREDICTION_INSTALL_PATH', None))

        spec = importlib.util.spec_from_file_location('mp_report_test', REPORT_PY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        return module

    def test_sqlite_branch_parses_space_separated_time(self):
        import pandas as pd
        report = self._load_report()
        frame = pd.DataFrame({'started_time': ['Sun Mar 23 10:08:22'],
                              'finished_time': ['Sun Mar 23 11:00:00'],
                              'cpu_time': [60], 'processors_requested': [2],
                              'span_hosts': [1], 'interactive_mode': [False],
                              'user': ['u'], 'job_id': [1]})
        slots = report.SlotsReport.__new__(report.SlotsReport)
        slots.df = frame
        slots.min_runtime = 0

        slots.data_process()

        self.assertEqual(len(slots.df), 1)
        self.assertEqual(slots.df['run_time'].tolist(), [3098.0])

    def test_merge_path_is_per_mode_and_process(self):
        source = read_text(REPORT_PY)
        self.assertIn("merge_path = '/tmp/memPrediction.%s.%s.%d.merge.csv' % (USER, mode, os.getpid())",
                      source)


class ErrorTableEmptySampleTests(unittest.TestCase):
    """write_error_table must survive empty human/total samples.

    Once esub.mem_predict becomes the default every job carries pre_mem, so
    human_df is empty; -min_rt can likewise empty the whole frame.  Both used
    to raise ValueError out of sklearn's mean_squared_error.
    """

    def _build_report(self, frame):
        report = SqliteTimeFormatTests._load_report(self)
        instance = report.MemoryReport.__new__(report.MemoryReport)
        instance.df = frame
        instance.table_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, instance.table_dir, True)
        instance.table_dic = {}

        return instance

    def test_all_jobs_predicted_does_not_crash(self):
        import pandas as pd
        frame = pd.DataFrame({'max_mem': [1.0, 4.0, 8.0],
                              'rusage_mem': [2.0, 8.0, 16.0],
                              'pre_mem': [1.2, 4.5, 9.0]})
        report = self._build_report(frame)

        report.write_error_table()

        content = read_text(os.path.join(report.table_dir, 'error.table'))
        self.assertIn('human rusage memory rmse: 0', content)
        self.assertIn('total rusage memory rmse:', content)

    def test_empty_frame_does_not_crash(self):
        import pandas as pd
        frame = pd.DataFrame({'max_mem': pd.Series(dtype=float),
                              'rusage_mem': pd.Series(dtype=float),
                              'pre_mem': pd.Series(dtype=float)})
        report = self._build_report(frame)

        report.write_error_table()

        content = read_text(os.path.join(report.table_dir, 'error.table'))
        self.assertIn('human rusage memory rmse: 0', content)
        self.assertIn('model predict memory rmse: 0', content)
        self.assertIn('total rusage memory rmse: 0', content)

    def test_mixed_sample_still_reports_real_numbers(self):
        import pandas as pd
        frame = pd.DataFrame({'max_mem': [1.0, 4.0],
                              'rusage_mem': [2.0, 8.0],
                              'pre_mem': [0.0, 4.0]})
        report = self._build_report(frame)

        report.write_error_table()

        content = read_text(os.path.join(report.table_dir, 'error.table'))
        self.assertIn('human rusage memory rmse: 1.0', content)


class InstallCleanupSymlinkTests(unittest.TestCase):
    def test_cleanup_removes_symlinked_latest(self):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, True)
        os.makedirs(os.path.join(tmp_dir, 'db', 'model_db'))
        os.makedirs(os.path.join(tmp_dir, 'model_v1'))
        os.symlink(os.path.join(tmp_dir, 'model_v1'),
                   os.path.join(tmp_dir, 'db', 'model_db', 'latest'))

        spec = importlib.util.spec_from_file_location('mp_install_test', INSTALL_PY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        old_cwd = module.CWD
        module.CWD = tmp_dir

        try:
            installer = module.Installation(False, False)
            installer.tool_list = ['db/model_db/latest']
            installer.cleanup()
        finally:
            module.CWD = old_cwd

        self.assertFalse(os.path.lexists(os.path.join(tmp_dir, 'db', 'model_db', 'latest')))


class EsTemplateSetupTests(unittest.TestCase):
    def test_template_uses_environment_variables(self):
        source = read_text(ESUB_TEMPLATE)
        self.assertIn('LSB_SUB_JOB_DESCRIPTION_NEW}; ALLOC_MEMORY_USER=$1', source)
        self.assertNotIn('JOB_PREDICT_MEMORY_GB', source)
        self.assertNotIn('JOB_REQUIRE_MEMORY', source)

    def test_template_is_syntactically_valid(self):
        result = subprocess.run(['bash', '-n', ESUB_TEMPLATE], capture_output=True, text=True)

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_es_template_script_reads_env_not_placeholders(self):
        path = os.path.join(REPO_ROOT, 'memPrediction', 'web_app', 'conf',
                            'create_es_template.sh')
        source = read_text(path)
        self.assertIn('ESURL="${ESURL:-}"', source)
        self.assertNotIn('${ESURL}', source)
        self.assertIn('"@${CONF_DIR}/${template}.json"', source)


class PredictWebBodyLimitTests(unittest.TestCase):
    """The network-facing prediction endpoint must cap the request body."""

    def test_max_content_length_configured(self):
        tree = ast.parse(read_text(PREDICT_WEB_PY))
        configured = []

        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue

            for target in node.targets:
                if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Attribute)
                        and target.value.attr == 'config'
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value == 'MAX_CONTENT_LENGTH'):
                    configured.append(ast.unparse(node.value))

        self.assertEqual(configured, ['64 * 1024'])


if __name__ == '__main__':
    unittest.main()
