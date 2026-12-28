# -*- coding: utf-8 -*-
################################
# File Name   : test_skill_loading.py
# Author      : liyanqing.1987
# Created On  : 2026-12-25
# Description : progressive-disclosure skill loading: catalog only carries
#               name + description, body comes through the load_skill tool.
################################

import os
import tempfile
import unittest

from common import common_ai

SKILL_TEMPLATE = """---
name: {name}
description: {description}
version: 1.0.0
---

# {name} body
"""


def _make_thread(skills):
    messages = [{"role": "system", "content": "base"}]
    return common_ai.AiChatThread(
        api_base_url='http://x', api_key='k', model_name='m', messages=messages,
        skills=skills)


class SkillLoadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.skills_dir = os.path.join(self.tmp_dir.name, 'skills')
        os.makedirs(self.skills_dir)

        for name, description in (('skill_a', 'alpha: a, b'), ('skill_b', 'beta')):
            skill_dir = os.path.join(self.skills_dir, name)
            os.makedirs(skill_dir)

            with open(os.path.join(skill_dir, 'SKILL.md'), 'w', encoding='utf-8') as handle:
                handle.write(SKILL_TEMPLATE.format(name=name, description=description))

        self.skills = common_ai.load_skills(self.skills_dir)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_frontmatter_parses_name_and_description(self):
        first = self.skills[0]
        self.assertEqual(first['name'], 'skill_a')
        self.assertEqual(first['description'], 'alpha: a, b')
        self.assertNotIn('tags', first)
        self.assertNotIn('keywords', first)
        self.assertTrue(first['content'].startswith('# skill_a body'))

    def test_catalog_lists_name_and_description_only(self):
        catalog = common_ai.build_skills_prompt(self.skills)
        self.assertIn('load_skill', catalog)
        self.assertIn('- skill_a: alpha: a, b', catalog)
        self.assertIn('- skill_b: beta', catalog)
        self.assertNotIn('# skill_a body', catalog)

    def test_load_skill_returns_body(self):
        self.assertEqual(common_ai.execute_load_skill(self.skills, 'skill_a'),
                         '# skill_a body')

    def test_load_skill_unknown_lists_available(self):
        result = common_ai.execute_load_skill(self.skills, 'missing')
        self.assertIn('Unknown skill: missing', result)
        self.assertIn('skill_a', result)
        self.assertIn('skill_b', result)

    def test_thread_exposes_catalog_and_tool(self):
        thread = _make_thread(self.skills)

        self.assertIn('- skill_a: alpha: a, b', thread._system_content)
        self.assertIn('load_skill', [t['function']['name'] for t in thread._tools_openai()])
        self.assertIn('load_skill', [t['name'] for t in thread._tools_anthropic()])

    def test_thread_without_skills_has_no_catalog_or_tool(self):
        thread = _make_thread([])

        self.assertEqual(thread._system_content, 'base')
        self.assertEqual([t['function']['name'] for t in thread._tools_openai()],
                         [t['function']['name'] for t in common_ai.TOOLS_OPENAI])
        self.assertEqual([t['name'] for t in thread._tools_anthropic()],
                         [t['name'] for t in common_ai.TOOLS_ANTHROPIC])

    def test_execute_load_skill_records_source(self):
        thread = _make_thread(self.skills)

        result = thread._execute_tool('load_skill', {'name': 'skill_a'})

        self.assertEqual(result, '# skill_a body')
        self.assertEqual(thread._sources['skills'], ['skill_a'])

        thread._execute_tool('load_skill', {'name': 'missing'})
        self.assertEqual(thread._sources['skills'], ['skill_a'])


class ShippedSkillsTests(unittest.TestCase):
    """仓库内实际 SKILL.md 的渐进披露回归。"""

    def setUp(self):
        self.skills_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'skills')
        self.skills = common_ai.load_skills(self.skills_dir)

    def test_all_skills_have_description(self):
        names = [skill['name'] for skill in self.skills]
        self.assertEqual(sorted(names), ['jobmine_usage', 'lsf_job_diagnosis', 'lsfmonitor_usage'])

        for skill in self.skills:
            self.assertTrue(skill['description'].strip(),
                            f'{skill["name"]} 缺少 description')

    def test_no_legacy_tags_or_keywords(self):
        for skill in self.skills:
            for key in ('tags', 'keywords'):
                self.assertNotIn(key, skill)

    def test_shipped_skill_frontmatter_has_no_tags_or_keywords(self):
        for skill in self.skills:
            with open(os.path.join(self.skills_dir, skill['name'], 'SKILL.md'),
                      encoding='utf-8') as handle:
                head = handle.read().split('---', 2)[1]

            for key in ('tags:', 'keywords:'):
                self.assertNotIn(key, head)


if __name__ == '__main__':
    unittest.main()
