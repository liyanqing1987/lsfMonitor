# -*- coding: utf-8 -*-
################################
# File Name   : profile.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Environment profile: the company-specific layer of jobmine.
################################

import copy
import importlib.util
import json
import os
import re
import sys

from .util import is_over_broad_pattern

CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config')
DEFAULT_PATH = os.path.join(CONFIG_DIR, 'profile.json')
SITE_PATH = os.path.join(CONFIG_DIR, 'profile.site.json')
PARSER_DIR = os.path.join(CONFIG_DIR, 'parsers')


def read_json(path, strict=False):
    """Read a JSON file, returning an empty dict when it is absent or broken.

    A truncated profile_auto.json must not take down every jobMine command, so
    parse failures degrade to an empty layer with a warning instead of raising.

    With strict=True a file that exists but cannot be parsed returns None
    instead of {}: a caller that is about to overwrite the file must tell
    "absent" (safe to write a fresh layer) apart from "corrupt" (writing {}
    would silently wipe every learned rule).
    """

    if not path or not os.path.isfile(path):
        return {}

    try:
        with open(path, encoding='utf-8-sig') as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        print(f'*Warning*: cannot read profile "{path}": {error}', file=sys.stderr)

        return None if strict else {}

    if not isinstance(data, dict):
        print(f'*Warning*: profile "{path}" is not a JSON object, ignored', file=sys.stderr)

        return None if strict else {}

    return data


RENAMED_KEYS = {
    'dispatch_wrapper_names': 'dispatch_wrapper_patterns',
    'scratch_roots': 'scratch_path_tokens',
}


def normalize_keys(data_dict):
    """Map old profile keys to their new names before merging one layer."""

    for new_key, old_key in RENAMED_KEYS.items():
        if old_key in data_dict and new_key not in data_dict:
            data_dict[new_key] = data_dict[old_key]

    return data_dict


def config_value(data_dict, new_key, old_key, default=None):
    """Read a renamed key, keeping old cluster profiles readable."""

    if new_key in data_dict:
        return data_dict[new_key]

    return data_dict.get(old_key, default)


def compile_patterns(patterns_list, label):
    """Compile regexes, skipping invalid ones with a warning instead of crashing."""

    compiled_list = []

    for pattern in patterns_list or []:
        try:
            compiled_list.append(re.compile(pattern))
        except re.error as error:
            print(f'*Warning*: invalid {label} regex "{pattern}": {error}', file=sys.stderr)

    return compiled_list


def merge_profile(base_dict, overlay_dict):
    """Merge one profile layer over another, key by key.

    dict values merge recursively, list values are unioned (order preserved),
    scalars are replaced. A cluster layer therefore adds to the shipped
    vocabulary instead of silently replacing it.
    """

    for key, value in overlay_dict.items():
        if key.startswith('_'):
            base_dict[key] = value
            continue

        # "remove_<key>": [...] lets the hand-maintained layer retract list
        # entries learned automatically, which a union-only merge cannot do.
        if key.startswith('remove_') and isinstance(value, list):
            target_key = key[len('remove_'):]
            target = base_dict.get(target_key)

            if isinstance(target, list):
                base_dict[target_key] = [item for item in target if item not in value]

            continue

        current = base_dict.get(key)

        if isinstance(current, dict) and isinstance(value, dict):
            merge_profile(current, value)
            continue

        if isinstance(current, list) and isinstance(value, list):
            merged_list = list(current)

            for item in value:
                if item not in merged_list:
                    merged_list.append(item)

            base_dict[key] = merged_list
            continue

        base_dict[key] = value

    return base_dict


def load_parsers(directory=PARSER_DIR):
    """Import every parser plugin so it can register itself."""

    if not os.path.isdir(directory):
        return []

    loaded_list = []

    for name in sorted(os.listdir(directory)):
        if not name.endswith('.py') or name.startswith('_'):
            continue

        path = os.path.join(directory, name)
        spec = importlib.util.spec_from_file_location(f'jobmine_parser_{name[:-3]}', path)

        if spec is None or spec.loader is None:
            print(f'*Warning*: cannot load parser plugin "{path}".', file=sys.stderr)
            continue

        module = importlib.util.module_from_spec(spec)

        try:
            spec.loader.exec_module(module)
        except Exception as warning:  # noqa: BLE001 - one broken plugin must not break jobMine
            print(f'*Warning*: failed to load parser plugin "{path}": {warning}', file=sys.stderr)
            continue

        loaded_list.append(name)

    return loaded_list


class Profile:
    """Company-specific settings, merged over the shipped defaults."""

    def __init__(self, data_dict, root=None, cluster=None):
        self.data = data_dict
        # Layer provenance: manual rules (shipped + hand-maintained) drive
        # history re-mining; auto-learned rules must not (they change often).
        self.manual_data = data_dict
        self.auto_data = {}
        self.stage_tools = data_dict.get('stage_tools', {})
        self.stage_aliases = data_dict.get('stage_aliases', {})
        self.stage_names = set(self.stage_tools) | set(self.stage_aliases)
        self.stage_list = list(self.stage_tools) + [stage for stage in self.stage_aliases
                                                    if stage not in self.stage_tools]
        self.tool_stage = {}

        # Keyed lowercase: profile.json carries vendor spellings (Argus,
        # Vitis_HLS) while the binary a job runs is lowercase.
        for stage, tools_list in self.stage_tools.items():
            for tool in tools_list:
                self.tool_stage.setdefault(str(tool).lower(), stage)

        self.noise_set = {str(item).lower() for item in data_dict.get('noise_commands', [])}
        self.wrapper_list = data_dict.get('wrapper_prefixes', [])
        self.scheduler_env_prefixes = data_dict.get('scheduler_env_prefixes', ['LSB_'])
        self.job_name_separator = data_dict.get('job_name_separator', '___')
        self.project_roots = data_dict.get('project_roots', [])
        self.shell_commands = set(data_dict.get('shell_commands', []))
        self.make_commands = data_dict.get('make_commands', ['make', 'gmake'])
        self.tune_ignore = set(data_dict.get('tune_ignore', []))
        self.config_extensions = data_dict.get('config_extensions', [])
        self.script_extensions = tuple(data_dict.get('script_extensions', []))
        self.session_markers = data_dict.get('session_markers', [])
        self.flow_scope_pattern = data_dict.get('flow_scope_pattern', '')
        # Set by jobmine_core.profile_for when the promoted scope rules could
        # not be read from flow.db: scope-sensitive callers (stats.rebuild)
        # must not re-key flows without them or the scoped rows get orphaned.
        self.scope_read_failed = False
        self.flow_scope_patterns = ([self.flow_scope_pattern] if self.flow_scope_pattern else [])
        self.flow_scope_patterns += [pattern for pattern in data_dict.get('flow_scope_patterns', [])
                                     if pattern not in self.flow_scope_patterns]
        self.flow_scope_patterns = [pattern for pattern in self.flow_scope_patterns
                                    if self._valid_pattern(pattern, 'flow_scope_pattern')]
        self.head_normalizers = [(item[0], item[1])
                                 for item in data_dict.get('head_normalizers', [])]
        # Read-time filter: drop any over-broad generated-head pattern already on
        # disk (older profile_auto.json, manual edits). This covers every
        # deployment without a data migration and agrees with ai_review's write
        # gate, so a bad pattern can never collapse flow mining even if it
        # landed before the fix.
        _generated_raw = data_dict.get('generated_head_patterns', [])
        _generated_safe = [pattern for pattern in _generated_raw
                           if not is_over_broad_pattern(pattern)]
        self.generated_head_patterns = compile_patterns(
            _generated_safe, 'generated_head_pattern')
        self.junk_head_patterns = compile_patterns(
            data_dict.get('junk_head_patterns', []), 'junk_head_pattern')
        self.unwrap_utilities = set(data_dict.get('unwrap_utilities', []))
        self.host_role_patterns = {role: compile_patterns(patterns, f'host_role_factor {role}')
                                   for role, patterns in data_dict.get('host_role_patterns', {}).items()}
        self.origin_host_patterns = compile_patterns(
            data_dict.get('origin_host_patterns', []), 'origin_host_pattern')
        self.wrapper_flow_patterns = compile_patterns(
            data_dict.get('wrapper_flow_patterns', []), 'wrapper_flow_pattern')
        self.archive_min_jobs = data_dict.get('archive_min_jobs', 20)
        self.archive_min_users = data_dict.get('archive_min_users', 2)
        self.archive_min_days = data_dict.get('archive_min_days', 3)
        self.archive_min_day_jobs = data_dict.get('archive_min_day_jobs', 3)
        self.structural_fast_path = data_dict.get('structural_fast_path', True)
        self.structural_min_days = data_dict.get('structural_min_days', 2)
        self.max_symlink_depth = data_dict.get('max_symlink_depth', 4)
        self.auto_scope = data_dict.get('auto_scope', True)
        self.scope_max_patterns = data_dict.get('scope_max_patterns', 5)
        self.scope_shadow_days = int(data_dict.get('scope_shadow_days', 3) or 3)
        self.scope_min_stability = float(data_dict.get('scope_min_stability', 0.67) or 0.67)
        self.scope_min_jobs = int(data_dict.get('scope_min_jobs', 50) or 50)
        self.scope_min_users = int(data_dict.get('scope_min_users', 2) or 2)
        self.scope_min_jobs_per_value = float(data_dict.get('scope_min_jobs_per_value', 20) or 20)
        self.scope_retire_days = int(data_dict.get('scope_retire_days', 30) or 30)
        self.scope_eval_sample_limit = int(data_dict.get('scope_eval_sample_limit', 20000) or 20000)
        self.scope_learn_sample_limit = int(data_dict.get('scope_learn_sample_limit', 50000) or 50000)
        self.max_include_depth = data_dict.get('max_include_depth', 6)
        self.max_file_bytes = data_dict.get('max_file_bytes', 2 * 1024 * 1024)
        self.max_config_bytes = data_dict.get('max_config_bytes', 512 * 1024)
        self.max_snapshot_bytes = data_dict.get('max_snapshot_bytes', 64 * 1024 * 1024)
        # A vManager flow.json.gz decompresses to 5-75MB (p50 5MB); the generic
        # 2MB file cap would reject most sessions. Its own cap keeps the read
        # bounded without losing the session structure.
        self.max_session_bytes = int(data_dict.get('max_session_bytes',
                                                   64 * 1024 * 1024) or 64 * 1024 * 1024)
        # Root-cause analysis reads failure logs, so its window is the main
        # cost knob of a refresh; 7 days stays the default.
        rootcause_days = data_dict.get('rootcause_window_days', 7)
        self.rootcause_window_days = (int(rootcause_days)
                                      if rootcause_days not in (None, '') else 7)

        # Information-driven log snapshot: level-by-level find under each job
        # cwd (the first error-bearing level stops the descent), a chunked
        # early-exit sniff for error tokens, and only the matched lines with a
        # short context plus a short head/tail are stored.
        self.snapshot_log_globs = data_dict.get('snapshot_log_globs', [])
        self.snapshot_find_depth = data_dict.get('snapshot_find_depth', 4)
        self.snapshot_find_max_files = data_dict.get('snapshot_find_max_files', 5)
        self.snapshot_scan_files_per_level = data_dict.get('snapshot_scan_files_per_level', 50)
        # Whole-walk entry budget. Files per level and find depth do not bound
        # a memory-compiler pool, whose root has hundreds of thousands of
        # entries one level down; without this the walk outlives
        # snapshot_cwd_timeout and the killed child loses every row it had.
        self.snapshot_scan_max_entries = data_dict.get('snapshot_scan_max_entries', 20000)
        self.snapshot_scan_chunk_bytes = data_dict.get('snapshot_scan_chunk_bytes', 1024 * 1024)
        self.snapshot_scan_full_bytes = data_dict.get('snapshot_scan_full_bytes', 8 * 1024 * 1024)
        self.snapshot_error_patterns = data_dict.get('snapshot_error_patterns', [])
        self.snapshot_context_lines = data_dict.get('snapshot_context_lines', 3)
        self.snapshot_head_lines = data_dict.get('snapshot_head_lines', 8)
        self.snapshot_tail_lines = data_dict.get('snapshot_tail_lines', 6)
        # A snippet is typically a few KB (first error + context + short
        # head/tail); the cap only bounds pathological logs full of errors.
        self.snapshot_extract_max_bytes = data_dict.get('snapshot_extract_max_bytes', 32 * 1024)
        # A stalled hard-mounted NFS export blocks stat()/read() forever; each
        # cwd group runs in a forked child killed after this many seconds, and
        # cwds under these prefixes are skipped outright.
        self.snapshot_cwd_timeout = data_dict.get('snapshot_cwd_timeout', 300)
        self.snapshot_skip_paths = data_dict.get('snapshot_skip_paths', [])
        self.dispatch_wrapper_flow_patterns = []
        self.dispatch_wrapper_names = list(config_value(
            data_dict, 'dispatch_wrapper_names', 'dispatch_wrapper_patterns', []))

        for name in self.dispatch_wrapper_names:
            self.dispatch_wrapper_flow_patterns.append(re.compile(re.escape(str(name))))

        # Wrapper log wording and log-echo prefixes are site knowledge too: a
        # dispatcher's exception names and the tools that print their own
        # command line differ per site.
        #
        # None means "key absent, use the engine default"; an explicit empty
        # list means "configured as empty" and is kept as such, so a site can
        # actually turn the behaviour off instead of silently getting the
        # defaults back.
        self.wrapper_log_prefix = str(data_dict.get('wrapper_log_prefix') or 'vm')
        classes_raw = data_dict.get('wrapper_log_classes')
        self.wrapper_log_classes = None if classes_raw is None else [
            (str(name), tuple(str(token) for token in tokens))
            for name, tokens in classes_raw
            if isinstance(tokens, (list, tuple))]
        echo_raw = data_dict.get('log_echo_prefixes')
        self.log_echo_prefixes = None if echo_raw is None else tuple(echo_raw)

        self.tool_log_files = dict(data_dict.get('tool_log_files') or {})
        self.tool_error_patterns = dict(data_dict.get('tool_error_patterns') or {})
        self.startup_file_names = list(data_dict.get('startup_file_names') or [])
        self.startup_rel_paths = list(data_dict.get('startup_rel_paths') or [])
        self.tool_stage_notes = dict(data_dict.get('tool_stage_notes') or {})
        self.module_tool_alias = dict(data_dict.get('module_tool_alias') or {})
        self.term_categories = data_dict.get('term_categories', {})
        self.exit_categories = data_dict.get('exit_categories', {})
        self.scratch_roots = config_value(
            data_dict, 'scratch_roots', 'scratch_path_tokens', [])
        self.tune_thresholds = data_dict.get('tune_thresholds', {})

    def is_known_tool(self, name):
        """Return True when name is a tool registered in stage_tools."""

        return bool(name) and str(name).lower() in self.tool_stage

    @staticmethod
    def _valid_pattern(pattern, label):
        """Return True when a profile regex compiles."""

        try:
            re.compile(pattern)

            return True
        except re.error as error:
            print(f'*Warning*: invalid {label} regex "{pattern}": {error}', file=sys.stderr)

            return False

    def admits_flow(self, jobs, days, users):
        """Decide whether cumulative evidence is enough to archive a flow.

        Require a broad, repeatable signal instead of a single-user burst:
        at least archive_min_users people AND archive_min_jobs jobs, or the
        same flow active on archive_min_days days with archive_min_day_jobs
        jobs. The old "any one of users/jobs/days" rule let a one-off
        temporary script with many jobs (or one user touching it twice)
        enter the flow space.
        """

        if users >= self.archive_min_users and jobs >= self.archive_min_jobs:
            return True

        return days >= self.archive_min_days and jobs >= self.archive_min_day_jobs

    @classmethod
    def load(cls, path=None, root=None, cluster=None):
        """Load defaults, auto-learned rules, then the manual site layer."""

        data_dict = normalize_keys(read_json(DEFAULT_PATH) or {})
        auto_dict = {}
        manual_dict = copy.deepcopy(data_dict)

        if not data_dict:
            print(f'*Warning*: global profile not found or empty: {DEFAULT_PATH}', file=sys.stderr)

        if root and cluster:
            data_dir = os.path.join(root, cluster, 'jobmine')
            auto_dict = normalize_keys(read_json(os.path.join(data_dir, 'profile_auto.json')) or {})
            cluster_manual = normalize_keys(read_json(os.path.join(data_dir, 'profile.json')) or {})
            merge_profile(data_dict, auto_dict)
            merge_profile(data_dict, cluster_manual)
            merge_profile(manual_dict, cluster_manual)

        site_dict = normalize_keys(read_json(SITE_PATH) or {})
        merge_profile(data_dict, site_dict)
        merge_profile(manual_dict, site_dict)

        if path:
            if os.path.isfile(path):
                override = normalize_keys(read_json(path) or {})
                merge_profile(data_dict, override)
                merge_profile(manual_dict, override)
            else:
                print(f'*Warning*: profile not found: {path}', file=sys.stderr)

        load_parsers()

        profile = cls(data_dict, root, cluster)
        profile.manual_data = manual_dict
        profile.auto_data = auto_dict

        return profile

    def canonical_stage(self, stage):
        """Return the canonical stage name for an alias (emu -> dv)."""

        return self.stage_aliases.get(stage, stage)

    def stage_of_tool(self, tool):
        """Return the design stage for a tool name, or None."""

        stage = self.tool_stage.get(str(tool).lower()) if tool else None

        return self.canonical_stage(stage) if stage else None

    def is_noise(self, head):
        """Return True when the command head carries no design meaning."""

        return (head or '').lower() in self.noise_set
