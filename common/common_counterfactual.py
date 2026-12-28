# -*- coding: utf-8 -*-
################################
# File Name   : common_counterfactual.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Counterfactual evaluation for PEND diagnoses: re-run the
#               feasibility check with one input changed, testing deterministic
#               constraints only
################################

import re


def split_host_spec(value):
    """Parse a Specified Hosts value ("2*hostA:hostB") into a host set."""
    hosts = set()

    for token in re.split(r'[:\s]+', str(value or '')):
        token = token.strip()

        if not token:
            continue

        match = re.match(r'^\d+\*(\S+)$', token)
        hosts.add(match.group(1) if match else token)

    return hosts


def resolve_scope(specified_hosts, queue, queue_members, known_hosts=None):
    """
    Decide which hosts the feasibility test may consider.

    Returns (allowed_hosts or None, scope_text, filtered). None means "use
    every host"; filtered=False tells evaluate() that the range could not be
    narrowed, so a "yes" must be downgraded to "maybe".

    known_hosts lets the caller drop names that are not real hosts. A
    Specified Hosts value is often a host group (bsub -m flow); such a name
    would empty the candidate set, so it falls through to the queue members
    instead of producing an "unknown" answer with a misleading reason.
    """
    specified = split_host_spec(specified_hosts)

    if specified:
        if known_hosts:
            specified &= set(known_hosts)

        if specified:
            return (specified, '作业指定的主机', True)

    members = set(queue_members or [])

    if members:
        return (members, f'队列 {queue} 的成员主机', True)

    return (None, '全集群 open 主机（未按队列/指定主机过滤）', False)


def _can_run(host, slots, mem_mb):
    """Return True when one candidate host can fit the request right now."""
    if str(host.get('status', '')) != 'ok':
        return False

    free_slots = host.get('free_slots')

    if free_slots is None or slots > free_slots:
        return False

    if mem_mb is not None:
        free_mem = host.get('free_mem_mb')

        if free_mem is None or mem_mb > free_mem:
            return False

    return True


def _count_runnable(hosts, slots, mem_mb):
    return sum(1 for host in hosts if _can_run(host, slots, mem_mb))


def _slot_ok_hosts(hosts, slots):
    """Hosts that are open with enough slots, ignoring memory."""

    return [host for host in hosts
            if str(host.get('status', '')) == 'ok'
            and host.get('free_slots') is not None
            and host.get('free_slots') >= slots]


def _all_memory_unknown(hosts):
    """True when none of the given hosts reports available memory."""

    return all(host.get('free_mem_mb') is None for host in hosts)


def _alternatives(job, hosts):
    """Build the list of single-change alternatives to test."""
    slots = job.get('slots')
    mem_mb = job.get('mem_request_mb')
    mem_mb = int(mem_mb) if mem_mb else mem_mb
    alternatives = []

    if slots and slots > 1:
        alternatives.append({'change': f'slots {slots} -> 1', 'slots': 1, 'mem_mb': mem_mb})

    if mem_mb:
        alternatives.append({'change': f'mem {mem_mb} MB -> {mem_mb // 2} MB', 'slots': slots, 'mem_mb': mem_mb // 2})
        alternatives.append({'change': f'mem {mem_mb} MB -> {mem_mb // 4} MB', 'slots': slots, 'mem_mb': mem_mb // 4})

    return alternatives


def evaluate(job, hosts, scope='', filtered=True):
    """
    Answer "if I change one thing, can it start now?" with current host data.

    job: {'slots': int or None, 'mem_request_mb': int or None,
          'select': str or '' (e.g. 'select[cs]' — a custom resource
          constraint this check cannot evaluate)}
    hosts: [{'host', 'status', 'free_slots', 'free_mem_mb'}, ...]
    scope: human-readable candidate range (specified hosts / queue members)
    filtered: False when the candidate range could not be narrowed. A "yes"
          over the whole cluster may be wrong for this job, so it is
          downgraded to "maybe" instead of being stated as fact.

    Returns a dict with the current answer plus one entry per alternative;
    every entry carries its assumption so the reader knows what "now" means.
    """
    slots = job.get('slots')
    mem_mb = job.get('mem_request_mb')

    if slots is None and mem_mb is None:
        return {
            'question': '调整 slots/内存后现在能开始吗？',
            'result': 'unknown',
            'reason': '作业未解析到 slot/内存请求，无法试算',
        }

    if slots is None:
        slots = 1

    if not hosts:
        return {
            'question': '按当前请求，现在有主机能立即开始吗？',
            'result': 'unknown',
            'reason': '未获取到候选主机数据（bhosts/lsload 为空或解析失败）',
            'assumption': '无主机数据，无法试算',
            'tested': [],
        }

    runnable = _count_runnable(hosts, slots, mem_mb)
    assumption = f'候选主机范围：{scope}' if scope else '候选主机为全集群 open 主机'
    assumption += '，且假设主机状态在试算期间不变'
    caveats = []
    alt_caveats = []

    if not filtered:
        caveats.append('未能按队列成员/指定主机过滤候选主机，结果可能过于乐观')

    result = {
        'question': '按当前请求，现在有主机能立即开始吗？',
        'result': 'yes' if runnable > 0 else 'no',
        'reason': f'{runnable} 台候选主机当前可满足（slot>={slots}' + (f'，mem>={mem_mb}MB' if mem_mb else '') + '）',
        'assumption': assumption,
        'tested': [],
    }

    # lsload failing leaves every host without memory data while bhosts still
    # reports slots. Those hosts are then rejected by _can_run, so the answer
    # reads "0 hosts can fit (mem>=X)" — a definitive no that claims memory was
    # checked. Report the missing data instead of a false verdict.
    slot_ok = _slot_ok_hosts(hosts, slots)

    if runnable == 0 and mem_mb and slot_ok and _all_memory_unknown(slot_ok):
        result['result'] = 'unknown'
        result['reason'] = ('内存数据缺失（lsload 未返回可用内存），无法判断'
                            f'{len(slot_ok)} 台 slot 足够的主机能否满足 mem>={mem_mb}MB')
        result['assumption'] = assumption + '；内存数据不可用'

    # A "yes" computed over hosts this job cannot actually use is not proof
    if runnable > 0 and not filtered:
        result['result'] = 'maybe'

    # A select[...] custom resource constraint cannot be checked here; a
    # plain "yes" would be over-confident when that constraint is the real
    # blocker, so downgrade to "maybe" and say why — in the overall answer AND
    # in every alternative, so a later reader quoting only an alternative is
    # still warned
    select = str(job.get('select') or '').strip()

    if select:
        result['result'] = 'maybe' if runnable > 0 else result['result']
        caveats.append(f'请求含 {select} 资源约束，试算仅覆盖 slot/内存——结果可能过于乐观')
        alt_caveats.append(f'含 {select} 约束未试算，结论仅供参考')

    # A span[hosts=N] multi-host request needs N hosts at once; the test
    # above checks one host only, so warn instead of guessing
    # (span[hosts=1] is the common single-host form and needs no warning)
    span_hosts = job.get('span_hosts')

    if span_hosts and span_hosts > 1:
        caveats.append(f'多主机作业（span[hosts={span_hosts}]）按单主机试算——结果可能过于乐观')
        alt_caveats.append('多主机作业按单主机试算，结论仅供参考')

    if caveats:
        result['caveat'] = '；'.join(caveats)

    for alt in _alternatives({'slots': slots, 'mem_request_mb': mem_mb}, hosts):
        count = _count_runnable(hosts, alt['slots'], alt['mem_mb'])
        alt_result = 'yes' if count > 0 else 'no'

        if count > 0 and not filtered:
            alt_result = 'maybe'

        # Same missing-data guard as the main verdict: an alternative rejected
        # only because memory data is absent must not read as "lowering the
        # request does not help either"
        alt_slot_ok = _slot_ok_hosts(hosts, alt['slots'])

        if count == 0 and alt['mem_mb'] and alt_slot_ok and _all_memory_unknown(alt_slot_ok):
            alt_result = 'unknown'

        tested = {
            'change': alt['change'],
            'result': alt_result,
            'runnable_hosts': count,
        }

        if alt_caveats:
            tested['caveat'] = '；'.join(alt_caveats)

        result['tested'].append(tested)

    return result
