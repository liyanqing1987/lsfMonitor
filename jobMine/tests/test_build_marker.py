# -*- coding: utf-8 -*-
################################
# File Name   : test_build_marker.py
# Author      : liyanqing.1987
# Created On  : 2026-11-03
# Description : Tests for the jobmine_build marker (stale markers must not
#               block readers).
################################

import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

import importlib.util

from engine import storage  # noqa: E402


class BuildMarkerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = self.temp_dir.name
        self.cluster = 'C'
        os.makedirs(storage.store_dir(self.root, self.cluster), exist_ok=True)
        self.marker = storage.building_marker(self.root, self.cluster)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_no_marker_is_not_building(self):
        self.assertFalse(storage.is_building(self.root, self.cluster))

    def write_marker(self, text, age=0):
        with open(self.marker, 'w') as handle:
            handle.write(text)

        if age:
            timestamp = time.time() - age
            os.utime(self.marker, (timestamp, timestamp))

    def test_live_pid_is_building(self):
        storage.set_building(self.root, self.cluster, os.getpid())
        self.assertTrue(storage.is_building(self.root, self.cluster))

    def test_dead_pid_is_stale_and_removed(self):
        with mock.patch.object(storage.os, 'kill', side_effect=ProcessLookupError):
            storage.set_building(self.root, self.cluster, os.getppid())
            self.assertFalse(storage.is_building(self.root, self.cluster))

        self.assertFalse(os.path.exists(self.marker))

    def test_reused_pid_is_stale_and_removed(self):
        self.write_marker(f'{socket.gethostname()}:{os.getppid()}')

        with mock.patch.object(storage.os, 'kill'), \
             mock.patch.object(storage, '_pid_is_build', return_value=False):
            self.assertFalse(storage.is_building(self.root, self.cluster))

        self.assertFalse(os.path.exists(self.marker))

    def test_empty_pid_is_ignored_after_timeout(self):
        self.write_marker(f'{socket.gethostname()}:',
                          age=storage.BUILDING_MARKER_MAX_AGE + 60)

        self.assertFalse(storage.is_building(self.root, self.cluster))
        self.assertFalse(os.path.exists(self.marker))

    def test_other_host_marker_expires(self):
        self.write_marker('other-host:12345', age=storage.BUILDING_MARKER_MAX_AGE + 60)

        self.assertFalse(storage.is_building(self.root, self.cluster))
        self.assertFalse(os.path.exists(self.marker))

    def test_other_host_fresh_marker_blocks(self):
        self.write_marker('other-host:12345')

        self.assertTrue(storage.is_building(self.root, self.cluster))

    def test_permission_error_marker_expires(self):
        self.write_marker(f'{socket.gethostname()}:{os.getppid()}',
                          age=storage.BUILDING_MARKER_MAX_AGE + 60)

        with mock.patch.object(storage.os, 'kill', side_effect=PermissionError):
            self.assertFalse(storage.is_building(self.root, self.cluster))

        self.assertFalse(os.path.exists(self.marker))

    def test_permission_error_fresh_marker_blocks(self):
        self.write_marker(f'{socket.gethostname()}:{os.getppid()}')

        with mock.patch.object(storage.os, 'kill', side_effect=PermissionError):
            self.assertTrue(storage.is_building(self.root, self.cluster))

    def test_set_building_defaults_to_current_pid(self):
        storage.set_building(self.root, self.cluster)

        with open(self.marker, encoding='utf-8') as handle:
            text = handle.read()

        self.assertEqual(text, f'{socket.gethostname()}:{os.getpid()}')
        self.assertTrue(storage.is_building(self.root, self.cluster))

    def test_marker_is_cluster_scoped(self):
        # The marker moved from <root>/.jobmine-building to
        # <root>/<cluster>/jobmine/.jobmine-building so builds on different
        # clusters sharing one root are independent. A marker for one cluster
        # must never make another cluster look busy.
        other = 'D'
        os.makedirs(storage.store_dir(self.root, other), exist_ok=True)

        storage.set_building(self.root, self.cluster, os.getpid())

        self.assertTrue(storage.is_building(self.root, self.cluster))
        self.assertFalse(storage.is_building(self.root, other))

        # The two markers live in different store dirs, not the shared root.
        self.assertNotEqual(storage.building_marker(self.root, self.cluster),
                            storage.building_marker(self.root, other))
        self.assertTrue(storage.building_marker(self.root, self.cluster).startswith(
            storage.store_dir(self.root, self.cluster)))

    def test_progress_file_is_cluster_scoped(self):
        # touch_progress writes <root>/<cluster>/jobmine/.jobmine-progress; a
        # heartbeat for one cluster must not overwrite another's. Without this,
        # the watchdog of one cluster could read the other's heartbeat.
        other = 'D'
        os.makedirs(storage.store_dir(self.root, other), exist_ok=True)

        storage.touch_progress(self.root, self.cluster, 'mine')
        storage.touch_progress(self.root, other, 'refresh')

        path_c = os.path.join(storage.store_dir(self.root, self.cluster),
                              '.jobmine-progress')
        path_d = os.path.join(storage.store_dir(self.root, other),
                              '.jobmine-progress')
        self.assertNotEqual(path_c, path_d)

        with open(path_c, encoding='utf-8') as handle:
            self.assertIn('mine', handle.read())

        with open(path_d, encoding='utf-8') as handle:
            self.assertIn('refresh', handle.read())

    def test_set_building_ignores_predictable_temp_symlink(self):
        victim = os.path.join(self.root, 'victim.txt')

        with open(victim, 'w', encoding='utf-8') as handle:
            handle.write('keep')

        os.symlink(victim, f'{self.marker}.{os.getpid()}.tmp')

        storage.set_building(self.root, self.cluster, 12345)

        with open(victim, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), 'keep')

        self.assertTrue(os.path.isfile(self.marker))
        self.assertFalse(os.path.islink(self.marker))


class ViewBuildGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.path.join(JOBMINE_ROOT, 'bin', 'jobmine_view.py')
        spec = importlib.util.spec_from_file_location('jobmine_view_guard', path)
        cls.view = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.view)

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_read_is_allowed_with_warning_while_building(self):
        connections = storage.open_store(self.temp_dir.name, 'DEMO_CLUSTER')

        for connection in connections:
            connection.close()

        storage.set_building(self.temp_dir.name, 'DEMO_CLUSTER', os.getpid())
        stderr = io.StringIO()

        # Resolve the cluster from the store, not the host's lsid: this test
        # exercises the building-marker guard, not cluster resolution (which
        # legitimately fails when lsid reports a cluster absent from this
        # private root).
        with mock.patch.object(self.view.source, 'current_cluster',
                               return_value='DEMO_CLUSTER'), \
                contextlib.redirect_stderr(stderr):
            rc = self.view.main(['--db-root', self.temp_dir.name, 'list'])

        self.assertEqual(rc, 0)
        self.assertIn('derived statistics may come from the previous completed build.',
                      stderr.getvalue())

    def test_json_read_stays_valid_while_building(self):
        connections = storage.open_store(self.temp_dir.name, 'DEMO_CLUSTER')

        for connection in connections:
            connection.close()

        storage.set_building(self.temp_dir.name, 'DEMO_CLUSTER', os.getpid())
        output = io.StringIO()
        stderr = io.StringIO()

        with mock.patch.object(self.view.source, 'current_cluster',
                               return_value='DEMO_CLUSTER'), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(stderr):
            rc = self.view.main(['--db-root', self.temp_dir.name, '--json', 'list'])

        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(output.getvalue().strip().splitlines()[-1]), [])
        self.assertIn('derived statistics may come from the previous completed build.',
                      stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
