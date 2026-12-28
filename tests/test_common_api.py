# -*- coding: utf-8 -*-
################################
# File Name   : test_common_api.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Unit tests for the shared data-contract layer
#               (common/common_api.py).
################################

import datetime
import os
import sys
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import common_api


class UnitNormalizationTest(unittest.TestCase):
    def test_memory_units(self):
        self.assertEqual(common_api.to_mb('931_m'), 931.0)
        self.assertEqual(common_api.to_mb('1.7_g'), 1740.8)
        self.assertEqual(common_api.to_mb('48 Gbytes'), 49152.0)
        self.assertEqual(common_api.to_mb('2 Mbytes'), 2.0)
        self.assertEqual(common_api.to_mb(123), 123.0)
        self.assertIsNone(common_api.to_mb('N/A'))
        self.assertIsNone(common_api.to_mb('-'))

    def test_percent_and_int(self):
        self.assertEqual(common_api.to_percent('2%'), 2.0)
        self.assertEqual(common_api.to_percent('12.5'), 12.5)
        self.assertIsNone(common_api.to_percent('N/A'))
        self.assertEqual(common_api.to_int('10'), 10)
        self.assertEqual(common_api.to_int('Uncounted'), 'Uncounted')
        self.assertIsNone(common_api.to_int('-'))
        self.assertEqual(common_api.to_float('13065'), 13065.0)

    def test_timestamp_formats(self):
        iso = common_api.to_iso('20261027_100000')
        self.assertTrue(iso.startswith('2026-10-27T10:00:00'))

        iso = common_api.to_iso('20261027')
        self.assertTrue(iso.startswith('2026-10-27T00:00:00'))

        iso = common_api.to_iso(1730000000)
        self.assertIsNotNone(iso)
        self.assertIn('T', iso)

        # LSF times have no year and must infer it (exact year inference has
        # its own test below; keep these assertions year-agnostic)
        iso = common_api.to_iso('Oct 26 17:43')
        self.assertRegex(iso, r'^\d{4}-10-26T17:43:00')

        iso = common_api.to_iso('Mon 10/27 10:00')
        self.assertRegex(iso, r'^\d{4}-10-27T10:00:00')

        self.assertIsNone(common_api.to_iso('never'))

    def test_year_rollover(self):
        # A December timestamp seen in January must fall back one year
        now = datetime.datetime.now().astimezone()
        value = 'Dec 31 23:00'
        iso = common_api.to_iso(value)
        parsed = datetime.datetime.fromisoformat(iso)

        self.assertLessEqual(parsed, now + datetime.timedelta(days=1))


class PayloadNormalizationTest(unittest.TestCase):
    def test_lsf_row_canonicalization(self):
        rows = [{'JOBID': '101', 'USER': ' alice ', 'STAT': 'RUN',
                 'QUEUE': 'normal', 'SUBMIT_TIME': 'Oct 26 17:43'}]
        (normalized, fields, units) = common_api.normalize_rows(rows, 'jobs')

        self.assertEqual(normalized[0]['job_id'], 101)
        self.assertEqual(normalized[0]['user'], 'alice')
        self.assertEqual(normalized[0]['status'], 'RUN')
        self.assertEqual(normalized[0]['queue'], 'normal')
        self.assertRegex(normalized[0]['submit_time'], r'^\d{4}-10-26T17:43')
        self.assertEqual(fields['JOBID'], 'job_id')
        self.assertEqual(units['submit_time'], 'iso8601')

    def test_ambiguous_max_is_per_command(self):
        (queues, _fields, _units) = common_api.normalize_rows(
            [{'QUEUE_NAME': 'normal', 'MAX': '10'}], 'queues')
        (users, _fields, _units) = common_api.normalize_rows(
            [{'USER/GROUP': 'alice', 'MAX': '20'}], 'users')

        self.assertEqual(queues[0]['max_slots'], 10)
        self.assertEqual(users[0]['max_jobs'], 20)

    def test_columnar_conversion(self):
        payload = {'sample_time': ['20261027_100000', '20261027_100500'],
                   'ut': ['5%', '10%']}
        (normalized, _fields, units) = common_api.normalize_payload(payload, 'host-load')

        self.assertIsInstance(normalized, list)
        self.assertEqual(normalized[0]['ut'], 5.0)
        self.assertEqual(units['ut'], 'percent')

    def test_non_table_dict_is_not_columnar(self):
        payload = {'hosts': ['cmp01'], 'queues': ['normal']}
        (normalized, _fields, _units) = common_api.normalize_payload(payload, 'db:clusters')

        self.assertIsInstance(normalized, dict)
        self.assertEqual(normalized['hosts'], ['cmp01'])

    def test_nested_rows_are_normalized(self):
        payload = [{'feature': 'PrimeTime', 'in_use': '1', 'users': [
            {'user': 'alice', 'num': '1', 'start_time': 'Mon 10/27 10:00'}]}]
        (normalized, _fields, _units) = common_api.normalize_payload(payload, 'license')

        self.assertEqual(normalized[0]['in_use'], 1)
        self.assertEqual(normalized[0]['users'][0]['num'], 1)
        self.assertRegex(normalized[0]['users'][0]['start_time'], r'^\d{4}-10-27T10:00')


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {'job_id': 1, 'status': 'RUN', 'queue': 'normal', 'user': 'alice',
             'mem': 100, 'submit_time': '2026-10-26T17:43:00+08:00'},
            {'job_id': 2, 'status': 'EXIT', 'queue': 'normal', 'user': 'bob',
             'mem': 300, 'submit_time': '2026-10-26T17:44:00+08:00'},
            {'job_id': 3, 'status': 'RUN', 'queue': 'long', 'user': 'alice',
             'mem': 200, 'submit_time': '2026-10-26T17:45:00+08:00'},
        ]

    def test_envelope_shape(self):
        envelope = common_api.apply_contract(
            self.rows, 'jobs', cluster='demo', source='bjobs -w', kind='live')

        self.assertTrue(envelope['ok'])
        self.assertEqual(envelope['schema_version'], common_api.SCHEMA_VERSION)
        self.assertEqual(envelope['command'], 'jobs')
        self.assertEqual(envelope['cluster'], 'demo')
        self.assertEqual(envelope['source'], 'bjobs -w')
        self.assertEqual(envelope['total'], 3)
        self.assertEqual(envelope['returned'], 3)
        self.assertFalse(envelope['truncated'])
        self.assertIsNone(envelope['next_cursor'])
        self.assertEqual(len(envelope['data']), 3)

    def test_error_envelope(self):
        envelope = common_api.apply_contract({'error': 'not found'}, 'job', kind='live')

        self.assertFalse(envelope['ok'])
        self.assertEqual(envelope['error'], 'not found')
        self.assertNotIn('data', envelope)

    def test_fields_projection(self):
        envelope = common_api.apply_contract(
            self.rows, 'jobs', fields='job_id,status', kind='live')

        self.assertEqual(envelope['data'][0], {'job_id': 1, 'status': 'RUN'})
        self.assertEqual(envelope['missing_fields'], [])

    def test_fields_projection_single_object(self):
        """单对象结果（job/host-detail 等）也必须按 fields 投影，且缺失字段
        只报告真正不存在的字段。"""
        payload = {'job_id': '123', 'status': 'RUN', 'user': 'alice',
                   'job_info': 'x' * 50, 'command': 'make'}

        envelope = common_api.apply_contract(
            payload, 'job', fields='status,user,nosuch', kind='live')

        self.assertEqual(envelope['data'], {'status': 'RUN', 'user': 'alice'})
        self.assertEqual(envelope['missing_fields'], ['nosuch'])

    def test_fields_projection_nested_single_object_not_emptied(self):
        """db job 把记录放在 job 子键下，fields 不能把整份 data 变成空对象。"""
        payload = {'jobid': '123', 'cluster': 'demo',
                   'job': {'status': 'EXIT', 'user': 'alice',
                           'command': 'make -j8', 'queue': 'normal'}}

        envelope = common_api.apply_contract(
            payload, 'db:job', fields='status,user', kind='history')

        self.assertEqual(envelope['data'], {'job': {'status': 'EXIT', 'user': 'alice'}})
        self.assertEqual(envelope['missing_fields'], [])

    def test_fields_projection_mixed_top_level_and_nested(self):
        payload = {'jobid': '123', 'cluster': 'demo',
                   'job': {'status': 'EXIT', 'user': 'alice'}}

        envelope = common_api.apply_contract(
            payload, 'db:job', fields='cluster,user', kind='history')

        self.assertEqual(envelope['data'], {'cluster': 'demo', 'job': {'user': 'alice'}})
        self.assertEqual(envelope['missing_fields'], [])

    def test_fields_projection_deep_nested_and_list(self):
        """深层字典与列表元素中的字段也要投影，不能静默丢弃。"""
        payload = {'jobid': '1', 'status': 'RUN',
                   'findings': {'matched': True,
                                'finding': {'title': 'queue full',
                                            'actions': [{'cmd': 'bmod -m 8'}]}}}

        envelope = common_api.apply_contract(
            payload, 'job-diagnose', fields='status,title,cmd', kind='live')

        self.assertEqual(envelope['data']['status'], 'RUN')
        self.assertEqual(envelope['data']['findings']['finding']['title'], 'queue full')
        self.assertEqual(envelope['data']['findings']['finding']['actions'],
                         [{'cmd': 'bmod -m 8'}])
        self.assertEqual(envelope['missing_fields'], [])

    def test_fields_projection_keeps_empty_table_payload(self):
        """空表 payload 不能被误当成单对象投影。"""
        payload = {'jobs': [], 'count': 0}

        envelope = common_api.apply_contract(
            payload, 'jobs', fields='job_id', kind='live')

        self.assertEqual(envelope['data'], {'jobs': [], 'count': 0})

    def test_pagination_and_cursor(self):
        envelope = common_api.apply_contract(
            self.rows, 'jobs', limit=2, kind='live')

        self.assertEqual(envelope['returned'], 2)
        self.assertEqual(envelope['total'], 3)
        self.assertTrue(envelope['truncated'])
        self.assertIsNotNone(envelope['next_cursor'])

        second = common_api.apply_contract(
            self.rows, 'jobs', limit=2, cursor=envelope['next_cursor'], kind='live')

        self.assertEqual([row['job_id'] for row in second['data']], [3])
        self.assertFalse(second['truncated'])

    def test_invalid_cursor_starts_at_zero(self):
        self.assertEqual(common_api.decode_cursor('not-a-cursor'), 0)

    def test_summary_is_bounded_and_meaningful(self):
        envelope = common_api.apply_contract(self.rows, 'jobs', summary=True, kind='live')
        summary = envelope['data']

        self.assertEqual(summary['row_count'], 3)
        self.assertEqual(summary['group_by']['status'], {'RUN': 2, 'EXIT': 1})
        self.assertEqual(summary['group_by']['queue'], {'normal': 2, 'long': 1})
        self.assertEqual(summary['metrics']['mem']['sum'], 600.0)
        self.assertNotIn('job_id', summary['metrics'])
        self.assertEqual(summary['top']['mem'][0]['job_id'], 2)

    def test_summary_keeps_freshness_and_ignores_paging(self):
        old = int(datetime.datetime.now().timestamp()) - 7200
        rows = [{'sample_second': old, 'status': 'RUN', 'mem': 100},
                {'sample_second': old, 'status': 'EXIT', 'mem': 300}]

        envelope = common_api.apply_contract(
            rows, 'db:queue', kind='sampled', summary=True, limit=1)

        self.assertTrue(envelope['stale'])
        self.assertTrue(envelope['summary_mode'])
        self.assertEqual(envelope['data']['row_count'], 2)
        self.assertEqual(envelope['total'], 2)
        self.assertNotIn('offset', envelope)

    def test_source_truncation_is_declared(self):
        envelope = common_api.apply_contract(
            self.rows[:1], 'jobs', source_truncated=True, kind='live')

        self.assertTrue(envelope['source_truncated'])
        self.assertTrue(envelope['truncated'])
        self.assertIn('hint', envelope)

    def test_downsample_is_declared(self):
        envelope = common_api.apply_contract(
            self.rows, 'db:queue',
            downsample={'original_points': 500, 'max_points': 100}, kind='sampled')

        self.assertTrue(envelope['downsampled'])
        self.assertEqual(envelope['original_points'], 500)
        self.assertEqual(envelope['downsample_max_points'], 100)

    def test_budget_fitting_never_silently_truncates(self):
        rows = [{'job_id': index, 'status': 'RUN', 'payload': 'x' * 2000}
                for index in range(50)]

        envelope = common_api.apply_contract(rows, 'jobs', budget_bytes=4000, kind='live')

        self.assertTrue(envelope['budget_applied'])
        self.assertLessEqual(len(envelope.get('data') or []), len(rows))
        self.assertTrue(envelope.get('truncated') or envelope.get('data_omitted'))

    def test_budget_after_pagination_preserves_total_and_cursor(self):
        rows = [{'job_id': index, 'payload': 'x' * 300} for index in range(50)]

        envelope = common_api.apply_contract(
            rows, 'jobs', limit=20, budget_bytes=4000, compact=True, kind='live')

        self.assertEqual(envelope['total'], 50)
        self.assertGreater(envelope['returned'], 0)
        self.assertLess(envelope['returned'], 20)
        self.assertEqual(common_api.decode_cursor(envelope['next_cursor']),
                         envelope['returned'])

        # Resuming from a later page must keep the absolute offset
        second = common_api.apply_contract(
            rows, 'jobs', limit=20, cursor=common_api.encode_cursor(20),
            budget_bytes=4000, compact=True, kind='live')

        self.assertEqual(second['offset'], 20)
        self.assertEqual(common_api.decode_cursor(second['next_cursor']),
                         20 + second['returned'])

    def test_live_freshness(self):
        envelope = common_api.apply_contract(self.rows, 'jobs', kind='live')

        self.assertFalse(envelope['stale'])
        self.assertEqual(envelope['data_age_seconds'], 0)

    def test_sampled_freshness_is_old(self):
        old = int(datetime.datetime.now().timestamp()) - 7200
        rows = [{'sample_second': old, 'sample_time': '20260101_000000', 'run': 1}]

        envelope = common_api.apply_contract(rows, 'db:queue', kind='sampled')

        self.assertTrue(envelope['stale'])
        self.assertGreater(envelope['data_age_seconds'], 3600)

    def test_daily_sample_date_uses_wider_threshold(self):
        today = datetime.datetime.now().strftime('%Y%m%d')
        envelope = common_api.apply_contract(
            [{'sample_date': today, 'slot': '50'}], 'db:host-util', kind='sampled')

        self.assertFalse(envelope['stale'])
        self.assertIsNotNone(envelope['collected_at'])
        self.assertTrue(envelope['data'][0]['sample_date'].startswith(
            datetime.datetime.now().strftime('%Y-%m-%d')))

    def test_history_kind_reports_age_but_not_stale(self):
        old = int(datetime.datetime.now().timestamp()) - 7200
        envelope = common_api.apply_contract(
            [{'sample_second': old, 'value': 1}], 'db:job-mem', kind='history')

        self.assertIsNone(envelope['stale'])
        self.assertGreater(envelope['data_age_seconds'], 3600)
        self.assertIsNotNone(envelope['collected_at'])

    def test_static_kind_has_unknown_freshness(self):
        envelope = common_api.apply_contract([{'cluster': 'demo'}], 'db:clusters', kind='static')

        self.assertIsNone(envelope['stale'])
        self.assertIsNone(envelope['collected_at'])


class BudgetCursorTests(unittest.TestCase):

    def test_oversized_row_is_compacted_instead_of_dropped(self):
        # A row whose long string can be shortened still carries its key
        # field, so it must be returned (marked) rather than omitted
        envelope = {'data': [{'hosts': 'x' * 5000}], 'total': 1, 'offset': 0}
        result = common_api.fit_budget(envelope, 1000)

        self.assertTrue(result.get('row_compacted'))
        self.assertEqual(result.get('returned'), 1)
        self.assertIsNone(result.get('next_cursor'))
        self.assertIsNone(result.get('data_omitted'))

    def test_unsalvageable_row_is_skipped_but_cursor_advances(self):
        # Nothing about this row can be compacted; it is skipped, and the
        # cursor must still move forward or the caller loops forever
        envelope = {'data': [{'v': 'y' * 5000}], 'total': 3, 'offset': 0}
        result = common_api.fit_budget(envelope, 100)

        self.assertTrue(result.get('data_omitted'))
        self.assertEqual(result.get('returned'), 0)
        self.assertEqual(result.get('skipped_rows'), 1)
        self.assertEqual(common_api.decode_cursor(result.get('next_cursor')), 1)

    def test_bulk_list_is_sampled_so_page_completes(self):
        # The license feature case: one huge user list must not swallow the
        # whole page, and its size must stay visible
        rows = [{'feature': 'Xcelium', 'users': ['u%d' % i for i in range(4000)]},
                {'feature': 'PrimeTime', 'users': ['u%d' % i for i in range(3)]}]

        envelope = common_api.apply_contract(
            rows, 'db:license', budget_bytes=20000, compact=True, kind='sampled')

        self.assertEqual(envelope['returned'], 1)
        self.assertTrue(envelope['row_compacted'])
        self.assertEqual(envelope['compacted_fields'], ['users'])

        first = envelope['data'][0]
        self.assertEqual(first['users_total'], 4000)
        self.assertTrue(first['users_truncated'])
        self.assertLess(len(first['users']), 4000)
        self.assertLessEqual(envelope['data'][0]['users'][0], 'u3')
        self.assertEqual(common_api.decode_cursor(envelope['next_cursor']), 1)

    def test_every_row_survives_a_budget_paginated_full_scan(self):
        # End-to-end guarantee behind the fix: accumulating every page must
        # recover the complete row set even with oversized rows mixed in
        rows = [{'feature': 'F%d' % index,
                 'users': ['u%d' % j for j in range(3000 if index % 7 == 0 else 2)]}
                for index in range(40)]

        seen = set()
        cursor = ''

        while True:
            envelope = common_api.apply_contract(
                rows, 'db:license', cursor=cursor, budget_bytes=20000,
                compact=True, kind='sampled')

            for row in envelope.get('data') or []:
                seen.add(row['feature'])

            cursor = envelope.get('next_cursor') or ''

            if not cursor:
                break

        self.assertEqual(len(seen), len(rows))


class MultiListSummaryTests(unittest.TestCase):
    """Every table-like list of a payload must be summarized."""

    def test_every_list_is_summarized(self):
        payload = {
            'cluster': 'c1',
            'hosts': [{'host': 'h1', 'ut': 10}, {'host': 'h2', 'ut': 20}],
            'queues': [{'queue': 'q1', 'run': 5}, {'queue': 'q2', 'run': 7}],
        }

        envelope = common_api.apply_contract(payload, 'cluster-summary',
                                             kind='sampled', summary=True)
        data = envelope['data']

        self.assertEqual(data['cluster'], 'c1')
        self.assertEqual(data['hosts']['row_count'], 2)
        self.assertEqual(data['queues']['row_count'], 2)

    def test_single_list_payload_keeps_flat_summary(self):
        payload = {'sort_by': 'RUN', 'users': [{'user': 'u1', 'run': 3}]}

        envelope = common_api.apply_contract(payload, 'users', kind='live', summary=True)
        data = envelope['data']

        self.assertEqual(data['row_count'], 1)


class FreshnessWithFieldsTests(unittest.TestCase):
    """F1018: --fields must not drop the freshness metadata."""

    def test_fields_keep_stale(self):
        payload = [{'host': 'h1', 'ut': 50, 'sample_second': int(time.time()) - 7200}]

        envelope = common_api.apply_contract(payload, 'host-util', kind='sampled', fields='ut')

        self.assertTrue(envelope['stale'])


class IdleFactorUnitTests(unittest.TestCase):
    """F1009: idle_factor is a 0~1 ratio, not a percent."""

    def test_idle_factor_gets_ratio_unit(self):
        payload = [{'host': 'h1', 'ut': 10, 'idle_factor': 0.9}]

        envelope = common_api.apply_contract(payload, 'jobs', kind='live')

        self.assertEqual(envelope['units'].get('idle_factor'), 'ratio')


class HistoricalFreshnessTests(unittest.TestCase):
    """F9730: history rows carry no sample_* columns; fall back to job times."""

    def test_history_falls_back_to_finished_time(self):
        payload = [{'job': '1', 'finished_time': '2026-11-15 10:00:00',
                    'submitted_time': '2026-11-15 09:00:00'}]

        collected_at, _age, stale = common_api.compute_freshness(payload, 'history')

        self.assertIsNotNone(collected_at)
        self.assertIsNone(stale)

    def test_static_still_returns_null(self):
        payload = [{'job': '1', 'finished_time': '2026-11-15 10:00:00'}]

        self.assertEqual(common_api.compute_freshness(payload, 'static'),
                         (None, None, None))

    def test_history_uses_finished_date_when_no_time_column(self):
        """db user / db efficiency / db wait-time rows only carry finished_date."""
        payload = [{'job': '1', 'finished_date': '20261121', 'cpu_time': 0.0}]

        collected_at, _age, stale = common_api.compute_freshness(payload, 'history')

        self.assertIsNotNone(collected_at)
        self.assertTrue(collected_at.startswith('2026-11-21'))
        self.assertIsNone(stale)

    def test_history_finished_date_beats_older_submitted_time(self):
        """db wait-time 'slowest' rows submit days before they finish; the
        finished date must win or freshness reports the submission date."""
        payload = [{'job': '1',
                    'submitted_time': 'Wed Nov 11 07:31:23',
                    'started_time': 'Sat Nov 21 09:56:26',
                    'finished_date': '20261121'}]

        collected_at, _age, _stale = common_api.compute_freshness(payload, 'history')

        self.assertTrue(collected_at.startswith('2026-11-21'))

    def test_history_falls_back_to_top_level_date_range(self):
        """db commands rows merge several days and carry no timestamp of their
        own; its top-level date_range is the only thing that can date it."""
        payload = {'cluster': 'C1', 'days': 1, 'date_range': ['20261115', '20261121'],
                   'commands': [{'command': 'vm_remote_job2', 'jobs': 128347}]}

        collected_at, _age, stale = common_api.compute_freshness(payload, 'history')

        self.assertTrue(collected_at.startswith('2026-11-21'))
        self.assertIsNone(stale)

    def test_history_without_any_date_still_returns_null(self):
        payload = {'commands': [{'command': 'x', 'jobs': 1}], 'date_range': []}

        self.assertEqual(common_api.compute_freshness(payload, 'history'),
                         (None, None, None))


class ClusterSummaryMemUnitTests(unittest.TestCase):
    """F9729: cluster-summary's per-host mem is a percentage, not MB."""

    def test_mem_unit_is_percent(self):
        payload = {'hosts': [{'name': 'h1', 'mem': 2.9}]}

        envelope = common_api.apply_contract(payload, 'cluster-summary', kind='live')

        self.assertEqual(envelope['units'].get('mem'), 'percent')


class MultiListPaginationTests(unittest.TestCase):
    """多列表 payload 的分页必须覆盖每一个表状列表，不能只截第一个。

    cluster-summary 类 payload 带多个列表（hosts/queues/pending_reasons/
    active_users）；旧实现只分页第一个 ROW_KEYS 命中，其余列表每页全量
    重复且 page 元数据只描述一个列表，翻页消费方按 total 去重会统计翻倍。
    """

    def _payload(self):
        return {
            'cluster': 'demo',
            'hosts': [{'host': 'h%d' % i} for i in range(5)],
            'queues': [{'queue': 'q%d' % i} for i in range(3)],
            'pending_reasons': [{'reason': 'r%d' % i} for i in range(2)],
            'active_users': [{'user': 'u%d' % i} for i in range(4)],
        }

    def test_multilist_pagination_cuts_every_list(self):
        envelope = common_api.apply_contract(
            self._payload(), 'cluster-summary', limit=2, kind='live')

        data = envelope['data']

        self.assertEqual(len(data['hosts']), 2)
        self.assertEqual(len(data['queues']), 2)
        self.assertEqual(len(data['pending_reasons']), 2)
        self.assertEqual(len(data['active_users']), 2)
        self.assertEqual(envelope['paginated_keys'],
                         ['hosts', 'queues', 'pending_reasons', 'active_users'])
        self.assertEqual(envelope['total'], 5)
        self.assertTrue(envelope['truncated'])
        self.assertIsNotNone(envelope['next_cursor'])

    def test_multilist_pagination_walks_every_page(self):
        seen_hosts = []
        cursor = ''

        while True:
            envelope = common_api.apply_contract(
                self._payload(), 'cluster-summary', limit=2, cursor=cursor, kind='live')

            seen_hosts.extend(row['host'] for row in envelope['data']['hosts'])

            if not envelope['next_cursor']:
                break

            cursor = envelope['next_cursor']

        # 每页的每个列表互不重复，全页走完恰好覆盖一次（不翻倍）
        self.assertEqual(sorted(seen_hosts), ['h%d' % i for i in range(5)])

    def test_single_list_pagination_unchanged(self):
        envelope = common_api.apply_contract(
            {'jobs': [{'job_id': i} for i in range(5)]}, 'jobs', limit=2, kind='live')

        self.assertEqual(len(envelope['data']['jobs']), 2)
        self.assertEqual(envelope['total'], 5)
        self.assertNotIn('paginated_keys', envelope)


class FieldsAllMissTests(unittest.TestCase):
    """--fields 全部未命中时必须返回空对象，不能静默回退到完整 payload。

    旧实现 `(projected or payload)` 在全未命中（projected 为空 dict）时回退
    整份 payload，fields 收紧输出体积与敏感字段的语义被静默违背。
    """

    def test_flat_object_all_miss_returns_empty_object(self):
        envelope = common_api.apply_contract(
            {'tool': 'LSF', 'cluster': 'demo', 'master': 'm1'},
            'cluster-info', fields='nosuch', kind='live')

        self.assertEqual(envelope['data'], {})
        self.assertEqual(envelope['missing_fields'], ['nosuch'])

    def test_flat_object_partial_hit_still_projects(self):
        envelope = common_api.apply_contract(
            {'tool': 'LSF', 'cluster': 'demo', 'master': 'm1'},
            'cluster-info', fields='cluster,nosuch', kind='live')

        self.assertEqual(envelope['data'], {'cluster': 'demo'})
        self.assertEqual(envelope['missing_fields'], ['nosuch'])

    def test_all_miss_empty_object_is_not_error(self):
        # 全未命中返回空对象是合法契约（missing_fields 说明原因），不是 error
        envelope = common_api.apply_contract(
            {'tool': 'LSF'}, 'cluster-info', fields='nosuch', kind='live')

        self.assertTrue(envelope['ok'])


class MultiListReturnedTests(unittest.TestCase):
    """多列表分页的 returned 必须等于本页实际切出的行数。

    旧实现用 end - offset：末页不满时高报，offset 越过 total 时为负数，
    与单列表路径的 len(page) 语义不一致，按 returned 累计进度的消费方会算错。
    """

    def _payload(self):
        return {
            'hosts': [{'host': 'h%d' % i} for i in range(5)],
            'queues': [{'queue': 'q%d' % i} for i in range(3)],
        }

    def test_last_page_returned_matches_rows(self):
        envelope = common_api.apply_contract(
            self._payload(), 'cluster-summary', limit=2,
            cursor=common_api.encode_cursor(4), kind='live')

        # offset=4、total=5：实际只切出 1 行，returned 不能报 2
        self.assertEqual(len(envelope['data']['hosts']), 1)
        self.assertEqual(envelope['returned'], 1)

    def test_offset_past_total_returned_not_negative(self):
        envelope = common_api.apply_contract(
            self._payload(), 'cluster-summary', limit=0,
            cursor=common_api.encode_cursor(99), kind='live')

        self.assertEqual(envelope['offset'], 99)
        self.assertTrue(all(envelope['data'][key] == [] for key in ('hosts', 'queues')))
        self.assertEqual(envelope['returned'], 0)


if __name__ == '__main__':
    unittest.main()
