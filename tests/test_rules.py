# -*- coding: utf-8 -*-
################################
# File Name   : test_rules.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Tests for the evidence-based diagnosis rules engine and
#               counterfactual.
################################

import copy
import os
import tempfile
import unittest

from common import common_counterfactual
from common import common_rules

RULE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config', 'lsf', 'pend.yaml')
SLOW_RULE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config', 'lsf', 'slow.yaml')
FAIL_RULE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config', 'lsf', 'fail.yaml')

# Fixed facts snapshots: each case carries the expected rule id. Changing a
# rule must keep these green — that is what makes diagnosis "regressable".
# Reason texts mirror the cluster's REAL bjobs -p wording (snapshot
# 2026-11-09: 45% queue JOBS limit, 42% queue resource limit, 13% new job,
# <1% user limit / host limit / no suitable hosts, 0% license).
CASES = [
    {'name': 'queue_closed', 'expected': 'PEND_QUEUE_CLOSED',
     'facts': {'job_status': 'PEND', 'job_queue': 'closed_q', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': '',
               'queue_status': 'Closed:Inactive', 'queue_max': 100, 'queue_run': 0,
               'queue_pend': 5, 'queue_njobs': 5}},
    {'name': 'queue_jobs_limit', 'expected': 'PEND_QUEUE_JOBS_LIMIT',
     'facts': {'job_status': 'PEND', 'job_queue': 'adamf_regression', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': 'JOBS limit defined for the queue has been reached (10);',
               'queue_status': 'Open:Active', 'queue_max': 500, 'queue_run': 10,
               'queue_pend': 12, 'queue_njobs': 22}},
    {'name': 'queue_resource_limit', 'expected': 'PEND_QUEUE_RESOURCE_LIMIT',
     'facts': {'job_status': 'PEND', 'job_queue': 'adamf_regression', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': 'Resource limit defined on queue has been reached (Resource: slots, Queue: q, Limit Name: q, Limit Value: 10);',
               'queue_status': 'Open:Active', 'queue_max': 500, 'queue_run': 10,
               'queue_pend': 3, 'queue_njobs': 13}},
    {'name': 'user_jobs_limit', 'expected': 'PEND_USER_JOBS_LIMIT',
     'facts': {'job_status': 'PEND', 'job_queue': 'normal', 'job_user': 'bob',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': 'JOBS limit defined for the user or user group has been reached (100);',
               'queue_status': 'Open:Active', 'queue_max': 100, 'queue_run': 10,
               'queue_pend': 2, 'queue_njobs': 12}},
    {'name': 'host_resource_limit', 'expected': 'PEND_HOST_RESOURCE_LIMIT',
     'facts': {'job_status': 'PEND', 'job_queue': 'adas_sp', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 3792, 'job_age_seconds': 500,
               'pending_reasons': 'Resource limit defined on host(s) and/or host group has been reached (Resource: slots, Limit Name: r, Limit Value: 0): 1 host;',
               'queue_status': 'Open:Active', 'queue_max': 100, 'queue_run': 50,
               'queue_pend': 1, 'queue_njobs': 51}},
    {'name': 'no_suitable_hosts', 'expected': 'PEND_NO_SUITABLE_HOSTS',
     'facts': {'job_status': 'PEND', 'job_queue': 'interactive', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 2048, 'job_age_seconds': 500,
               'pending_reasons': 'There are no suitable hosts for the job;',
               'queue_status': 'Open:Active', 'queue_max': 100, 'queue_run': 10,
               'queue_pend': 2, 'queue_njobs': 12}},
    {'name': 'new_job_waiting', 'expected': 'PEND_NEW_JOB_WAITING',
     'facts': {'job_status': 'PEND', 'job_queue': 'normal', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 30,
               'pending_reasons': 'New job is waiting for scheduling;',
               'queue_status': 'Open:Active', 'queue_max': 100, 'queue_run': 10,
               'queue_pend': 1, 'queue_njobs': 11}},
    {'name': 'dependency', 'expected': 'PEND_DEPENDENCY',
     'facts': {'job_status': 'PEND', 'job_queue': 'normal', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': 'Job dependency condition not satisfied;',
               'queue_status': 'Open:Active', 'queue_max': 100, 'queue_run': 10,
               'queue_pend': 2, 'queue_njobs': 12}},
    {'name': 'queue_jobs_limit_variant', 'expected': 'PEND_QUEUE_JOBS_LIMIT',
     'facts': {'job_status': 'PEND', 'job_queue': 'adamf_regression', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': 'JOBS limit defined on queue has been reached;',
               'queue_status': 'Open:Active', 'queue_max': 500, 'queue_run': 10,
               'queue_pend': 12, 'queue_njobs': 22}},
    {'name': 'queue_resource_limit_variant', 'expected': 'PEND_QUEUE_RESOURCE_LIMIT',
     'facts': {'job_status': 'PEND', 'job_queue': 'adamf_regression', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': 'Resource (slot) limit defined on queue has been reached;',
               'queue_status': 'Open:Active', 'queue_max': 500, 'queue_run': 10,
               'queue_pend': 3, 'queue_njobs': 13}},
    {'name': 'queue_slot_full_fallback', 'expected': 'PEND_QUEUE_SLOT_FULL',
     'facts': {'job_status': 'PEND', 'job_queue': 'normal', 'job_user': 'alice',
               'job_slots': 2, 'job_mem_request_mb': 1000, 'job_age_seconds': 500,
               'pending_reasons': 'Something the reason text did not classify',
               'queue_status': 'Open:Active', 'queue_max': 100, 'queue_run': 100,
               'queue_pend': 3, 'queue_njobs': 103}},
    {'name': 'no_match', 'expected': None,
     'facts': {'job_status': 'PEND', 'job_queue': 'normal', 'job_user': 'alice',
               'job_slots': 1, 'job_mem_request_mb': 1000, 'job_age_seconds': 3600,
               'pending_reasons': 'Something nobody predicted',
               'queue_status': 'Open:Active', 'queue_max': 100, 'queue_run': 10,
               'queue_pend': 1, 'queue_njobs': 11}},
]


class LoadRulesTest(unittest.TestCase):
    def test_load_and_sort(self):
        rules = common_rules.load_rules(RULE_FILE)

        self.assertGreaterEqual(len(rules), 7)
        severities = [rule['severity'] for rule in rules]
        self.assertEqual(severities, sorted(severities, key=lambda s: {'high': 0, 'medium': 1, 'low': 2}[s]))

    def test_missing_file_raises(self):
        with self.assertRaises(common_rules.RulesError):
            common_rules.load_rules('/no/such/file.yaml')


class MatchRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = common_rules.load_rules(RULE_FILE)

    def test_cases(self):
        for case in CASES:
            facts = dict(case['facts'])
            facts['_sources'] = {'job': 'bjobs -UF 1', 'queue': 'bqueues -w'}
            facts['_collected_at'] = '2026-11-09T10:00:00+08:00'
            result = common_rules.match_rules(self.rules, facts)

            if case['expected'] is None:
                self.assertFalse(result['matched'], msg=case['name'])
                self.assertIn('未匹配到已知模式', result['note'])
            else:
                self.assertTrue(result['matched'], msg=case['name'])
                self.assertEqual(result['finding']['id'], case['expected'], msg=case['name'])

    def test_evidence_carries_source_and_time(self):
        # queue_resource_limit case: its evidence includes pending_reasons,
        # whose 'pending' prefix must still resolve to a source command
        facts = dict(copy.deepcopy(CASES[2]['facts']))
        facts['_sources'] = {'job': 'bjobs -UF 123', 'queue': 'bqueues -w',
                             'pending': 'bjobs -UF 123'}
        facts['_collected_at'] = '2026-11-09T10:00:00+08:00'
        result = common_rules.match_rules(self.rules, facts)

        self.assertTrue(result['matched'])
        evidence = result['finding']['evidence']
        self.assertGreater(len(evidence), 0)

        for item in evidence:
            self.assertNotEqual(item['source'], '')
            self.assertEqual(item['collected_at'], '2026-11-09T10:00:00+08:00')

    def test_missing_file_raises(self):
        with self.assertRaises(common_rules.RulesError):
            common_rules.load_rules('/no/such/file.yaml')

    def test_non_dict_rule_entry_raises_rules_error(self):
        # A hand-edited rule file with a stray string entry must surface as
        # RulesError (which the CLI degrades on), not an AttributeError
        # traceback that breaks the JSON contract
        with tempfile.NamedTemporaryFile('w', suffix='.yaml', delete=False) as handle:
            handle.write('rules:\n  - id: OK\n    when: "1"\n    summary: s\n  - just a string\n')
            path = handle.name

        self.addCleanup(os.unlink, path)

        with self.assertRaises(common_rules.RulesError):
            common_rules.load_rules(path)

    def test_summary_renders_facts(self):
        facts = dict(CASES[2]['facts'])
        facts['_sources'] = {'job': 'bjobs -UF 1', 'queue': 'bqueues -w'}
        facts['_collected_at'] = '2026-11-09T10:00:00+08:00'
        result = common_rules.match_rules(self.rules, facts)

        self.assertIn('adamf_regression', result['finding']['summary'])
        self.assertIn('RUN=10', result['finding']['summary'])
        self.assertNotIn('{{', result['finding']['summary'])

    def test_broken_expression_is_skipped(self):
        rules = [{'id': 'BAD', 'when': 'job_slots ~', 'summary': 'never'}]
        result = common_rules.match_rules(rules, {'job_slots': 1})

        self.assertFalse(result['matched'])

    def test_unlimited_queue_max_is_skipped(self):
        # MAX '-' normalizes to None; None >= None raises inside safe_eval and
        # the slot-limit rule must be skipped rather than crash the diagnosis
        facts = {'job_status': 'PEND', 'job_queue': 'unlimit', 'pending_reasons': 'x',
                 'queue_status': 'Open:Active', 'queue_max': None, 'queue_run': 10,
                 'queue_pend': 3, 'job_age_seconds': 500, 'job_slots': 1,
                 'job_mem_request_mb': 100, 'queue_njobs': 13,
                 '_sources': {}, '_collected_at': ''}
        result = common_rules.match_rules(self.rules, facts)

        self.assertFalse(result['matched'])


SLOW_CASES = [
    {'name': 'idle_low_license_first', 'expected': 'SLOW_IDLE_LICENSE_FIRST',
     'facts': {'idle_factor': 0.08, 'cpu_time': '12.5', 'mem_mb': 100.0,
               'rusage_mem_mb': 1000, 'max_mem_mb': 300, 'started_on': 'h1',
               'started_time': 'Mon Nov  9 10:00:00', 'host_status': 'ok',
               'host_ut': 5, 'host_free_mem_mb': 800000.0}},
    {'name': 'node_cpu_busy', 'expected': 'SLOW_NODE_CPU_BUSY',
     'facts': {'idle_factor': 0.85, 'cpu_time': '3600', 'mem_mb': 500.0,
               'rusage_mem_mb': 1000, 'max_mem_mb': 600, 'started_on': 'h1',
               'started_time': 'Mon Nov  9 10:00:00', 'host_status': 'ok',
               'host_ut': 96, 'host_free_mem_mb': 800000.0}},
    {'name': 'mem_near_limit', 'expected': 'SLOW_MEM_NEAR_LIMIT',
     'facts': {'idle_factor': 0.9, 'cpu_time': '1200', 'mem_mb': 500.0,
               'rusage_mem_mb': 1000, 'max_mem_mb': 950, 'started_on': 'h1',
               'started_time': 'Mon Nov  9 10:00:00', 'host_status': 'ok',
               'host_ut': 90, 'host_free_mem_mb': 800000.0}},
    {'name': 'just_started_no_idle_factor', 'expected': 'SLOW_LOG_TRIAGE',
     'facts': {'idle_factor': None, 'cpu_time': '', 'mem_mb': 0.0,
               'rusage_mem_mb': 1000, 'max_mem_mb': 100, 'started_on': 'h1',
               'started_time': 'Mon Nov  9 10:00:00', 'host_status': 'ok',
               'host_ut': 50, 'host_free_mem_mb': 500000.0, 'job_cwd': '/w'}},
    {'name': 'triage_fallback', 'expected': 'SLOW_LOG_TRIAGE',
     'facts': {'idle_factor': 0.45, 'cpu_time': '100', 'mem_mb': 500.0,
               'rusage_mem_mb': 1000, 'max_mem_mb': 400, 'started_on': 'h1',
               'started_time': 'Mon Nov  9 10:00:00', 'host_status': 'ok',
               'host_ut': 50, 'host_free_mem_mb': 500000.0, 'job_cwd': '/w'}},
]


class SlowRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = common_rules.load_rules(SLOW_RULE_FILE)

    def test_cases(self):
        for case in SLOW_CASES:
            facts = dict(case['facts'])
            facts['_sources'] = {'job': 'bjobs -UF 1', 'host': 'lsload'}
            facts['_collected_at'] = '2026-11-09T10:00:00+08:00'
            result = common_rules.match_rules(self.rules, facts)

            if case['expected'] is None:
                self.assertFalse(result['matched'], msg=case['name'])
            else:
                self.assertTrue(result['matched'], msg=case['name'])
                self.assertEqual(result['finding']['id'], case['expected'], msg=case['name'])

    def test_thresholds_are_relative(self):
        # All thresholds in the rule file must be ratios/percentages (<=100),
        # never absolute host-specific memory values: absolute thresholds
        # break on other environments' hardware
        for rule in self.rules:
            for token in str(rule['when']).split():
                if token.replace('.', '').replace('>', '').replace('<', '').replace('=', '').isdigit():
                    number = float(token.replace('>', '').replace('<', '').replace('=', '').replace('.', ''))

                    if '.' in token:
                        number = float(token.replace('>', '').replace('<', '').replace('=', ''))

                    self.assertLessEqual(number, 100, msg=f"{rule['id']} uses absolute threshold {token}")


FAIL_CASES = [
    {'name': 'oom_confirmed_lsf', 'expected': 'FAIL_OOM_CONFIRMED',
     'facts': {'exit_code': '137', 'term_signal': 'TERM_MEMLIMIT',
               'exit_code_reason': 'SIGKILL…', 'term_signal_reason': 'LSF 因内存超限杀死…',
               'max_mem_mb': 48000.0, 'rusage_mem_mb': 50000.0,
               'cpu_time': '3600', 'finished_time': 'Mon Nov  9 10:00:00'}},
    {'name': 'oom_confirmed_ratio', 'expected': 'FAIL_OOM_CONFIRMED',
     'facts': {'exit_code': '137', 'term_signal': '',
               'exit_code_reason': 'SIGKILL…', 'term_signal_reason': '',
               'max_mem_mb': 46000.0, 'rusage_mem_mb': 50000.0,
               'cpu_time': '3600', 'finished_time': 'Mon Nov  9 10:00:00'}},
    {'name': 'oom_system_suspect', 'expected': 'FAIL_OOM_SYSTEM_SUSPECT',
     'facts': {'exit_code': '137', 'term_signal': '',
               'exit_code_reason': 'SIGKILL…', 'term_signal_reason': '',
               'max_mem_mb': 10000.0, 'rusage_mem_mb': 50000.0,
               'cpu_time': '3600', 'finished_time': 'Mon Nov  9 10:00:00'}},
    {'name': 'walltime', 'expected': 'FAIL_WALLTIME',
     'facts': {'exit_code': '152', 'term_signal': 'TERM_RUNLIMIT',
               'exit_code_reason': 'SIGXCPU…', 'term_signal_reason': '超运行时限…',
               'max_mem_mb': 1000.0, 'rusage_mem_mb': 5000.0,
               'cpu_time': '86400', 'finished_time': 'Mon Nov  9 10:00:00'}},
    # 152 is SIGXCPU: without TERM_RUNLIMIT it is a CPU-time limit, not a
    # wall-clock limit
    {'name': 'cpu_limit', 'expected': 'FAIL_CPU_LIMIT',
     'facts': {'exit_code': '152', 'term_signal': '',
               'exit_code_reason': 'SIGXCPU…', 'term_signal_reason': '',
               'max_mem_mb': 1000.0, 'rusage_mem_mb': 5000.0,
               'cpu_time': '86400', 'finished_time': 'Mon Nov  9 10:00:00'}},
    # An explicit kill is not an OOM even when memory was near the reservation
    {'name': 'owner_kill_high_mem', 'expected': 'FAIL_USER_CANCELLED',
     'facts': {'exit_code': '137', 'term_signal': 'TERM_OWNER',
               'exit_code_reason': 'SIGKILL…', 'term_signal_reason': '用户终止…',
               'max_mem_mb': 48000.0, 'rusage_mem_mb': 50000.0,
               'cpu_time': '3600', 'finished_time': 'Mon Nov  9 10:00:00'}},
    # External SIGKILL must not be reported as a confirmed OOM
    {'name': 'killed_external_high_mem', 'expected': 'FAIL_KILLED_EXTERNAL',
     'facts': {'exit_code': '137', 'term_signal': 'TERM_EXTERNAL_SIGNAL',
               'exit_code_reason': 'SIGKILL…', 'term_signal_reason': '外部信号…',
               'max_mem_mb': 48000.0, 'rusage_mem_mb': 50000.0,
               'cpu_time': '3600', 'finished_time': 'Mon Nov  9 10:00:00'}},
    {'name': 'user_cancelled', 'expected': 'FAIL_USER_CANCELLED',
     'facts': {'exit_code': '130', 'term_signal': 'TERM_OWNER',
               'exit_code_reason': 'Ctrl+C…', 'term_signal_reason': '用户终止…',
               'max_mem_mb': 100.0, 'rusage_mem_mb': 1000.0,
               'cpu_time': '10', 'finished_time': 'Mon Nov  9 10:00:00'}},
    {'name': 'no_match', 'expected': None,
     'facts': {'exit_code': '2', 'term_signal': '',
               'exit_code_reason': 'shell 命令误用…', 'term_signal_reason': '',
               'max_mem_mb': 500.0, 'rusage_mem_mb': 1000.0,
               'cpu_time': '5', 'finished_time': 'Mon Nov  9 10:00:00'}},
]


class FailRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = common_rules.load_rules(FAIL_RULE_FILE)

    def test_cases(self):
        for case in FAIL_CASES:
            facts = dict(case['facts'])
            facts['_sources'] = {'job': 'bjobs -UF 1', 'exit': 'exit_code.yaml', 'term': 'term_signal.yaml'}
            facts['_collected_at'] = '2026-11-09T10:00:00+08:00'
            result = common_rules.match_rules(self.rules, facts)

            if case['expected'] is None:
                self.assertFalse(result['matched'], msg=case['name'])
            else:
                self.assertTrue(result['matched'], msg=case['name'])
                self.assertEqual(result['finding']['id'], case['expected'], msg=case['name'])

    def test_table_reasons_feed_evidence(self):
        # The lookup-table translations must appear as evidence facts, so
        # the consumer sees the full chain (137 -> SIGKILL table text)
        facts = dict(FAIL_CASES[0]['facts'])
        facts['_sources'] = {'job': 'bjobs -UF 1', 'exit': 'exit_code.yaml', 'term': 'term_signal.yaml'}
        facts['_collected_at'] = '2026-11-09T10:00:00+08:00'
        result = common_rules.match_rules(self.rules, facts)
        evidence = {item['fact']: item for item in result['finding']['evidence']}

        self.assertIn('exit_code_reason', evidence)
        self.assertEqual(evidence['exit_code_reason']['source'], 'exit_code.yaml')
        self.assertIn('term_signal_reason', evidence)
        self.assertEqual(evidence['term_signal_reason']['source'], 'term_signal.yaml')
        # Unregistered prefixes (max_mem_mb -> "max") fall back to the job
        # source so the evidence chain stays traceable
        self.assertIn('max_mem_mb', evidence)
        self.assertEqual(evidence['max_mem_mb']['source'], 'bjobs -UF 1')


class CounterfactualTest(unittest.TestCase):
    HOSTS = [
        {'host': 'h1', 'status': 'ok', 'free_slots': 8, 'free_mem_mb': 64000},
        {'host': 'h2', 'status': 'ok', 'free_slots': 2, 'free_mem_mb': 4000},
        {'host': 'h3', 'status': 'closed_Busy', 'free_slots': 64, 'free_mem_mb': 200000},
    ]

    def test_current_request_fits(self):
        result = common_counterfactual.evaluate({'slots': 4, 'mem_request_mb': 32000}, self.HOSTS)

        self.assertEqual(result['result'], 'yes')
        self.assertEqual(result['reason'], '1 台候选主机当前可满足（slot>=4，mem>=32000MB）')

    def test_no_fit_but_slot_reduction_helps(self):
        # h1 has plenty of memory but only 3 free slots: 4 slots does not
        # fit anywhere, 1 slot does — the classic "can I just use fewer slots"
        hosts = [{'host': 'h1', 'status': 'ok', 'free_slots': 3, 'free_mem_mb': 64000},
                 {'host': 'h2', 'status': 'ok', 'free_slots': 1, 'free_mem_mb': 4000}]
        result = common_counterfactual.evaluate({'slots': 4, 'mem_request_mb': 3000}, hosts)

        self.assertEqual(result['result'], 'no')
        changes = {item['change']: item['result'] for item in result['tested']}
        self.assertEqual(changes['slots 4 -> 1'], 'yes')

    def test_mem_reduction_alternatives(self):
        # Slots fit but memory does not: halving/quartering the reservation
        # flips the answer
        hosts = [{'host': 'h1', 'status': 'ok', 'free_slots': 8, 'free_mem_mb': 64000}]
        result = common_counterfactual.evaluate({'slots': 2, 'mem_request_mb': 70000}, hosts)

        self.assertEqual(result['result'], 'no')
        changes = {item['change']: item['result'] for item in result['tested']}
        self.assertEqual(changes['mem 70000 MB -> 35000 MB'], 'yes')
        self.assertEqual(changes['mem 70000 MB -> 17500 MB'], 'yes')

    def test_empty_hosts_is_unknown(self):
        result = common_counterfactual.evaluate({'slots': 2, 'mem_request_mb': 100}, [])

        self.assertEqual(result['result'], 'unknown')
        self.assertIn('未获取到候选主机数据', result['reason'])

    def test_unparseable_request_is_unknown(self):
        result = common_counterfactual.evaluate({'slots': None, 'mem_request_mb': None}, self.HOSTS)

        self.assertEqual(result['result'], 'unknown')

    def test_missing_host_facts_are_not_matched(self):
        hosts = [{'host': 'h1', 'status': 'ok', 'free_slots': None, 'free_mem_mb': None}]
        result = common_counterfactual.evaluate({'slots': 1, 'mem_request_mb': 100}, hosts)

        self.assertEqual(result['result'], 'no')

    def test_slots_ok_but_memory_data_missing_is_unknown(self):
        # lsload failed: bhosts still reports slots, but no host has memory data.
        # Answering "0 hosts fit (mem>=X)" would claim memory was checked.
        hosts = [{'host': 'h1', 'status': 'ok', 'free_slots': 64, 'free_mem_mb': None},
                 {'host': 'h2', 'status': 'ok', 'free_slots': 32, 'free_mem_mb': None}]
        result = common_counterfactual.evaluate({'slots': 8, 'mem_request_mb': 10240}, hosts)

        self.assertEqual(result['result'], 'unknown')
        self.assertIn('内存数据缺失', result['reason'])

        # The alternatives must not contradict the main verdict by reporting a
        # definitive "no" for the same missing-data reason.
        for tested in result['tested']:
            self.assertEqual(tested['result'], 'unknown', tested['change'])

    def test_memory_shortage_stays_no(self):
        # Memory data present but insufficient: a real "no", not "unknown".
        hosts = [{'host': 'h1', 'status': 'ok', 'free_slots': 64, 'free_mem_mb': 1024}]
        result = common_counterfactual.evaluate({'slots': 8, 'mem_request_mb': 10240}, hosts)

        self.assertEqual(result['result'], 'no')

    def test_partial_memory_data_stays_no(self):
        # At least one host reports real (insufficient) memory: a grounded "no".
        hosts = [{'host': 'h1', 'status': 'ok', 'free_slots': 64, 'free_mem_mb': None},
                 {'host': 'h2', 'status': 'ok', 'free_slots': 64, 'free_mem_mb': 1024}]
        result = common_counterfactual.evaluate({'slots': 8, 'mem_request_mb': 10240}, hosts)

        self.assertEqual(result['result'], 'no')

    def test_alternative_without_slot_fit_stays_no(self):
        # The unknown downgrade for an alternative requires slot-fit hosts whose
        # memory is unknown. Here no host can slot-fit even the lowered slot
        # count, so every alternative must stay a plain "no" — the memory-only
        # alternatives never get slot-fit hosts to be uncertain about.
        hosts = [{'host': 'h1', 'status': 'ok', 'free_slots': 0, 'free_mem_mb': None}]
        result = common_counterfactual.evaluate({'slots': 8, 'mem_request_mb': 10240}, hosts)

        self.assertEqual(result['result'], 'no')

        for tested in result['tested']:
            self.assertEqual(tested['result'], 'no', tested['change'])

    def test_select_constraint_downgrades_to_maybe(self):
        # slot/mem alone would fit, but select[cs] cannot be checked here —
        # a plain "yes" would be over-confident when select is the blocker
        result = common_counterfactual.evaluate(
            {'slots': 1, 'mem_request_mb': 1000, 'select': 'select[cs]'}, self.HOSTS)

        self.assertEqual(result['result'], 'maybe')
        self.assertIn('select[cs]', result['caveat'])

    def test_select_constraint_keeps_no_as_no(self):
        result = common_counterfactual.evaluate(
            {'slots': 64, 'mem_request_mb': 1000, 'select': 'select[cs]'}, self.HOSTS)

        self.assertEqual(result['result'], 'no')
        self.assertIn('caveat', result)

    def test_unfiltered_yes_downgrades_to_maybe(self):
        # Without a queue/specified-host filter the host list may contain
        # hosts this job cannot use, so "yes" is not proof
        result = common_counterfactual.evaluate(
            {'slots': 1, 'mem_request_mb': 1000}, self.HOSTS, filtered=False)

        self.assertEqual(result['result'], 'maybe')
        self.assertIn('未能按队列成员/指定主机过滤', result['caveat'])

    def test_unfiltered_alternatives_downgrade(self):
        result = common_counterfactual.evaluate(
            {'slots': 4, 'mem_request_mb': 1000}, self.HOSTS, filtered=False)
        changes = {item['change']: item['result'] for item in result['tested']}

        self.assertEqual(changes['slots 4 -> 1'], 'maybe')

    def test_filtered_scope_reaches_assumption(self):
        result = common_counterfactual.evaluate(
            {'slots': 1, 'mem_request_mb': 1000}, self.HOSTS,
            scope='队列 normal 的成员主机', filtered=True)

        self.assertEqual(result['result'], 'yes')
        self.assertIn('队列 normal 的成员主机', result['assumption'])


class CounterfactualScopeTest(unittest.TestCase):
    def test_split_host_spec(self):
        self.assertEqual(common_counterfactual.split_host_spec('2*h1:h2'), {'h1', 'h2'})
        self.assertEqual(common_counterfactual.split_host_spec(''), set())

    def test_specified_hosts_win(self):
        (allowed, scope, filtered) = common_counterfactual.resolve_scope('h1:h2', 'normal', ['h3'])

        self.assertEqual(allowed, {'h1', 'h2'})
        self.assertEqual(scope, '作业指定的主机')
        self.assertTrue(filtered)

    def test_queue_members_are_used(self):
        (allowed, scope, filtered) = common_counterfactual.resolve_scope('', 'normal', ['h1', 'h2'])

        self.assertEqual(allowed, {'h1', 'h2'})
        self.assertIn('normal', scope)
        self.assertTrue(filtered)

    def test_unresolvable_scope_falls_back(self):
        (allowed, scope, filtered) = common_counterfactual.resolve_scope('', 'normal', [])

        self.assertIsNone(allowed)
        self.assertIn('未按队列/指定主机过滤', scope)
        self.assertFalse(filtered)

    def test_specified_host_group_falls_back_to_queue(self):
        # 'flow' is a host group, not a host: filtering it against the host
        # list would leave an empty candidate set and a misleading reason
        (allowed, scope, filtered) = common_counterfactual.resolve_scope(
            'flow', 'cad', ['h1', 'h2'], known_hosts={'h1', 'h2'})

        self.assertEqual(allowed, {'h1', 'h2'})
        self.assertIn('cad', scope)
        self.assertTrue(filtered)

    def test_specified_real_hosts_are_intersected(self):
        (allowed, _, filtered) = common_counterfactual.resolve_scope(
            'h1:h3', 'cad', ['h2'], known_hosts={'h1', 'h2'})

        self.assertEqual(allowed, {'h1'})
        self.assertTrue(filtered)


class RulesLoadTests(unittest.TestCase):

    def _write(self, content):
        handle = tempfile.NamedTemporaryFile('wb', suffix='.yaml', delete=False)
        handle.write(content)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_top_level_list_raises_rules_error(self):
        path = self._write(b'- id: r1\n  when: "x"\n  summary: s\n')

        with self.assertRaises(common_rules.RulesError):
            common_rules.load_rules(path)

    def test_non_utf8_file_raises_rules_error(self):
        path = self._write(b'\xff\xfe\x00invalid')

        with self.assertRaises(common_rules.RulesError):
            common_rules.load_rules(path)


class CounterfactualCaveatTests(unittest.TestCase):
    """F992/F995: select / span constraints must add caveats, including alternatives."""

    HOSTS = [{'host': 'h1', 'status': 'ok', 'free_slots': 8, 'free_mem_mb': 64000}]

    def test_select_caveat_reaches_alternatives(self):
        result = common_counterfactual.evaluate(
            {'slots': 4, 'mem_request_mb': None, 'select': 'select[cs]'},
            self.HOSTS, scope='测试', filtered=True)

        self.assertEqual(result['result'], 'maybe')
        self.assertIn('select[cs]', result.get('caveat', ''))

        for tested in result['tested']:
            self.assertIn('caveat', tested)

    def test_span_caveat(self):
        result = common_counterfactual.evaluate(
            {'slots': 4, 'mem_request_mb': None, 'span_hosts': 4},
            self.HOSTS, scope='测试', filtered=True)

        self.assertIn('span', result.get('caveat', ''))


if __name__ == '__main__':
    unittest.main()
