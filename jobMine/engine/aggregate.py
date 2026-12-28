# -*- coding: utf-8 -*-
################################
# File Name   : aggregate.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Generic aggregation: flow identity, parameter domains and
#               outcome statistics.
################################

import collections
import os
import re

from .command import extract_params, skeleton as command_skeleton
from .scope import is_noise_value, normalize_value, NOISE_PATTERNS
from .source import SUCCESS_EXIT_CODES

MAX_VALUES = 50


def flow_key(command, cwd, profile):
    """Derive a flow identity from the command skeleton and the working scope."""

    head = command_skeleton(command, profile)

    for pattern in profile.flow_scope_patterns:
        matched = re.search(pattern, cwd or '')

        if matched:
            # A manually configured pattern may have no capture group; fall
            # back to the full match instead of raising IndexError.
            scope = matched.group(1) if matched.lastindex else matched.group(0)

            # The learned pattern's char class admits '.' and '-', so a
            # timestamped run dir (top_riscv_regr_fhy.orca_jenkins.26_12_24_...)
            # would become one scope per Jenkins run. Reuse the learner's
            # noise check here too; a noisy match means "no scope".
            if is_noise_value(scope, set(), set()):
                # A date/version suffix on a business name (tb_chn_20261030)
                # is the family the learner keeps: its normalized value is
                # clean, and the noise matched only the trailing suffix.
                normalized = normalize_value(scope)

                if normalized == scope or is_noise_value(normalized, set(), set()):
                    continue

                noise_inside = any(
                    pattern.search(scope) and pattern.search(scope).start() < len(normalized)
                    for pattern in NOISE_PATTERNS)

                if noise_inside:
                    continue

                scope = normalized

            return f'{head} @ {scope}'

    return head


def aggregate(records_iter, profile, flow_filter=None):
    """Aggregate job records into per-flow statistics.

    Test-only: the production path (mine.py / stats.py) streams records and
    builds the same counters inline, so nothing outside the test suite calls
    this. Kept because the tests assert the reference semantics against it.
    """

    flows_dict = {}

    for record in records_iter:
        key = flow_key(record.get('command'), record.get('cwd'), profile)

        if flow_filter and not key.startswith(flow_filter):
            continue

        entry = flows_dict.setdefault(key, {
            'jobs': 0,
            'users': set(),
            'exit': collections.Counter(),
            'params': collections.defaultdict(collections.Counter),
            'cwds': collections.Counter(),
        })
        entry['jobs'] += 1
        entry['users'].add(record.get('user'))
        entry['exit'][record.get('exit_code') or '<empty>'] += 1
        entry['cwds'][record.get('cwd') or ''] += 1

        for param_key, param_value in extract_params(record.get('command'),
                                                      drop_rusage=True).items():
            entry['params'][param_key][param_value] += 1

    return flows_dict


def failure_rate(exit_dict):
    """Return the share of jobs with a failing exit code.

    Success codes ("", "0", "-") are excluded consistently with
    source.is_failure_exit so rates do not change between LSF sites.

    Test-only: production computes the rate inline while streaming.
    """

    total = sum(exit_dict.values())

    if not total:
        return 0.0

    fails = sum(count for code, count in exit_dict.items()
                if code not in SUCCESS_EXIT_CODES)

    return 100 * fails / total


def stage_of(flow_dict, profile):
    """Infer the design stage from the flow name, tools and configs."""

    tokens_list = [flow_dict.get('flow_name') or '']
    tokens_list.extend(flow_dict.get('tools') or [])

    for path in flow_dict.get('configs') or {}:
        tokens_list.append(os.path.basename(path))

    for token in tokens_list:
        stage = profile.stage_of_tool(token)

        if stage:
            return stage

        for piece in re.split(r'[\s_./@:]+', token):
            stage = profile.stage_of_tool(piece)

            if stage:
                return stage

    return 'unknown'
