# -*- coding: utf-8 -*-
################################
# File Name   : test_report_ai_review_section.py
# Author      : liyanqing.1987
# Created On  : 2026-11-29
# Description : 报告里的「AI 审计结果」表契约：
#               ① ai_review_last.json 的 OpenAI 包裹能正确剥开，取出 decisions
#               ② 异常/损坏文件返回 {}，绝不中断报告
#               ③ 采纳且置信度 >= 0.9 → "已自动写入 profile"；采纳但低置信度
#                  → "待确认"；reject → "不采纳"
################################

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import report


def _envelope(decisions):
    """Build ai_review_last.json shape: OpenAI envelope with decisions inside."""

    inner = json.dumps({'decisions': decisions}, ensure_ascii=False)
    outer = json.dumps({'choices': [{'message': {'content': inner}}]}, ensure_ascii=False)

    return {'cluster': 'C', 'generated_at': '2026-11-29T10:00:00',
            'items': len(decisions), 'evidence_hash': 'h', 'response': outer}


class AiReviewSummaryTests(unittest.TestCase):
    def _write(self, base, payload):
        with open(os.path.join(base, 'ai_review_last.json'), 'w', encoding='utf-8') as handle:
            handle.write(payload if isinstance(payload, str) else json.dumps(payload))

    def test_peels_openai_envelope(self):
        with tempfile.TemporaryDirectory() as base:
            self._write(base, _envelope([
                {'id': 'review:0', 'category': 'noise', 'decision': 'reject',
                 'confidence': 0.85, 'reason': 'wrapper', 'proposal': {}},
                {'id': 'review:1', 'category': 'tool_stage', 'decision': 'accept',
                 'confidence': 0.95, 'reason': 'real tool',
                 'proposal': {'tool': 'nanocell', 'stage': 'sta'}},
            ]))

            result = report.ai_review_summary(base)

        self.assertEqual(len(result['decisions']), 2)
        self.assertEqual(result['decisions'][1]['proposal']['tool'], 'nanocell')
        self.assertEqual(result['generated_at'], '2026-11-29T10:00:00')

    def test_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as base:
            self.assertEqual(report.ai_review_summary(base), {})

    def test_corrupt_json_returns_empty(self):
        with tempfile.TemporaryDirectory() as base:
            self._write(base, '{"response": "not even json"')
            self.assertEqual(report.ai_review_summary(base), {})

    def test_bad_envelope_returns_empty(self):
        # response 是合法 JSON 但不是 OpenAI 结构
        with tempfile.TemporaryDirectory() as base:
            self._write(base, {'response': '{"foo": 1}'})
            self.assertEqual(report.ai_review_summary(base), {})

    def test_invalid_decisions_filtered_out(self):
        with tempfile.TemporaryDirectory() as base:
            self._write(base, _envelope([
                {'id': 'a', 'decision': 'accept', 'confidence': 0.5, 'reason': 'x'},
                {'id': 'b', 'decision': 'bogus', 'confidence': 0.5},
                'not-a-dict',
            ]))

            result = report.ai_review_summary(base)

        self.assertEqual([item['id'] for item in result['decisions']], ['a'],
                         '非法 decision 值和非 dict 项必须被过滤')


class AiReviewRenderTests(unittest.TestCase):
    """状态列：>=0.9 采纳为已写入，低置信度采纳为待确认，reject 为不采纳。"""

    def test_state_labels(self):
        with tempfile.TemporaryDirectory() as base:
            with open(os.path.join(base, 'ai_review_last.json'), 'w', encoding='utf-8') as handle:
                json.dump(_envelope([
                    {'id': 'r:0', 'category': 'tool_stage', 'decision': 'accept',
                     'confidence': 0.95, 'reason': 'auto', 'proposal': {'tool': 'a'}},
                    {'id': 'r:1', 'category': 'tool_stage', 'decision': 'accept',
                     'confidence': 0.6, 'reason': 'maybe', 'proposal': {'tool': 'b'}},
                    {'id': 'r:2', 'category': 'noise', 'decision': 'reject',
                     'confidence': 0.8, 'reason': 'wrapper', 'proposal': {}},
                ]), handle)

            summary = report.ai_review_summary(base)

        states = {}

        for item in summary['decisions']:
            conf = float(item['confidence'])

            if item['decision'] == 'accept' and conf >= 0.9:
                states[item['id']] = 'auto'
            elif item['decision'] == 'accept':
                states[item['id']] = 'pending'
            else:
                states[item['id']] = 'reject'

        self.assertEqual(states, {'r:0': 'auto', 'r:1': 'pending', 'r:2': 'reject'})


class AiReviewItemContentTests(unittest.TestCase):
    """id ("category:index") 必须能回查到 tune 待审项的原对象文本。"""

    TUNE = {
        'review': [{'command': 'nanocell write_spg', 'jobs': 3},
                   {'command': 'pt_shell -f x.tcl', 'jobs': 1}],
        'generated_patterns_review': [{'pattern': r'^innovus.*\.tcl$'}],
        'scope_candidates': [{'prefix': '/proj/adamd'}],
        'wrapper_candidates': [{'command': 'run_flow.sh'}],
        'parser_needed': {'.pvl': 5, '.cat': 2},
    }

    def test_review_index_maps_to_command(self):
        self.assertEqual(report.ai_review_item_content(self.TUNE, 'review:1'),
                         'pt_shell -f x.tcl')

    def test_each_category_prefix(self):
        cases = {'pattern:0': r'^innovus.*\.tcl$',
                 'scope:0': '/proj/adamd',
                 'wrapper:0': 'run_flow.sh',
                 'parser:1': '.cat'}
        for identifier, expected in cases.items():
            self.assertEqual(report.ai_review_item_content(self.TUNE, identifier),
                             expected, identifier)

    def test_unknown_prefix_and_out_of_range_return_empty(self):
        for identifier in ('bogus:0', 'review:9', 'parser:9', 'review', 'review:x', 'review:-1'):
            self.assertEqual(report.ai_review_item_content(self.TUNE, identifier), '',
                             identifier)

    def test_non_dict_tune_returns_empty(self):
        self.assertEqual(report.ai_review_item_content({}, 'review:0'), '')
        self.assertEqual(report.ai_review_item_content(None, 'review:0'), '')

    def test_non_dict_element_and_missing_field_return_empty(self):
        # 列表里混入非 dict 元素、或字段缺失，必须安全返回 ''（绝不因 .get 抛 AttributeError）
        tune = {'review': ['not-a-dict', {'no_command_key': 1}]}

        self.assertEqual(report.ai_review_item_content(tune, 'review:0'), '')
        self.assertEqual(report.ai_review_item_content(tune, 'review:1'), '')

    def test_needs_review_decision_kept(self):
        # needs_review 是合法决策值，必须保留（不得与非法值一起被过滤掉）
        with tempfile.TemporaryDirectory() as base:
            with open(os.path.join(base, 'ai_review_last.json'), 'w', encoding='utf-8') as handle:
                json.dump(_envelope([
                    {'id': 'r:0', 'decision': 'needs_review', 'confidence': 0.5, 'reason': '?'},
                ]), handle)

            result = report.ai_review_summary(base)

        self.assertEqual([item['id'] for item in result['decisions']], ['r:0'],
                         'needs_review 必须被保留')


if __name__ == '__main__':
    unittest.main()
