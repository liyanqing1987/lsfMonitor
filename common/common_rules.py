# -*- coding: utf-8 -*-
################################
# File Name   : common_rules.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Evidence-based diagnosis rules engine: matches YAML rules
#               against a facts dict, returning evidence and suggested actions
################################

import os
import re
import yaml
from common import common


class RulesError(Exception):
    """Raised when a rule file is missing or a rule is malformed."""


def load_rules(rule_file):
    """
    Load rules from a YAML file.

    Returns a list of rule dicts sorted by severity (high first) so callers
    can stop at the first match — a closed queue must not be reported as
    "slots full" as well.
    """
    if not os.path.isfile(rule_file):
        raise RulesError(f'Rule file not found: {rule_file}')

    try:
        with open(rule_file, 'r', encoding='utf-8') as handle:
            content = yaml.safe_load(handle) or {}
    except (yaml.YAMLError, UnicodeDecodeError, OSError) as error:
        raise RulesError(f'Invalid rule file "{rule_file}": {error}')

    if not isinstance(content, dict):
        raise RulesError(f'Rule file "{rule_file}" must have a mapping at the top level')

    rules = content.get('rules', [])

    if not isinstance(rules, list):
        raise RulesError(f'"rules" in "{rule_file}" must be a list')

    for rule in rules:

        if not isinstance(rule, dict):
            raise RulesError(f'"rules" entries must be mappings in "{rule_file}"')

        for field in ('id', 'when', 'summary'):
            if not rule.get(field):
                raise RulesError(f'Rule missing "{field}" in "{rule_file}"')

        for field in ('evidence', 'actions'):
            if field in rule and not isinstance(rule[field], list):
                raise RulesError(f'Rule "{rule.get("id")}" field "{field}" must be a list in "{rule_file}"')

            if field == 'actions':
                for action in rule.get('actions', []):
                    if not isinstance(action, dict):
                        raise RulesError(f'Rule "{rule.get("id")}" actions entries must be mappings in "{rule_file}"')

    order = {'high': 0, 'medium': 1, 'low': 2}
    rules.sort(key=lambda rule: order.get(str(rule.get('severity', 'medium')).lower(), 1))

    return rules


def _fact_source(facts, name):
    """Return the source command and collection time for one fact name.

    Sources are recorded per prefix (job_status -> the "job" source), so each
    piece of evidence can point back to the command that produced it. An
    unregistered prefix (e.g. max_mem_mb -> "max") falls back to the "job"
    source: job facts come from the job query unless stated otherwise.
    """
    prefix = str(name).split('_')[0]
    sources = facts.get('_sources', {})

    return sources.get(prefix, sources.get('job', '')), facts.get('_collected_at', '')


def _render(template, facts):
    """Replace {{fact_name}} placeholders with the fact values."""
    def replace(match):
        name = match.group(1)
        value = facts.get(name)

        if value is None:
            return 'unknown'

        return str(value)

    return re.sub(r'\{\{(\w+)\}\}', replace, str(template))


def collect_evidence(rule, facts):
    """Build the evidence list for a matched rule (fact/value/source/time)."""
    evidence = []

    for name in rule.get('evidence', []):
        (source, collected_at) = _fact_source(facts, name)
        evidence.append({
            'fact': name,
            'value': facts.get(name),
            'source': source,
            'collected_at': collected_at,
        })

    return evidence


def match_rules(rules, facts):
    """
    Match rules against facts in severity order; the first hit wins.

    Returns a dict:
      {'matched': bool, 'finding': rule result or None,
       'note': explanation when nothing matched}
    A rule that fails to evaluate is skipped, not fatal — one bad rule must
    not take the whole diagnosis down.
    """
    for rule in rules:

        try:
            matched = common.safe_eval_expr(rule['when'], facts)
        except Exception:
            continue

        if not matched:
            continue

        (source, collected_at) = _fact_source(facts, rule.get('evidence', [rule['id']])[0] if rule.get('evidence') else 'job')

        return {
            'matched': True,
            'finding': {
                'id': rule['id'],
                'title': rule.get('title', rule['id']),
                'severity': rule.get('severity', 'medium'),
                'confidence': rule.get('confidence', 0.8),
                'summary': _render(rule['summary'], facts),
                'evidence': collect_evidence(rule, facts),
                'counterfactual': rule.get('counterfactual', ''),
                'actions': [
                    {'cmd': _render(action.get('cmd', ''), facts),
                     'impact': _render(action.get('impact', ''), facts),
                     'requires_admin': bool(action.get('requires_admin', False)),
                     'reversible': bool(action.get('reversible', False))}
                    for action in rule.get('actions', [])
                ],
                'collected_at': collected_at,
            },
        }

    return {'matched': False, 'finding': None, 'note': '未匹配到已知模式（宁可不猜，也不编一个原因）'}
