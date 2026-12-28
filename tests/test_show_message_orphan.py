# -*- coding: utf-8 -*-
################################
# File Name   : test_show_message_orphan.py
# Author      : liyanqing.1987
# Created On  : 2026-11-07
# Description : Persistent ShowMessage windows must be terminated on the
#               exception path.
################################

import os
import sys
import tempfile
import unittest
from unittest import mock

from support import make_install_tree


class ShowMessageOrphanTests(unittest.TestCase):
    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}

        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        from PyQt5.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.module_backup = {
            name: module for name, module in sys.modules.items()

            if name.startswith('gui') or name in ('config_lsf', 'config_license',
                                                  'config_run', 'config_ai', 'config')}

        for module_name in ('gui.lsf_panel', 'gui.license_panel'):
            sys.modules.pop(module_name, None)

        import gui.lsf_panel
        import gui.license_panel

        cls.lsf_panel = gui.lsf_panel
        cls.license_panel = gui.license_panel

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        for name in list(sys.modules):
            if ((name.startswith('gui') or name in ('config_lsf', 'config_license',
                                                     'config_run', 'config_ai', 'config'))
                    and name not in cls.module_backup):
                del sys.modules[name]

        sys.modules.update(cls.module_backup)

    def _fake_show_message_class(self, calls):
        class FakeShowMessage:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                calls.append('start')

            def terminate(self):
                calls.append('terminate')

            def wait(self, _ms):
                calls.append('wait')

        return FakeShowMessage

    def test_update_load_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.get_load_info.side_effect = RuntimeError('load.db unreadable')

            with self.assertRaises(RuntimeError):
                self.lsf_panel.LsfPanel.update_load_tab_load_info(fake_self)

        self.assertIn('start', calls)
        self.assertIn('terminate', calls)

    def test_get_license_dic_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.license_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            with mock.patch.object(self.license_panel, 'common_license') as fake_common_license:
                fake_common_license.GetLicenseInfo.return_value.get_license_info.side_effect = RuntimeError('lmstat parse failure')

                fake_self = mock.MagicMock()
                fake_self.administrator_list = ['ALL']

                with self.assertRaises(RuntimeError):
                    self.license_panel.LicensePanel.get_license_dic(fake_self, force=True, show_message=True)

        self.assertIn('start', calls)
        self.assertIn('terminate', calls)

    def test_gen_jobs_tab_table_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()

            with mock.patch.object(self.lsf_panel.common_lsf, 'get_bjobs_uf_info',
                                   side_effect=RuntimeError('bjobs -UF failed')):
                with self.assertRaises(RuntimeError):
                    self.lsf_panel.LsfPanel.gen_jobs_tab_table(fake_self)

        self.assertIn('start', calls)
        self.assertIn('terminate', calls)

    def test_gen_users_tab_table_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.get_user_info.return_value = {'alice': {'job_num': 1}}
            fake_self.users_tab_table.setRowCount.side_effect = RuntimeError('table render failed')

            with self.assertRaises(RuntimeError):
                self.lsf_panel.LsfPanel.gen_users_tab_table(fake_self)

        self.assertIn('start', calls)
        self.assertIn('terminate', calls)

    def test_filter_feature_tab_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.license_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.license_dic = {'PrimeTime': {}}

            with mock.patch.object(self.license_panel.common_license, 'FilterLicenseDic',
                                   side_effect=RuntimeError('feature filter failed')):
                with self.assertRaises(RuntimeError):
                    self.license_panel.LicensePanel.filter_feature_tab_license_feature(
                        fake_self, get_license_info=False)

        self.assertIn('start', calls)
        self.assertIn('terminate', calls)

    def test_filter_usage_tab_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.license_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.license_dic = {'PrimeTime': {}}

            with mock.patch.object(self.license_panel.common_license, 'FilterLicenseDic',
                                   side_effect=RuntimeError('usage filter failed')):
                with self.assertRaises(RuntimeError):
                    self.license_panel.LicensePanel.filter_usage_tab_license_feature(
                        fake_self, get_license_info=False)

        self.assertIn('start', calls)
        self.assertIn('terminate', calls)

    def test_filter_expires_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.license_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.license_dic = {'PrimeTime': {}}

            with mock.patch.object(self.license_panel.common_license, 'FilterLicenseDic',
                                   side_effect=RuntimeError('expires filter failed')):
                with self.assertRaises(RuntimeError):
                    self.license_panel.LicensePanel.filter_expires_tab_license_feature(
                        fake_self, get_license_info=False)

        self.assertIn('start', calls)
        self.assertIn('terminate', calls)

    def test_fresh_lsf_info_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.lsf_info_dic = {'queue': {'update_second': 0, 'attr': 'queue_info',
                                                'fetch': mock.Mock(side_effect=RuntimeError('bqueues failed'))}}

            with self.assertRaises(RuntimeError):
                self.lsf_panel.LsfPanel.fresh_lsf_info(fake_self, 'queue')

        self.assertIn('terminate', calls)

    def test_check_job_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.job_tab_job_line.text.return_value = '123'

            with mock.patch.object(self.lsf_panel.common_lsf, 'get_bjobs_uf_info',
                                   side_effect=RuntimeError('bjobs -UF failed')):
                with self.assertRaises(RuntimeError):
                    self.lsf_panel.LsfPanel.check_job_on_job_tab(fake_self)

        self.assertIn('terminate', calls)

    def test_get_user_info_terminate_on_exception(self):
        calls = []

        with tempfile.TemporaryDirectory() as base:
            os.makedirs(os.path.join(base, 'user'))
            open(os.path.join(base, 'user', '20261101.db'), 'w').close()

            with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
                fake_self = mock.MagicMock()
                fake_self.cluster_db_path = base
                fake_self.users_tab_status_combo.currentText.return_value = 'ALL'
                fake_self.users_tab_queue_combo.currentText.return_value = 'ALL'
                fake_self.users_tab_user_line.text.return_value = ''
                fake_self.users_tab_begin_date_edit.date.return_value = self.lsf_panel.QDate(2026, 11, 1)
                fake_self.users_tab_end_date_edit.date.return_value = self.lsf_panel.QDate(2026, 11, 1)

                with mock.patch.object(self.lsf_panel.common_sqlite3, 'connect_db_file',
                                       side_effect=RuntimeError('user db unreadable')):
                    with self.assertRaises(RuntimeError):
                        self.lsf_panel.LsfPanel.get_user_info(fake_self)

        self.assertIn('terminate', calls)

    def test_refresh_queues_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.gen_queues_tab_table.side_effect = RuntimeError('queue render failed')

            with self.assertRaises(RuntimeError):
                self.lsf_panel.LsfPanel.refresh_queues_tab_table(fake_self)

        self.assertIn('terminate', calls)

    def test_update_utilization_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.get_queue_utilization_info.return_value = ({'q': {}}, {'q': {}}, 0, 1)
            fake_self.gen_utilization_tab_table.side_effect = RuntimeError('utilization render failed')

            with self.assertRaises(RuntimeError):
                self.lsf_panel.LsfPanel.update_utilization_tab_info(fake_self)

        self.assertIn('terminate', calls)

    def test_get_queue_utilization_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.lsf_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.utilization_tab_begin_date_edit.date.return_value = self.lsf_panel.QDate(2026, 11, 1)
            fake_self.utilization_tab_end_date_edit.date.return_value = self.lsf_panel.QDate(2026, 11, 1)
            fake_self.lsf_db_root = object()  # Path(object()) raises TypeError

            with self.assertRaises(TypeError):
                self.lsf_panel.LsfPanel.get_queue_utilization_info(fake_self)

        self.assertIn('terminate', calls)

    def test_filter_curve_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.license_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.get_curve_info.side_effect = RuntimeError('curve db unreadable')

            with self.assertRaises(RuntimeError):
                self.license_panel.LicensePanel.filter_curve_tab(fake_self)

        self.assertIn('terminate', calls)

    def test_filter_utilization_terminate_on_exception(self):
        calls = []

        with mock.patch.object(self.license_panel, 'ShowMessage', self._fake_show_message_class(calls)):
            fake_self = mock.MagicMock()
            fake_self.get_utilization_info.side_effect = RuntimeError('utilization db unreadable')

            with self.assertRaises(RuntimeError):
                self.license_panel.LicensePanel.filter_utilization_tab(fake_self)

        self.assertIn('terminate', calls)


if __name__ == '__main__':
    unittest.main()
