# -*- coding: utf-8 -*-
################################
# File Name   : symlink.py
# Author      : liyanqing.1987
# Created On  : 2026-10-26
# Description : Controlled symlink resolution for static analysis.
################################

import os

DEFAULT_MAX_HOPS = 4


def resolve_path(path, max_hops=DEFAULT_MAX_HOPS):
    """Resolve a symlink chain, returning (resolved, hops, error)."""

    current = os.path.abspath(path)
    seen_set = set()
    hops = 0

    while os.path.islink(current):
        hops += 1

        if hops > max_hops:
            return current, hops, 'too_deep'

        if current in seen_set:
            return current, hops, 'loop'

        seen_set.add(current)

        try:
            target = os.readlink(current)
        except OSError:
            return current, hops, 'unreadable'

        current = os.path.normpath(target if os.path.isabs(target)
                                   else os.path.join(os.path.dirname(current), target))

    if not os.path.exists(current):
        return current, hops, 'broken'

    return current, hops, None


def is_binary(data):
    """Return True for NUL bytes or a high share of control characters."""

    sample = data[:8192]

    if not sample:
        return False

    if b'\x00' in sample:
        return True

    control = sum(1 for byte in sample if byte < 9 or 13 < byte < 32)

    return control / len(sample) > 0.05


def read_text(path, max_bytes, max_hops=DEFAULT_MAX_HOPS):
    """Read a text file after controlled symlink resolution.

    Binaries are rejected: tool executables are not methodology carriers.
    """

    resolved, _, error = resolve_path(path, max_hops)

    if error or not os.path.isfile(resolved):
        return None

    try:
        if os.path.getsize(resolved) > max_bytes:
            return None

        with open(resolved, 'rb') as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        return None

    if len(data) > max_bytes or is_binary(data):
        return None

    return data.decode('utf-8', errors='replace')


def real_path(path, max_hops=DEFAULT_MAX_HOPS):
    """Return the resolved target when path is a symlink, else an empty string."""

    resolved, hops, error = resolve_path(path, max_hops)

    return resolved if hops and not error else ''
