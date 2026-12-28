# -*- coding: utf-8 -*-
################################
# File Name   : test_update_lock_symlink.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : tools/update.py must not chmod a lock file through a symlink (a
#               root cron could otherwise be exploited for privilege
#               escalation).
################################

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPDATE_PY = os.path.join(REPO_ROOT, 'memPrediction', 'tools', 'update.py')


class UpdateLockSymlinkTests(unittest.TestCase):
    def _make_prefix(self):
        prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, prefix, ignore_errors=True)
        os.makedirs(os.path.join(prefix, 'config'))
        model_db = os.path.join(prefix, 'db', 'model_db')

        # 必须放一个"完整模型"，否则 update.py 在加锁前就 exit 1
        model_dir = os.path.join(model_db, '2026_03_01_00_00')
        os.makedirs(os.path.join(model_dir, 'rpt'))
        os.makedirs(os.path.join(model_dir, 'config'))

        with open(os.path.join(model_dir, 'rpt', 'rpt'), 'w', encoding='utf-8') as handle:
            handle.write('The RMSE is 1.0000\n')

        with open(os.path.join(model_dir, 'config', 'config'), 'w', encoding='utf-8') as handle:
            handle.write('model_file: model/xgb_reg.model\n')

        config_path = os.path.join(prefix, 'config', 'config.py')

        with open(config_path, 'w', encoding='utf-8') as handle:
            handle.write('predict_model = "%s"\n' % os.path.join(model_db, 'latest'))

        return prefix, model_db

    def _run_update(self, prefix):
        env = dict(os.environ)
        env['MEM_PREDICTION_INSTALL_PATH'] = prefix
        env['PYTHONPATH'] = os.path.join(REPO_ROOT, 'memPrediction')
        env['MEM_PREDICTION_UPDATE_LOCK_TIMEOUT'] = '0'

        return subprocess.run([sys.executable, UPDATE_PY], env=env,
                              capture_output=True, text=True, timeout=120)

    def test_lock_symlink_target_mode_is_not_changed(self):
        prefix, model_db = self._make_prefix()

        target = os.path.join(prefix, 'outside-target')

        with open(target, 'w', encoding='utf-8') as handle:
            handle.write('sensitive\n')

        os.chmod(target, 0o600)

        lock_path = os.path.join(model_db, '.update.lock')
        os.symlink(target, lock_path)

        self._run_update(prefix)

        target_mode = stat.S_IMODE(os.stat(target).st_mode)
        self.assertEqual(target_mode, 0o600,
                         'update.py 必须拒绝跟随 .update.lock 软链改目标权限（实际 %o）' % target_mode)

    def test_regular_lock_file_is_group_writable(self):
        prefix, model_db = self._make_prefix()

        lock_path = os.path.join(model_db, '.update.lock')

        with open(lock_path, 'w', encoding='utf-8') as handle:
            handle.write('')

        os.chmod(lock_path, 0o600)

        self._run_update(prefix)

        lock_mode = stat.S_IMODE(os.stat(lock_path).st_mode)
        self.assertEqual(lock_mode, 0o666,
                         '普通锁文件仍需设成 666 供共享 model_db 的其他账号使用（实际 %o）' % lock_mode)


if __name__ == '__main__':
    unittest.main()
