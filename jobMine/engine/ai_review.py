# -*- coding: utf-8 -*-
################################
# File Name   : ai_review.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : AI-assisted review of tune findings.
################################

import datetime
import hashlib
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request

from . import storage
from .profile import read_json
from .util import is_over_broad_pattern

REVIEW_SCHEMA_VERSION = 1
AUTO_CATEGORIES = {'tool_stage', 'generated_pattern'}
ALLOWED_DECISIONS = {'accept', 'reject', 'needs_review'}
ALLOWED_STAGES = {'dv', 'syn', 'sta', 'pd', 'pv', 'fv', 'dft', 'lint', 'analog',
                  'memory', 'emu', 'fpga', 'power'}
MAX_SAMPLES = 3
MAX_SAMPLE_CHARS = 300
AUTO_CONFIDENCE = 0.9


# A run of characters that can appear in a username or path segment. Matched
# against the known-user set so a username is masked wherever it appears: as a
# whole path segment (/ic/data/usr/<u>), a trailing segment (/scratch/<u>), a
# relative prefix (<u>/...), a CLI argument (--user <u>), or a bare token (a
# scope value that is just the directory name). Ordinary directories (src,
# bin, lib) are not in the user set and are left untouched.
_USER_TOKEN_RE = re.compile(r'[A-Za-z0-9._\-]+')
# Characters that may sit inside a username. A username glued to one of these
# on either side is a longer identifier, not a username plus a file suffix.
_USER_CHARS = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-')


def sanitize_sample(text, users=None):
    """Trim a sample and replace user directory names.

    users is the set of real cluster usernames; when given, any token equal to
    a known username is masked regardless of where it sits in the string.
    """

    value = (text or '').strip()[:MAX_SAMPLE_CHARS]
    value = re.sub(r'/users/[^/]+/', '/users/<user>/', value)
    value = re.sub(r'/home/[^/]+/', '/home/<user>/', value)

    if users:
        value = _USER_TOKEN_RE.sub(lambda match: _mask_token(match.group(0), users), value)

    return value


def _mask_token(token, users):
    """Mask a token that is a known username, keeping any leading dots.

    A file-derived extension can look like '.<surname>' (e.g. '.wang'); mask
    the name while keeping the dot so the extension shape survives.

    A username glued to a file suffix ('<user>.log', 'build_<user>_<date>.sh',
    '<user>.bak') is still a username leak. The one case that must stay
    untouched is a sibling identifier spelled '<user>_<word>' (e.g. 'shice_dut'):
    the underscore there is part of the name, not a separator before a suffix.
    """

    if token in users:
        return '<user>'

    stripped = token.lstrip('.')

    if stripped in users:
        return token[:len(token) - len(stripped)] + '<user>'

    # Longest first, then alphabetical: 'syven.wang' contains 'wang', and a
    # set's iteration order varies with the hash seed, so the order must not
    # decide the output. The alphabetical tie-break covers equal-length names.
    for user in sorted(users, key=lambda name: (-len(name), name)):
        for (prefix, suffix) in _glued_forms(token, user):
            if prefix and prefix[-1].isalpha():
                continue

            # Symmetric guard: a suffix that starts with a letter is the rest of
            # a longer identifier (bqueues, rootfs), not a glued file extension.
            if suffix and suffix[0].isalpha():
                continue

            if not _is_sibling_identifier(suffix):
                return prefix + '<user>' + suffix

    return token


def _glued_forms(token, user):
    """Yield (prefix, suffix) for every occurrence of user inside token."""

    start = 0

    while True:
        index = token.find(user, start)

        if index < 0:
            return

        yield (token[:index], token[index + len(user):])

        start = index + 1


def _is_sibling_identifier(suffix):
    """True when suffix marks the match as '<user>_<word>', a different name."""

    return len(suffix) > 1 and suffix[0] == '_' and suffix[1].isalpha()


def sanitize_value(value, users=None):
    """Apply sanitize_sample recursively to every string in a payload."""

    if isinstance(value, str):
        return sanitize_sample(value, users)

    if isinstance(value, (list, tuple)):
        return type(value)(sanitize_value(item, users) for item in value)

    if isinstance(value, dict):
        # Keys too: a tool name equal to an account name would otherwise leak
        # as a JSON key.
        return {sanitize_sample(key, users): sanitize_value(item, users)
                for key, item in value.items()}

    return value


def known_users(root, cluster):
    """Return the set of real usernames seen in this cluster's knowledge store.

    A missing/locked store or an old store without the table cannot be masked
    by username, so emit a one-line warning: the export still goes out with the
    generic /users/ and /home/ patterns only. Silence here would let the
    site-specific layout leak usernames with no trace.
    """

    flow_db = os.path.join(storage.store_dir(root, cluster), 'flow.db')

    try:
        connection = storage.connect_ro(flow_db)
    except Exception as error:  # noqa: BLE001 - never block the review on this
        print(f'*Warning*: cannot read users for sanitization from "{flow_db}": {error}',
              file=sys.stderr)

        return set()

    try:
        return {row[0] for row in connection.execute(
            "SELECT DISTINCT user FROM flow_day_user WHERE user != ''")}
    except Exception as error:  # noqa: BLE001 - old store without the table
        print(f'*Warning*: cannot read users for sanitization from "{flow_db}": {error}',
              file=sys.stderr)

        return set()
    finally:
        connection.close()


def evidence_items(report_dict, limit=200, users=None):
    """Build a flat, sanitized evidence list from tune_report.json."""

    items_list = []

    for index, row in enumerate((report_dict.get('review') or [])[:limit]):
        items_list.append({
            'id': f'review:{index}', 'category': 'command',
            'command': sanitize_sample(row.get('command', ''), users), 'jobs': row.get('jobs', 0),
            'users': row.get('users', 0),
            'suggestion': sanitize_value(row.get('suggestion', ''), users),
            'signals': sanitize_value(row.get('signals', {}), users),
            'samples': [sanitize_sample(item, users) for item in (row.get('samples') or [])[:MAX_SAMPLES]],
        })

    for index, row in enumerate((report_dict.get('generated_patterns_review') or [])[:limit]):
        items_list.append({
            'id': f'pattern:{index}', 'category': 'generated_pattern',
            'pattern': sanitize_sample(row.get('pattern', ''), users), 'variants': row.get('variants', 0),
            'jobs': row.get('jobs', 0), 'confidence': row.get('confidence', ''),
            'samples': [sanitize_sample(item, users) for item in (row.get('samples') or [])[:MAX_SAMPLES]],
        })

    for index, row in enumerate((report_dict.get('scope_candidates') or [])[:limit]):
        items_list.append({
            'id': f'scope:{index}', 'category': 'scope',
            'pattern': sanitize_sample(row.get('pattern', ''), users),
            'prefix': sanitize_sample(row.get('prefix', ''), users),
            'values': sanitize_value(row.get('values', 0), users), 'users': row.get('users', 0),
            'jobs': row.get('jobs', 0),
            'samples': [sanitize_sample(item, users) for item in (row.get('samples') or [])[:MAX_SAMPLES]],
        })

    for index, row in enumerate((report_dict.get('wrapper_candidates') or [])[:limit]):
        items_list.append({
            'id': f'wrapper:{index}', 'category': 'wrapper',
            'command': sanitize_sample(row.get('command', ''), users), 'jobs': row.get('jobs', 0),
            'users': row.get('users', 0), 'payload_tools': sanitize_value(row.get('payload_tools', {}), users),
            'samples': [sanitize_sample(item, users) for item in (row.get('samples') or [])[:MAX_SAMPLES]],
        })

    for index, (extension, count) in enumerate((report_dict.get('parser_needed') or {}).items()):
        items_list.append({
            'id': f'parser:{index}', 'category': 'parser',
            'extension': sanitize_sample(extension, users), 'jobs': count,
        })

    return items_list


def export_evidence(root, cluster, limit=200):
    """Read tune_report.json and return a sanitized evidence package."""

    path = os.path.join(storage.store_dir(root, cluster), 'tune_report.json')
    report_dict = read_json(path)

    if not report_dict:
        return {'schema_version': REVIEW_SCHEMA_VERSION, 'cluster': cluster,
                'generated_at': '', 'items': [], 'error': f'tune_report.json not found: {path}'}

    items_list = evidence_items(report_dict, limit, known_users(root, cluster))
    payload = {
        'schema_version': REVIEW_SCHEMA_VERSION, 'cluster': cluster,
        'generated_at': report_dict.get('generated_at', ''),
        'jobs': report_dict.get('jobs', 0),
        'items': items_list,
    }
    payload['evidence_hash'] = hashlib.sha256(
        json.dumps(items_list, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:16]

    return payload


def system_prompt():
    return (
        'You review cluster job-mining vocabulary findings. Return ONLY a JSON object:\n'
        '{"decisions":[{"id":"...","category":"...","decision":"accept|reject|needs_review",'
        '"confidence":0.0,"reason":"...","evidence_refs":["..."],"proposal":{}}]}\n'
        'Rules: every id and evidence_ref must exist in the input. Do not invent items.\n'
        'For items with category "command": reply with category "tool_stage" when the command '
        'is a stable tool worth keeping in the vocabulary (decision accept, with a proposal), '
        'or "noise" when it is a wrapper/one-off that should be ignored — never "command".\n'
        'tool_stage proposals need {"tool":"...","stage":"..."} where tool appears verbatim in a sample '
        'and stage is one of dv,syn,sta,pd,pv,fv,dft,lint,analog,memory,emu,fpga,power.\n'
        'generated_pattern proposals need {"pattern":"..."} that is a valid regex and matches '
        'at least one sample basename.\n'
        'For every other category, keep the item category. '
        'Use needs_review when evidence is insufficient.'
    )


def load_ai_settings(config=None, cluster=''):
    """Return AI endpoint settings from lsfMonitor's config_ai.py only.

    jobMine never stores AI credentials. When a cluster is given, its
    config_ai_<CLUSTER>.py override is applied, matching lsfMonitor's GUI.
    """

    try:
        from common import common_config

        ai_config = common_config.load_config('ai', cluster)
        return (getattr(ai_config, 'ai_api_base_url', '') or '',
                getattr(ai_config, 'ai_api_key', '') or '',
                getattr(ai_config, 'ai_model_name', '') or '')
    except Exception:
        return '', '', ''


def write_review_raw(root, cluster, evidence_dict, raw):
    """Persist the last AI review round-trip for audit.

    applied/rejected counts cannot distinguish "the model returned no
    decisions" from "the model said needs_review on everything"; the raw
    reply is the only way to tell them apart afterwards.
    """

    path = os.path.join(storage.store_dir(root, cluster), 'ai_review_last.json')
    payload = {'cluster': cluster,
               'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
               'items': len(evidence_dict.get('items') or []),
               'evidence_hash': evidence_dict.get('evidence_hash', ''),
               'response': raw}
    tmp_path = path + '.tmp'

    # Best effort: a store that cannot be written (read-only, missing) must
    # not fail the review itself.
    try:
        with open(tmp_path, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

        os.replace(tmp_path, path)
    except OSError as warning:
        print(f'*Warning*: cannot persist AI review reply: {warning}', file=sys.stderr)


def last_evidence_hash(root, cluster):
    """Return the evidence hash of the last stored review, '' when unknown."""

    path = os.path.join(storage.store_dir(root, cluster), 'ai_review_last.json')
    payload = read_json(path)

    return str(payload.get('evidence_hash') or '')


def run_review(root, cluster, config=None, dry_run=False):
    """Run one AI review after tune; never raise into the build."""

    if not getattr(config, 'ai_review', False):
        return {'skipped': 'disabled'}

    base_url, api_key, model_name = load_ai_settings(config, cluster)

    if not (base_url and api_key and model_name):
        return {'skipped': 'AI not configured'}

    try:
        evidence_dict = export_evidence(root, cluster)

        if not evidence_dict.get('items'):
            return {'skipped': 'no review items'}

        # The same evidence package yields the same review; re-asking the
        # model costs up to 300s per refresh and, since its replies vary,
        # would append rules on every run for an unchanged input. A dry run
        # is a preview and must not silence the next real review.
        if not dry_run and evidence_dict.get('evidence_hash') and \
                evidence_dict.get('evidence_hash') == last_evidence_hash(root, cluster):
            return {'skipped': 'evidence unchanged'}

        review_dict, raw = call_ai(evidence_dict, base_url, api_key, model_name)
        valid_list, rejected_list = validate_review(evidence_dict, review_dict)
        needs_count = sum(1 for decision in valid_list
                          if decision.get('decision') == 'needs_review')
        record = apply_review(root, cluster, {'decisions': valid_list}, dry_run=dry_run)
        # A skipped apply (profile_auto unreadable) or a dry run did not take
        # effect: keep the audit reply but store no hash, so the same evidence
        # is reviewed again instead of being silenced by the skip above.
        stored_dict = evidence_dict

        if dry_run or record.get('skipped'):
            stored_dict = dict(evidence_dict, evidence_hash='')

        write_review_raw(root, cluster, stored_dict, raw)

        return {'applied': record.get('applied', []), 'rejected': len(rejected_list),
                'decisions': len(valid_list), 'needs_review': needs_count,
                'dry_run': dry_run}
    except Exception as error:  # noqa: BLE001 - AI must not break jobmine_build
        print(f'*Warning*: AI review skipped: {error}', file=sys.stderr)

        return {'error': str(error)}


def endpoint_url(base_url, model_name):
    """Build an endpoint URL from the configured base, accepting with or without /v1."""

    url = (base_url or '').rstrip('/')

    if not any(f'/v{number}' in url for number in range(1, 10)):
        url += '/v1'

    if 'claude' in model_name.lower():
        return url if url.endswith('/messages') else url + '/messages'

    return url if url.endswith('/chat/completions') else url + '/chat/completions'


def call_ai(evidence_dict, base_url, api_key, model_name, timeout=300):
    """Call an OpenAI- or Anthropic-compatible chat endpoint and parse JSON.

    A full evidence package (200 items with samples) makes the model generate
    one decision per item; 120s was not enough for that reply on a busy
    endpoint, so the default budget covers a full-size round-trip. A reply
    occasionally contains malformed JSON around a long sample string, so one
    malformed reply is retried once before giving up.
    """

    if not base_url or not api_key or not model_name:
        raise RuntimeError('AI is not configured: ai_api_base_url/ai_api_key/ai_model_name')

    user_prompt = ('Review the following evidence package and return the JSON decisions.\n'
                   + json.dumps(evidence_dict, ensure_ascii=False))
    headers = {'Content-Type': 'application/json'}
    url = endpoint_url(base_url, model_name)

    if 'claude' in model_name.lower():
        payload = {'model': model_name, 'max_tokens': 4096,
                   'system': system_prompt(),
                   'messages': [{'role': 'user', 'content': user_prompt}]}
        headers['x-api-key'] = api_key
        headers['anthropic-version'] = '2023-06-01'
    else:
        payload = {'model': model_name, 'temperature': 0,
                   'messages': [{'role': 'system', 'content': system_prompt()},
                                {'role': 'user', 'content': user_prompt}]}
        headers['Authorization'] = f'Bearer {api_key}'

    request = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'),
                                     headers=headers, method='POST')

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode('utf-8', errors='replace')
    except urllib.error.HTTPError as error:
        detail = error.read().decode('utf-8', errors='replace')[:1000]
        raise RuntimeError(f'AI HTTP {error.code}: {detail}') from error
    except urllib.error.URLError as error:
        raise RuntimeError(f'AI connection failed: {error.reason}') from error

    data_dict = json.loads(body)

    if 'claude' in model_name.lower():
        content = ''.join(block.get('text', '') for block in data_dict.get('content', []))
    else:
        choices_list = data_dict.get('choices') or []
        content = choices_list[0].get('message', {}).get('content', '') if choices_list else ''

    try:
        return parse_json_content(content), body
    except ValueError:
        # One retry: a reply this long occasionally carries a stray quote
        # inside a sample string, and a fresh call usually comes back clean.
        retry_request = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'),
                                               headers=headers, method='POST')

        with urllib.request.urlopen(retry_request, timeout=timeout) as response:
            retry_body = response.read().decode('utf-8', errors='replace')

        retry_dict = json.loads(retry_body)

        if 'claude' in model_name.lower():
            retry_content = ''.join(block.get('text', '')
                                    for block in retry_dict.get('content', []))
        else:
            retry_choices = retry_dict.get('choices') or []
            retry_content = (retry_choices[0].get('message', {}).get('content', '')
                             if retry_choices else '')

        return parse_json_content(retry_content), retry_body


def parse_json_content(content):
    """Extract the first JSON object from a model response."""

    text = (content or '').strip()

    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)

    start = text.find('{')

    if start == -1:
        raise ValueError(f'model did not return JSON: {text[:300]}')

    try:
        result, _ = json.JSONDecoder().raw_decode(text, start)
    except json.JSONDecodeError as error:
        raise ValueError(f'model did not return JSON: {text[:300]}') from error

    return result


def validate_review(evidence_dict, review_dict):
    """Validate decisions against the evidence package; return (valid, rejected)."""

    items_dict = {item['id']: item for item in evidence_dict.get('items', [])}
    valid_list, rejected_list = [], []

    for decision in (review_dict.get('decisions') or []):
        # F41718: the model output is untrusted — a non-dict element must
        # reject that one decision, not raise AttributeError and discard
        # every earlier valid decision
        if not isinstance(decision, dict):
            rejected_list.append({'decision': decision, 'reason': 'invalid decision shape'})
            continue

        identifier = str(decision.get('id') or '')
        item = items_dict.get(identifier)
        reason = ''

        if item is None:
            reason = 'unknown id'
        elif decision.get('category') not in (item['category'],) and not (
                item['category'] == 'command' and decision.get('category') in ('noise', 'tool_stage')):
            reason = 'category mismatch'
        elif decision.get('decision') not in ALLOWED_DECISIONS:
            reason = 'invalid decision'
        else:
            try:
                confidence = float(decision.get('confidence'))
            except (TypeError, ValueError):
                confidence = -1

            if not math.isfinite(confidence) or confidence < 0 or confidence > 1:
                reason = 'invalid confidence'
            elif decision.get('decision') == 'accept':
                proposal = decision.get('proposal') or {}

                # F21080: the model output is untrusted — a non-dict proposal
                # must reject this one decision, not raise AttributeError and
                # discard every earlier valid decision
                if not isinstance(proposal, dict):
                    reason = 'invalid proposal'
                elif decision['category'] == 'tool_stage':
                    tool = str(proposal.get('tool') or '')
                    stage = str(proposal.get('stage') or '')
                    samples = item.get('samples') or []

                    if not tool or not any(tool in sample for sample in samples):
                        reason = 'tool not found in samples'
                    elif stage not in ALLOWED_STAGES:
                        reason = 'invalid stage'
                elif decision['category'] == 'generated_pattern':
                    pattern = str(proposal.get('pattern') or '')

                    try:
                        compiled = re.compile(pattern)
                    except re.error:
                        reason = 'invalid regex'

                    if not reason and not any(compiled.search(sample)
                                              for sample in (item.get('samples') or [])):
                        reason = 'pattern does not match samples'
                    elif not reason and is_over_broad_pattern(pattern):
                        reason = 'pattern too broad'
                    elif not reason:
                        # The model may only accept or reject the tune-discovered
                        # pattern, never widen it: pin the applied regex to the
                        # structured template pattern (full-anchored, already
                        # filtered by variants>=min and avg_jobs<=max). This
                        # closes the "AI rewrites '^run' and collapses flows"
                        # path at the accept/reject boundary. A missing canonical
                        # pattern is fail-closed (reject), never trust the model.
                        canonical = str(item.get('pattern') or '')

                        if not canonical:
                            reason = 'missing canonical pattern'
                        else:
                            decision.setdefault('proposal', {})['pattern'] = canonical

        (valid_list if not reason else rejected_list).append(
            {'decision': decision, 'reason': reason} if reason else decision)

    return valid_list, rejected_list


def apply_review(root, cluster, review_dict, dry_run=True):
    """Apply high-confidence auto decisions to profile_auto.json with a backup."""

    base = storage.store_dir(root, cluster)
    auto_path = os.path.join(base, 'profile_auto.json')
    log_path = os.path.join(base, 'review_log.jsonl')
    data_dict = read_json(auto_path, strict=True)
    auto_writable = data_dict is not None

    if not auto_writable:
        # A corrupt profile_auto.json must not be overwritten with a review-only
        # state; skip this round so the previously learned rules survive.
        print(f'*Warning*: cannot read "{auto_path}", review not applied', file=sys.stderr)
        data_dict = {}

    applied_list = []

    for decision in review_dict.get('decisions') or []:
        # Model output is untrusted input: reject anything that is not the
        # expected object shape instead of raising AttributeError.
        if not isinstance(decision, dict):
            continue

        if decision.get('category') not in AUTO_CATEGORIES:
            continue

        if decision.get('decision') != 'accept':
            continue

        try:
            confidence = float(decision.get('confidence'))
        except (TypeError, ValueError):
            continue

        if not math.isfinite(confidence) or confidence < AUTO_CONFIDENCE:
            continue

        proposal = decision.get('proposal') or {}

        if not isinstance(proposal, dict):
            continue

        if decision['category'] == 'tool_stage':
            stage = str(proposal.get('stage') or '')
            tool = str(proposal.get('tool') or '')

            # Same schema checks as validate_review: apply_review is also
            # called directly, so it must not write an invalid stage.
            if not stage or not tool or stage not in ALLOWED_STAGES:
                continue

            tools_list = data_dict.setdefault('stage_tools', {}).setdefault(stage, [])

            if tool not in tools_list:
                tools_list.append(tool)
                applied_list.append({'category': 'tool_stage', 'tool': tool, 'stage': stage})
        else:
            pattern = str(proposal.get('pattern') or '')

            if not pattern:
                continue

            try:
                re.compile(pattern)
            except re.error:
                continue

            # Defense in depth: never write a grossly over-broad pattern even
            # when apply_review is called without validate_review.
            if is_over_broad_pattern(pattern):
                continue

            patterns_list = data_dict.setdefault('generated_head_patterns', [])

            if pattern not in patterns_list:
                patterns_list.append(pattern)
                applied_list.append({'category': 'generated_pattern', 'pattern': pattern})

    record = {'time': datetime.datetime.now().isoformat(timespec='seconds'),
              'cluster': cluster, 'dry_run': dry_run, 'applied': applied_list,
              'decisions': len(review_dict.get('decisions') or [])}
    persist_failed = bool(applied_list) and not dry_run and not auto_writable

    if persist_failed:
        # The write is skipped below, so the record must not claim the
        # decisions took effect: keep them under 'blocked' for the audit log.
        record['blocked'] = applied_list
        record['applied'] = []
        record['skipped'] = 'profile_auto_unreadable'

    if applied_list and not dry_run and auto_writable:
        backup_dir = os.path.join(base, 'backup')
        backup_path = os.path.join(backup_dir, os.path.basename(auto_path) + '.bak.'
                                   + datetime.datetime.now().strftime('%Y%m%d%H%M%S'))

        if os.path.isfile(auto_path):
            try:
                os.makedirs(backup_dir, exist_ok=True)

                with open(auto_path, encoding='utf-8') as source, \
                     open(backup_path, 'w', encoding='utf-8') as target:
                    target.write(source.read())
            except OSError:
                backup_path = ''

        tmp_path = auto_path + '.tmp'

        with open(tmp_path, 'w', encoding='utf-8') as handle:
            json.dump(data_dict, handle, ensure_ascii=False, indent=2)
            handle.write('\n')

        os.replace(tmp_path, auto_path)

        if backup_path:
            record['backup'] = backup_path

    with open(log_path, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + '\n')

    return record
