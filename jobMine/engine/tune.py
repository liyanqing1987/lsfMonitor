# -*- coding: utf-8 -*-
################################
# File Name   : tune.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Profile tuning: derive environment knowledge from the mined job
#               history.
################################

import collections
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3

from common import common
from . import command, storage
from .profile import read_json

FILE_REF_PATTERN = re.compile(r'([\w./\-]+\.([A-Za-z][A-Za-z0-9]{0,7}))\b')
MIN_JOBS = 50
REVIEW_LIMIT = 50
PARSER_MIN_REFS = 100
MAX_CPU_SAMPLES = 5000
MAX_SCOPE_VALUES = 5000
REPORT_KEEP = 10

# Pre-write crash backups: only the newest few carry any recovery value.
BAK_KEEP = 3

# Store-root files written by older layouts; moved into backup/ on sight.
LEGACY_PATTERNS = ('profile_auto.json.bak.*', 'tune_report_20*.json')


def backup_dir_for(path):
    """The store's backup/ directory for generated history files."""

    return os.path.join(os.path.dirname(path), 'backup')


def migrate_legacy_backups(base):
    """Move root-level backup files into backup/ and prune old .bak copies.

    Older layouts wrote the pre-write .bak copies and the per-run tune_report
    history next to the live files; on sight they move into backup/, where
    tune keeps BAK_KEEP crash backups and REPORT_KEEP report snapshots.
    """

    backup_dir = os.path.join(base, 'backup')
    moved = 0

    try:
        for pattern in LEGACY_PATTERNS:
            for path in glob.glob(os.path.join(base, pattern)):
                try:
                    os.makedirs(backup_dir, exist_ok=True)
                    os.replace(path, os.path.join(backup_dir, os.path.basename(path)))
                    moved += 1
                except OSError:
                    pass

        prune_backups(backup_dir)
    except OSError:
        pass

    return moved


def prune_backups(backup_dir):
    """Keep only the newest BAK_KEEP pre-write .bak copies."""

    if not os.path.isdir(backup_dir):
        return 0

    removed = 0

    for old_path in sorted(glob.glob(os.path.join(backup_dir, '*.bak.*')))[:-BAK_KEEP]:
        try:
            os.remove(old_path)
            removed += 1
        except OSError:
            pass

    return removed


def write_json_atomic(path, payload):
    """Write JSON through a backup + temp file so a crash cannot corrupt it.

    The pre-write backup lands in backup/, not next to the live file, so the
    store root keeps only current artifacts.
    """

    if os.path.isfile(path):
        backup_dir = backup_dir_for(path)

        try:
            os.makedirs(backup_dir, exist_ok=True)
            backup_path = os.path.join(backup_dir,
                                       os.path.basename(path) + '.bak.'
                                       + datetime.datetime.now().strftime('%Y%m%d%H%M%S'))
            shutil.copy2(path, backup_path)
        except OSError:
            pass

    temporary_path = path + '.tmp'

    with open(temporary_path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write('\n')

    os.replace(temporary_path, path)


def tune_threshold(profile, key, default):
    """Return a profile-overridable tune threshold."""

    try:
        return int((getattr(profile, 'tune_thresholds', {}) or {}).get(key, default))
    except (TypeError, ValueError):
        return default


def hard_reject_head(head, profile):
    """Return True for generated/normalized heads that must never become tools."""

    if not head or '<N>' in head:
        return True

    if any(pattern.search(head) for pattern in profile.generated_head_patterns):
        return True

    # task_31_0_123 style wrappers survive normalization as task_31_0_<N>.
    return bool(re.search(r'_\d+_\d+$', head))


def stage_hint(cwd, profile):
    """Infer a design stage from a working directory path."""

    for stage in profile.stage_list:
        if f'/{stage}/' in (cwd or '') or (cwd or '').endswith(f'/{stage}'):
            return profile.canonical_stage(stage)

    return ''


GENERATED_MIN_VARIANTS = 20
GENERATED_HIGH_VARIANTS = 50
GENERATED_MAX_AVG_JOBS = 2.0
HEX_TOKEN_PATTERN = re.compile(r'[0-9a-f]{8,}')
NUM_TOKEN_PATTERN = re.compile(r'\d+')


def head_template(head):
    """Reduce one command head to a template by masking hex ids and numbers."""

    template = HEX_TOKEN_PATTERN.sub('<HEX>', head.lower())

    return NUM_TOKEN_PATTERN.sub('<N>', template)


def template_to_pattern(template):
    """Turn a masked template back into a regular expression pattern."""

    parts_list = re.split(r'(<HEX>|<N>)', template)
    pieces_list = []

    for part in parts_list:
        if part == '<HEX>':
            pieces_list.append('[0-9a-f]{8,}')
        elif part == '<N>':
            pieces_list.append(r'\d+')
        elif part:
            pieces_list.append(re.escape(part))

    return '^' + ''.join(pieces_list) + '$'


def discover_generated_patterns(heads_dict, profile):
    """Discover machine-generated script patterns from the head distribution.

    A generated family shows one masked template with many distinct identities,
    each running only a handful of times (per-run wrapper scripts). Families
    already covered by the profile are skipped.
    """

    templates_dict = {}

    for head, jobs in heads_dict.items():
        template = head_template(head)
        entry = templates_dict.setdefault(template, {'variants': 0, 'jobs': 0, 'samples': []})
        entry['variants'] += 1
        entry['jobs'] += jobs

        if len(entry['samples']) < 3:
            entry['samples'].append(head)

    candidates_list = []

    for template, entry in templates_dict.items():
        avg_jobs = entry['jobs'] / entry['variants'] if entry['variants'] else 0

        if (entry['variants'] < tune_threshold(profile, 'generated_min_variants', GENERATED_MIN_VARIANTS)
                or avg_jobs > float((getattr(profile, 'tune_thresholds', {}) or {}).get(
                    'generated_max_avg_jobs', GENERATED_MAX_AVG_JOBS))):
            continue

        if all(any(pattern.search(sample) for pattern in profile.generated_head_patterns)
               for sample in entry['samples']):
            continue

        candidates_list.append({
            'pattern': template_to_pattern(template),
            'template': template,
            'variants': entry['variants'],
            'jobs': entry['jobs'],
            'avg_jobs': round(avg_jobs, 2),
            'samples': entry['samples'],
            'confidence': 'high' if entry['variants'] >= tune_threshold(
                profile, 'generated_high_variants', GENERATED_HIGH_VARIANTS) else 'medium',
        })

    return sorted(candidates_list, key=lambda item: -item['variants'])


JOB_NAME_SEPARATOR_CANDIDATES = ['___', '__', '--', '::', '||']
SCOPE_MIN_VALUES = 3
SCOPE_MAX_VALUES = 500
SCOPE_MIN_USERS = 2
SCOPE_MIN_JOBS = 1000
EXTENSION_MIN_REFS = 1000
WRAPPER_MIN_JOBS = 50
WRAPPER_ARG_SKIP_PATTERN = re.compile(r'^(\d+|-[^\s]*|[A-Za-z_]\w*=\S*)$')


def coverage_of(counter, profile):
    """Return (classified_jobs, total_jobs, unknown_jobs)."""

    total = sum(counter.values())
    unknown = 0

    for skeleton, count in counter.items():
        if not skeleton.startswith('cmd:'):
            continue

        head = skeleton[4:]

        if not profile.stage_of_tool(head) and not profile.is_noise(head) and head not in profile.shell_commands:
            unknown += count

    return total - unknown, total, unknown


class TuneScan:
    """One-pass, bounded-memory accumulator for tune analyses."""

    def __init__(self, profile, registered_extensions):
        self.profile = profile
        self.registered_extensions = registered_extensions
        self.counter = collections.Counter()
        self.evidence_dict = {}
        self.heads_dict = collections.Counter()
        self.separator_hits = collections.Counter()
        self.total_names = 0
        self.scope_groups = {}
        self.wrapper_dict = {}
        self.extension_counter = collections.Counter()
        self.parser_counter = collections.Counter()
        self.jobs = 0
        # A day's jobs repeat the same command string many times; the skeleton
        # and payload segment only depend on the command text (the profile is
        # fixed for one scan), so derive them once per distinct command.
        self.command_cache = {}

    def add(self, command_text, user, cwd, cpu_seconds, job_name):
        self.jobs += 1
        command_text = command_text or ''
        cached = self.command_cache.get(command_text)

        if cached is None:
            skeleton_text = command.skeleton(command_text, self.profile)
            text = command.main_segment(command_text, self.profile)
            cached = (skeleton_text, text)

            if len(self.command_cache) < 200000:
                self.command_cache[command_text] = cached

        skeleton, text = cached
        self.counter[skeleton] += 1

        if skeleton.startswith('cmd:'):
            head = skeleton[4:]

            if not self.profile.stage_of_tool(head) and not self.profile.is_noise(head) \
                    and head not in self.profile.shell_commands:
                entry = self.evidence_dict.setdefault(head, {
                    'jobs': 0, 'users': set(), 'cpu_list': [], 'samples': [],
                    'cwd_list': [], 'invoked_by': set()})
                entry['jobs'] += 1
                entry['users'].add(user)

                if cpu_seconds and len(entry['cpu_list']) < MAX_CPU_SAMPLES:
                    entry['cpu_list'].append(cpu_seconds)

                if len(entry['samples']) < 3:
                    entry['samples'].append(command_text[:200])

                if len(entry['cwd_list']) < 5:
                    entry['cwd_list'].append(cwd or '')

        words_list = text.split()

        if words_list:
            head = os.path.basename(words_list[0])

            if head.endswith(self.profile.script_extensions):
                self.heads_dict[head] += 1

            self._add_wrapper(head, words_list, command_text, user)

        if job_name:
            self.total_names += 1

            for separator in sorted(JOB_NAME_SEPARATOR_CANDIDATES, key=len, reverse=True):
                if separator in job_name:
                    self.separator_hits[separator] += 1
                    break

        self._add_scope(cwd or '', user)
        self._add_extensions(command_text)

    def _add_scope(self, cwd, user):
        all_parts_list = [part for part in cwd.split('/') if part]
        parts_list = all_parts_list[-4:]

        for index, part in enumerate(parts_list):
            prefix = part.split('_')[0] + '_' if '_' in part else part

            if len(prefix) < 3:
                continue

            position = len(all_parts_list) - len(parts_list) + index - 1
            parent = all_parts_list[position] if position >= 0 else ''
            entry = self.scope_groups.setdefault(prefix, {
                'values': set(), 'users': set(), 'jobs': 0, 'parents': collections.Counter()})

            if len(entry['values']) < MAX_SCOPE_VALUES:
                entry['values'].add(part)

            entry['users'].add(user)
            entry['jobs'] += 1
            entry['parents'][parent] += 1

    def _add_wrapper(self, head, words_list, command_text, user):
        first_word = words_list[0]
        path_like = '/' in first_word and not first_word.startswith(('./', '../'))

        if (len(words_list) < 2 or not head or path_like
                or head in self.profile.unwrap_utilities or head in self.profile.shell_commands
                or self.profile.is_noise(head) or self.profile.is_known_tool(head)
                or head.endswith(self.profile.script_extensions)
                or command.is_junk_head(head, self.profile)
                or command.is_generated_head(head, self.profile)):
            return

        payload = ''

        for word in words_list[1:6]:
            if WRAPPER_ARG_SKIP_PATTERN.match(word):
                continue

            base = os.path.basename(word.strip('"\''))

            if self.profile.is_known_tool(base):
                payload = base

            break

        if not payload:
            return

        entry = self.wrapper_dict.setdefault(head, {
            'jobs': 0, 'users': set(), 'payloads': collections.Counter(), 'samples': []})
        entry['jobs'] += 1
        entry['users'].add(user)
        entry['payloads'][payload] += 1

        if len(entry['samples']) < 3:
            entry['samples'].append(command_text[:160])

    def _add_extensions(self, command_text):
        for matched in FILE_REF_PATTERN.finditer(command_text):
            extension = '.' + matched.group(2).lower()
            self.extension_counter[extension] += 1

            if extension not in self.registered_extensions:
                self.parser_counter[extension] += 1

    def finish(self):
        """Return the same structures the old multi-pass functions produced."""

        separator_dict = None

        if self.total_names and self.separator_hits:
            separator, count = self.separator_hits.most_common(1)[0]
            share = count / self.total_names
            separator_dict = {
                'separator': separator, 'names': count, 'total': round(self.total_names),
                'share': round(share, 3), 'current': self.profile.job_name_separator,
                'auto': share >= float((getattr(self.profile, 'tune_thresholds', {}) or {}).get(
                            'separator_min_share', 0.5)) and count >= tune_threshold(
                            self.profile, 'separator_min_names', 100)
                        and separator != self.profile.job_name_separator,
            }

        scope_candidates = []

        for prefix, entry in self.scope_groups.items():
            if not (tune_threshold(self.profile, 'scope_min_values', SCOPE_MIN_VALUES)
                    <= len(entry['values']) <= tune_threshold(
                        self.profile, 'scope_max_values', SCOPE_MAX_VALUES)):
                continue

            if (len(entry['users']) < tune_threshold(self.profile, 'scope_min_users', SCOPE_MIN_USERS)
                    or entry['jobs'] < tune_threshold(self.profile, 'scope_min_jobs', SCOPE_MIN_JOBS)):
                continue

            sample = '/' + sorted(entry['values'])[0]
            top_parent_share = entry['parents'].most_common(1)[0][1] / entry['jobs'] if entry['jobs'] else 0

            if top_parent_share < 0.5 or len(entry['parents']) > 3:
                continue

            if any(re.search(pattern, sample) for pattern in self.profile.flow_scope_patterns):
                continue

            scope_candidates.append({
                'pattern': f'/({re.escape(prefix)}[A-Za-z0-9_.-]+)(?:/|$)', 'prefix': prefix,
                'values': len(entry['values']), 'users': len(entry['users']),
                'jobs': entry['jobs'], 'samples': sorted(entry['values'])[:5],
            })

        scope_candidates = sorted(scope_candidates, key=lambda item: -item['jobs'])[:5]
        wrapper_candidates = []

        for head, entry in self.wrapper_dict.items():
            if entry['jobs'] < tune_threshold(self.profile, 'wrapper_min_jobs', WRAPPER_MIN_JOBS):
                continue

            wrapper_candidates.append({
                'command': head, 'jobs': entry['jobs'], 'users': len(entry['users']),
                'payload_tools': dict(entry['payloads'].most_common(3)),
                'samples': entry['samples'],
                'suggestion': 'add to unwrap_utilities after review',
            })

        wrapper_candidates = sorted(wrapper_candidates, key=lambda item: -item['jobs'])
        configured_set = set(self.profile.config_extensions) | set(self.profile.script_extensions)
        artifact_set = {'.log', '.so', '.o', '.a', '.elf', '.out', '.db', '.pyc', '.vcd',
                        '.fsdb', '.wave', '.wlf', '.dump', '.od', '.d', '.map', '.rpt',
                        '.lis', '.bs', '.vdb', '.s001', '.lnx86', '.grd',
                        # Source / netlist / build-output extensions verified on the
                        # live cluster to be real file references that never carry
                        # configuration. They cannot get a config parser, so listing
                        # them under "parser needed" is noise, not a to-do.
                        '.sv', '.svh', '.v', '.vhd', '.vhdl', '.sp', '.cc', '.cpp', '.c',
                        '.h', '.hpp', '.uc', '.lib', '.s003', '.nlib', '.work', '.inst',
                        '.tab', '.internal'}
        # Tokens like /proj/x/users/syven.wang or /proj/adam/qiuyu.qy are user-name
        # directories; FILE_REF_PATTERN reads `name.surname` as a file extension.
        # They are person names, not file types, and never need a parser. Listed
        # explicitly (verified on the live cluster) rather than guessed: a generic
        # "all-letters suffix" heuristic would also swallow real configs such as
        # .ccf (ICC2 coverage config), which must keep surfacing as a gap.
        username_dir_set = {'.wang', '.zhouyu', '.qy', '.micreven'}

        extension_candidates = {
            extension: count for extension, count in self.extension_counter.most_common(30)
            if count >= tune_threshold(self.profile, 'extension_min_refs', EXTENSION_MIN_REFS) and extension not in configured_set
            and extension not in artifact_set and extension not in username_dir_set}
        parser_needed = {
            extension: count for extension, count in self.parser_counter.most_common(20)
            if count >= tune_threshold(self.profile, 'parser_min_refs', PARSER_MIN_REFS)
            and extension not in configured_set and extension not in artifact_set
            and extension not in username_dir_set}

        return {
            'counter': self.counter, 'evidence': self.evidence_dict,
            'heads': self.heads_dict, 'separator': separator_dict,
            'scope_candidates': scope_candidates, 'wrapper_candidates': wrapper_candidates,
            'extension_candidates': extension_candidates, 'parser_needed': parser_needed,
        }


def tune_cluster(root, cluster, profile, min_jobs=MIN_JOBS):
    """Tune one cluster's profile from its mined history."""

    min_jobs = tune_threshold(profile, 'min_jobs', min_jobs)
    base = storage.store_dir(root, cluster)
    dates_list = storage.trace_dates(root, cluster)
    flow_db = os.path.join(base, 'flow.db')

    if not dates_list:
        common.bprint(f'no mined history for "{cluster}" yet, run "jobmine_build" first.',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
        return None

    from . import config_parser
    scan = TuneScan(profile, set(config_parser.PARSERS))
    steps_list = []

    # Buffer per day and drop a day that failed mid-iteration: a half-copied
    # file yields part of its rows before iter_day_rows swallows the error, and
    # those leftover rows must not skew the tool/extension thresholds (same
    # contract as stats and rootcause).
    skipped_dates = set()

    for date in dates_list:
        buffer_list = []

        for record in storage.iter_day_rows(
                root, cluster, [date],
                'SELECT command, user, cwd, cpu_seconds, job_name FROM job', label='tune',
                skipped_dates=skipped_dates):
            buffer_list.append(record)

        if date in skipped_dates:
            continue

        for record in buffer_list:
            scan.add(*record)

    if not scan.jobs:
        common.bprint(f'no mined history for "{cluster}" yet, run "jobmine_build" first.',
                      date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
        return None

    if os.path.isfile(flow_db):
        flow_conn = storage.connect_ro(flow_db)

        try:
            steps_list = list(flow_conn.execute('SELECT flow_key, args FROM v_flow_step_current'))
        except sqlite3.Error as warning:
            # A corrupt / half-copied / old flow.db (missing the view) must
            # degrade to "no invoked_by attribution", not abort the whole
            # refresh; flow.db is separate from the day rows already scanned.
            common.bprint(f'cannot read flow steps from "{flow_db}": {warning}',
                          date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
            steps_list = []
        finally:
            flow_conn.close()

    for flow_key, args in steps_list:
        if not args:
            continue

        for head in scan.evidence_dict:
            if head in args:
                scan.evidence_dict[head]['invoked_by'].add(flow_key)

    scanned = scan.finish()
    counter = scanned['counter']
    evidence_dict = scanned['evidence']

    classified, total, unknown = coverage_of(counter, profile)
    review_list = []

    for head, entry in sorted(evidence_dict.items(), key=lambda item: -item[1]['jobs']):
        if (head.startswith('.') or '=' in head or '/' in head
                or head in profile.shell_commands or head in profile.tune_ignore):
            continue

        if hard_reject_head(head, profile):
            review_list.append({
                'command': head, 'jobs': entry['jobs'], 'users': len(entry['users']),
                'suggestion': 'generated', 'stage': '',
                'samples': entry['samples'][:3],
            })
            continue

        avg_cpu = round(sum(entry['cpu_list']) / len(entry['cpu_list']), 2) if entry['cpu_list'] else None
        stage = ''

        for cwd in entry['cwd_list']:
            stage = stage_hint(cwd, profile)

            if stage:
                break

        invoked = sorted(entry['invoked_by'])[:3]
        has_config = any(profile.config_extensions and any(ext in sample for ext in profile.config_extensions)
                         for sample in entry['samples'])
        strong_tool = bool(invoked) or has_config or (avg_cpu is not None and avg_cpu >= 60)
        script_like = head.endswith(profile.script_extensions)
        item_dict = {
            'command': head, 'jobs': entry['jobs'], 'users': len(entry['users']),
            'avg_cpu_seconds': avg_cpu, 'invoked_by_flows': invoked,
            'config_refs': has_config, 'samples': entry['samples'],
            'signals': {
                'cwd_stage': stage,
                'used_by_flows': invoked,
                'config_refs': has_config,
                'avg_cpu_seconds': avg_cpu,
            },
        }

        # Semantic classification is proposal-only: cwd/stage evidence is not a
        # reliable tool identity, so it must be reviewed or matched against a
        # curated registry before it changes the profile.
        if strong_tool and stage and not script_like:
            item_dict['suggestion'] = 'tool (review)'
            item_dict['stage'] = stage
        elif script_like:
            item_dict['suggestion'] = 'script'
        elif strong_tool:
            item_dict['suggestion'] = 'tool?'
            item_dict['stage'] = ''
        else:
            item_dict['suggestion'] = 'noise?' if entry['jobs'] >= min_jobs and (avg_cpu or 0) < 5 else 'unknown'

        review_list.append(item_dict)

    heads_dict = scanned['heads']
    generated_list = discover_generated_patterns(heads_dict, profile)
    separator_dict = scanned['separator']
    scope_candidates_list = scanned['scope_candidates']
    extension_candidates_dict = scanned['extension_candidates']
    wrapper_candidates_list = scanned['wrapper_candidates']
    generated_auto_list = [item for item in generated_list if item['confidence'] == 'high']
    generated_review_list = [item for item in generated_list if item['confidence'] != 'high']

    auto_path = os.path.join(base, 'profile_auto.json')
    auto_file = read_json(auto_path, strict=True)
    auto_writable = auto_file is not None

    if not auto_writable:
        # A file that exists but cannot be parsed must NOT be overwritten with
        # an _auto-only state: that would silently wipe every learned rule.
        common.bprint(f'*Warning*: cannot read "{auto_path}", profile_auto.json not updated',
                      date_format='%Y-%m-%d %H:%M:%S')
        auto_file = {}

    # stage_tools are never auto-applied: they are semantic claims and stay in
    # tune_report.json's review list. Only naming/structural learnings are auto.
    applied_list = []

    if generated_auto_list:
        patterns_list = auto_file.setdefault('generated_head_patterns', [])

        for item in generated_auto_list:
            if item['pattern'] not in patterns_list:
                patterns_list.append(item['pattern'])
                applied_list.append({'kind': 'generated_head_pattern',
                                     'pattern': item['pattern'],
                                     'variants': item['variants'], 'jobs': item['jobs']})

    if separator_dict and separator_dict['auto']:
        auto_file['job_name_separator'] = separator_dict['separator']
        applied_list.append({'kind': 'job_name_separator',
                             'value': separator_dict['separator'],
                             'share': separator_dict.get('share'),
                             'count': separator_dict.get('count')})

    auto_file['_auto'] = {
        'updated': datetime.date.today().strftime('%Y%m%d'),
        'source': 'tune',
        'applied': applied_list,
    }

    if auto_writable:
        write_json_atomic(auto_path, auto_file)

    from . import config_parser
    auto_blocked = [] if auto_writable else applied_list
    report_dict = {
        'cluster': cluster,
        'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'jobs': total,
        'coverage': {
            'classified_jobs_pct': round(100 * classified / total, 2) if total else 0.0,
            'unknown_jobs': unknown,
            'unknown_heads': len(evidence_dict),
        },
        'auto_applied': applied_list if auto_writable else [],
        'auto_persisted': auto_writable,
        'auto_blocked': auto_blocked,
        'review': review_list[:REVIEW_LIMIT],
        'review_total': len(review_list),
        'generated_patterns_applied': [{key: item[key] for key in
                                       ('pattern', 'variants', 'jobs', 'samples')}
                                      for item in generated_auto_list] if auto_writable else [],
        'generated_patterns_review': [{key: item[key] for key in
                                      ('pattern', 'variants', 'jobs', 'samples', 'confidence')}
                                     for item in generated_review_list],
        'job_name_separator': separator_dict,
        'scope_candidates': scope_candidates_list,
        'extension_candidates': extension_candidates_dict,
        'wrapper_candidates': wrapper_candidates_list,
        'parser_needed': scanned['parser_needed'],
    }
    # Root-level backup files from older layouts move into backup/ on sight,
    # and the .bak pool is pruned to the newest few.
    migrate_legacy_backups(base)

    report_path = os.path.join(base, 'tune_report.json')

    with open(report_path, 'w', encoding='utf-8') as handle:
        json.dump(report_dict, handle, ensure_ascii=False, indent=2)

    # Per-run snapshots are audit history; keep a bounded number of them under
    # backup/, out of the store root.
    backup_dir = os.path.join(base, 'backup')
    os.makedirs(backup_dir, exist_ok=True)
    stamp_path = os.path.join(backup_dir,
                              f'tune_report_{report_dict["generated_at"].replace(":", "")}.json')

    with open(stamp_path, 'w', encoding='utf-8') as handle:
        json.dump(report_dict, handle, ensure_ascii=False, indent=2)

    stamp_files_list = sorted(glob.glob(os.path.join(backup_dir, 'tune_report_*.json')))

    for old_path in stamp_files_list[:-REPORT_KEEP]:
        try:
            os.remove(old_path)
        except OSError:
            pass

    common.bprint(f'* tune {cluster}: coverage {report_dict["coverage"]["classified_jobs_pct"]}%,'
                  f' auto-applied {len(applied_list)}, review {len(review_list)},'
                  f' parser-needed {len(report_dict["parser_needed"])},'
                  f' generated-patterns {len(generated_auto_list)}(auto)/{len(generated_review_list)}(review),'
                  f' scope-candidates {len(scope_candidates_list)},'
                  f' ext-candidates {len(extension_candidates_dict)},'
                  f' wrapper-candidates {len(wrapper_candidates_list)}',
                  date_format='%Y-%m-%d %H:%M:%S', indent=4)

    return report_dict
