# -*- coding: utf-8 -*-
################################
# File Name   : deconstruct.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Generic deconstruction engine: job command -> flow structure
#               (M1-M6).
################################

import gzip
import hashlib
import json
import os
import re
import zlib

from . import config_parser, makefile, symlink
from .command import (config_refs, executed_heads, expand_shell_c, extract_params,
                      is_make_head, main_segment, make_target, unwrap_utility)

MAX_CHAIN_STEPS = 40
MAX_CONFIGS = 40
# Tool names that are also ordinary words or directory abbreviations: matched
# as an exact command head, never by scanning a makefile or splitting a head.
AMBIGUOUS_TOOL_TOKENS = frozenset({
    'ads', 'afs', 'cdc', 'ds', 'esp', 'fm', 'jg', 'lc', 'lint', 'mdv', 'mmp',
    'mw', 'nano', 'nt', 'syn', 'trek', 'vp', 'wv', 'xa',
})
MAKEFILE_NAMES = ('Makefile', 'makefile', 'GNUmakefile')
MAKEFILE_OPTION_PATTERN = re.compile(r'(?:^|\s)(?:-f|--file)(?:=|\s+)?(\S+)')
MAKE_VARIABLE_PATTERN = re.compile(r'\$[({](\w+)[)}]')
TOOL_VERSION_PATTERN = re.compile(r'(?:^|[._-])v?\d+(?:[._-]\d+){1,}', re.I)


def is_tool_installation(path):
    """Detect vendor tool wrappers by a versioned bin/ directory.

    Examples: /cadence/vmanager/24.07.001/tools/.../bin/vm_remote_job2,
    /ic/software/cadence/jasper/2023.09/bin/jaspergold. A human flow script in
    a project's scripts/bin directory normally has no version component before
    bin and is therefore kept.
    """

    parts_list = [part for part in (path or '').split('/') if part]

    if 'bin' not in parts_list:
        return False

    index = parts_list.index('bin')
    before_bin = parts_list[:index]

    # A project's own scripts/bin tree is a methodology carrier even when a
    # version-styled directory sits above it; only a vendor layout has the
    # version segment directly next to bin.
    if any(part.lower() in ('scripts', 'script') for part in before_bin):
        return False

    return any(TOOL_VERSION_PATTERN.search(part) for part in before_bin)


MAX_STEPS = 200
EXCERPT_CHARS = 400
MAX_LAYOUT_ENTRIES = 60

# Environment extraction covers the common shell/module conventions instead of
# one company's habits: module systems (load/add/swap/switch), bash/ksh
# (export NAME=value), csh/tcsh (setenv NAME value, set NAME = value).
MODULE_PATTERN = re.compile(r'\bmodule\s+(?:load|add|swap|switchto|switch)\s+([^\n;|&]+)')
ENV_PATTERN = re.compile(r'\b(?:export|setenv)\s+([A-Za-z_]\w*)[=\s]+(\S+)')
ENV_SET_PATTERN = re.compile(r'\bset\s+([A-Za-z_]\w*)\s*=\s*(\S+)')

# Version detection: module specs, fused tool-version names (vcs-2023.12) and
# version-like path segments next to a known tool (.../vcs/2023.12/bin/vcs).
DIGIT_PATTERN = re.compile(r'\d')
VERSION_LIKE_PATTERN = re.compile(r'^v?\d+(?:[\.\-_]\d+)+[\w.\-]*$')
VERSION_SUFFIX_PATTERN = re.compile(r'^([\w.\-]+?)[\-_]v?(\d+(?:[\.\-_]\d+)+[\w.\-]*)$')
TOOL_TOKEN_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.+\-]*$')


def _clean_tool_token(value):
    """Return a token that can be a real tool/version name, else ''.

    Shell punctuation and placeholders leak in from module lines that sit in
    comments or construct commands (`module load (vcs/verdi/pt ...)`,
    `module load vcs/${vcs_version}`, redirects `2>`). None of those is a
    nameable tool or version, so they are dropped instead of stored.
    """

    text = (value or '').strip().strip('\'"()')

    if not text or not TOOL_TOKEN_PATTERN.match(text):
        return ''

    return text


def _strip_inline_comment(line):
    """Drop a shell comment starting at an unquoted, word-leading '#'."""

    if '#' not in line:
        return line

    quote = ''
    index = 0

    while index < len(line):
        char = line[index]

        if char == '\\' and quote != "'":
            index += 2
            continue

        if quote:
            if char == quote:
                quote = ''

            index += 1
            continue

        if char in ('"', "'"):
            quote = char
        elif char == '#' and (index == 0 or line[index - 1] in ' \t\r\n;|&('):
            return line[:index]

        index += 1

    return line


def _strip_quoted_module_text(line):
    """Blank out quoted strings that hold prose `module load ...` text."""

    if 'module' not in line or ('"' not in line and "'" not in line):
        return line

    result = []
    index = 0

    while index < len(line):
        char = line[index]

        if char == '\\' and index + 1 < len(line):
            result.append(line[index:index + 2])
            index += 2
            continue

        if char in ('"', "'"):
            quote = char
            end = index + 1

            while end < len(line):
                if line[end] == '\\' and quote == '"' and end + 1 < len(line):
                    end += 2
                    continue

                if line[end] == quote:
                    break

                end += 1

            segment = line[index:end + 1]

            if MODULE_PATTERN.search(segment):
                result.append(' ')
            else:
                result.append(segment)

            index = end + 1
            continue

        result.append(char)
        index += 1

    return ''.join(result)


def _in_quote(line, position):
    """Return True when the character at position sits inside quotes."""

    quote = ''
    index = 0

    while index < position:
        char = line[index]

        if char == '\\' and quote != "'":
            index += 2
            continue

        if quote:
            if char == quote:
                quote = ''

            index += 1
            continue

        if char in ('"', "'"):
            quote = char

        index += 1

    return bool(quote)


def _looks_like_version_token(value):
    """A version token must contain a digit and differ from the package name."""

    return bool(value) and any(char.isdigit() for char in value)


def _normalize_hint_line(line):
    """Drop #! / #BSUB directive segments and unquote `bash -c` bodies."""

    if ';' not in line and '#' not in line and 'sh' not in line:
        return line

    segments_list = []

    for segment in line.split(';'):
        stretched = segment.strip()

        if stretched.startswith('#'):
            continue

        segments_list.append(segment)

    return expand_shell_c(';'.join(segments_list))


def collect_version_hints(texts_list, profile):
    """Collect (package, version) candidates from module lines and tool paths.

    A clue is version evidence only: `module load xcelium/26.05.081` says
    which Xcelium package is loaded, not which tool ran. Binding to a real
    executed tool happens in bind_tool_versions.
    """

    hints_dict = {}

    def record(package, version, source):
        package = _clean_tool_token(package)
        version = _clean_tool_token(version)

        if not package or not version or not _looks_like_version_token(version):
            return

        if version == package:
            return

        current = hints_dict.get(package)

        if current is None or (source == 'module' and current.get('source') != 'module'):
            hints_dict[package] = {'version': version, 'source': source}

    for text in texts_list:
        if not text:
            continue

        kept_lines = []

        # Comment words mention `module load ...` as prose; matching them
        # invented rows like tool='(vcs', version='verdi/pt'.
        for line in text.splitlines():
            line = _strip_inline_comment(_normalize_hint_line(line))

            if not line.strip():
                continue

            kept_lines.append(_strip_quoted_module_text(line))

            if 'module' not in line:
                continue

            for matched in MODULE_PATTERN.finditer(line):
                if _in_quote(line, matched.start()):
                    continue

                for token in matched.group(1).split():
                    if token.startswith('-') or '=' in token:
                        continue

                    name, _, version = token.partition('/')
                    name = _clean_tool_token(os.path.basename(name))

                    if not name or profile.is_noise(name):
                        continue

                    record(name, version, 'module')

        joined_text = '\n'.join(kept_lines)

        if not DIGIT_PATTERN.search(joined_text):
            continue

        for word in re.findall(r'[\w.\-/]*\d[\w.\-/]*', joined_text):
            base = os.path.basename(word)
            matched = VERSION_SUFFIX_PATTERN.match(base)

            if matched and _is_known_tool(profile, matched.group(1)):
                record(matched.group(1), matched.group(2), 'tool_path')
                continue

            segments_list = word.split('/')

            for index, segment in enumerate(segments_list):
                if (index and VERSION_LIKE_PATTERN.match(segment)
                        and _is_known_tool(profile, segments_list[index - 1])):
                    record(segments_list[index - 1], segment, 'tool_path')

    return hints_dict


def _is_known_tool(profile, name):
    """Return True when name is a staged tool or an EDA catalog tool."""

    checker = getattr(profile, 'is_known_tool', None)

    if checker is not None:
        return bool(checker(name))

    return bool(profile.stage_of_tool(name))


def bind_tool_versions(hints_dict, executed_tools, profile):
    """Attach version clues to tools that actually ran.

    A clue whose package is aliased (xcelium -> xrun/xmsim) is bound to the
    executed alias; clues that match nothing executed (orca, cad, lic) are
    dropped instead of stored as fake tools.
    """

    versions_dict = {}
    alias_dict = getattr(profile, 'module_tool_alias', None) or {}
    executed_set = set(executed_tools or ())

    for package, item in hints_dict.items():
        targets_list = []

        if _is_known_tool(profile, package):
            targets_list.append(package)

        for alias in alias_dict.get(package, ()) or ():
            if alias not in targets_list:
                targets_list.append(alias)

        tool = next((name for name in targets_list if name in executed_set
                     and _is_known_tool(profile, name)), '')

        if not tool:
            continue

        current = versions_dict.get(tool)

        if current is None or (item.get('source') == 'module'
                               and current.get('source') != 'module'):
            versions_dict[tool] = {'version': item['version'],
                                   'source': item.get('source', 'module')}

    return versions_dict


def add_unversioned_tools(versions_dict, executed_tools, profile):
    """Record executed EDA tools even when no version clue was found.

    A tool that actually ran is useful evidence on its own, so an empty
    version is kept instead of dropping the tool entirely.
    """

    for tool in executed_tools or ():
        if tool and _is_known_tool(profile, tool) and tool not in versions_dict:
            versions_dict[tool] = {'version': '', 'source': 'exec'}

    return versions_dict


def collect_tool_versions(texts_list, profile, executed_tools=None):
    """Collect tool versions from module lines and tool paths.

    When executed_tools is given, version clues are bound only to tools that
    actually ran. Without it, only registered stage tools are kept.
    """

    hints_dict = collect_version_hints(texts_list, profile)

    if executed_tools is not None:
        return bind_tool_versions(hints_dict, executed_tools, profile)

    executed_set = {name for name in hints_dict if _is_known_tool(profile, name)}

    return bind_tool_versions(hints_dict, executed_set, profile)


def read_text(path, max_bytes, max_hops=symlink.DEFAULT_MAX_HOPS):
    """Read a text file through the bounded symlink resolver.

    Shared methodology files are commonly symlinked, so links are followed up
    to max_hops. Any access failure (permission, stale NFS handle, IO error,
    broken link, loop) reads as "unreadable" and is recorded as unresolved.
    """

    return symlink.read_text(path, max_bytes, max_hops)


def content_hash(text):
    """Return a short content hash used for knowledge deduplication."""

    return hashlib.sha256(text.encode('utf-8', errors='replace')).hexdigest()[:16]


def scope_of_path(path, profile, user=''):
    """Classify a file as personal / project / company from its absolute path.

    A path containing the job owner's account name is personal, regardless of
    whether the site uses /<project>/<user>, /<project>/users/<user> or a
    central user directory. Other paths under a project or scratch root are
    project files; paths outside those roots are company-wide assets.
    """

    if not os.path.isabs(path):
        return 'project'

    parts_list = [part for part in path.split('/') if part]

    if user and user in parts_list:
        return 'personal'

    roots_list = list(profile.project_roots) + list(profile.scratch_roots)

    if not roots_list:
        return 'project'

    for root in roots_list:
        root = root.rstrip('/')

        if path == root or path.startswith(root + '/'):
            return 'project'

    return 'company'


CWD_METHODOLOGY_SUFFIXES = frozenset(('.tcl', '.sdc', '.cfg', '.f'))
CWD_METHODOLOGY_LIMIT = 24
CWD_METHODOLOGY_MAX_BYTES = 64 * 1024
CWD_METHODOLOGY_MAX_SUBDIRS = 12


def collect_cwd_methodology(cwd, profile, result_dict, user=''):
    """Collect methodology files that live in the tool cwd but are not named
    on the command line.

    Backend EDA jobs keep their methodology in tcl/sdc/cfg files next to the
    run directory (set_timing_constraint_*.tcl, set_derate.*.tcl,
    update_MMMC_*.tcl, ...). A direct tool call never references them, so the
    old code archived such flows with no L2 content at all. One level of
    subdirectories is included because vManager chains keep the setup files
    under chain_*/ or sim/ rather than the invocation directory.
    """

    scan_dirs = [cwd]

    try:
        for entry in sorted(os.scandir(cwd), key=lambda item: item.name):
            if len(scan_dirs) > CWD_METHODOLOGY_MAX_SUBDIRS:
                break

            if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(('.', '__')):
                scan_dirs.append(entry.path)
    except OSError:
        pass

    names_list = []

    for scan_dir in scan_dirs:
        try:
            names_list.extend(os.path.join(scan_dir, name)
                              for name in sorted(os.listdir(scan_dir)))
        except OSError:
            continue

    startup_names = set(getattr(profile, 'startup_file_names', None) or [])
    rel_candidates = [os.path.join(cwd, rel)
                      for rel in (getattr(profile, 'startup_rel_paths', None) or [])]
    existing_set = {os.path.normpath(item.get('path', ''))
                    for item in (result_dict.get('methodology_files') or [])}
    configs_dict = result_dict.setdefault('configs', {})
    count = 0

    # Vendor-documented startup/setup files (e.g. innovus_startup.tcl,
    # .cadence/innovus/innovus.tcl, synopsys_sim.setup) may have no suffix;
    # they are added explicitly so real methodology files are never skipped.
    for extra_path in rel_candidates:
        if os.path.isfile(extra_path):
            names_list.append(extra_path)

    for name in names_list:
        if count >= CWD_METHODOLOGY_LIMIT:
            break

        path = name if os.path.isabs(name) else os.path.join(cwd, name)
        base_name = os.path.basename(path)

        if (os.path.splitext(base_name)[1].lower() not in CWD_METHODOLOGY_SUFFIXES
                and base_name not in startup_names):
            continue

        if os.path.normpath(path) in existing_set or not os.path.isfile(path):
            continue

        read_path, _, error = symlink.resolve_path(path, profile.max_symlink_depth)

        if error or not read_path or not os.path.isfile(read_path):
            continue

        text = read_text(read_path, min(profile.max_file_bytes, CWD_METHODOLOGY_MAX_BYTES))

        if not text:
            continue

        result_dict.setdefault('methodology_files', []).append(
            file_record(path, text, profile, read_path, user))
        existing_set.add(os.path.normpath(path))
        count += 1

        parsed = config_parser.parse(path, profile.max_config_bytes, profile.max_symlink_depth)

        if parsed and path not in configs_dict and len(configs_dict) < MAX_CONFIGS:
            parsed['referenced_by'] = 'cwd-scan'
            real_path = symlink.real_path(path, profile.max_symlink_depth)

            if real_path:
                parsed['real_path'] = real_path

            configs_dict[path] = parsed


def collect_configs(cwd, texts_list, profile):
    """Parse configuration files referenced in the given texts."""

    configs_dict, seen_set = {}, set()

    for text, source_file in texts_list:
        for ref in config_refs(text, profile):
            path = os.path.normpath(ref if ref.startswith('/') else os.path.join(cwd, ref))

            if path in seen_set or len(configs_dict) >= MAX_CONFIGS:
                continue

            seen_set.add(path)
            parsed = config_parser.parse(path, profile.max_config_bytes,
                                         profile.max_symlink_depth)

            if parsed:
                parsed['referenced_by'] = source_file
                real_path = symlink.real_path(path, profile.max_symlink_depth)

                if real_path:
                    parsed['real_path'] = real_path

                configs_dict[path] = parsed

    return configs_dict


def file_record(path, text, profile, read_path=None, user=''):
    """Build a methodology-file record (M2) from a file's text.

    path is the path the job sees (the symlink itself when linked); read_path
    is the resolved target that was actually read.
    """

    real_path = ''

    if read_path and os.path.abspath(path) != os.path.abspath(read_path):
        real_path = os.path.realpath(read_path)

    return {
        'path': path,
        'real_path': real_path,
        'kind': os.path.splitext(path)[1].lstrip('.') or 'text',
        'hash': content_hash(text),
        'lines': text.count('\n'),
        'excerpt': text[:EXCERPT_CHARS],
        'scope': scope_of_path(real_path or path, profile, user),
    }


SHELL_KEYWORDS = frozenset(('fi', 'done', 'then', 'else', 'elif', 'esac', 'do', 'in',
                            'for', 'while', 'if', 'case', 'end', 'endif'))


def clean_env_value(value):
    """Strip quotes and shell line-continuation/export artifacts from a value."""

    cleaned = (value or '').strip().strip('\'"').rstrip(';\\').strip()

    if cleaned.endswith(';export'):
        cleaned = cleaned[:-7].strip()

    return cleaned


def collect_environment(texts_list, profile, executed_tools=None):
    """Extract tool versions and environment variables from the given texts (M3).

    Covers bash/ksh (export), csh/tcsh (setenv / set NAME = value), module
    systems and versioned tool paths; company differences need no profile.
    Shell keywords captured by greedy regexes are rejected instead of stored
    as bogus environment values.

    When executed_tools is given, version clues are bound only to tools that
    actually ran; clues for environment packages (orca, cad, lic) are dropped.
    """

    env_dict = {}

    for text in texts_list:
        if not text:
            continue

        if 'export' in text or 'setenv' in text:
            for matched in ENV_PATTERN.finditer(text):
                value = clean_env_value(matched.group(2))

                if value and value not in SHELL_KEYWORDS:
                    env_dict.setdefault(matched.group(1), value[:120])

        if 'set' in text:
            for matched in ENV_SET_PATTERN.finditer(text):
                value = clean_env_value(matched.group(2))

                if value and value not in SHELL_KEYWORDS:
                    env_dict.setdefault(matched.group(1), value[:120])

    if executed_tools is not None:
        hints_dict = collect_version_hints(texts_list, profile)
        versions_dict = bind_tool_versions(hints_dict, executed_tools, profile)
        add_unversioned_tools(versions_dict, executed_tools, profile)

        return versions_dict, env_dict

    versions_dict = collect_tool_versions(texts_list, profile)

    return versions_dict, env_dict


ASSIGNMENT_LINE_PATTERN = re.compile(r'^\s*[A-Za-z_]\w*\s*=\s*(?:\S*)\s*$')


def join_continuation_lines(lines_list):
    """Merge backslash-continued lines into single logical commands.

    A submit command is usually wrapped across several lines; reading it line
    by line leaves the payload on its own line, where it looks like a stray
    option (`-o log`, `bash run.sh`) instead of the command that ran.
    """

    joined_list = []
    pending = ''

    for line in lines_list:
        stripped = line.rstrip()

        if stripped.endswith('\\'):
            pending = (pending + ' ' + stripped[:-1].strip()).strip()
            continue

        if pending:
            joined_list.append((pending + ' ' + stripped.strip()).strip())
            pending = ''
            continue

        joined_list.append(line)

    if pending:
        joined_list.append(pending)

    return joined_list


def expand_make_variables(line, variable_dict, max_depth=5):
    """Replace `$(NAME)` / `${NAME}` with the makefile's value.

    A variable may be defined in terms of another (`A := $(B)`), so the
    substitution is repeated until it settles. A name that is unknown or a
    make function call (`$(shell ...)`) is left as it is.
    """

    text = line or ''

    for _ in range(max_depth):
        expanded = MAKE_VARIABLE_PATTERN.sub(
            lambda m: variable_dict.get(m.group(1), m.group(0)), text)

        if expanded == text:
            break

        text = expanded

    return text


def tool_of_recipe(recipe_list, profile, variable_dict=None):
    """Return the first known EDA tool invoked in a recipe, with its line.

    variable_dict expands `$(SIM)` so a tool reached through a make variable
    is reported the same way as one written out literally.
    """

    for line in join_continuation_lines(recipe_list):
        stripped = line.strip().lstrip('@+-').strip()

        if not stripped or stripped.startswith(('#', '//', '"""', "'''")):
            continue

        # Python/shell assignments (`BASE = ...`, `x=...`) are not commands;
        # scanning their tokens would match catalog names like BASE/print.
        if ASSIGNMENT_LINE_PATTERN.match(stripped):
            continue

        if variable_dict:
            stripped = expand_make_variables(stripped, variable_dict)

        for head in executed_heads(stripped, profile):
            if _is_known_tool(profile, head):
                return head, line[:300]

    return '', ''


def tool_token_pattern(profile):
    """Build (and cache on the profile) a word-boundary pattern over tools.

    Names that double as ordinary words or directory abbreviations are left
    out: this pattern scans whole makefiles and config files, where `lc`,
    `ds` or `nt` are far more often a path fragment or a target than a tool.
    They still match as an exact command head through profile.stage_of_tool.
    """

    cached = getattr(profile, 'tool_token_cache', None)

    if cached is not None:
        return cached[1]

    names_list = sorted((name for name in profile.tool_stage
                         if name.lower() not in AMBIGUOUS_TOOL_TOKENS),
                        key=len, reverse=True)
    pattern = None

    if names_list:
        pattern = re.compile(r'\b(' + '|'.join(re.escape(name) for name in names_list) + r')\b',
                             re.IGNORECASE)

    profile.tool_token_cache = (True, pattern)

    return pattern


def detect_tools(texts_list, profile):
    """Find known tool names in texts (recipes, variable values, configs).

    Tool identity is often carried by a variable (`simulator := vcs`) rather
    than by a literal command line, so the whole makefile text is scanned.
    Module lines name environment packages, not executed tools, so they are
    left out of the scan.
    """

    pattern = tool_token_pattern(profile)
    tools_set = set()

    if not pattern:
        return tools_set

    for text in texts_list:
        if not text:
            continue

        cleaned = '\n'.join(_strip_quoted_module_text(_strip_inline_comment(line))
                            for line in text.splitlines()
                            if not MODULE_PATTERN.search(line))
        cleaned = re.sub(r'^\s*#.*$', ' ', cleaned, flags=re.MULTILINE)

        for matched in pattern.finditer(cleaned):
            tools_set.add(matched.group(1))

    return tools_set


def collect_layout(cwd):
    """Record the directory skeleton around the job (M1)."""

    entries_list = []

    try:
        names_list = sorted(os.listdir(cwd))
    except OSError:
        return {'cwd': cwd, 'subdirs': []}

    for name in names_list[:MAX_LAYOUT_ENTRIES]:
        path = os.path.join(cwd, name)

        if os.path.islink(path):
            continue

        if os.path.isdir(path):
            entries_list.append(name + '/')

    return {'cwd': cwd, 'subdirs': entries_list}


def find_makefile(cwd, command, profile):
    """Return (link_path, resolved_path) of the Makefile a job actually uses.

    Honours "make -f X" and accepts the conventional Makefile/makefile/
    GNUmakefile names; returns ('', '') when none is readable.
    """

    matched = MAKEFILE_OPTION_PATTERN.search(command or '')
    names_list = [matched.group(1)] if matched else list(MAKEFILE_NAMES)

    for name in names_list:
        path = name if os.path.isabs(name) else os.path.join(cwd, name)
        resolved, _, error = symlink.resolve_path(path, profile.max_symlink_depth)

        if not error and os.path.isfile(resolved):
            return path, resolved

    return '', ''


def session_marker_path(cwd, profile):
    """Return the session marker file present in cwd, or ''."""

    for marker in profile.session_markers:
        candidate = os.path.join(cwd, marker)

        if os.path.isfile(candidate):
            return candidate

    return ''


def load_session_data(path, max_bytes):
    """Read a session marker: gzip or plain JSON, bounded by max_bytes."""

    if path.endswith('.gz'):
        with gzip.open(path, 'rb') as handle:
            data = handle.read(max_bytes + 1)

        if len(data) > max_bytes:
            raise ValueError(f'session file exceeds {max_bytes} bytes')

        return json.loads(data.decode('utf-8', errors='replace'))

    if os.path.getsize(path) > max_bytes:
        raise ValueError(f'session file exceeds {max_bytes} bytes')

    with open(path, encoding='utf-8', errors='replace') as handle:
        return json.load(handle)


def deconstruct_make(main_process, cwd, profile, result_dict, command, user=''):
    """Deconstruct a make-driven job by following its include chain."""

    target = make_target(main_process, profile)
    result_dict['entry_target'] = target
    makefile_link, read_path = find_makefile(cwd, main_process, profile)

    if not read_path:
        result_dict['unresolved'].append(f'Makefile not found or unreadable in {cwd}')
        result_dict['resolution_status'] = 'partial'
        return result_dict

    if os.path.islink(makefile_link):
        result_dict['symlinks'].append({'path': makefile_link,
                                        'target': os.path.realpath(read_path)})

    visited_set = {os.path.realpath(read_path)}
    pending_list = [(read_path, makefile_link, [cwd], 0)]
    texts_list, files_list = [], []
    targets_file_dict, recipes_dict = {}, {}
    variables_list, variables_dict = [], {}
    all_texts = [command or '']

    while pending_list:
        read_path, link_path, base_dirs_list, depth = pending_list.pop()

        if depth > profile.max_include_depth:
            continue

        text = read_text(read_path, profile.max_file_bytes, profile.max_symlink_depth)

        if text is None:
            result_dict['unresolved'].append(f'unreadable: {link_path}')
            continue

        texts_list.append((text, link_path))
        all_texts.append(text)

        if not is_tool_installation(link_path):
            files_list.append(file_record(link_path, text, profile, read_path, user))

        result_dict['chain'].append(link_path)
        file_variables, file_targets, file_recipes, include_list = makefile.parse_text(text, link_path)
        result_dict['conditions'].extend(makefile.condition_entries(text, link_path))
        variables_list.extend(file_variables)
        # VAR_PATTERN only accepts plain names, but .DEFAULT_GOAL decides what
        # a bare "make" runs, so the dotted form is read separately.
        variables_list.extend(makefile.default_goal_entries(text, link_path))

        for entry_dict in file_variables:
            variables_dict[entry_dict['name']] = entry_dict['value']

        for name, deps in file_targets.items():
            result_dict['targets'].setdefault(name, deps)
            targets_file_dict.setdefault(name, link_path)

        for name, lines_list in file_recipes.items():
            recipes_dict.setdefault(name, lines_list)

        for entry_dict in include_list:
            raw = makefile.expand_variables(entry_dict['raw'], variables_dict)
            resolved, reason, link_path = makefile.resolve_include(base_dirs_list, raw, profile)

            if reason == 'symlink_error':
                result_dict['unresolved'].append(f'symlink include unresolved: {link_path}')
                continue

            if reason == 'symlink':
                result_dict['symlinks'].append({'path': link_path,
                                                'target': os.path.realpath(resolved)})

            if not resolved and '$' in entry_dict['raw']:
                resolved, reason, link_path = makefile.resolve_by_suffix(
                    [cwd], entry_dict['raw'], profile.max_include_depth,
                    profile.max_symlink_depth)

                if link_path and os.path.islink(link_path):
                    result_dict['symlinks'].append({'path': link_path,
                                                    'target': os.path.realpath(resolved)})

            if not resolved:
                result_dict['unresolved'].append(
                    f'include unresolved: {entry_dict["raw"]} '
                    f'({link_path or entry_dict["raw"]}:{entry_dict["line"]})')
                continue

            real_resolved = os.path.realpath(resolved)

            if real_resolved not in visited_set:
                visited_set.add(real_resolved)
                pending_list.append((resolved, link_path or resolved,
                                     [os.path.dirname(resolved)], depth + 1))

    # A bare "make" runs the Makefile's default goal: .DEFAULT_GOAL when set
    # (the last assignment wins, as in GNU make), otherwise the first
    # non-special target (even a clean target — that is what GNU make runs).
    if not target:
        default_goal = ''

        for entry_dict in variables_list:
            if entry_dict.get('name') == '.DEFAULT_GOAL' and entry_dict.get('value'):
                default_goal = makefile.expand_variables(entry_dict['value'], variables_dict)

        target = default_goal or next(
            (name for name in result_dict['targets'] if not name.startswith('.')), None)
        result_dict['entry_target'] = target

    if target and target not in result_dict['targets']:
        # A .DEFAULT_GOAL naming a target the parsed files do not define (an
        # included file that stayed unresolved) is not a reproducible chain.
        result_dict['unresolved'].append(f'make default target not defined: {target}')
        result_dict['resolution_status'] = 'partial'

    if target:
        step_names_list, chain_truncated = makefile.expand_chain(
            result_dict['targets'], target, MAX_CHAIN_STEPS)
    else:
        step_names_list, chain_truncated = [], False
        result_dict['unresolved'].append('make default target not found')
        result_dict['resolution_status'] = 'partial'

    # F21076: a truncated chain must not pass as a complete resolved flow —
    # the downstream template/briefing would present it as reproducible
    if chain_truncated:
        result_dict['unresolved'].append(
            f'make chain truncated at {MAX_CHAIN_STEPS} steps (dependency closure larger)')

    variable_dict = {entry_dict['name']: entry_dict['value']
                     for entry_dict in variables_list if entry_dict.get('name')}

    for seq, name in enumerate(step_names_list):
        tool, args = tool_of_recipe(recipes_dict.get(name, []), profile, variable_dict)

        result_dict['steps'].append({
            'seq': seq, 'step': name, 'target': name, 'tool': tool, 'args': args,
            'source_file': targets_file_dict.get(name, ''), 'source_line': 0,
        })

    command_params_dict = extract_params(command)
    seen_variables_set = set()

    for entry_dict in variables_list[:MAX_STEPS]:
        key = (entry_dict['name'], entry_dict['file'], entry_dict['line'])

        if key in seen_variables_set:
            continue

        seen_variables_set.add(key)
        result_dict['variables'].append({
            'name': entry_dict['name'], 'value': entry_dict['value'][:300],
            'source_file': entry_dict['file'], 'source_line': entry_dict['line'],
            'overridden_by': 'command_line' if entry_dict['name'] in command_params_dict else 'makefile',
        })

    result_dict['methodology_files'] = files_list
    result_dict['configs'] = collect_configs(cwd, texts_list, profile)
    # Only the steps the executed targets actually ran count as executed: a
    # target this job never called may name a tool of its own, and
    # detect_tools would also pick up tools merely mentioned in the makefile.
    executed_tools_set = {step['tool'] for step in result_dict['steps'] if step['tool']}
    executed_tools_set |= {head for head in executed_heads(command, profile)
                           if _is_known_tool(profile, head)}

    tools_set = set(executed_tools_set)

    if not tools_set:
        tools_set = detect_tools(all_texts, profile)

    result_dict['tools'] = sorted(tools_set)
    versions_dict, env_dict = collect_environment(
        all_texts, profile, executed_tools=executed_tools_set)
    result_dict['tool_versions'] = [{'tool': tool, 'version': item['version'],
                                     'source': item['source']}
                                    for tool, item in sorted(versions_dict.items())]
    result_dict['env_vars'] = env_dict

    if target not in result_dict['targets']:
        result_dict['unresolved'].append(f'target "{target}" not found in make chain')

    result_dict['resolution_status'] = 'partial' if result_dict['unresolved'] else 'resolved'

    return result_dict


def deconstruct_session(cwd, profile, result_dict):
    """Deconstruct a job driven by a session directory (e.g. vManager)."""

    flow_path = session_marker_path(cwd, profile)

    if not flow_path:
        result_dict['unresolved'].append('no session marker found in cwd')
        result_dict['resolution_status'] = 'partial'
        return result_dict

    try:
        data_dict = load_session_data(
            flow_path, getattr(profile, 'max_session_bytes', None)
            or getattr(profile, 'max_file_bytes', 2 * 1024 * 1024))
    except (OSError, gzip.BadGzipFile, ValueError, json.JSONDecodeError,
            EOFError, zlib.error) as error:
        result_dict['unresolved'].append(f'session file unreadable: {error}')
        result_dict['resolution_status'] = 'partial'
        return result_dict

    if not isinstance(data_dict, dict):
        result_dict['unresolved'].append('session file root is not a JSON object')
        result_dict['resolution_status'] = 'partial'
        return result_dict

    # A launch sidecar (jobs_manager_launch.json) is also a session marker but
    # carries only dispatch params and a log path, no flow definition. Treating
    # it as the flow archives an empty structure as "resolved" and hides the
    # real tool/config of the job, so hand the job back to the caller.
    # Emptiness is judged by content, not by key presence: {"flow": null} and
    # {"flow": {}} are as empty as a missing key and must not sneak past.
    flow_dict = data_dict.get('flow')
    definitions_list = data_dict.get('job-definitions')
    flow_dict = flow_dict if isinstance(flow_dict, dict) else {}
    definitions_list = definitions_list if isinstance(definitions_list, list) else []

    if not flow_dict and not definitions_list:
        return None

    groups_set, cases_set = set(), set()
    separator = getattr(profile, 'job_name_separator', '___') or '___'

    for item in definitions_list:
        if not isinstance(item, dict):
            continue

        parts_list = str(item.get('fqn') or '').split(separator)

        if len(parts_list) > 1:
            groups_set.add(parts_list[1])

        if len(parts_list) > 2:
            cases_set.add(parts_list[2])

    result_dict['chain'].append(flow_path)
    result_dict['flow_name'] = flow_dict.get('fqn')
    result_dict['job_count'] = flow_dict.get('number-of-jobs')
    result_dict['parallel'] = flow_dict.get('max-runs-in-parallel')
    result_dict['test_groups'] = sorted(groups_set)
    result_dict['test_cases'] = sorted(cases_set)
    steps_list = [item for item in definitions_list if isinstance(item, dict)]
    result_dict['steps'] = [{'seq': seq,
                             'step': str(item.get('cmd-type') or item.get('command') or ''),
                             'target': '',
                             'tool': '', 'args': '', 'source_file': flow_path, 'source_line': 0}
                            for seq, item in enumerate(steps_list[:3])]
    result_dict['configs'] = {flow_path: {'kind': 'session',
                                          'flow': flow_dict.get('fqn'),
                                          'job_count': flow_dict.get('number-of-jobs'),
                                          'groups': len(groups_set), 'cases': len(cases_set)}}
    result_dict['resolution_status'] = 'resolved'

    return result_dict


def script_path_of(head, cwd, profile):
    """Return the on-disk script path named by head, or ''.

    The suffix list is only a hint: what makes a file a methodology script is
    that it exists here and holds readable text, so an unusual suffix (or no
    suffix at all) still resolves while a vendor binary with a script-like
    name does not.

    A relative head needs the job's own cwd: without one it would resolve
    against the mining process's working directory and read the wrong file.
    """

    if not head or is_tool_installation(head):
        return ''

    if not head.startswith('/') and not cwd:
        return ''

    path = head if head.startswith('/') else os.path.join(cwd, head)
    resolved, _, error = symlink.resolve_path(path, profile.max_symlink_depth)

    if error or not os.path.isfile(resolved):
        return ''

    return resolved


def is_readable_script(path, max_bytes=512):
    """Return True when the file starts as text rather than binary.

    Only regular files are opened: a FIFO would block forever on open() and a
    device node is never a methodology script.
    """

    if not path or not os.path.isfile(path):
        return False

    try:
        with open(path, 'rb') as handle:
            chunk = handle.read(max_bytes)
    except OSError:
        return False

    return bool(chunk) and b'\x00' not in chunk


def deconstruct_command(main_process, cwd, profile, result_dict, command, user=''):
    """Deconstruct a job whose main process is a script or a direct tool call."""

    # "bash run.sh" / "python3 -u x.py" must resolve to the payload script,
    # otherwise the real script is never read and the flow is archived with an
    # empty structure but resolution_status='resolved'.
    payload = unwrap_utility(main_process, profile) or main_process
    words = payload.split()
    head = words[0] if words else ''
    base = os.path.basename(head)
    script_path = script_path_of(head, cwd, profile)
    # A script suffix names a script whether or not the file can be read now;
    # treating the missing file as "not a script" would archive the job as a
    # direct tool call and claim it was fully resolved.
    looks_like_script = head.endswith(profile.script_extensions)
    is_script = bool(script_path) and (
        looks_like_script or is_readable_script(script_path))

    if looks_like_script and not is_script:
        result_dict['unresolved'].append(f'unreadable script: {base}')
        result_dict['resolution_status'] = 'partial'

        return result_dict

    # A session marker only owns the flow when the command itself does not
    # name a script; otherwise a stale/foreign marker would archive the real
    # script as someone else's session flow.
    session_marker = '' if is_script else session_marker_path(cwd, profile)

    if session_marker:
        session_result = deconstruct_session(cwd, profile, result_dict)

        # deconstruct_session returns None when the marker is only a launch
        # sidecar (no flow definition); fall through to the tool-direct branch
        # so the job's real command line is still deconstructed.
        if session_result is not None:
            return session_result

    # 直接调用的工具（cmd:，且命令头没有可识别的脚本后缀）不是方法学载体：
    # 不读取工具本身（可能是二进制，也可能是厂商 shell 包装器），但仍从命令行
    # 提取工具身份、配置引用和环境信息。
    if not is_script:
        texts_list = [(command or '', 'command')]
        executed_tools_set = {head for head in executed_heads(command, profile)
                              if _is_known_tool(profile, head)}

        if _is_known_tool(profile, base):
            executed_tools_set.add(base)

        tools_set = executed_tools_set | detect_tools([command or ''], profile)
        result_dict['tools'] = sorted(tools_set)
        result_dict['configs'] = collect_configs(cwd, texts_list, profile)
        # The cwd itself is the methodology carrier for tool-direct jobs
        collect_cwd_methodology(cwd, profile, result_dict, user)
        versions_dict, env_dict = collect_environment(
            [command or ''], profile, executed_tools=executed_tools_set)
        result_dict['tool_versions'] = [{'tool': tool, 'version': item['version'],
                                         'source': item['source']}
                                        for tool, item in sorted(versions_dict.items())]
        result_dict['env_vars'] = env_dict
        result_dict['resolution_status'] = 'resolved'

        return result_dict

    link_path = head if head.startswith('/') else os.path.join(cwd or '', head)
    read_path = script_path
    text = None

    if read_path:
        text = read_text(read_path, profile.max_file_bytes)

        if os.path.islink(link_path):
            result_dict['symlinks'].append({'path': link_path, 'target': read_path})

    texts_list = [(command or '', 'command')]

    if text is not None:
        result_dict['chain'].append(link_path)
        texts_list.append((text, link_path))
        result_dict['methodology_files'] = [file_record(link_path, text, profile, read_path, user)]
        steps_list = []

        # F21077: a script longer than the step budget must not pass as a
        # complete resolved flow — but only when the dropped tail actually
        # carries commands; a tail of blank lines/comments truncates nothing
        script_lines = text.splitlines()
        dropped_tail = script_lines[MAX_STEPS:]

        if any(line.strip() and not line.strip().startswith('#') for line in dropped_tail):
            result_dict['unresolved'].append(
                f'script steps truncated at {MAX_STEPS} lines ({len(script_lines)} total)')

        # A backslash-continued command is one logical step: recording each
        # physical line separately put the payload on its own row, where it
        # read like a stray option. source_line keeps the first physical line.
        logical_list = []
        pending_text, pending_line = '', 0

        for seq, line in enumerate(script_lines[:MAX_STEPS]):
            stripped = line.strip()

            if not pending_text and (not stripped or stripped.startswith('#')):
                continue

            if not pending_text:
                pending_line = seq

            body = stripped[:-1].strip() if stripped.endswith('\\') else stripped

            if stripped.endswith('\\'):
                pending_text = (pending_text + ' ' + body).strip()
                continue

            pending_text = (pending_text + ' ' + body).strip()
            logical_list.append((pending_line, pending_text))
            pending_text = ''

        if pending_text:
            logical_list.append((pending_line, pending_text))

        for seq, stripped in logical_list:
            tool, _ = tool_of_recipe([stripped], profile)
            steps_list.append({'seq': seq, 'step': stripped[:200], 'target': '',
                               'tool': tool, 'args': stripped[:300],
                               'source_file': link_path, 'source_line': seq + 1})

        result_dict['steps'] = steps_list
        executed_tools_set = {step['tool'] for step in steps_list if step['tool']}
        executed_tools_set |= {head for head in executed_heads(command, profile)
                               if _is_known_tool(profile, head)}
        result_dict['tools'] = sorted(executed_tools_set
                                      | detect_tools([text, command or ''], profile))
    else:
        result_dict['unresolved'].append(f'direct tool call or unreadable script: {base}')
        executed_tools_set = set()

        if _is_known_tool(profile, base):
            result_dict['tools'] = [base]
            executed_tools_set.add(base)

    result_dict['configs'] = collect_configs(cwd, texts_list, profile)
    versions_dict, env_dict = collect_environment(
        [command or '', text or ''], profile,
        executed_tools=executed_tools_set)
    result_dict['tool_versions'] = [{'tool': tool, 'version': item['version'],
                                     'source': item['source']}
                                    for tool, item in sorted(versions_dict.items())]
    result_dict['env_vars'] = env_dict
    result_dict['resolution_status'] = 'partial' if result_dict['unresolved'] else 'resolved'

    return result_dict


def deconstruct(job_dict, profile):
    """Deconstruct one job record into a flow structure."""

    cwd = (job_dict.get('cwd') or '').strip()
    command = job_dict.get('command') or ''
    user = job_dict.get('user') or ''
    main_process = main_segment(command, profile)
    # Keep make detection aligned with skeleton(): unwrap nohup/time/env/
    # bash-style prefixes first, or a prefixed "make" falls through to the
    # direct-tool branch and its Makefile chain is never parsed.
    payload_process = unwrap_utility(main_process, profile) or main_process
    result_dict = {
        'job': job_dict.get('job'), 'user': job_dict.get('user'), 'cwd': cwd,
        'main_process': main_process, 'entry_target': None, 'flow_name': None,
        'chain': [], 'steps': [], 'variables': [], 'targets': {}, 'configs': {},
        'methodology_files': [], 'symlinks': [], 'conditions': [],
        'layout': {'cwd': cwd, 'subdirs': []},
        'tool_versions': [], 'env_vars': {}, 'tools': [], 'unresolved': [],
        'resolution_status': 'resolved',
    }

    if not cwd or not os.path.isdir(cwd):
        result_dict['unresolved'].append(f'cwd not accessible: {cwd}')
        result_dict['resolution_status'] = 'unreachable_in_zone'
        return result_dict

    result_dict['layout'] = collect_layout(cwd)

    # A bare "make" has no target yet still runs the Makefile's default one;
    # keying the branch on make_target alone sent it to the tool-direct path.
    if make_target(payload_process, profile) or is_make_head(payload_process, profile):
        return deconstruct_make(payload_process, cwd, profile, result_dict, command, user)

    return deconstruct_command(payload_process, cwd, profile, result_dict, command, user)
