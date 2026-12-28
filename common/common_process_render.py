# -*- coding: utf-8 -*-
################################
# File Name   : common_process_render.py
# Author      : liyanqing.1987
# Created On  : 2026-11-11
# Description : Render process-trace snapshots to text lines (no third-party deps)
################################

def format_process_lines(snapshot, max_rows=None):
    """
    Render a process snapshot (dict from tools/process_tracer.trace_once) into
    text lines. Kept dependency-free so both the PyQt-based CLI and the AI
    backend can share one implementation.

    max_rows: truncate the process table to this many rows (None = no limit).
    """
    lines = []

    if snapshot.get('job'):
        lines.append(f'Job: {snapshot["job"]}')
    elif snapshot.get('pid'):
        lines.append(f'PID: {snapshot["pid"]}')

    if not snapshot.get('ok'):
        lines.append(f'Error: {snapshot.get("error", "")}')

        return lines

    processes = snapshot.get('processes') or []
    shown_processes = processes if max_rows is None else processes[:max_rows]
    lines.append('USER\tPID\t%CPU\t%MEM\tSTAT\tSTARTED\tCOMMAND')

    for process in shown_processes:
        lines.append('\t'.join(str(process.get(key, '')) for key in
                               ('user', 'pid', 'cpu', 'mem', 'stat', 'started', 'command')))

    omitted_num = 0 if max_rows is None else len(processes) - len(shown_processes)

    if omitted_num:
        lines.append(f'... ({omitted_num} more processes omitted)')

    if snapshot.get('error'):
        lines.append(f'Warning: {snapshot["error"]}')

    return lines
