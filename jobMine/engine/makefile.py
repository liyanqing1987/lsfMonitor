# -*- coding: utf-8 -*-
################################
# File Name   : makefile.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Generic Makefile parsing: variables, targets, recipes and the
#               include chain.
################################

import os
import re

from . import symlink

INCLUDE_PATTERN = re.compile(r'^\s*-?s?include\s+(\S.*)$')
VAR_PATTERN = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*([:?+]?=)\s*(.*?)\s*$')
TARGET_PATTERN = re.compile(r'^([A-Za-z_][A-Za-z0-9_.\-]*)\s*::?'
                            r'(?!\s*:?\s*(?:(?:export|override|private)\s+)*'
                            r'[A-Za-z_][A-Za-z0-9_.\-]*\s*(?:\+=|\?=|!=|::=|:=|=)|\s*[:+]?=)(.*)$')
COND_PATTERN = re.compile(r'^\s*(ifeq|ifneq|ifdef|ifndef|else|endif)\b(.*)$')
DEFAULT_GOAL_PATTERN = re.compile(r'^\s*(\.DEFAULT_GOAL)\s*:?=\s*(.*?)\s*$')


def default_goal_entries(text, path=''):
    """Return the .DEFAULT_GOAL assignment of a makefile, if any.

    VAR_PATTERN deliberately rejects dotted names, so the one dotted variable
    that changes what a bare ``make`` runs is parsed here instead.
    """

    entries_list = []

    for line, number in join_continuations(text):
        matched = DEFAULT_GOAL_PATTERN.match(line)

        if matched and matched.group(2):
            entries_list.append({'name': matched.group(1), 'value': matched.group(2),
                                 'op': ':=', 'line': number, 'file': path})

    return entries_list


def _split_prerequisites(text):
    """Return a target's prerequisites, dropping make syntax that is not one.

    A trailing "# comment", the "| order-only" separator and an inline ";"
    recipe are legal on a target line; splitting the raw remainder makes each
    of their words a prerequisite, which then shows up as a fake step.
    """

    cleaned = text.split('#', 1)[0].split(';', 1)[0].split('|', 1)[0]

    return cleaned.split()


def join_continuations(text):
    """Join backslash-continued lines into single logical lines.

    Returns a list of (logical_line, first_line_number) pairs.
    """

    lines_list, buffer, start_line = [], '', 0

    for number, line in enumerate(text.splitlines(), start=1):
        if line.rstrip().endswith('\\'):
            if not buffer:
                start_line = number

            buffer += line.rstrip()[:-1] + ' '
            continue

        if buffer:
            lines_list.append((buffer + line, start_line))
            buffer = ''
            continue

        lines_list.append((line, number))

    if buffer:
        lines_list.append((buffer, start_line))

    return lines_list


def parse_text(text, path=''):
    """Parse Makefile text.

    Returns (variables_list, targets_dict, recipes_dict, include_list):
      variables_list: [{'name', 'value', 'op', 'line', 'file'}] in file order,
                      keeping every assignment so override chains stay visible
      targets_dict  : target name -> prerequisite list
      recipes_dict  : target name -> recipe command lines
      include_list  : [{'raw', 'line', 'file'}]
    """

    variables_list, targets_dict, recipes_dict, include_list = [], {}, {}, []
    current_target = ''

    for line, number in join_continuations(text):
        if not line:
            continue

        if line.startswith('\t'):
            if current_target:
                recipes_dict.setdefault(current_target, []).append(line.strip())

            continue

        if line.lstrip().startswith('#'):
            continue

        matched = INCLUDE_PATTERN.match(line)

        if matched:
            # GNU make splits include operands on whitespace (no quoting); a
            # single "include a.mk b.mk" declares two files, so record each.
            # A '#' starts a comment on non-recipe lines, so drop it and after.
            for raw_name in matched.group(1).split('#', 1)[0].split():
                include_list.append({'raw': raw_name, 'line': number, 'file': path})

            continue

        matched = VAR_PATTERN.match(line)

        if matched:
            variables_list.append({'name': matched.group(1), 'value': matched.group(3),
                                   'op': matched.group(2), 'line': number, 'file': path})
            continue

        matched = TARGET_PATTERN.match(line)

        if matched:
            current_target = matched.group(1)
            targets_dict[current_target] = _split_prerequisites(matched.group(2) or '')
            continue

        current_target = ''

    return variables_list, targets_dict, recipes_dict, include_list


def condition_entries(text, path=''):
    """Return targets defined inside ifeq/ifdef/ifndef blocks with their conditions."""

    stack_list = []
    entries_list = []

    for line, number in join_continuations(text):
        stripped = line.strip()
        matched = COND_PATTERN.match(stripped)

        if matched:
            kind, argument = matched.group(1), matched.group(2).strip()

            if kind in ('ifeq', 'ifneq', 'ifdef', 'ifndef'):
                stack_list.append(f'{kind}({argument})')
            elif kind == 'else' and stack_list:
                stack_list[-1] = stack_list[-1] + ' ELSE'
            elif kind == 'endif' and stack_list:
                stack_list.pop()

            continue

        matched = TARGET_PATTERN.match(line)

        if matched and stack_list:
            entries_list.append({'condition': ' AND '.join(stack_list),
                                 'target': matched.group(1),
                                 'source_file': path, 'source_line': number})

    return entries_list


VARIABLE_REF_PATTERN = re.compile(r'\$[({]([A-Za-z_][A-Za-z0-9_]*)[)}]')


def expand_variables(text, variables_dict, depth=3):
    """Expand $(NAME) / ${NAME} references using the known variable values."""

    expanded = text

    for _ in range(depth):
        matched = VARIABLE_REF_PATTERN.search(expanded)

        if not matched or matched.group(1) not in variables_dict:
            break

        value = variables_dict[matched.group(1)]
        expanded = expanded[:matched.start()] + value + expanded[matched.end():]

    return expanded


def resolve_include(base_dirs_list, raw, profile):
    """Resolve one include reference, following symlinks with a bounded depth.

    Returns (resolved, reason, link_path); reason is None for a regular file,
    'symlink' for a resolved link, and 'symlink_error' when the chain is
    broken, cyclic or too deep.
    """

    for base_dir in base_dirs_list:
        candidate = os.path.normpath(os.path.join(base_dir, raw))

        if os.path.islink(candidate):
            resolved, _, error = symlink.resolve_path(candidate, profile.max_symlink_depth)

            if error or not os.path.isfile(resolved):
                return None, 'symlink_error', candidate

            return resolved, 'symlink', candidate

        if os.path.isfile(candidate):
            return candidate, None, candidate

    return None, None, None


def resolve_by_suffix(base_dirs_list, raw, max_levels, max_hops=4):
    """Resolve a variable-built include path by matching its literal suffix.

    $(PROJ_PATH)/scripts/sim.mk cannot be expanded statically when PROJ_PATH
    comes from the environment. The literal part after the last variable is
    unique enough to locate the file by walking up from the working directory;
    an ambiguous match is refused instead of guessed.
    """

    suffix = VARIABLE_REF_PATTERN.sub('', raw).strip('/')

    if not suffix or '/' not in suffix:
        return None, 'unresolved', None

    base_dir = os.path.abspath(base_dirs_list[0] if base_dirs_list else '.')
    candidates_set = set()

    for _ in range(max_levels):
        candidate = os.path.join(base_dir, suffix)

        resolved, _, error = symlink.resolve_path(candidate, max_hops)

        if not error and os.path.isfile(resolved):
            candidates_set.add(os.path.normpath(candidate))

        parent = os.path.dirname(base_dir)

        if parent == base_dir:
            break

        base_dir = parent

    if len(candidates_set) == 1:
        candidate = candidates_set.pop()
        resolved, _, error = symlink.resolve_path(candidate, max_hops)

        if error or not os.path.isfile(resolved):
            return None, 'unresolved', None

        return resolved, 'suffix_match', candidate

    return None, 'unresolved', None


def expand_chain(targets_dict, root, max_steps):
    """Expand a target's prerequisite chain in dependency order.

    Prerequisites built from make functions ($(if ...), $(filter ...)) are
    dynamic expressions, not target names; they are skipped instead of being
    reported as steps.

    Returns (ordered_list, truncated): truncated is True when the walk hit
    max_steps with unvisited targets left, so the caller can surface the
    truncation instead of presenting a partial chain as complete.
    """

    ordered_list, seen_set = [], set()
    truncated = [False]

    def visit(name):
        if name in seen_set:
            return

        seen_set.add(name)

        for dep in targets_dict.get(name, []):
            if '$' not in dep:
                visit(dep)

        # DFS enqueues all frames before the first append, so an entry check
        # cannot stop a deep chain; check right before appending instead
        if len(ordered_list) >= max_steps:
            truncated[0] = True

            return

        ordered_list.append(name)

    visit(root)

    return ordered_list, truncated[0]
