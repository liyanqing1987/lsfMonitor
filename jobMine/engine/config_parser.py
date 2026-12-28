# -*- coding: utf-8 -*-
################################
# File Name   : config_parser.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Pluggable configuration parsers.
################################

import os
import re

from . import symlink

PARSERS = {}

SET_PATTERN = re.compile(r'^\s*set\s+([A-Za-z_]\w*)\s+(.*)$')
SOURCE_PATTERN = re.compile(r'^\s*(?:source|include|do)\s+(\S+)')
PROC_PATTERN = re.compile(r'^\s*proc\s+([A-Za-z_]\w*)')
COMMAND_PATTERN = re.compile(r'^\s*([a-z_]\w{2,})\b')
FILELIST_PATTERN = re.compile(r'(\S+\.(?:v|sv|svh|vhd|F|f))\b')
SCS_INCLUDE_PATTERN = re.compile(r'^\s*include\s+"?([^"\s]+)"?')
SCS_SECTION_PATTERN = re.compile(r'^\s*([a-z]\w*)\s+(\w+)\s')
CFG_FILE_PATTERN = re.compile(r'-f\s+([\w$./{}-]+)')
CFG_DEFINE_PATTERN = re.compile(r'\+define\+([A-Za-z_]\w*)')
CFG_KEY_PATTERN = re.compile(r"\$\w+\{'([A-Za-z0-9_]+)'\}\s*=|^([A-Z][A-Z0-9_]*)\s*[:=]")
MAX_ENTRIES = 200


def register(*extensions):
    """Register a parser function for one or more file extensions."""

    def decorator(func):
        for extension in extensions:
            PARSERS[extension] = func

        return func

    return decorator


def read_text(path, max_bytes, max_hops=4):
    """Read a text file through the bounded symlink resolver."""

    return symlink.read_text(path, max_bytes, max_hops)


def join_continuations(text):
    """Join backslash-continued lines into single logical lines."""

    lines_list, buffer = [], ''

    for line in text.splitlines():
        if line.rstrip().endswith('\\'):
            buffer += line.rstrip()[:-1] + ' '
            continue

        lines_list.append(buffer + line)
        buffer = ''

    if buffer:
        lines_list.append(buffer)

    return lines_list


def parse(path, max_bytes, max_hops=4):
    """Dispatch to the registered parser for this file extension."""

    extension = os.path.splitext(path)[1].lower()
    parser = PARSERS.get(extension)

    if not parser:
        return None

    text = read_text(path, max_bytes, max_hops)

    if text is None:
        return None

    return parser(path, text)


@register('.tcl', '.tclsh')
def parse_tcl(path, text):
    """Extract settings, sourced files, procedures and commands from tcl."""

    variables_dict, sources_list, procs_list, commands_set = {}, [], [], set()

    for line in join_continuations(text):
        stripped = line.strip()

        if not stripped or stripped.startswith('#'):
            continue

        matched = SET_PATTERN.match(line)

        if matched:
            variables_dict.setdefault(matched.group(1), matched.group(2)[:200])
            continue

        matched = SOURCE_PATTERN.match(line)

        if matched:
            sources_list.append(matched.group(1))
            continue

        matched = PROC_PATTERN.match(line)

        if matched:
            procs_list.append(matched.group(1))
            continue

        matched = COMMAND_PATTERN.match(line)

        if matched:
            commands_set.add(matched.group(1))

    return {'kind': 'tcl', 'variables': variables_dict,
            'sources': sources_list[:MAX_ENTRIES], 'procs': procs_list[:MAX_ENTRIES],
            'commands': sorted(commands_set)[:MAX_ENTRIES], 'lines': text.count('\n')}


@register('.f', '.lst', '.list')
def parse_filelist(path, text):
    """Extract referenced source files from a file list."""

    files_list = []

    for line in text.splitlines():
        stripped = line.strip()

        if not stripped or stripped.startswith(('//', '#')):
            continue

        matched = FILELIST_PATTERN.search(stripped)

        if matched:
            files_list.append(matched.group(1))

    return {'kind': 'filelist', 'files': files_list[:MAX_ENTRIES],
            'count': len(files_list), 'lines': text.count('\n')}


@register('.scs')
def parse_scs(path, text):
    """Extract includes and analysis sections from a Spectre netlist."""

    includes_list, sections_set = [], set()

    for line in text.splitlines():
        stripped = line.strip()

        if not stripped or stripped.startswith(('//', '*')):
            continue

        matched = SCS_INCLUDE_PATTERN.match(line)

        if matched:
            includes_list.append(matched.group(1))
            continue

        matched = SCS_SECTION_PATTERN.match(line)

        if matched:
            sections_set.add(matched.group(1))

    return {'kind': 'scs', 'includes': includes_list[:MAX_ENTRIES],
            'sections': sorted(sections_set), 'lines': text.count('\n')}


@register('.cfg')
def parse_cfg(path, text):
    """Extract filelist references, defines and option keys from a config file."""

    files_list, defines_set, keys_set = [], set(), set()

    for line in join_continuations(text):
        stripped = line.strip()

        if not stripped or stripped.startswith(('#', '//')):
            continue

        for matched in CFG_FILE_PATTERN.finditer(stripped):
            if matched.group(1) not in files_list:
                files_list.append(matched.group(1))

        for matched in CFG_DEFINE_PATTERN.finditer(stripped):
            defines_set.add(matched.group(1))

        matched = CFG_KEY_PATTERN.match(stripped)

        if matched:
            keys_set.add(matched.group(1) or matched.group(2))

    return {'kind': 'cfg', 'files': files_list[:MAX_ENTRIES],
            'defines': sorted(defines_set), 'keys': sorted(keys_set)[:MAX_ENTRIES],
            'lines': text.count('\n')}
