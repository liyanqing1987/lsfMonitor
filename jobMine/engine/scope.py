# -*- coding: utf-8 -*-
################################
# File Name   : scope.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Data-driven flow-scope discovery.
################################

import math
import re

MAX_COMPONENTS = 4
MIN_PREFIX_LEN = 3

GENERIC_PREFIXES = {'chain', 'case', 'job', 'session', 'launch', 'run', 'tmp', 'pre', 'post'}

NOISE_PATTERNS = (
    re.compile(r'^\d+$'),
    re.compile(r'^[0-9a-f]{8,}$', re.I),
    re.compile(r'\d{4}[-_]?\d{2}[-_]?\d{2}'),
    re.compile(r'\d{2}[-_]\d{2}[-_]\d{2}'),
    re.compile(r'(?:^|[._-])session(?:[._-]|$)', re.I),
)


def is_noise_value(value, user_set, project_set):
    """Reject usernames, project names, dates, sessions and hash-like names."""

    if not value or value in user_set or value in project_set:
        return True

    return any(pattern.search(value) for pattern in NOISE_PATTERNS)


_SUFFIX_PATTERN = re.compile(r'(?:_(?:v?\d{1,4}(?:[._]\d{1,4})*|\d{6,8}))+$', re.I)


def normalize_value(value):
    """Drop trailing date/version/number suffixes so one family stays one value.

    ``rv_core_2p0_25_1223`` and ``rv_core_2p0_20261030`` both normalize to
    ``rv_core_2p0``; the pattern itself still matches the original directory.
    """

    normalized = _SUFFIX_PATTERN.sub('', value)

    return normalized or value


def learn_scope_patterns(records_iter, known_patterns=(), min_users=2,
                         min_values=3, max_values=500, min_jobs=50,
                         max_patterns=6):
    """Learn scope regexes from (user, cwd, project) records.

    Returns a list of dicts with pattern, values, users and jobs, ordered by
    evidence strength. Records are consumed once.
    """

    prefix_dict = {}
    user_set, project_set = set(), set()

    for record in records_iter:
        user, cwd, project = record[0], record[1], record[2]
        user_set.add(user)
        project_set.add(project)
        parts_list = [part for part in (cwd or '').split('/') if part]
        recent_list = parts_list[-MAX_COMPONENTS:]

        for index, child in enumerate(recent_list):
            position = len(parts_list) - len(recent_list) + index
            parent = parts_list[position - 1] if position else ''

            if not parent:
                continue

            if '_' not in child:
                continue

            prefix = child.split('_')[0] + '_'

            if len(prefix) < MIN_PREFIX_LEN or prefix[:-1].lower() in GENERIC_PREFIXES:
                continue

            entry = prefix_dict.setdefault(prefix, {
                'prefix': prefix, 'values': set(), 'users': set(), 'jobs': 0,
            })
            entry['values'].add(normalize_value(child))
            entry['users'].add(user)
            entry['jobs'] += 1

    candidates_list = []

    for prefix, entry in prefix_dict.items():
        value_count = len(entry['values'])

        if not (min_values <= value_count <= max_values):
            continue

        if len(entry['users']) < min_users or entry['jobs'] < min_jobs:
            continue

        if any(is_noise_value(value, user_set, project_set) for value in entry['values']):
            continue

        if is_noise_value(prefix, user_set, project_set):
            continue

        # chain_0 / case_12 这类纯编号家族是会话/流水线序号，不是业务 scope
        if all(re.fullmatch(re.escape(prefix) + r'\d+', value) for value in entry['values']):
            continue

        pattern = f'/({re.escape(prefix)}[A-Za-z0-9_.-]+)(?:/|$)'

        if any(re.search(known, '/' + sorted(entry['values'])[0]) for known in known_patterns):
            continue

        candidates_list.append({
            'pattern': pattern, 'prefix': prefix,
            'values': value_count, 'users': len(entry['users']), 'jobs': entry['jobs'],
            'samples': sorted(entry['values'])[:5],
            'score': len(entry['users']) * min(value_count, 50) * math.log(entry['jobs'] + 1),
        })

    candidates_list.sort(key=lambda item: (-item['score'], -item['jobs'], item['pattern']))

    return candidates_list[:max_patterns]
