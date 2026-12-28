# -*- coding: utf-8 -*-
################################
# File Name   : test_job_count_units.py
# Author      : liyanqing.1987
# Created On  : 2026-11-14
# Description : Cluster/queue job counts must be job row counts, not the
#               bqueues task/slot numbers.
################################

import os
import sqlite3
import tempfile
import time
import types
import unittest
from unittest import mock

from common import common_ai

# 2 个作业占 34 slot：RUN 列 = 34，作业行数 = 2
# 2 个 RUN 作业（占 34 slot）+ 1 个 PEND 作业
BJOBS_DIC = {
    'JOBID': ['101', '102', '103', '104'],
    'USER': ['alice', 'bob', 'carol', 'dave'],
    'STAT': ['RUN', 'RUN', 'PEND', 'USUSP'],
    'QUEUE': ['q1', 'q1', 'q1', 'q1'],
    'FROM_HOST': ['h0', 'h0', 'h0', 'h0'],
    'EXEC_HOST': ['32*h1', '2*h1', '-', '1*h1'],
    'JOB_NAME': ['sim_a', 'sim_b', 'sim_c', 'sim_d'],
    'SUBMIT_TIME': ['Nov  1 10:00', 'Nov  1 10:01', 'Nov  1 10:02', 'Nov  1 10:03'],
}


def _queue_bjobs_rows(queue, run, pend):
    """{column: [values]} shaped like common_lsf.get_bjobs_info for one queue."""
    stats = ['RUN'] * run + ['PEND'] * pend
    count = len(stats)

    return {'JOBID': [str(i) for i in range(count)],
            'STAT': stats,
            'QUEUE': [queue] * count}


def _raw_data(include_bjobs=True):
    data = {
        'bqueues': {
            'QUEUE_NAME': ['q1'],
            'PRIO': ['30'],
            'STATUS': ['Open:Active'],
            'MAX': ['-'],
            'NJOBS': ['67'],
            # slot 口径：PEND 占 32（1 个 bsub -n 32 的作业），bjobs 里只有 1 行
            'PEND': ['32'],
            'RUN': ['34'],
            'SUSP': ['0'],
        },
        'queue_host': {'q1': ['h1']},
        'bhosts': {'HOST_NAME': ['h1'], 'STATUS': ['ok'], 'MAX': ['64'],
                   'NJOBS': ['3'], 'RUN': ['3'], 'SSUSP': ['0'], 'USUSP': ['0']},
        'lshosts': {'HOST_NAME': ['h1'], 'ncpus': ['32'], 'maxmem': ['128G']},
        'lsload': {'HOST_NAME': ['h1'], 'ut': ['50'], 'mem': ['1G'],
                   'tmp': ['1G'], 'swp': ['1G']},
    }

    if include_bjobs:
        data['bjobs'] = BJOBS_DIC
    else:
        # 显式表达"快照里没有 bjobs"，避免回退路径去打真实 LSF
        data['bjobs'] = RuntimeError('bjobs unavailable')

    return data


class ClusterJobCountTests(unittest.TestCase):
    def test_jobs_run_counts_job_rows_not_slots(self):
        metrics = common_ai.compute_cluster_metrics('lsf', raw_data=_raw_data())

        # 2 个 RUN 作业（占 34 slot）；修复前这里是 34
        self.assertEqual(metrics['jobs_run'], 2,
                         'jobs_run 必须是作业行数（2），不能是 bqueues RUN 列的 slot 数（34）')

    def test_jobs_pend_counts_job_rows(self):
        metrics = common_ai.compute_cluster_metrics('lsf', raw_data=_raw_data())

        self.assertEqual(metrics['jobs_pend'], 1)

    def test_queue_rows_use_the_same_unit_as_cluster_totals(self):
        # 报告里集群横幅与队列表必须同口径，否则会出现"运行 15800"上面
        # 挂着合计 35500 的队列行（red team 实测的 8 倍矛盾）
        metrics = common_ai.compute_cluster_metrics('lsf', raw_data=_raw_data())
        queue = metrics['queues'][0]

        self.assertEqual(queue['run'], 2, '队列行也必须是作业行数')
        self.assertEqual(queue['pend'], 1)
        self.assertEqual(queue['susp'], 1)
        self.assertEqual(queue['njobs'], 4)
        self.assertEqual(queue['run'] + queue['pend'] + queue['susp'], metrics['jobs_run'] + metrics['jobs_pend'] + metrics['jobs_susp'])

    def test_queue_rows_keep_task_numbers_alongside(self):
        metrics = common_ai.compute_cluster_metrics('lsf', raw_data=_raw_data())
        queue = metrics['queues'][0]

        self.assertEqual(queue['tasks_run'], 34, 'bqueues 的 task 口径保留在 tasks_run')
        self.assertEqual(queue['tasks_pend'], 32, 'tasks_pend 是 bqueues 的 slot 口径（32），不是作业行数')

    def test_cluster_susp_is_job_rows(self):
        # bhosts 的 SSUSP/USUSP 是 slot 数；集群 jobs_susp 必须是作业行数
        metrics = common_ai.compute_cluster_metrics('lsf', raw_data=_raw_data())

        self.assertEqual(metrics['jobs_susp'], 1)
        self.assertEqual(metrics['tasks_susp'], 0)

    def test_falls_back_to_bqueues_when_bjobs_missing(self):
        # 没有 bjobs 快照时不能崩，退化为 bqueues 值并标注来源
        with mock.patch('common.common_lsf.get_bjobs_info', side_effect=RuntimeError('no lsf')):
            metrics = common_ai.compute_cluster_metrics('lsf', raw_data=_raw_data(include_bjobs=False))

        self.assertEqual(metrics['jobs_run'], 34)
        self.assertEqual(metrics.get('jobs_run_source'), 'bqueues')


class HalfSnapshotTests(unittest.TestCase):
    """bqueues 有数、bjobs 无该队列行（并发快照竞态）时不得混加两种口径。"""

    def _raw(self):
        data = _raw_data()

        # q2 只在 bqueues 出现（RUN=34 task），bjobs 快照里没有它的行
        data['bqueues'] = {
            'QUEUE_NAME': ['q1', 'q2'],
            'PRIO': ['30', '30'],
            'STATUS': ['Open:Active', 'Open:Active'],
            'MAX': ['-', '-'],
            'NJOBS': ['36', '34'],
            'PEND': ['1', '0'],
            'RUN': ['34', '34'],
            'SUSP': ['0', '0'],
        }
        data['queue_host'] = {'q1': ['h1'], 'q2': ['h1']}

        return data

    def test_drained_queue_does_not_reintroduce_task_units(self):
        metrics = common_ai.compute_cluster_metrics('lsf', raw_data=self._raw())
        queue_sum = sum(q['run'] for q in metrics['queues'])

        self.assertEqual(metrics['jobs_run'], 2)
        self.assertEqual(queue_sum, metrics['jobs_run'],
                         '队列行的 run 之和必须等于集群 jobs_run；退回 bqueues task 数会重新引入 8 倍矛盾')
        drained = [q for q in metrics['queues'] if q['name'] == 'q2'][0]
        self.assertEqual(drained['run'], 0)
        self.assertEqual(drained['tasks_run'], 34, 'task 口径仍可从 tasks_run 读到')


class QueueJobCountTests(unittest.TestCase):
    def test_queue_metrics_jobs_run_is_job_rows(self):
        metrics = common_ai.compute_queue_metrics('q1', raw_data=_raw_data(), cluster='C1')

        self.assertEqual(metrics['jobs_run'], 2)
        self.assertEqual(metrics['jobs_pend'], 1)
        # 挂起数也必须是作业行数（1 个 USUSP 作业），不能是 bqueues SUSP 的 task 数
        self.assertEqual(metrics['jobs_susp'], 1)
        # task 口径仍保留在独立字段
        self.assertEqual(metrics.get('tasks_run'), 34)
        self.assertEqual(metrics.get('tasks_pend'), 32)

    def test_queue_metrics_falls_back_without_bjobs(self):
        with mock.patch('common.common_lsf.get_bjobs_info', side_effect=RuntimeError('no lsf')):
            metrics = common_ai.compute_queue_metrics('q1', raw_data=_raw_data(include_bjobs=False), cluster='C1')

        self.assertEqual(metrics['jobs_run'], 34)


class QueueUtilizationDbTests(unittest.TestCase):
    """util_slot is the live bhosts ratio (F10198), never a sampled mean."""

    def test_compute_queue_metrics_uses_db_value(self):
        raw_data = {
            'bqueues': {'QUEUE_NAME': ['normal'], 'MAX': ['-'], 'NJOBS': ['4'],
                        'PEND': ['0'], 'RUN': ['4'], 'SUSP': ['0'], 'STATUS': ['Open:Active'],
                        'PRIO': ['30']},
            # job counts come from bjobs rows; supply them so this case never
            # shells out to a real cluster
            'bjobs': _queue_bjobs_rows('normal', 4, 0),
            'queue_host': {'normal': ['h1', 'h2']},
            'bhosts': {'HOST_NAME': ['h1', 'h2'], 'STATUS': ['ok', 'ok'], 'MAX': ['8', '8'],
                       'NJOBS': ['4', '4'], 'RUN': ['4', '4'], 'SSUSP': ['0', '0'],
                       'USUSP': ['0', '0']},
            'lshosts': {'HOST_NAME': ['h1', 'h2'], 'ncpus': ['8', '8'], 'maxmem': ['8G', '8G']},
            'lsload': {'HOST_NAME': ['h1', 'h2'], 'ut': ['10', '10'], 'mem': ['4G', '4G'],
                       'tmp': ['1G', '1G'], 'swp': ['1G', '1G']},
        }

        metrics = common_ai.compute_queue_metrics('normal', raw_data=raw_data, cluster='C1')

        # F10198: util_slot is always the live bhosts ratio, same unit as
        # slots_used/slots_idle in the same table; the sampled mean never
        # overrides it.
        self.assertEqual(metrics['util_slot'], 50.0)
        self.assertEqual(metrics['slots_used'], 8)
        self.assertEqual(metrics['slots_idle'], 8)


class QueueLshostsCollectedTests(unittest.TestCase):
    """F13: the queue snapshot collects lshosts."""

    def test_lshosts_task_present(self):
        from common import common_lsf

        for name in ('get_bqueues_info', 'get_queue_host_info', 'get_bhosts_info',
                     'get_lsload_info', 'get_lshosts_info', 'get_bjobs_info'):
            original = getattr(common_lsf, name)

            def _stub(*args, _original=original, **kwargs):
                return {}

            setattr(common_lsf, name, _stub)
            self.addCleanup(setattr, common_lsf, name, original)

        original_aggregate = common_ai._aggregate_pending_reasons
        original_render = common_ai._render_command_output
        common_ai._aggregate_pending_reasons = lambda *args, **kwargs: []
        common_ai._render_command_output = lambda *args, **kwargs: ''
        self.addCleanup(setattr, common_ai, '_aggregate_pending_reasons', original_aggregate)
        self.addCleanup(setattr, common_ai, '_render_command_output', original_render)

        raw_data = common_ai._collect_queue_data('normal')

        self.assertIn('lshosts', raw_data)


class StaleUtilDbTests(unittest.TestCase):
    """The queue report's DB utilization must not override live data when stale."""

    def _make_db(self, db_dir, sample_second, slot):
        db_file = os.path.join(db_dir, 'C1', 'utilization.db')
        os.makedirs(os.path.dirname(db_file), exist_ok=True)
        conn = sqlite3.connect(db_file)
        conn.execute("CREATE TABLE IF NOT EXISTS 'utilization_h1' (sample_second INTEGER PRIMARY KEY,"
                     " sample_time TEXT, slot TEXT, cpu TEXT, mem TEXT)")
        conn.execute("INSERT OR REPLACE INTO 'utilization_h1' VALUES (?, 't', ?, '50', '60')",
                     (sample_second, slot))
        conn.commit()
        conn.close()

    def _metrics_with_db(self, sample_second, slot, live_njobs):
        raw_data = {
            'bqueues': {'QUEUE_NAME': ['normal'], 'MAX': ['-'], 'NJOBS': ['4'],
                        'PEND': ['0'], 'RUN': ['4'], 'SUSP': ['0'], 'STATUS': ['Open:Active'],
                        'PRIO': ['30']},
            # see test_compute_queue_metrics_uses_db_value: stays hermetic
            'bjobs': _queue_bjobs_rows('normal', 4, 0),
            'queue_host': {'normal': ['h1']},
            'bhosts': {'HOST_NAME': ['h1'], 'STATUS': ['ok'], 'MAX': ['8'],
                       'NJOBS': [str(live_njobs)], 'RUN': [str(live_njobs)],
                       'SSUSP': ['0'], 'USUSP': ['0']},
            'lshosts': {'HOST_NAME': ['h1'], 'ncpus': ['8'], 'maxmem': ['8G']},
            'lsload': {'HOST_NAME': ['h1'], 'ut': ['10'], 'mem': ['4G'],
                       'tmp': ['1G'], 'swp': ['1G']},
        }

        with tempfile.TemporaryDirectory() as root:
            db_dir = os.path.join(root, 'lsf')
            os.makedirs(db_dir, exist_ok=True)
            self._make_db(db_dir, sample_second, slot)

            with mock.patch('common.common_config.load_config',
                            return_value=types.SimpleNamespace(db_path=root)), \
                 mock.patch('common.common_db_path.resolve_db_path', return_value=db_dir):
                metrics = common_ai.compute_queue_metrics('normal', raw_data=raw_data, cluster='C1')

        return metrics

    def test_stale_db_sample_falls_back_to_live(self):
        metrics = self._metrics_with_db(int(time.time()) - 30 * 86400, '95.0', 0)

        # A 30-day-old sample must not override today's live bhosts snapshot
        self.assertEqual(metrics['util_slot'], 0.0)
        self.assertEqual(metrics['slots_used'], 0)

    def test_fresh_db_sample_used_for_util_not_for_counts(self):
        metrics = self._metrics_with_db(int(time.time()) - 600, '50.0', 0)

        # F10198: even a fresh sample must not override the live ratio —
        # util_slot is always slots_used/slots_total from the live bhosts
        # snapshot, same unit as the used/idle rows in the same table. Live
        # says 0 used here, so the queue emptied out within the sample window.
        self.assertEqual(metrics['util_slot'], 0.0)
        self.assertEqual(metrics['slots_used'], 0)
        self.assertEqual(metrics['slots_idle'], 8)


class MixedMaxSlotsTests(unittest.TestCase):
    """slots_used must be the live NJOBS sum even when a fresh sampled
    utilization exists: mean-of-percentages × slots_total only equals the true
    sum when every member host has the same MAX (mixed fleets otherwise get
    numbers that contradict the host detail rows in the same report)."""

    def test_mixed_max_hosts_report_true_used(self):
        from common import common_ai

        raw_data = {
            'bqueues': {'QUEUE_NAME': ['normal'], 'MAX': ['-'], 'NJOBS': ['90'],
                        'PEND': ['0'], 'RUN': ['90'], 'SUSP': ['0'], 'STATUS': ['Open:Active'],
                        'PRIO': ['30']},
            'bjobs': _queue_bjobs_rows('normal', 90, 0),
            'queue_host': {'normal': ['big', 'small']},
            # big: MAX=100 NJOBS=90 (90%); small: MAX=10 NJOBS=0 (0%)
            'bhosts': {'HOST_NAME': ['big', 'small'], 'STATUS': ['ok', 'ok'],
                       'MAX': ['100', '10'], 'NJOBS': ['90', '0'], 'RUN': ['90', '0'],
                       'SSUSP': ['0', '0'], 'USUSP': ['0', '0']},
            'lshosts': {'HOST_NAME': ['big', 'small'], 'ncpus': ['100', '10'],
                        'maxmem': ['100G', '10G']},
            'lsload': {'HOST_NAME': ['big', 'small'], 'ut': ['90', '0'], 'mem': ['90G', '1G'],
                       'tmp': ['10G', '1G'], 'swp': ['1G', '1G']},
        }

        # A fresh sampled mean utilization of 45% (mean of 90% and 0%)
        metrics = common_ai.compute_queue_metrics('normal', raw_data=raw_data, cluster='C1')

        # True used = ΣNJOBS = 90, not slots_total(110) × 45% = 50
        self.assertEqual(metrics['slots_used'], 90)
        self.assertEqual(metrics['slots_idle'], 20)
        # F10198: util_slot also uses the live ratio (90/110), so it can never
        # contradict the used/idle rows rendered next to it in the same table.
        self.assertEqual(metrics['util_slot'], 81.8)
