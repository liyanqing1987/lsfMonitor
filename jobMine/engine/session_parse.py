# -*- coding: utf-8 -*-
################################
# File Name   : session_parse.py
# Author      : liyanqing.1987
# Created On  : 2026-11-07
# Description : Turn a captured vManager session into compact summaries so a
#               dispatch-wrapper job and its inner work become explainable
################################

import collections
import gzip
import json
import os
import zlib

# A vManager flow.json.gz decompresses to p50 5MB / p90 28MB / max 74MB on IC1;
# 8MB rejected ~44% of sessions. 64MB matches profile.max_session_bytes.
MAX_SESSION_BYTES = 64 * 1024 * 1024
MAX_TESTS = 40
MAX_GROUPS = 20
MAX_JOB_DEFS = 200

NON_TOOL_TYPES = frozenset(('PRE_GROUP', 'PRE_SESSION', 'POST_GROUP', 'POST_SESSION',
                            'PRE', 'POST'))
LOG_ARG_FLAGS = ('-l', '-log', '--log', '-logfile', '--logfile', '+logfile')


def _load_json(path, max_bytes=MAX_SESSION_BYTES):
    """Read one gzip or plain JSON file, refusing oversized content."""

    raw = None

    try:
        with gzip.open(path, 'rb') as handle:
            raw = handle.read(max_bytes + 1)
    except (EOFError, zlib.error):
        return None
    except OSError:
        try:
            with open(path, 'rb') as handle:
                raw = handle.read(max_bytes + 1)
        except OSError:
            return None

    if not raw or len(raw) > max_bytes:
        return None

    try:
        return json.loads(raw.decode('utf-8', 'ignore'))
    except ValueError:
        return None


def _int_value(value, default=0):
    """Coerce a vManager counter to int, tolerating strings and None."""

    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def tool_of_definition(item):
    """Return the tool a job definition runs, or '' for flow control jobs."""

    kind = str(item.get('cmd-type') or item.get('command') or '').upper()

    if kind in NON_TOOL_TYPES:
        return ''

    command = str(item.get('command') or '').strip()
    head = command.split()[0] if command else ''

    if not head:
        return ''

    base = os.path.basename(head.strip('"\''))

    if not base or base.upper() in NON_TOOL_TYPES or base.upper() == 'RUN':
        return ''

    return base[:60]


def log_hint_of_args(args_list):
    """Find a per-job log path from the job arguments, when one is given."""

    if not isinstance(args_list, list):
        return ''

    for index, token in enumerate(args_list):
        if str(token).lower() in LOG_ARG_FLAGS and index + 1 < len(args_list):
            return str(args_list[index + 1])[:300]

    return ''


def parse_session_summary(path, max_bytes=MAX_SESSION_BYTES):
    """Return a compact session summary, or None when unreadable/oversized."""

    data_dict = _load_json(path, max_bytes or MAX_SESSION_BYTES)

    if not isinstance(data_dict, dict):
        return None

    flow_dict = data_dict.get('flow') or {}
    definitions_list = data_dict.get('job-definitions') or []

    if not isinstance(flow_dict, dict) or not isinstance(definitions_list, list):
        return None

    groups_dict = collections.Counter()
    tools_dict = collections.Counter()
    tests_list = []

    for item in definitions_list:
        if not isinstance(item, dict):
            continue

        kind = item.get('cmd-type') or item.get('command') or ''

        if not isinstance(kind, str) or not kind:
            continue

        groups_dict[kind] += 1

        if kind.upper() not in NON_TOOL_TYPES:
            tool = tool_of_definition(item)

            if tool:
                tools_dict[tool] += 1

        if kind.upper() == 'RUN' and len(tests_list) < MAX_TESTS:
            name = item.get('fqn') or item.get('name') or ''
            tests_list.append({'name': name[-160:],
                               'logical': item.get('logical-name') or ''})

    session_name = flow_dict.get('fqn')

    if not isinstance(session_name, str) or not session_name:
        session_name = os.path.basename(path)

    return {
        'session_name': session_name,
        'jobs': _int_value(flow_dict.get('number-of-jobs'), len(definitions_list)),
        'parallel': _int_value(flow_dict.get('max-runs-in-parallel')),
        'groups': dict(groups_dict.most_common(MAX_GROUPS)),
        'tests': tests_list,
        'tools': dict(tools_dict.most_common(12)),
        'logical_jobs': len(definitions_list),
        # A session document is identified by carrying 'flow' or
        # 'job-definitions'. The launch sidecar has neither, so the caller can
        # tell the two apart without depending on the file name.
        'is_session_document': 'flow' in data_dict or 'job-definitions' in data_dict,
    }


def parse_launch_summary(path, max_bytes=1024 * 1024):
    """Read jobs_manager_launch.json: dispatch resources and wrapper log."""

    data_dict = _load_json(path, max_bytes)

    if not isinstance(data_dict, dict):
        return None

    return {
        'name': str(data_dict.get('name') or '')[:300],
        'dir': str(data_dict.get('dir') or '')[:500],
        'log': str(data_dict.get('log') or '')[:500],
        'dispatch_params': str(data_dict.get('dispatch-params') or '')[:500],
        'jobs': _int_value(data_dict.get('jobs')),
        'queuing_policy': str(data_dict.get('queuing-policy') or '')[:80],
        'drm': str(data_dict.get('drm') or '')[:40],
    }


def parse_session_jobs(path, max_jobs=MAX_JOB_DEFS, max_bytes=MAX_SESSION_BYTES):
    """Return the inner job definitions of one session (bounded)."""

    data_dict = _load_json(path, max_bytes or MAX_SESSION_BYTES)

    if not isinstance(data_dict, dict):
        return []

    definitions_list = data_dict.get('job-definitions') or []

    if not isinstance(definitions_list, list):
        return []

    jobs_list = []

    for item in definitions_list[:max_jobs]:
        if not isinstance(item, dict):
            continue

        name = item.get('fqn') or item.get('name') or ''

        if not name:
            continue

        jobs_list.append({
            # Keep the full name: it is matched against LSF job_name, where a
            # long session prefix must not be truncated away.
            'name': str(name),
            'logical': str(item.get('logical-name') or '')[:40],
            'cmd_type': str(item.get('cmd-type') or item.get('command') or '')[:40],
            'tool': tool_of_definition(item),
            'dispatch_params': str(item.get('dispatch-params') or '')[:300],
            'estimated_seconds': _int_value(item.get('estimated-duration')),
            'log_hint': log_hint_of_args(item.get('args')),
        })

    return jobs_list
