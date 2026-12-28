# -*- coding: utf-8 -*-
################################
# File Name   : persona_live.py
# Author      : liyanqing.1987
# Created On  : 2026-12-04
# Description : Live (not cached) queue access for the persona: which queues
#               the user may submit to, read straight from the scheduler.
################################

import contextlib
import re
import shutil
import sys

from common import common_lsf

# bqueues answers in ~30ms for one user; cap it so a stalled mbatchd cannot
# hang `jobmine_view user`.
QUEUE_TIMEOUT = 8

# A scheduler username: letters, digits, dot, underscore, dash. The user name
# is concatenated into a shell command (bqueues runs through shell=True), so
# any other character must be rejected before it reaches the shell.
_USER_PATTERN = re.compile(r'[A-Za-z0-9._-]+')


def _command_present(command):
    """Return True when a scheduler command exists on PATH."""

    return shutil.which(command) is not None


def accessible_queues(user):
    """Return the queues the user may submit to, or [] when unavailable.

    One `bqueues -w -u <user>` call (~30ms). An empty result means "no access" or
    "not LSF"; the caller renders it as silence, not "none". Queue-level limits
    (RUNLIMIT/MEMLIMIT) are a queue-dimension attribute and live in
    `bmonitor_cli queue <name>`, not in a per-user profile.
    """

    # Reject anything that is not a plain username: it is spliced into a shell
    # command below, so ';' / '$()' / backticks must never get through.
    if not user or not _USER_PATTERN.fullmatch(user) or not _command_present('bqueues'):
        return []

    # A failed bqueues reports through bprint -> print -> stdout. That would
    # corrupt `jobmine_view user --json`, whose stdout must be one JSON document,
    # so route the command's diagnostics to stderr.
    try:
        with contextlib.redirect_stdout(sys.stderr):
            queues_dict = common_lsf.get_bqueues_info(
                'bqueues -w -u ' + user, timeout=QUEUE_TIMEOUT)
    except Exception:  # noqa: BLE001 - best-effort, never fatal
        return []

    return [str(name).strip() for name in queues_dict.get('QUEUE_NAME') or []
            if str(name).strip()]


def render_queues(queues_list):
    """Render the accessible-queue line, or '' when unavailable."""

    if not queues_list:
        return ''

    return '- 可用队列: ' + ', '.join(queues_list)
