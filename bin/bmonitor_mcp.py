# -*- coding: utf-8 -*-
################################
# File Name   : bmonitor_mcp.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Minimal MCP server over stdio exposing read-only queries as MCP
#               tools; each is a thin adapter over `bmonitor_cli --envelope`
################################

import json
import os
import re
import subprocess
import sys

_INSTALL_PATH = os.environ.get('LSFMONITOR_INSTALL_PATH', os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SERVER_NAME = 'bmonitor'
SERVER_VERSION = '1.0.0'
PROTOCOL_VERSION = '2024-11-05'

CLI_TIMEOUT = 180
DEFAULT_PAGE_SIZE = 200
DEFAULT_BUDGET_BYTES = 60000

JOB_STATUS = ['PEND', 'RUN', 'SSUSP', 'USUSP', 'PSUSP', 'DONE', 'EXIT', 'UNKWN', 'WAIT', 'ZOMBI']

# Generic contract options accepted by every tool; mirrors the schema built in
# _public_tool() and must be named in unknown-argument suggestions.
CONTRACT_PARAMS = ('summary', 'cursor', 'fields', 'page_size', 'budget_bytes')

_IDENTIFIER_RE = re.compile(r'^[A-Za-z0-9_.-]+$')
_JOBID_RE = re.compile(r'^\d+(\[\d+\])?$')
_DATE_RE = re.compile(r'^\d{8}$')
# Cursor values are opaque base64 tokens echoed back by the CLI; fields are
# comma-separated field names
_CURSOR_RE = re.compile(r'^[A-Za-z0-9+/=_-]+$')
_FIELDS_RE = re.compile(r'^[A-Za-z0-9_,]+$')


# ---------------------------------------------------------------------------
# Tool definitions: every tool maps 1:1 to a bmonitor_cli command
# ---------------------------------------------------------------------------

TOOLS = [
    {
        'name': 'cluster_info',
        'description': '集群基本信息：调度器类型/版本、集群名、master 节点。',
        'command': ['cluster-info'],
    },
    {
        'name': 'host_groups',
        'description': '列出所有 host group 及其成员主机。',
        'command': ['host-groups'],
    },
    {
        'name': 'cluster_summary',
        'description': '集群整体画像：主机状态、slot/cpu/mem 利用率、作业计数、每队列指标、排队原因 Top、活跃用户 Top。回答"集群整体怎么样"时优先使用。',
        'command': ['cluster-summary'],
        'timeout': 240,
        # Aggregates contain several independent lists (hosts/queues/reasons);
        # paginating one of them would silently hide part of the picture
        'page_size': 0,
    },
    {
        'name': 'pending_reasons',
        'description': '全集群 PEND 作业的排队原因 Top-N 聚合。回答"为什么都在排队"时优先使用。',
        'command': ['pending-reasons'],
        'page_size': 0,
        'params': [
            {'name': 'top', 'type': 'integer', 'flag': '--top', 'minimum': 1, 'maximum': 100, 'default': 10},
        ],
    },
    {
        'name': 'jobs',
        'description': '当前作业列表（bjobs -w），支持按用户、状态、队列、执行主机筛选。',
        'command': ['jobs'],
        'params': [
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
            {'name': 'status', 'type': 'string', 'flag': '--status', 'enum': JOB_STATUS},
            {'name': 'queue', 'type': 'string', 'flag': '--queue', 'validate': 'identifier'},
            {'name': 'host', 'type': 'string', 'flag': '--host', 'validate': 'identifier'},
            {'name': 'limit', 'type': 'integer', 'flag': '--limit', 'minimum': 0, 'maximum': 10000, 'default': 0},
        ],
    },
    {
        'name': 'job_detail',
        'description': '单个作业详情（bjobs -UF 解析后的结构化字段）。',
        'command': ['job'],
        'params': [
            {'name': 'jobid', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'jobid'},
        ],
    },
    {
        'name': 'job_diagnose',
        'description': '诊断作业为什么 PEND / SLOW / FAIL。返回结构化 findings（结论/严重度/置信度/证据链/建议动作）；PEND 另附 counterfactual（降低 slot/内存后现在能否开始，已按指定主机/队列成员过滤，过滤不到时降级为 maybe）。',
        'command': ['job'],
        'params': [
            {'name': 'jobid', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'jobid'},
            {'name': 'issue', 'type': 'string', 'flag': '--diagnose', 'enum': ['pend', 'slow', 'fail'], 'required': True},
        ],
    },
    {
        'name': 'job_history',
        'description': '作业历史事件流水（bhist -l），用于 bjobs 已看不到的已完成作业。',
        'command': ['job-hist'],
        'timeout': 240,
        'params': [
            {'name': 'jobid', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'jobid'},
        ],
    },
    {
        'name': 'job_output',
        'description': '运行中作业的实时 stdout（bpeek）。默认返回首尾摘要，避免超大输出；需要全文时传 summary=false。',
        'command': ['job-output'],
        'default_summary': True,
        'params': [
            {'name': 'jobid', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'jobid'},
        ],
    },
    {
        'name': 'hosts',
        'description': '主机状态与资源概览（bhosts/lsload/lshosts），支持按状态、队列、host group 筛选。',
        'command': ['hosts'],
        'params': [
            {'name': 'status', 'type': 'string', 'flag': '--status'},
            {'name': 'queue', 'type': 'string', 'flag': '--queue', 'validate': 'identifier'},
            {'name': 'group', 'type': 'string', 'flag': '--group', 'validate': 'identifier'},
            {'name': 'sort_load', 'type': 'boolean', 'flag': '--sort-load'},
            {'name': 'limit', 'type': 'integer', 'flag': '--limit', 'minimum': 0, 'maximum': 10000, 'default': 0},
        ],
    },
    {
        'name': 'host_detail',
        'description': '单主机调度负载详情（bhosts -l）：r15s/ut/mem/slots 等。',
        'command': ['host-detail'],
        'params': [
            {'name': 'host', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
        ],
    },
    {
        'name': 'host_load',
        'description': '主机历史负载曲线（读采样 DB 的 host_load.db）：ut/tmp/swp/mem 时序。',
        'command': ['host-load'],
        'params': [
            {'name': 'host', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
        ],
    },
    {
        'name': 'queues',
        'description': '队列状态总览（bqueues -w）。',
        'command': ['queues'],
    },
    {
        'name': 'queue_detail',
        'description': '单队列详情：运行计数 + 真实调度约束（RUNLIMIT/USERS/HOSTS/RES_REQ）+ 成员主机。',
        'command': ['queue'],
        'params': [
            {'name': 'queue', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
        ],
    },
    {
        'name': 'users',
        'description': '用户级作业计数（busers all），可按列排序。',
        'command': ['users'],
        'params': [
            {'name': 'sort', 'type': 'string', 'flag': '--sort', 'enum': ['JL/P', 'MAX', 'NJOBS', 'PEND', 'RUN', 'SSUSP', 'USUSP', 'RSV']},
        ],
    },
    {
        'name': 'license',
        'description': 'EDA License feature 占用快照（lmstat）：issued/in_use/available 与占用者。',
        'command': ['license'],
        'timeout': 240,
        'params': [
            {'name': 'feature', 'type': 'string', 'flag': '--feature', 'validate': 'identifier'},
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
        ],
    },
    {
        'name': 'license_expires',
        'description': 'License feature 到期时间。',
        'command': ['license-expires'],
        'timeout': 240,
        'params': [
            {'name': 'feature', 'type': 'string', 'flag': '--feature', 'validate': 'identifier'},
        ],
    },
    {
        'name': 'license_usage',
        'description': 'License 使用明细：每个 checkout 的用户、提交/执行主机、版本、开始时间。',
        'command': ['license-usage'],
        'timeout': 240,
        'params': [
            {'name': 'feature', 'type': 'string', 'flag': '--feature'},
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
        ],
    },
    {
        'name': 'db_clusters',
        'description': ('已采样的集群列表及数据日期范围、已采样主机与队列。'
                        'unreadable 列出不可读的 db 文件；此时对应的 hosts/queues 键缺失，'
                        '不代表该集群没有主机或队列。'),
        'command': ['db', 'clusters'],
    },
    {
        'name': 'db_job',
        'description': '历史已完成作业详情（读 job/<date>.db）。',
        'command': ['db', 'job'],
        'params': [
            {'name': 'jobid', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'jobid'},
        ],
    },
    {
        'name': 'db_jobs',
        'description': '历史已完成作业列表，支持用户/状态/队列/项目/主机/退出码/日期筛选。',
        'command': ['db', 'jobs'],
        'params': [
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
            {'name': 'status', 'type': 'string', 'flag': '--status', 'enum': JOB_STATUS},
            {'name': 'queue', 'type': 'string', 'flag': '--queue', 'validate': 'identifier'},
            {'name': 'project', 'type': 'string', 'flag': '--project', 'validate': 'identifier'},
            {'name': 'host', 'type': 'string', 'flag': '--host', 'validate': 'identifier'},
            {'name': 'exit_code', 'type': 'integer', 'flag': '--exit-code', 'minimum': 0, 'maximum': 255},
            {'name': 'date', 'type': 'string', 'flag': '--date', 'validate': 'date'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'limit', 'type': 'integer', 'flag': '--limit', 'minimum': 0, 'maximum': 10000},
        ],
    },
    {
        'name': 'db_efficiency',
        'description': ('历史作业的 CPU 效率（cpu_time/(槽位×运行时长)）与内存超配比'
                        '（max_mem/rusage_mem）统计，含分位数与低效作业榜。'),
        'command': ['db', 'efficiency'],
        'page_size': 0,
        'params': [
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
            {'name': 'project', 'type': 'string', 'flag': '--project', 'validate': 'identifier'},
            {'name': 'queue', 'type': 'string', 'flag': '--queue', 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'top', 'type': 'integer', 'flag': '--top', 'minimum': 1, 'maximum': 1000},
            {'name': 'max_jobs', 'type': 'integer', 'flag': '--max-jobs', 'minimum': 1, 'maximum': 2000000},
            {'name': 'low_cpu', 'type': 'number', 'flag': '--low-cpu', 'minimum': 0, 'maximum': 1},
            {'name': 'low_mem', 'type': 'number', 'flag': '--low-mem', 'minimum': 0, 'maximum': 1},
        ],
    },
    {
        'name': 'db_wait_time',
        'description': ('历史作业的排队时长（started_time - submitted_time）统计，'
                        '含分位数、超 1 小时作业数与按队列分组。'),
        'command': ['db', 'wait-time'],
        'page_size': 0,
        'params': [
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
            {'name': 'project', 'type': 'string', 'flag': '--project', 'validate': 'identifier'},
            {'name': 'queue', 'type': 'string', 'flag': '--queue', 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'top', 'type': 'integer', 'flag': '--top', 'minimum': 1, 'maximum': 1000},
            {'name': 'max_jobs', 'type': 'integer', 'flag': '--max-jobs', 'minimum': 1, 'maximum': 2000000},
        ],
    },
    {
        'name': 'db_commands',
        'description': ('历史作业按启动命令聚合：作业数、失败率、平均槽位、'
                        'CPU 效率与内存使用率。'),
        'command': ['db', 'commands'],
        'page_size': 0,
        'params': [
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
            {'name': 'project', 'type': 'string', 'flag': '--project', 'validate': 'identifier'},
            {'name': 'queue', 'type': 'string', 'flag': '--queue', 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'top', 'type': 'integer', 'flag': '--top', 'minimum': 1, 'maximum': 1000},
            {'name': 'max_jobs', 'type': 'integer', 'flag': '--max-jobs', 'minimum': 1, 'maximum': 2000000},
        ],
    },
    {
        'name': 'db_job_mem',
        'description': '运行中作业的内存与 idle_factor 时序（读 job_data/*.db）。',
        'command': ['db', 'job-mem'],
        'params': [
            {'name': 'jobid', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'jobid'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
        ],
    },
    {
        'name': 'db_user',
        'description': '指定用户的历史已完成作业汇总。',
        'command': ['db', 'user'],
        'params': [
            {'name': 'user', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
            {'name': 'date', 'type': 'string', 'flag': '--date', 'validate': 'date'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'limit', 'type': 'integer', 'flag': '--limit', 'minimum': 0, 'maximum': 10000},
        ],
    },
    {
        'name': 'db_queue',
        'description': '队列负载趋势：slot/pend/run 时序（读 queue.db）。',
        'command': ['db', 'queue'],
        'params': [
            {'name': 'queue', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
        ],
    },
    {
        'name': 'db_queue_hosts',
        'description': '队列成员主机变更历史。',
        'command': ['db', 'queue-hosts'],
        'params': [
            {'name': 'queue', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 30},
        ],
    },
    {
        'name': 'db_group_hosts',
        'description': 'host group 成员主机变更历史。',
        'command': ['db', 'group-hosts'],
        'params': [
            {'name': 'group', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 30},
        ],
    },
    {
        'name': 'db_host_jobs',
        'description': '主机作业数趋势（读 host_dynamic.db）。',
        'command': ['db', 'host-jobs'],
        'params': [
            {'name': 'host', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
        ],
    },
    {
        'name': 'db_host_util',
        'description': '主机利用率趋势：slot/cpu/mem（读 utilization.db / utilization_day.db）。',
        'command': ['db', 'host-util'],
        'params': [
            {'name': 'host', 'type': 'string', 'flag': None, 'positional': True, 'required': True, 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'daily', 'type': 'boolean', 'flag': '--daily'},
        ],
    },
    {
        'name': 'db_cluster_util',
        'description': '集群/队列/host group 维度的利用率趋势：slot/cpu/mem。',
        'command': ['db', 'cluster-util'],
        'params': [
            {'name': 'queue', 'type': 'string', 'flag': '--queue', 'validate': 'identifier'},
            {'name': 'group', 'type': 'string', 'flag': '--group', 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'daily', 'type': 'boolean', 'flag': '--daily'},
        ],
    },
    {
        'name': 'db_license_servers',
        'description': '已采样的 license server / vendor / feature 清单。',
        'command': ['db', 'license-servers'],
        'params': [
            {'name': 'feature', 'type': 'string', 'flag': '--feature', 'validate': 'identifier'},
        ],
    },
    {
        'name': 'db_license',
        'description': '最新 License 采样快照（issued/in_use/available + 占用者），不触发实时 lmstat。',
        'command': ['db', 'license'],
        'params': [
            {'name': 'feature', 'type': 'string', 'flag': '--feature', 'validate': 'identifier'},
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
        ],
    },
    {
        'name': 'db_license_usage',
        'description': '历史 License checkout 记录。',
        'command': ['db', 'license-usage'],
        'params': [
            {'name': 'feature', 'type': 'string', 'flag': '--feature', 'validate': 'identifier'},
            {'name': 'user', 'type': 'string', 'flag': '--user', 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'limit', 'type': 'integer', 'flag': '--limit', 'minimum': 0, 'maximum': 10000},
        ],
    },
    {
        'name': 'db_license_util',
        'description': 'License feature 利用率趋势。',
        'command': ['db', 'license-util'],
        'params': [
            {'name': 'feature', 'type': 'string', 'flag': '--feature', 'validate': 'identifier'},
            {'name': 'days', 'type': 'integer', 'flag': '--days', 'minimum': 0, 'maximum': 3650, 'default': 7},
            {'name': 'daily', 'type': 'boolean', 'flag': '--daily'},
        ],
    },
]

TOOL_MAP = {tool['name']: tool for tool in TOOLS}


# ---------------------------------------------------------------------------
# Argument validation and CLI invocation
# ---------------------------------------------------------------------------

def _to_bool(value):
    """Coerce a JSON boolean or its string spelling; bool('false') is True."""

    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')

    return bool(value)


def _validate_param(param, value):
    """Validate one tool argument; return (ok, normalized_value, error)."""

    kind = param.get('type', 'string')

    if kind == 'boolean':
        return True, _to_bool(value), ''

    if kind == 'integer':
        try:
            number = int(value)
        except (TypeError, ValueError):
            return False, None, f'{param["name"]} must be an integer'

        if 'minimum' in param and number < param['minimum']:
            return False, None, f'{param["name"]} must be >= {param["minimum"]}'

        if 'maximum' in param and number > param['maximum']:
            return False, None, f'{param["name"]} must be <= {param["maximum"]}'

        return True, number, ''

    if kind == 'number':
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False, None, f'{param["name"]} must be a number'

        if 'minimum' in param and number < param['minimum']:
            return False, None, f'{param["name"]} must be >= {param["minimum"]}'

        if 'maximum' in param and number > param['maximum']:
            return False, None, f'{param["name"]} must be <= {param["maximum"]}'

        return True, number, ''

    text = str(value)

    # A leading dash would be eaten by argparse as a new option instead of a
    # value, surfacing a confusing raw CLI error instead of a tool error
    if text.startswith('-'):
        return False, None, f'{param["name"]} must not start with "-"'

    if 'enum' in param and text not in param['enum']:
        return False, None, f'{param["name"]} must be one of {param["enum"]}'

    validator = param.get('validate')

    if validator == 'jobid' and not _JOBID_RE.match(text):
        return False, None, f'Invalid jobid "{text}"'

    if validator == 'identifier' and not _IDENTIFIER_RE.match(text):
        return False, None, f'Invalid {param["name"]} "{text}"'

    if validator == 'date' and not _DATE_RE.match(text):
        return False, None, f'Invalid date "{text}", expected YYYYMMDD'

    return True, text, ''


def _build_argv(tool, arguments, page_size, budget_bytes, summary):
    """Translate tool arguments into a bmonitor_cli argv list."""

    argv = list(tool['command'])
    params = {param['name']: param for param in tool.get('params', [])}

    # Generic contract options shared by every tool (mirroring 'summary'):
    # popped before the per-tool argument loop so they never hit the
    # unknown-argument check
    # `or ''` also normalizes JSON null to "not provided" — str(None) would be
    # the literal string "None", which passes the regex and silently degrades
    # to page 1 on the CLI side
    cursor = str(arguments.pop('cursor', '') or '')
    fields = str(arguments.pop('fields', '') or '')

    if cursor and not _CURSOR_RE.match(cursor):
        return None, 'Invalid cursor (expected the next_cursor value from a previous response)'

    if fields and not _FIELDS_RE.match(fields):
        return None, 'Invalid fields (expected comma-separated field names)'

    for name, value in arguments.items():
        if name not in params:
            # The suggestion must include the generic contract options: every
            # tool accepts them, so a typo of "summary" on a tool without its
            # own params must not read "valid: (none)".
            valid_list = list(CONTRACT_PARAMS) + list(params)
            return None, (f'Unknown argument "{name}" for tool "{tool["name"]}";'
                          f' valid: {", ".join(valid_list)}')

        # JSON null means "not provided", not the literal string "None"
        if value is None:
            if params[name].get('required'):
                return None, f'Missing required argument "{name}"'

            continue

        (ok, normalized, error) = _validate_param(params[name], value)

        if not ok:
            return None, error

        param = params[name]

        if param.get('positional'):
            argv.append(str(normalized))
        elif param['type'] == 'boolean':
            if normalized:
                argv.append(param['flag'])
        else:
            argv.extend([param['flag'], str(normalized)])

    for param in tool.get('params', []):
        if param.get('required') and param['name'] not in arguments:
            return None, f'Missing required argument "{param["name"]}"'

    argv.extend(['--envelope', '--compact', '--budget-bytes', str(budget_bytes)])

    if page_size:
        argv.extend(['--page-size', str(page_size)])

    if cursor:
        argv.extend(['--cursor', cursor])

    if fields:
        argv.extend(['--fields', fields])

    if summary:
        argv.append('--summary')

    return argv, ''


def _cli_command():
    """Return the argv prefix that runs bmonitor_cli for this install."""

    wrapper = os.path.join(_INSTALL_PATH, 'bin', 'bmonitor_cli')

    if os.path.isfile(wrapper) and os.access(wrapper, os.X_OK):
        return [wrapper]

    return [sys.executable, os.path.join(_INSTALL_PATH, 'bin', 'bmonitor_cli.py')]


def run_tool(tool, arguments):
    """Run one tool and return (text, is_error)."""

    # Explicit null means "use the tool default"; only an explicit 0 means
    # "no paging". A bare `or` would turn None into 0 and silently disable
    # paging, so the default is resolved before the truthiness check.
    page_size_raw = arguments.pop('page_size', tool.get('page_size', DEFAULT_PAGE_SIZE))

    if page_size_raw is None:
        page_size = tool.get('page_size', DEFAULT_PAGE_SIZE)
    else:
        page_size = int(page_size_raw or 0)

    budget_raw = arguments.pop('budget_bytes', tool.get('budget_bytes', DEFAULT_BUDGET_BYTES))

    # Explicit null means "use the tool default"; only an explicit 0 disables
    # the budget
    if budget_raw is None:
        budget_bytes = tool.get('budget_bytes', DEFAULT_BUDGET_BYTES)
    else:
        budget_bytes = int(budget_raw or 0)

    # Same rule for summary: null falls back to the tool's default_summary
    # instead of coercing to False and flipping job_output into full text.
    summary_raw = arguments.pop('summary', tool.get('default_summary', False))

    if summary_raw is None:
        summary = _to_bool(tool.get('default_summary', False))
    else:
        summary = _to_bool(summary_raw)

    if not 0 <= page_size <= 5000:
        return json.dumps({'ok': False, 'error': 'page_size must be 0..5000'},
                          ensure_ascii=False), True

    if budget_bytes != 0 and not 1000 <= budget_bytes <= 1000000:
        return json.dumps({'ok': False, 'error': 'budget_bytes must be 0 or 1000..1000000'},
                          ensure_ascii=False), True

    (argv, error) = _build_argv(tool, arguments, page_size, budget_bytes, summary)

    if argv is None:
        return json.dumps({'ok': False, 'error': error}, ensure_ascii=False), True

    command = _cli_command() + argv
    timeout = tool.get('timeout', CLI_TIMEOUT)

    try:
        proc = subprocess.run(command, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired:
        return json.dumps({'ok': False, 'error': f'Query timed out after {timeout}s'}, ensure_ascii=False), True
    except Exception as exc:
        return json.dumps({'ok': False, 'error': f'Query failed: {exc}'}, ensure_ascii=False), True

    text = (proc.stdout or '').strip()

    if not text:
        detail = (proc.stderr or '').strip()[:500]
        return json.dumps({'ok': False, 'error': detail or 'Empty response from bmonitor_cli'},
                          ensure_ascii=False), True

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return json.dumps({'ok': False, 'error': 'Invalid JSON from bmonitor_cli',
                           'raw': text[:1000]}, ensure_ascii=False), True

    if not isinstance(payload, dict):
        return json.dumps({'ok': False, 'error': 'Unexpected non-object JSON from bmonitor_cli'},
                          ensure_ascii=False), True

    is_error = proc.returncode != 0 or payload.get('ok') is False

    return text, is_error


# ---------------------------------------------------------------------------
# JSON-RPC over stdio
# ---------------------------------------------------------------------------

def _public_tool(tool):
    """Return the MCP tool descriptor (name/description/inputSchema)."""

    properties = {
        'summary': {'type': 'boolean',
                    'description': '返回聚合摘要而不是明细（默认按工具决定）'},
        'cursor': {'type': 'string',
                   'description': '续取下一页（使用上次响应中的 next_cursor，配合分页/budget 截断结果）'},
        'fields': {'type': 'string',
                   'description': '仅保留指定字段（逗号分隔，如 "job_id,status"）'},
        'page_size': {'type': 'integer', 'minimum': 0, 'maximum': 5000,
                      'description': '每页行数，0=不分页；默认按工具决定'},
        'budget_bytes': {'type': 'integer', 'minimum': 0, 'maximum': 1000000,
                         'description': '输出字节预算；默认 60000，0=不限制'},
    }
    required = []

    for param in tool.get('params', []):
        schema = {'type': param['type']}

        if 'enum' in param:
            schema['enum'] = param['enum']

        if 'minimum' in param:
            schema['minimum'] = param['minimum']

        if 'maximum' in param:
            schema['maximum'] = param['maximum']

        if 'default' in param:
            schema['default'] = param['default']

        properties[param['name']] = schema

        if param.get('required'):
            required.append(param['name'])

    descriptor = {
        'name': tool['name'],
        'description': tool['description'],
        'inputSchema': {'type': 'object', 'properties': properties, 'additionalProperties': False},
    }

    if required:
        descriptor['inputSchema']['required'] = required

    return descriptor


def handle_request(message):
    """Handle one JSON-RPC request; return a response dict or None."""

    # JSON-RPC 2.0: a message without an id is a notification and MUST NOT
    # receive a response, even when the method is unknown
    if 'id' not in message:
        return None

    request_id = message.get('id')
    method = message.get('method', '')
    params = message.get('params', {})

    # JSON-RPC 2.0: method must be a string; anything else is an invalid
    # request (returning -32603 later would lie about the failure being ours)
    if not isinstance(method, str):
        return {
            'jsonrpc': '2.0',
            'id': request_id,
            'error': {'code': -32600, 'message': 'Invalid Request: method must be a string'},
        }

    if params is None:
        params = {}

    if not isinstance(params, dict):
        return {
            'jsonrpc': '2.0',
            'id': request_id,
            'error': {'code': -32602, 'message': 'params must be an object'},
        }

    if method == 'initialize':
        requested = params.get('protocolVersion') or PROTOCOL_VERSION

        return {
            'jsonrpc': '2.0',
            'id': request_id,
            'result': {
                'protocolVersion': requested,
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': SERVER_NAME, 'version': SERVER_VERSION},
            },
        }

    if method == 'notifications/initialized':
        return None

    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {}}

    if method == 'tools/list':
        return {
            'jsonrpc': '2.0',
            'id': request_id,
            'result': {'tools': [_public_tool(tool) for tool in TOOLS]},
        }

    if method == 'tools/call':
        name = params.get('name', '')
        raw_arguments = params.get('arguments') or {}

        if not isinstance(raw_arguments, dict):
            return {
                'jsonrpc': '2.0',
                'id': request_id,
                'error': {'code': -32602, 'message': 'arguments must be an object'},
            }

        arguments = dict(raw_arguments)
        tool = TOOL_MAP.get(name)

        if tool is None:
            return {
                'jsonrpc': '2.0',
                'id': request_id,
                'error': {'code': -32602, 'message': f'Unknown tool "{name}"'},
            }

        (text, is_error) = run_tool(tool, arguments)

        return {
            'jsonrpc': '2.0',
            'id': request_id,
            'result': {
                'content': [{'type': 'text', 'text': text}],
                'isError': bool(is_error),
            },
        }

    if method.startswith('notifications/'):
        return None

    return {
        'jsonrpc': '2.0',
        'id': request_id,
        'error': {'code': -32601, 'message': f'Method not found: {method}'},
    }


def main():
    """Serve MCP over stdin/stdout.

    stdout is reserved for JSON-RPC responses; diagnostics go to stderr
    """

    for line in sys.stdin:
        line = line.strip()

        if not line:
            continue

        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response = {'jsonrpc': '2.0', 'id': None,
                        'error': {'code': -32700, 'message': f'Parse error: {exc}'}}
            print(json.dumps(response, ensure_ascii=False), flush=True)
            continue

        # Valid JSON but not an object (number, string, array, ...) is an
        # invalid request per JSON-RPC 2.0 — answer with -32600 and keep
        # serving instead of crashing on message.get('id')
        if not isinstance(message, dict):
            response = {'jsonrpc': '2.0', 'id': None,
                        'error': {'code': -32600, 'message': 'Invalid Request: expected a JSON object'}}
            print(json.dumps(response, ensure_ascii=False), flush=True)
            continue

        try:
            response = handle_request(message)
        except Exception as exc:
            response = {'jsonrpc': '2.0', 'id': message.get('id'),
                        'error': {'code': -32603, 'message': f'Internal error: {exc}'}}

        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
