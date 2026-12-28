# -*- coding: utf-8 -*-
################################
# File Name   : command.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Generic command parsing: wrapper stripping, skeletons and
#               parameter extraction.
################################

import os
import re

KV_PATTERN = re.compile(
    r'([A-Za-z_][A-Za-z0-9_]*)="([^"]*)"'
    r"|([A-Za-z_][A-Za-z0-9_]*)='([^']*)'"
    r'|([A-Za-z_][A-Za-z0-9_]*)=([^\s\'"]+)'
)


def wrapper_pattern(profile):
    """Build (and cache on the profile) the wrapper-stripping regex.

    The scheduler environment prefix (LSB_ on LSF/openlava/volclava) comes
    from the profile instead of being hardwired.
    Caching on the profile avoids id() reuse when profiles are short-lived.
    """

    pattern = getattr(profile, 'wrapper_pattern_cache', None)

    if pattern is None:
        # A wrapper is only a prefix when a separator follows it; consuming the
        # separator keeps "cd X && tool" from leaving a bare "&&" in the
        # payload, and excluding '&' from the body stops "cd X && tool; tail"
        # from swallowing the real command.
        alternatives = '|'.join(re.escape(prefix) + r'\s+[^;&]*(?:;|&&)\s*'
                                for prefix in profile.wrapper_list)
        env_prefixes = '|'.join(re.escape(prefix) for prefix in profile.scheduler_env_prefixes)
        scheduler_prefix = '(?:' + env_prefixes + r')[A-Za-z_]+=\S*\s*' if env_prefixes else ''
        pattern = re.compile(
            r'^\s*(?:#[^\n]*(?:\n|$)\s*|(?:' + alternatives + r')|' + scheduler_prefix + r')+')
        profile.wrapper_pattern_cache = pattern

    return pattern


def strip_wrappers(command, profile):
    """Strip shell and scheduler wrappers, returning the real main process."""

    return wrapper_pattern(profile).sub('', (command or '').strip()).strip()


SEGMENT_PATTERN = re.compile(r'\s*(?:;|&&)\s*')


SHELL_C_PATTERN = re.compile(
    r'^\s*(?:/\S*/)?(?:bash|sh|csh|tcsh|ksh|zsh)[\w.]*'
    r'(?:\s+[^\s"\']+)*?'
    r'\s+-[A-Za-z]*c[A-Za-z]*\s+(["\'])((?:(?!\1).)*)\1\s*$', re.DOTALL)
SHELL_C_INLINE_PATTERN = re.compile(
    r'(?:^|(?<=[\s;&|]))(?:/\S*/)?(?:bash|sh|csh|tcsh|ksh|zsh)[\w.]*'
    r'\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*c[A-Za-z]*\s+(["\'])(.*?)\1', re.DOTALL)


def unwrap_shell_c(text):
    """Peel `bash -c "..."` / `bash -lc '...'` wrappers to the inner command."""

    text = (text or '').strip()

    for _ in range(3):
        matched = SHELL_C_PATTERN.match(text)

        if not matched:
            break

        text = matched.group(2).strip()

    return text


def expand_shell_c(text):
    """Replace inline `bash -c "..."` bodies with their inner text."""

    text = text or ''

    for _ in range(3):
        updated = SHELL_C_INLINE_PATTERN.sub(lambda m: ' ' + m.group(2) + ' ', text)

        if updated == text:
            break

        text = updated

    return text


def split_segments(text):
    """Split a command on top-level ';' and '&&' outside quotes and $(...)."""

    text = text or ''

    # No separator character at all means nothing can split the command
    if ';' not in text and '&' not in text:
        return [text] if text.strip() else []

    segments_list, buffer_list, quote = [], [], ''
    index = 0
    depth = 0
    backtick = False

    while index < len(text):
        char = text[index]

        if quote:
            # \" inside a double-quoted string is an escaped quote, not the
            # closing quote; ignoring this split python3 -c "..." bodies.
            if char == '\\' and quote == '"' and index + 1 < len(text):
                buffer_list.append(char)
                buffer_list.append(text[index + 1])
                index += 2
                continue

            buffer_list.append(char)

            if char == quote:
                quote = ''

            index += 1
            continue

        if char == '\\' and index + 1 < len(text):
            buffer_list.append(text[index:index + 2])
            index += 2
            continue

        if backtick:
            buffer_list.append(char)

            if char == '`':
                backtick = False

            index += 1
            continue

        if char == '`':
            backtick = True
            buffer_list.append(char)
            index += 1
            continue

        if char == '(':
            depth += 1
            buffer_list.append(char)
            index += 1
            continue

        if char == ')':
            if depth:
                depth -= 1

            buffer_list.append(char)
            index += 1
            continue

        if char in ('"', "'"):
            quote = char
            buffer_list.append(char)
            index += 1
            continue

        if depth == 0 and (char == ';' or (char == '&' and text[index + 1:index + 2] == '&')):
            segments_list.append(''.join(buffer_list))
            buffer_list = []
            index += 2 if char == '&' else 1
            continue

        if (depth == 0 and char == '&'
                and text[index + 1:index + 2] != '&'
                and text[index + 1:index + 2] != '>'
                and (index == 0 or text[index - 1] not in '<>|')):
            buffer_list.append('&')
            segments_list.append(''.join(buffer_list))
            buffer_list = []
            index += 1
            continue

        buffer_list.append(char)
        index += 1

    segments_list.append(''.join(buffer_list))

    return [segment for segment in segments_list if segment.strip()]


KV_PREFIX_PATTERN = re.compile(
    r'^[A-Za-z_][A-Za-z0-9_]*(?:="[^"]*"|=\'[^\']*\'|=[^\s;&()`]+)(?=\s|$|;)')
WRAPPER_KEYWORD_SET = frozenset(('export', 'unset', 'setenv', 'umask', 'limit',
                                 'alias', 'pushd', 'popd'))


def _strip_kv_prefix(text):
    while True:
        stripped = KV_PREFIX_PATTERN.sub('', text, count=1)

        if stripped == text:
            return text

        text = stripped


def _strip_segment_comment(segment):
    """Drop a shell comment starting at an unquoted word-leading '#'."""

    quote = ''
    index = 0

    while index < len(segment):
        char = segment[index]

        if quote:
            if char == quote:
                quote = ''

            index += 1
            continue

        if char == '\\' and index + 1 < len(segment):
            index += 2
            continue

        if char in ('"', "'"):
            quote = char
        elif char == '#' and (index == 0 or segment[index - 1] in ' \t;|&('):
            return segment[:index].rstrip()

        index += 1

    return segment


def _strip_group_parens(text):
    """Unwrap a leading subshell group `( ... )` and its trailing suffix.

    A segment like "( cd $WS && make -j8 > log )" or
    "( cd $WS && make -j8 ) > log 2>&1" keeps the closing ')' glued to the
    last word when the outer splitter is not in subshell mode; peeling the
    matching group here lets the inner payload (`make -j8`) be parsed
    normally instead of the ')' becoming the make target. A trailing suffix
    after the matching ')' (redirect, pipe, background, &&/||) is returned
    separately so the caller can keep it as a segment.

    Returns (body, suffix); body == text when no leading group is present.
    """

    text = (text or '').strip()

    if not text.startswith('('):
        return text, ''

    depth = 0
    quote = ''
    index = 0

    while index < len(text):
        char = text[index]

        if quote:
            if char == '\\' and quote == '"' and index + 1 < len(text):
                index += 2
                continue

            if char == quote:
                quote = ''

            index += 1
            continue

        if char == '\\' and index + 1 < len(text):
            index += 2
            continue

        if char in ('"', "'"):
            quote = char
            index += 1
            continue

        if char == '(':
            depth += 1
        elif char == ')':
            depth -= 1

            if depth == 0:
                return text[1:index].strip(), text[index + 1:].strip()

        index += 1

    # Unbalanced group: leave the segment untouched.
    return text, ''


def _resolved_segments(text, profile, depth=0):
    """Split a command into top-level segments, unwrapping shell -c bodies."""

    text = _strip_kv_prefix(strip_wrappers(text or '', profile))

    if depth < 4:
        inner = unwrap_shell_c(text)

        if inner != text:
            return _resolved_segments(inner, profile, depth + 1)

    segments_list = []

    for segment in split_segments(text):
        segment = _strip_kv_prefix(segment.strip())

        if not segment:
            continue

        words_list = segment.split()

        if words_list and words_list[0] in SHELL_BODY_KEYWORD_SET:
            segment = ' '.join(words_list[1:])

            if not segment:
                continue

        body, suffix = _strip_group_parens(segment)

        if body != segment:
            segments_list.extend(_resolved_segments(body, profile, depth + 1))

            if suffix:
                segments_list.extend(_resolved_segments(suffix, profile, depth + 1))

            continue

        if depth < 4:
            inner = unwrap_shell_c(segment)

            if inner != segment:
                segments_list.extend(_resolved_segments(inner, profile, depth + 1))
                continue

        segments_list.append(segment)

    return segments_list


SHELL_KEYWORD_SET = frozenset(('if', 'then', 'else', 'elif', 'fi', 'for', 'while',
                               'until', 'do', 'done', 'case', 'esac', 'in',
                               'function', 'return', 'exit', 'true', 'false',
                               '[', 'test', '!'))
SHELL_HEADER_KEYWORD_SET = frozenset(('if', 'for', 'while', 'until', 'case', 'function'))
SHELL_BODY_KEYWORD_SET = frozenset(('then', 'else', 'elif', 'do'))
TOOL_HEAD_PATTERN = re.compile(r'^[A-Za-z_][A-Za-z0-9_.+\-]*$')


def main_segment(command, profile):
    """Return the payload segment of a (possibly compound) command.

    Leading KEY=VALUE prefixes and wrapper prefixes are stripped first;
    `bash -c "..."` / `bash -lc '...'` shells are unwrapped to their inner
    command; then, when the command is a ';' / '&&' chain, the first segment
    whose head is not a noise command is the payload ("ls; run.sh" ->
    "run.sh", "cd X && make Y" -> "make Y"). A chain made only of noise
    segments stays noise.
    """

    segments_list = _resolved_segments(command, profile)

    if not segments_list:
        return ''

    if len(segments_list) <= 1:
        return segments_list[0].strip()

    for segment in segments_list:
        segment = _strip_segment_comment(segment)

        if not segment.strip():
            continue

        words_list = segment.split()

        if not words_list:
            continue

        # `then tool ...` / `do tool ...` carries its payload after the
        # keyword; the keyword itself is not a command.
        while words_list and words_list[0] in SHELL_BODY_KEYWORD_SET:
            words_list = words_list[1:]

        if not words_list:
            continue

        head = os.path.basename(words_list[0])

        if '=' in head or head.startswith(('$', '`', '(', '{', '#')):
            continue

        # A bare redirect (`> log 2>&1`) is not a command. It reaches this loop
        # when a group `( ... ) > log` is split and every segment inside the
        # group is skipped below; returning it made the flow `junk:>`.
        if head.startswith(('>', '<', '&>', '&<', '|')) or SHELL_REDIRECT_PATTERN.match(head):
            continue

        # A chain segment is skippable when it carries no design meaning:
        #   - pure observation noise (ls/cd/echo) -> always skip;
        #   - a shell_commands entry that is a side-effect action (cp/git/tar/
        #     ssh/rm/...) -> skip so "git clone && make sim" still resolves to
        #     "make sim" instead of stopping at the prep step.
        # But make and the interpreter/unwrap tools (bash/python/env/...) are
        # NOT skipped: they ARE the payload or wrap it. When they were skipped
        # too, "make all && echo done" fell through to the trailing "echo done"
        # and became noise:echo (F10168). skeleton() unwraps/classifies them
        # downstream, so "bash run.sh" -> run.sh and "make all" stays make.
        if profile.is_noise(head) or head in WRAPPER_KEYWORD_SET or head in SHELL_KEYWORD_SET:
            continue

        if head in profile.wrapper_list:
            continue

        if (head in profile.shell_commands and head not in profile.unwrap_utilities
                and head not in profile.make_commands):
            continue

        # A pure cleanup make segment (make clean/distclean) is a side action;
        # skip it so "make clean && make sim" resolves to "make sim".
        if head in profile.make_commands:
            segment_targets = [normalize_head(item, profile)
                               for item in make_targets(' '.join(words_list), profile)]

            if segment_targets and all(is_clean_target(item) for item in segment_targets):
                continue

        return ' '.join(words_list)

    # Every segment was skipped: fall back to the last one that is a command,
    # not to a trailing bare redirect (same reason as the guard above).
    for segment in reversed(segments_list):
        stripped = segment.strip()
        first = stripped.split()[0] if stripped else ''

        if stripped and not first.startswith(('>', '<', '&>', '|')) \
                and not SHELL_REDIRECT_PATTERN.match(first):
            return stripped

    return segments_list[-1].strip()


# Matches a redirect token: a run of digits then a '<'/'>' operator (which may
# itself carry '&' and more operators, e.g. ``2>&1``), or a bare/leading
# '<'/'>' operator, optionally followed by a glued-on filename. A bare ``&``
# or a glued ``&>file`` is also a redirect. Without the trailing \S* branches,
# ``make &>log`` / ``make >build.log`` treat the glued redirect as the target.
SHELL_REDIRECT_PATTERN = re.compile(r'^(?:\d*[<>][^\s]*|[<>][^\s]*|&>[^\s]*|&)$')
# A redirect with NO glued target: nothing but the operator itself, so the
# next word is its operand (``> out``, ``2> out``, ``&>> out``, ``>& out``).
# Any other redirect token carries its own operand (``>out``, ``2>&1``), so
# the next word is a real argument and must not be swallowed.
SHELL_REDIRECT_BARE_PATTERN = re.compile(r'^(?:\d*[<>]+|&>+|>&)$')
MAKE_ARG_SHORT_OPTIONS = frozenset('fCIoW')
MAKE_OPTIONAL_ARG_SHORT_OPTIONS = frozenset('jl')
MAKE_ARG_LONG_OPTIONS = frozenset(('--file', '--directory', '--include-dir',
                                   '--old-file', '--what-if', '--eval'))
MAKE_OPTIONAL_ARG_LONG_OPTIONS = frozenset(('--jobs', '--load-average', '--max-load'))
NUMBER_PATTERN = re.compile(r'^\d+(?:\.\d+)?$')


def consume_make_option(word, words, index):
    """Return the index after one make option token.

    Options that take an argument consume the next token only when the value
    is not attached (-f Makefile vs -fMakefile). Optional-argument options
    (-j/-l) consume a following number and otherwise leave the target alone.
    """

    if word.startswith('--'):
        name, separator, _ = word.partition('=')

        if separator or index >= len(words):
            return index

        if name in MAKE_ARG_LONG_OPTIONS:
            return index + 1

        if name in MAKE_OPTIONAL_ARG_LONG_OPTIONS and NUMBER_PATTERN.match(words[index]):
            return index + 1

        return index

    cluster = word[1:]

    for position, option in enumerate(cluster):
        is_last = position == len(cluster) - 1

        if option in MAKE_ARG_SHORT_OPTIONS:
            return index + 1 if is_last and index < len(words) else index

        if option in MAKE_OPTIONAL_ARG_SHORT_OPTIONS:
            if is_last and index < len(words) and NUMBER_PATTERN.match(words[index]):
                return index + 1

            return index

    return index


# Make invocations that never run a target: printing information or a dry run.
MAKE_NO_TARGET_OPTIONS = frozenset(('-v', '--version', '-p', '--print-data-base',
                                    '-q', '--question', '-n', '--just-print', '--dry-run',
                                    '--recon'))
MAKE_DIRECTORY_OPTIONS = frozenset(('-C', '--directory'))


def _make_switches_directory(words):
    """Return True when make's -C/--directory points the run at another dir.

    All three spellings count: ``-C sub``, ``-Csub`` and ``--directory=sub``.
    Such a job's Makefile is not the job cwd's, so the cwd must not be parsed.
    Only make's own option positions count: a ``-C`` further along the line
    belongs to another command of a pipeline (``make all | grep -C 5``).
    """

    for word in words[1:]:
        if word in ('|', '||'):
            return False

        if word in MAKE_DIRECTORY_OPTIONS or word.startswith(('--directory=', '-C')):
            return True

        # The target ends the option part; everything after it is make's own
        # arguments, not options.
        if not word.startswith('-') and '=' not in word:
            return False

    return False


def _make_runs_no_target(words):
    """Return True for a make invocation that prints or dry-runs instead."""

    for word in words[1:]:
        if word in ('|', '||'):
            return False

        name = word.partition('=')[0]

        if name in MAKE_NO_TARGET_OPTIONS:
            return True

        if not word.startswith('-') and '=' not in word:
            return False

    return False


def is_make_head(command, profile=None):
    """Return True when the command runs make's default target in the cwd."""

    words = _split_words((command or '').strip())
    make_commands = getattr(profile, 'make_commands', None) or ('make', 'gmake')

    if not words or os.path.basename(words[0].strip('"\'')) not in make_commands:
        return False

    return not _make_switches_directory(words) and not _make_runs_no_target(words)


def make_target(command, profile=None):
    """Return the make target, skipping options and KEY=VALUE arguments.

    Options are skipped so that "make -f Makefile.x ncrun_l" yields ncrun_l
    instead of "-f". Clustered short options (-sf Makefile), attached values
    (-fMakefile, -j32) and long options (--file=x) are all handled.
    """

    words = _split_words((command or '').strip())
    make_commands = getattr(profile, 'make_commands', None) or ('make', 'gmake')

    if not words or os.path.basename(words[0]) not in make_commands:
        return None

    # The target belongs to another directory's Makefile, which the deconstructor
    # does not read; naming it here would parse the job cwd's Makefile instead.
    if _make_switches_directory(words):
        return None

    end_of_options = False
    index = 1

    while index < len(words):
        word = words[index]

        if not end_of_options and word == '--':
            end_of_options = True
            index += 1
            continue

        # Everything after a pipe belongs to another command, never to make
        if not end_of_options and word in ('|', '||'):
            break

        if not end_of_options and SHELL_REDIRECT_PATTERN.match(word):
            index += 1

            # "make >& log" / "make &>> log": a separated redirect target is
            # not a make target. Skip the next word only when the operator
            # carried no glued target itself; otherwise (``>log``, ``2>&1``)
            # the next word is a real argument.
            if SHELL_REDIRECT_BARE_PATTERN.match(word) and index < len(words):
                index += 1

            continue

        if not end_of_options and word.startswith('-') and len(word) > 1:
            index = consume_make_option(word, words, index + 1)
            continue

        if not end_of_options and '=' in word:
            index += 1
            continue

        return word

    return None


def make_targets(command, profile=None):
    """Return every make target in a make command line (in order).

    make_target() returns the first one; the cleanup-target check needs to
    know whether another (real) target follows it (``make clean all``).
    """

    words = _split_words((command or '').strip())
    make_commands = getattr(profile, 'make_commands', None) or ('make', 'gmake')

    if not words or os.path.basename(words[0]) not in make_commands:
        return []

    targets_list = []
    end_of_options = False
    index = 1

    while index < len(words):
        word = words[index]

        if not end_of_options and word == '--':
            end_of_options = True
            index += 1
            continue

        if not end_of_options and word in ('|', '||'):
            break

        if not end_of_options and SHELL_REDIRECT_PATTERN.match(word):
            index += 1

            if SHELL_REDIRECT_BARE_PATTERN.match(word) and index < len(words):
                index += 1

            continue

        if not end_of_options and word.startswith('-') and len(word) > 1:
            index = consume_make_option(word, words, index + 1)
            continue

        if not end_of_options and '=' in word:
            index += 1
            continue

        targets_list.append(word)
        index += 1

    return targets_list


def extract_params(command, drop_rusage=False):
    """Extract KEY=VALUE pairs from a command, honouring quotes.

    An empty quoted value ("KEY=") is a valid value and must not fall through
    to the unquoted alternative, which would yield None.

    A literal `rusage[mem=4000]` in the command text parses as the dirty pair
    `mem=4000]`. episode_action needs that pair to spot a reservation change,
    but it is not a parameter the user passed, so the flow parameter domain
    drops it via drop_rusage.
    """

    params_dict = {}

    if not command or '=' not in command:
        return params_dict

    for match in KV_PATTERN.finditer(command):
        key = match.group(1) or match.group(3) or match.group(5)
        value = next((group for group in (match.group(2), match.group(4), match.group(6))
                      if group is not None), None)

        if not key or key in params_dict:
            continue

        if drop_rusage and str(value).endswith(']'):
            continue

        params_dict[key] = value

    return params_dict


UTILITY_ARG_SKIP_PATTERN = re.compile(r'^(\d+|-[^\s]*|[A-Za-z_]\w*=\S*)$')
SHELL_VERSION_PATTERN = re.compile(r'^(bash|sh|csh|tcsh|ksh|zsh|python|perl|ruby|tclsh)[\d.]*$')
SUBMIT_INPUT_REDIRECT_PATTERN = re.compile(r'^<(?![<>&])')
# Scheduler submit commands: the submitted command is the payload after them.
SUBMIT_COMMAND_SET = frozenset(('bsub', 'qsub', 'sbatch', 'jsub', 'llsubmit'))
# Submit options whose value is the next token (`-q dv`). Every other token is
# either a glued flag (`-Is`) or already the submitted command. Long options
# (`--mem=4G`) carry their own value and are skipped by the generic pattern.
SUBMIT_VALUE_OPTIONS = frozenset(('-q', '-J', '-n', '-G', '-P', '-u', '-o', '-e',
                                  '-f', '-F', '-W', '-R', '-C', '-M', '-m', '-b',
                                  '-A', '-g', '-t', '-span', '-sla', '-w', '-xf',
                                  '-L', '-jobcmd', '-mod', '-outdir',
                                  '-oo', '-eo', '-oo_log', '-eo_log',
                                  '--partition', '--job-name', '--output', '--error',
                                  '--nodes', '--ntasks', '--time', '--account', '--mem'))
# Wrapper flags whose value is the next token ("env -u NAME", "bash -o OPT").
WRAPPER_VALUE_FLAGS = {
    'env': frozenset(('-u', '--unset', '-C', '--chdir', '-S', '--split-string')),
    'bash': frozenset(('-o', '--rcfile', '--init-file', '-O')),
    'time': frozenset(('-f', '-o', '--format', '--output')),
    'timeout': frozenset(('-s', '--signal', '-k', '--kill-after')),
    'exec': frozenset(('-a',)),
    'nice': frozenset(('-n', '--adjustment')),
    'stdbuf': frozenset(('-i', '-o', '-e', '--input', '--output', '--error')),
}


def _split_words(text):
    """Split a command line, keeping quoted multi-word values whole.

    `bsub -R "rusage[mem=4000] span[ptile=1]"` must keep the rusage string as
    one token, or `span[ptile=1]` would be taken for the submitted command.
    A command without any quote or backslash is split on whitespace directly
    (identical to shlex.split). For quoted commands a lightweight scanner
    reproduces shlex.split's POSIX behaviour; unbalanced quotes still fall
    back to whitespace.
    """

    if '"' not in text and "'" not in text and '\\' not in text:
        return text.split()

    out = []
    buf = []
    quote = ''
    index = 0
    length = len(text)
    had_token = False

    while index < length:
        char = text[index]

        if quote:
            if char == quote:
                quote = ''
                index += 1
                continue

            if char == '\\' and quote == '"' and index + 1 < length and text[index + 1] in '"\\$`\n':
                buf.append(text[index + 1])
                index += 2
                continue

            buf.append(char)
            index += 1
            continue

        if char == '\\':
            if index + 1 < length:
                buf.append(text[index + 1])
                index += 2
            else:
                buf.append(char)
                index += 1

            had_token = True
            continue

        if char in ('"', "'"):
            quote = char
            had_token = True
            index += 1
            continue

        if char.isspace():
            if buf or had_token:
                out.append(''.join(buf))
                buf = []
                had_token = False

            index += 1
            continue

        buf.append(char)
        had_token = True
        index += 1

    if quote:
        return text.split()

    if buf or had_token:
        out.append(''.join(buf))

    return out


def _skip_submit_options(words_list):
    """Drop a submit command's options; return the submitted command tokens.

    `bsub -q dv xrun -f a.f` -> ['xrun', '-f', 'a.f']. An option in
    SUBMIT_VALUE_OPTIONS consumes the next token as its value, so "dv" is not
    mistaken for the command.
    """

    index = 1

    while index < len(words_list):
        token = words_list[index]

        if token in SUBMIT_VALUE_OPTIONS:
            index += 2
            continue

        # `bsub < run.lsf` submits the script read from stdin: the script name
        # is the payload, not a redirect to drop. The glued form `<run.lsf`
        # carries the script name in the same token.
        if SUBMIT_INPUT_REDIRECT_PATTERN.match(token):
            if len(token) > 1:
                return [token[1:]] + words_list[index + 1:]

            if index + 1 < len(words_list):
                return words_list[index + 1:]

            return []

        if SHELL_REDIRECT_PATTERN.match(token):
            index += 1

            if SHELL_REDIRECT_BARE_PATTERN.match(token) and index < len(words_list):
                index += 1

            continue

        if token.startswith('-'):
            index += 1
            continue

        break

    return words_list[index:]


def unwrap_utility(text, profile):
    """Peel utility wrappers so the payload becomes the head.

    "bash run.sh" -> "run.sh", "python3 x.py" -> "x.py", "exec tool ..." ->
    "tool ...". Argument flags, numbers and VAR=VAL prefixes of the wrapper are
    skipped. A utility with no payload (gzip/cp/...) is left as-is so it can be
    classified as a utility action.

    Scheduler submit commands are peeled too: the flow is what got submitted,
    not the act of submitting (`bsub -q dv xrun -f a.f` -> "xrun -f a.f").
    """

    words_list = _split_words(text)
    seen_submit = False

    while words_list:
        base = os.path.basename(words_list[0])

        if base in SUBMIT_COMMAND_SET:
            if seen_submit:
                break

            seen_submit = True
            words_list = _skip_submit_options(words_list) or [base]
            continue

        matched = SHELL_VERSION_PATTERN.match(base)
        normalized = matched.group(1) if matched else base

        if normalized not in profile.unwrap_utilities and base not in profile.unwrap_utilities:
            break

        words_list = words_list[1:]
        value_flags = WRAPPER_VALUE_FLAGS.get(normalized, WRAPPER_VALUE_FLAGS.get(base, frozenset()))

        while words_list:
            token = words_list[0]

            if token in value_flags and len(words_list) > 1:
                words_list = words_list[2:]
                continue

            if UTILITY_ARG_SKIP_PATTERN.match(token):
                words_list = words_list[1:]
                continue

            break

    # Re-quote tokens that carried embedded whitespace: shlex.split removed the
    # quotes, and a downstream consumer (make_target) re-splits on whitespace,
    # so a value like CFLAGS="-I /a -I /b" would otherwise turn /a into a target.
    return ' '.join('"{}"'.format(token) if ' ' in token or '\t' in token else token
                    for token in words_list)


def is_junk_head(head, profile):
    """Return True when the head is a script fragment, not a command."""

    return any(pattern.search(head) for pattern in profile.junk_head_patterns)


CLEAN_TARGET_PATTERN = re.compile(r'^(?:clean|distclean|clobber|realclean|mostlyclean)$')


def is_clean_target(target):
    """Return True for a bare make cleanup target (clean/distclean/...)."""

    return bool(target) and bool(CLEAN_TARGET_PATTERN.match(str(target).lower()))


def is_utility_head(head, profile):
    """Return True for shell/system/desktop tools that never form a flow.

    make/gmake are excluded: they are real flow entry points (a bare "make"
    runs the default target). Treating them as utility here contradicted
    main_segment, which now keeps make as payload, and made bare "make" fall to
    noise:make while bare "gmake" became cmd:gmake (F10168/F40378).
    """

    if head in profile.make_commands:
        return False

    if head in SUBMIT_COMMAND_SET:
        return True

    return head in profile.shell_commands or bool(SHELL_VERSION_PATTERN.match(head))


def is_generated_head(head, profile):
    """Return True when the head matches a machine-generated name pattern.

    Random-named wrapper scripts (hex-id job scripts, .runner_N.sh,
    launcher_N.cmd) create one throwaway flow per run; they are recorded in
    L0 like any job, but carry no reusable flow knowledge.
    """

    return bool(head) and any(pattern.search(head) for pattern in profile.generated_head_patterns)


def normalize_head(head, profile):
    """Normalise sequence numbers out of a command head or make target.

    Personal launchers regenerate with a new index every run
    (".xxx_launch_108" -> ".xxx_launch_<N>"); without this the flow space
    grows without bound. Patterns come from the profile.
    """

    for pattern, replace in profile.head_normalizers:
        head = re.sub(pattern, replace, head)

    return head


def skeleton(command, profile):
    """Reduce a command to a coarse, site-independent skeleton.

    Classes: make / cmd / script / noise / gen / junk. Utility wrappers are
    unwrapped first, fragments are junk, and shell/system/desktop tools are
    noise - none of those form a flow.
    """

    text = unwrap_utility(main_segment(command, profile), profile)

    if not text.strip():
        return 'junk:<empty>'

    target = make_target(text, profile)

    if target:
        targets_list = [normalize_head(item, profile)
                        for item in make_targets(text, profile)] or [normalize_head(target, profile)]

        # A cleanup target (make clean/distclean) is a side action, not a
        # repeatable flow; keep it out of the flow space. When a real target
        # follows it (make clean all) keep the real one.
        real_list = [item for item in targets_list if not is_clean_target(item)]

        if not real_list:
            return 'noise:make ' + targets_list[0]

        return 'make ' + real_list[0]

    words = text.split()
    head = words[0]
    base = normalize_head(os.path.basename(head.strip('"\'')), profile)

    if is_junk_head(base, profile):
        return 'junk:' + base

    if profile.is_noise(base):
        return 'noise:' + base

    if is_generated_head(base, profile):
        return 'gen:' + base

    if is_utility_head(base, profile):
        return 'noise:' + base

    # A bare wrapper keyword (`export`, `source`, `umask`) carries no payload
    # once nothing follows it, so it is noise rather than a cmd: flow.
    if base in profile.wrapper_list:
        return 'noise:' + base

    if base.endswith(profile.script_extensions):
        return 'script:' + base

    return 'cmd:' + base


def executed_heads(command, profile):
    """Return the command heads that actually run in a compound command.

    This is the execution side of a command: shell wrappers, `bash -c`
    bodies and quark noise segments are resolved, then each segment's payload
    head is returned. Version evidence (module lines) is deliberately not
    consulted here.
    """

    heads_list = []

    for segment in _resolved_segments(command, profile):
        text = unwrap_utility(segment, profile) or segment
        words_list = text.split()

        if words_list and words_list[0] in SHELL_HEADER_KEYWORD_SET:
            continue

        while words_list and words_list[0] in SHELL_BODY_KEYWORD_SET:
            words_list = words_list[1:]

        while words_list and (words_list[0].startswith(('$', '`', '('))
                              or (len(words_list) > 1 and words_list[0].endswith('}'))
                              or (len(words_list) > 1 and words_list[0].endswith('='))):
            words_list = words_list[1:]

        if not words_list:
            continue

        if '=' in words_list[0] or words_list[0].startswith(('$', '`', '(', '{')):
            continue

        if len(words_list) > 1 and words_list[1] == '=':
            continue

        head = os.path.basename(words_list[0].strip('"\''))

        if not head or head.startswith(('-', '$', '(', '{', '#')):
            continue

        if profile.is_noise(head) or head in SHELL_KEYWORD_SET or head in WRAPPER_KEYWORD_SET:
            continue

        if (head in profile.shell_commands and head not in profile.unwrap_utilities
                and head not in profile.make_commands):
            continue

        if not TOOL_HEAD_PATTERN.match(head):
            continue

        heads_list.append(head)

    return heads_list


def config_refs(text, profile):
    """Return configuration file references found in a text blob."""

    if not text:
        return []

    suffix_group = '|'.join(re.escape(ext.lstrip('.')) for ext in profile.config_extensions)

    return re.findall(r'([\w./\-]+\.(?:' + suffix_group + r'))\b', text)
