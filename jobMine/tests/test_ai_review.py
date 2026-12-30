# -*- coding: utf-8 -*-
################################
# File Name   : test_ai_review.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Unit tests for AI-assisted tune review (no network calls):
#               sanitization, decision validation, pattern breadth gates.
################################

import json
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

JOBMINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, JOBMINE_ROOT)

from engine import ai_review, storage  # noqa: E402


class AiReviewTests(unittest.TestCase):
    def test_sanitize_sample_masks_users(self):
        text = '/work/proj/x/users/alice/run.sh -seed 1'
        result = ai_review.sanitize_sample(text)
        self.assertIn('/users/<user>/', result)
        self.assertNotIn('alice', result)

    def test_sanitize_sample_masks_known_user_outside_users_dir(self):
        # Site layout such as /ic/data/usr/<u> or /scratch/<u> is not covered by
        # the /users/ pattern; a known username must still be masked.
        users = {'shice', 'bowen.cui'}
        result = ai_review.sanitize_sample(
            'cd /ic/data/usr/shice/scs_bist && run', users)
        self.assertNotIn('shice', result)
        self.assertIn('/<user>/', result)

    def test_sanitize_sample_leaves_unknown_dirs(self):
        users = {'shice'}
        result = ai_review.sanitize_sample('/usr/bin/src/lib/run.sh', users)
        self.assertEqual(result, '/usr/bin/src/lib/run.sh')

    def test_sanitize_sample_masks_bare_and_edge_tokens(self):
        # Scope values/prefixes are bare directory names with no slashes; and a
        # username can end a path, start a relative path, or be a CLI argument.
        users = {'shice'}

        for text in ('shice', '/scratch/shice', 'shice/x', '--user shice'):
            self.assertNotIn('shice', ai_review.sanitize_sample(text, users), text)

    def test_sanitize_sample_does_not_split_usernames(self):
        # A token containing a username as a substring must not be mangled.
        users = {'shice'}
        result = ai_review.sanitize_sample('/proj/shice_dut/run.sh', users)
        self.assertIn('shice_dut', result)

    def test_sanitize_sample_masks_username_with_file_suffix(self):
        # A username glued to a file extension or a date-stamped script name is
        # still a username leak; the suffix starts with a non-letter so it
        # cannot be the "shice_dut" sibling-directory case.
        users = {'syven.wang'}
        cases = {
            'syven.wang.log': 'syven.wang',
            'build_syven.wang_20261101.sh': 'syven.wang',
            '/scratch/x/syven.wang.bak': 'syven.wang',
        }

        for text, leak in cases.items():
            self.assertNotIn(leak, ai_review.sanitize_sample(text, users), text)

    def test_sanitize_sample_keeps_sibling_dir_with_letter_suffix(self):
        # "shice_dut" is a different directory, not username "shice" plus junk.
        users = {'shice'}
        self.assertIn('shice_dut', ai_review.sanitize_sample('/proj/shice_dut/run.sh', users))

    def test_sanitize_sample_skips_alpha_prefixed_identifier(self):
        # A username that is merely the head of a longer identifier must stay
        # untouched; the prefix-side isalpha guard is the only thing doing it.
        users = {'syven.wang'}
        self.assertEqual(ai_review.sanitize_sample('xsyven.wang.log', users), 'xsyven.wang.log')

    def test_sanitize_sample_skips_alpha_suffixed_identifier(self):
        # Mirror case: a username followed by more letters is a longer word
        # (bqueues, rootfs), not a username with a glued file extension.
        for text in ('bqueues', 'rootfs', 'linker.log'):
            self.assertEqual(ai_review.sanitize_sample(text, {'bq', 'roo', 'li'}), text, text)

    def test_sanitize_sample_nested_username_masks_longest_first(self):
        # 'syven.wang' contains 'wang'; the longer name must win regardless of
        # set iteration order, else the output depends on PYTHONHASHSEED.
        self.assertEqual(ai_review.sanitize_sample('syven.wang.log', {'wang', 'syven.wang'}),
                         '<user>.log')

    def test_sanitize_sample_masks_dot_prefixed_extension(self):
        # A file-derived extension can look like '.<surname>'; keep the dot but
        # mask the name.
        users = {'wang'}
        self.assertEqual(ai_review.sanitize_sample('.wang', users), '.<user>')

    def test_evidence_items_sanitizes_patterns(self):
        # The pattern/prefix/values fields must also pass through sanitize, not
        # only samples: a scope value equal to a bare username must be masked.
        users = {'shice'}
        report = {
            'generated_patterns_review': [{'pattern': '^shice$', 'samples': ['shice']}],
            'scope_candidates': [{'pattern': '/(shice)(?:/|$)', 'prefix': 'shice',
                                  'values': ['shice'], 'samples': ['shice']}],
        }
        items = ai_review.evidence_items(report, users=users)
        self.assertNotIn('shice', json.dumps(items))

    def test_sanitize_value_recurses(self):
        users = {'shice'}
        payload = {'a': ['/x/shice/y'], 'b': {'c': '/y/shice/z'}, 'n': 3}
        result = ai_review.sanitize_value(payload, users)
        self.assertNotIn('shice', json.dumps(result))
        self.assertEqual(result['n'], 3)

    def test_evidence_items_sanitizes_all_fields(self):
        users = {'shice'}
        report = {
            'review': [{'command': '/ic/data/usr/shice/run', 'jobs': 1, 'users': 1,
                        'suggestion': 'see /usr/shice/log',
                        'signals': {'ref': '/ic/data/usr/shice/x'},
                        'samples': ['/ic/data/usr/shice/run.sh']}],
        }
        items = ai_review.evidence_items(report, users=users)
        self.assertNotIn('shice', json.dumps(items))

    def test_evidence_items_categories_and_ids(self):
        report = {
            'review': [{'command': 'foo', 'jobs': 10, 'users': 2, 'suggestion': 'noise?',
                        'samples': ['/x/users/alice/run.sh']}],
            'generated_patterns_review': [{'pattern': '^job_\\d+\\.sh$', 'variants': 30,
                                           'jobs': 30, 'samples': ['job_1.sh']}],
            'scope_candidates': [{'pattern': '/(tb_[a-z]+)', 'prefix': 'tb_',
                                  'values': 3, 'users': 2, 'jobs': 50, 'samples': ['tb_a']}],
            'wrapper_candidates': [{'command': 'run', 'jobs': 10, 'users': 2,
                                    'payload_tools': {'vcs': 10}, 'samples': ['./run -x']}],
            'parser_needed': {'.sp': 100},
        }
        items = ai_review.evidence_items(report)
        self.assertEqual({item['category'] for item in items},
                         {'command', 'generated_pattern', 'scope', 'wrapper', 'parser'})
        self.assertEqual(len({item['id'] for item in items}), len(items))
        self.assertEqual(items[0]['samples'][0].find('alice'), -1)

    def test_validate_review_accepts_matching_pattern(self):
        evidence = {'items': [{'id': 'pattern:0', 'category': 'generated_pattern',
                               'pattern': '^job_\\d+\\.sh$', 'samples': ['job_1.sh']}]}
        review = {'decisions': [{'id': 'pattern:0', 'category': 'generated_pattern',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'pattern': '^job_\\d+\\.sh$'},
                                 'evidence_refs': ['pattern:0']}]}
        valid, rejected = ai_review.validate_review(evidence, review)
        self.assertEqual(len(valid), 1)
        self.assertEqual(rejected, [])

    def test_validate_review_rejects_unknown_id_and_bad_pattern(self):
        evidence = {'items': [{'id': 'pattern:0', 'category': 'generated_pattern',
                               'pattern': '^job_\\d+\\.sh$', 'samples': ['job_1.sh']}]}
        review = {'decisions': [
            {'id': 'missing', 'category': 'generated_pattern', 'decision': 'accept',
             'confidence': 0.9, 'proposal': {'pattern': 'x'}},
            {'id': 'pattern:0', 'category': 'generated_pattern', 'decision': 'accept',
             'confidence': 0.9, 'proposal': {'pattern': '^nope$'}},
        ]}
        valid, rejected = ai_review.validate_review(evidence, review)
        self.assertEqual(valid, [])
        self.assertEqual(len(rejected), 2)

    def test_validate_review_rejects_non_dict_proposal(self):
        """F21080: a malformed proposal (string/list) must reject that one
        decision, not raise AttributeError and discard every valid one."""
        evidence = {'items': [{'id': 'pattern:0', 'category': 'generated_pattern',
                               'pattern': '^job_\\d+\\.sh$', 'samples': ['job_1.sh']}]}
        review = {'decisions': [
            {'id': 'pattern:0', 'category': 'generated_pattern', 'decision': 'accept',
             'confidence': 0.95, 'proposal': 'vcs dv'},
            {'id': 'pattern:0', 'category': 'generated_pattern', 'decision': 'accept',
             'confidence': 0.9, 'proposal': ['vcs', 'dv']},
        ]}
        valid, rejected = ai_review.validate_review(evidence, review)
        self.assertEqual(valid, [])
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all(item['reason'] == 'invalid proposal' for item in rejected))

    def test_validate_review_rejects_non_dict_decision(self):
        """F41718: a non-dict element in decisions must reject that one item,
        not raise AttributeError and discard the valid ones around it."""
        evidence = {'items': [{'id': 'pattern:0', 'category': 'generated_pattern',
                               'pattern': '^job_\\d+\\.sh$', 'samples': ['job_1.sh']}]}
        review = {'decisions': [
            None,
            'accept',
            {'id': 'pattern:0', 'category': 'generated_pattern', 'decision': 'accept',
             'confidence': 0.95, 'proposal': {'pattern': '^job_\\d+\\.sh$'}},
        ]}
        valid, rejected = ai_review.validate_review(evidence, review)
        self.assertEqual(len(valid), 1)
        self.assertEqual(valid[0]['id'], 'pattern:0')
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all(item['reason'] == 'invalid decision shape' for item in rejected))

    def test_apply_review_dry_run_and_apply(self):
        root = tempfile.mkdtemp(prefix='jm_review_')
        base = storage.store_dir(root, 'C1')
        os.makedirs(base, exist_ok=True)
        auto_path = os.path.join(base, 'profile_auto.json')

        with open(auto_path, 'w', encoding='utf-8') as handle:
            json.dump({'stage_tools': {}}, handle)

        review = {'decisions': [{'id': 'p', 'category': 'generated_pattern',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'pattern': '^job_\\d+\\.sh$'}}]}
        dry = ai_review.apply_review(root, 'C1', review, dry_run=True)
        self.assertEqual(len(dry['applied']), 1)

        with open(auto_path, encoding='utf-8') as handle:
            self.assertNotIn('generated_head_patterns', json.load(handle))

        applied = ai_review.apply_review(root, 'C1', review, dry_run=False)
        self.assertEqual(len(applied['applied']), 1)
        self.assertTrue(os.path.isfile(applied['backup']))

        with open(auto_path, encoding='utf-8') as handle:
            data = json.load(handle)

        self.assertIn('^job_\\d+\\.sh$', data['generated_head_patterns'])

        shutil.rmtree(root)

    def test_apply_review_corrupt_auto_does_not_report_applied(self):
        # profile_auto.json exists but cannot be parsed: the write is skipped,
        # so the record must not claim the decisions were applied (F21200).
        root = tempfile.mkdtemp(prefix='jm_review_')
        base = storage.store_dir(root, 'C1')
        os.makedirs(base, exist_ok=True)
        auto_path = os.path.join(base, 'profile_auto.json')

        with open(auto_path, 'w', encoding='utf-8') as handle:
            handle.write('{bad json')

        review = {'decisions': [{'id': 'p', 'category': 'generated_pattern',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'pattern': '^job_\\d+\\.sh$'}}]}
        record = ai_review.apply_review(root, 'C1', review, dry_run=False)

        self.assertEqual(record.get('applied'), [])
        self.assertEqual(record.get('skipped'), 'profile_auto_unreadable')
        self.assertEqual(len(record.get('blocked', [])), 1)

        with open(auto_path, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '{bad json')

        shutil.rmtree(root)

    def test_endpoint_url_normalizes_version(self):
        self.assertEqual(ai_review.endpoint_url('https://host', 'gpt-4o'),
                         'https://host/v1/chat/completions')
        self.assertEqual(ai_review.endpoint_url('https://host/v1', 'gpt-4o'),
                         'https://host/v1/chat/completions')
        self.assertEqual(ai_review.endpoint_url('https://host/v1/chat/completions', 'gpt-4o'),
                         'https://host/v1/chat/completions')
        self.assertEqual(ai_review.endpoint_url('https://host', 'claude-3'),
                         'https://host/v1/messages')
        self.assertEqual(ai_review.endpoint_url('https://host/v1', 'claude-3'),
                         'https://host/v1/messages')
        self.assertEqual(ai_review.endpoint_url('https://host/v1/messages', 'claude-3'),
                         'https://host/v1/messages')

    def test_run_review_skips_without_ai_config(self):
        config = SimpleNamespace(ai_review=True)

        with mock.patch.object(ai_review, 'load_ai_settings', return_value=('', '', '')):
            result = ai_review.run_review('/tmp', 'C', config)

        self.assertEqual(result.get('skipped'), 'AI not configured')

    def test_run_review_applies_validated_decisions(self):
        config = SimpleNamespace(ai_review=True)
        evidence = {'items': [{'id': 'review:0'}]}
        review = {'decisions': [{'id': 'review:0', 'category': 'tool_stage',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'tool': 'xrun', 'stage': 'dv'}}]}

        with mock.patch.object(ai_review, 'load_ai_settings',
                               return_value=('http://ai', 'key', 'model')), \
             mock.patch.object(ai_review, 'export_evidence', return_value=evidence), \
             mock.patch.object(ai_review, 'call_ai', return_value=(review, 'raw')), \
             mock.patch.object(ai_review, 'validate_review',
                               return_value=(review['decisions'], [])), \
             mock.patch.object(ai_review, 'apply_review',
                               return_value={'applied': [{'category': 'tool_stage'}]}) as apply_mock:
            result = ai_review.run_review('/tmp', 'C', config)

        self.assertEqual(result['decisions'], 1)
        self.assertEqual(result['applied'], [{'category': 'tool_stage'}])
        apply_mock.assert_called_once()

    def test_run_review_skips_unchanged_evidence(self):
        config = SimpleNamespace(ai_review=True)
        evidence = {'items': [{'id': 'review:0'}], 'evidence_hash': 'abc123'}

        with tempfile.TemporaryDirectory() as base:
            store = os.path.join(base, 'C', 'jobmine')
            os.makedirs(store)

            with open(os.path.join(store, 'ai_review_last.json'), 'w', encoding='utf-8') as handle:
                json.dump({'evidence_hash': 'abc123', 'response': '{}'}, handle)

            with mock.patch.object(ai_review, 'load_ai_settings',
                                   return_value=('http://ai', 'key', 'model')), \
                 mock.patch.object(ai_review, 'export_evidence', return_value=evidence), \
                 mock.patch.object(ai_review, 'call_ai') as call_mock, \
                 mock.patch.object(ai_review, 'apply_review') as apply_mock:
                result = ai_review.run_review(base, 'C', config)

        self.assertEqual(result.get('skipped'), 'evidence unchanged')
        call_mock.assert_not_called()
        apply_mock.assert_not_called()

    def test_run_review_does_not_lock_out_a_skipped_apply(self):
        config = SimpleNamespace(ai_review=True)
        evidence = {'items': [{'id': 'review:0'}], 'evidence_hash': 'abc123'}
        review = {'decisions': [{'id': 'review:0', 'category': 'tool_stage',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'tool': 'xrun', 'stage': 'dv'}}]}

        with tempfile.TemporaryDirectory() as base:
            os.makedirs(os.path.join(base, 'C', 'jobmine'))

            with mock.patch.object(ai_review, 'load_ai_settings',
                                   return_value=('http://ai', 'key', 'model')), \
                 mock.patch.object(ai_review, 'export_evidence', return_value=evidence), \
                 mock.patch.object(ai_review, 'call_ai', return_value=(review, 'raw')), \
                 mock.patch.object(ai_review, 'validate_review',
                                   return_value=(review['decisions'], [])), \
                 mock.patch.object(ai_review, 'apply_review',
                                   return_value={'applied': [], 'skipped': 'profile_auto_unreadable'}):
                ai_review.run_review(base, 'C', config)

            stored = ai_review.read_json(os.path.join(base, 'C', 'jobmine', 'ai_review_last.json'))
            self.assertEqual(stored.get('evidence_hash'), '')

            # The next run with the same evidence must call the model again.
            with mock.patch.object(ai_review, 'load_ai_settings',
                                   return_value=('http://ai', 'key', 'model')), \
                 mock.patch.object(ai_review, 'export_evidence', return_value=evidence), \
                 mock.patch.object(ai_review, 'call_ai', return_value=(review, 'raw')) as call_mock, \
                 mock.patch.object(ai_review, 'validate_review',
                                   return_value=(review['decisions'], [])), \
                 mock.patch.object(ai_review, 'apply_review',
                                   return_value={'applied': [], 'skipped': 'profile_auto_unreadable'}):
                ai_review.run_review(base, 'C', config)

            call_mock.assert_called_once()

    def test_run_review_never_raises(self):
        config = SimpleNamespace(ai_review=True)

        with mock.patch.object(ai_review, 'load_ai_settings',
                               return_value=('http://ai', 'key', 'model')), \
             mock.patch.object(ai_review, 'export_evidence', side_effect=RuntimeError('boom')):
            result = ai_review.run_review('/tmp', 'C', config)

        self.assertEqual(result.get('error'), 'boom')

    def test_load_ai_settings_uses_lsfmonitor_config_only(self):
        ai_config = SimpleNamespace(ai_api_base_url='http://internal', ai_api_key='key',
                                    ai_model_name='model')
        config = SimpleNamespace(ai_api_base_url='http://external', ai_api_key='',
                                 ai_model_name='external-model')

        with mock.patch('common.common_config.load_config', return_value=ai_config) as load_mock:
            self.assertEqual(ai_review.load_ai_settings(config, 'C'),
                             ('http://internal', 'key', 'model'))
            load_mock.assert_called_once_with('ai', 'C')

    def test_nan_confidence_is_rejected(self):
        evidence = {'items': [{'id': 'x', 'category': 'tool_stage',
                               'samples': ['xrun -f a.f']}]}
        review = {'decisions': [{'id': 'x', 'category': 'tool_stage',
                                 'decision': 'accept', 'confidence': 'nan',
                                 'proposal': {'tool': 'xrun', 'stage': 'dv'}}]}

        valid_list, rejected_list = ai_review.validate_review(evidence, review)

        self.assertEqual(valid_list, [])
        self.assertEqual(rejected_list[0]['reason'], 'invalid confidence')


class PatternBreadthTests(unittest.TestCase):
    """AI must not widen a generated pattern; grossly broad ones are rejected."""

    def test_over_broad_patterns_are_rejected(self):
        # Fully-anchored but degenerate/too-short cores, plus unanchored
        # prefixes (consumer runs pattern.search, so '^run_' is over-broad).
        for pattern in ('^.*$', '^\\d+$', '^a$', '^run_', '^run', 'run_\\d+$', '^sh$'):
            self.assertTrue(ai_review.is_over_broad_pattern(pattern), pattern)

    def test_structured_patterns_are_accepted(self):
        for pattern in ('^job_\\d+\\.sh$', '^launcher_\\d+\\.(cmd|sh|py)$',
                        '^[0-9a-f]{8,}([.\\-_][0-9a-f]+)*\\.(sh|csh|py)$'):
            self.assertFalse(ai_review.is_over_broad_pattern(pattern), pattern)

    def test_empty_canonical_is_fail_closed(self):
        evidence = {'items': [{'id': 'pattern:0', 'category': 'generated_pattern',
                               'pattern': '', 'variants': 30, 'jobs': 60,
                               'samples': ['run_1.sh']}]}
        review = {'decisions': [{'id': 'pattern:0', 'category': 'generated_pattern',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'pattern': '^run_\\d+\\.sh$'}}]}
        valid, rejected = ai_review.validate_review(evidence, review)

        self.assertEqual(valid, [], '空 canonical 必须 fail-closed 拒绝')
        self.assertEqual(rejected[0]['reason'], 'missing canonical pattern')

    def test_validate_pins_pattern_to_canonical(self):
        # The model proposes a different (narrower) pattern than the tune
        # canonical. Both match the samples, so it passes the match and
        # breadth gates, but the applied pattern must be the canonical one.
        evidence = {'items': [{'id': 'pattern:0', 'category': 'generated_pattern',
                               'pattern': '^run_\\d+\\.sh$', 'variants': 30, 'jobs': 60,
                               'samples': ['run_1.sh', 'run_2.sh']}]}
        review = {'decisions': [{'id': 'pattern:0', 'category': 'generated_pattern',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'pattern': '^run_[0-9]+\\.sh$'}}]}
        valid, _rejected = ai_review.validate_review(evidence, review)
        self.assertEqual(valid[0]['proposal']['pattern'], '^run_\\d+\\.sh$',
                         'AI 提交的 pattern 必须被固定为 tune 的原 pattern')

    def test_validate_rejects_broadened_pattern(self):
        evidence = {'items': [{'id': 'pattern:0', 'category': 'generated_pattern',
                               'pattern': '^run_\\d+\\.sh$', 'variants': 30, 'jobs': 60,
                               'samples': ['run_1.sh', 'run_2.sh']}]}
        review = {'decisions': [{'id': 'pattern:0', 'category': 'generated_pattern',
                                 'decision': 'accept', 'confidence': 0.95,
                                 'proposal': {'pattern': '^run'}}]}
        valid, rejected = ai_review.validate_review(evidence, review)

        self.assertEqual(valid, [], '过宽 pattern 必须被拒绝')
        self.assertEqual(rejected[0]['reason'], 'pattern too broad')


if __name__ == '__main__':
    unittest.main()
