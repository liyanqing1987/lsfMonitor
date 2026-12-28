# -*- coding: utf-8 -*-
################################
# File Name   : process_tracer.py
# Author      : liyanqing.1987
# Created On  : 2026-09-02
# Description : Show the process tree for a job / pid and trace process status
################################

import os
import re
import sys
import json
import argparse
import contextlib
import shlex
import subprocess
from PyQt5.QtWidgets import QApplication, QMainWindow, QTabWidget, QFrame, QGridLayout, QTableWidget, QTableWidgetItem, QHeaderView, QAction, qApp, QMessageBox
from PyQt5.QtCore import QTimer

sys.path.insert(0, str(os.environ['LSFMONITOR_INSTALL_PATH']))
from common import common
from common import common_lsf
from common import common_process_render
from common import common_pyqt5

os.environ['PYTHONUNBUFFERED'] = '1'


def read_args(argv=None):
    """
    Read in arguments.
    """
    parser = argparse.ArgumentParser(
        description='process_tracer — LSF 进程追踪工具\n\n通过 LSF job 或本地 pid 获取进程树，并实时追踪进程状态（CPU/内存/STAT 等）。',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument('-j', '--job',
                        default='',
                        help='指定要追踪的 LSF job ID（在远端执行主机上查看进程）')
    parser.add_argument('-p', '--pid',
                        default='',
                        help='指定要追踪的本地 pid（在本地查看进程树）')
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument('--json', action='store_true', default=False,
                              help='不启动 GUI，输出一次进程快照 JSON 后退出（供 AI 等脚本调用）')
    output_group.add_argument('--text', action='store_true', default=False,
                              help='不启动 GUI，输出一次进程快照文本后退出（供 AI 等脚本调用）')

    args = parser.parse_args(argv)

    if (not args.job) and (not args.pid):
        common.bprint('"--job" or "--pid" must be specified.', level='Error')
        sys.exit(1)

    output_format = 'json' if args.json else ('text' if args.text else '')

    return args.job, args.pid, output_format


class ProcessTraceError(Exception):
    """Process data could not be collected (job missing/not RUN, no pid, ...)."""


def resolve_pid_list(job='', pid=''):
    """Resolve the pid list to trace. Returns (job_dic, pid_list)."""
    if job:
        command = 'bjobs -UF ' + shlex.quote(str(job))
        job_dic = common_lsf.get_lsf_bjobs_uf_info(command)

        if job not in job_dic:
            raise ProcessTraceError(f'Job "{job}" is not found.')

        if job_dic[job]['status'] != 'RUN':
            raise ProcessTraceError(f'Job "{job}" is not running, cannot get process status.')

        if not job_dic[job]['pids']:
            raise ProcessTraceError(f'Not find PIDs information for job "{job}".')

        return job_dic, job_dic[job]['pids']

    pid_list = []
    command = 'pstree -p ' + shlex.quote(str(pid))
    (return_code, stdout, stderr) = common.run_command(command)

    for line in common_lsf.decode_output(stdout).split('\n'):
        line = line.strip()
        tmp_pid_list = re.findall(r'\((\d+)\)', line)

        if tmp_pid_list:
            pid_list.extend(tmp_pid_list)

    if not pid_list:
        raise ProcessTraceError('No valid pid was found.')

    return {}, pid_list


def build_bsub_command(job, job_dic):
    """Build the interactive bsub command reaching the job's first exec host.

    Returns (command, warning). command is empty when the host cannot be used.
    """
    bsub_command = 'bsub -Is '
    queue = job_dic[job]['queue']
    started_on = job_dic[job]['started_on']
    warning = ''

    if queue:
        bsub_command += ' -q ' + str(queue)

    if started_on:
        first_started_on_host = started_on.split()[0]
        bhosts_dic = common_lsf.get_bhosts_info('bhosts ' + str(first_started_on_host))

        if ('HOST_NAME' in bhosts_dic) and (first_started_on_host in bhosts_dic['HOST_NAME']):
            host_status = bhosts_dic['STATUS'][0]

            if host_status != 'ok':
                warning = f'Host "{first_started_on_host}" is {host_status} status, cannot submit job on it.'

                return '', warning

        bsub_command += ' -m ' + str(first_started_on_host)

    return bsub_command, ''


def collect_process_info(job, pid, job_dic, pid_list):
    """Run ps (locally or through bsub) and return (process_dic, trace_error, level)."""
    process_dic = {
                   'user': [],
                   'pid': [],
                   'cpu': [],
                   'mem': [],
                   'stat': [],
                   'started': [],
                   'command': [],
                  }
    trace_error = ''
    trace_error_level = 'Warning'

    command = 'ps -o ruser=userForLongName -o pid,%cpu,%mem,stat,start,command -p ' + ','.join(pid_list)

    if job:
        bsub_command, warning = build_bsub_command(job, job_dic)

        if bsub_command:
            command = str(bsub_command) + " '" + str(command) + "'"
        else:
            trace_error = 'Cannot build bsub command to reach the execution host (host not ok or no queue). Trace aborted.'
            trace_error_level = 'Error'

            return process_dic, trace_error, trace_error_level

    (return_code, stdout, stderr) = common.run_command(command)

    # ps -p returns non-zero (and "PID ... not found" on stderr) when none of
    # the PIDs exist on the host the interactive bsub landed on — e.g. a
    # multi-host job whose PIDs live on a different execution host
    if return_code != 0 and stderr:
        stderr_text = common_lsf.decode_output(stderr).strip()

        if stderr_text:
            trace_error = f'ps on execution host failed: {stderr_text}'
    elif not common_lsf.decode_output(stdout).strip():
        trace_error = 'No process found for the given PIDs on the execution host (PIDs may be on a different host for multi-host jobs, or bsub to the host was rejected).'

    for line in common_lsf.decode_output(stdout).split('\n'):
        line = line.strip()
        my_match = re.match(r'^(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+([a-zA-Z]{3}\s+\d{1,2}|\d{2}:\d{2}:\d{2})\s(.+)$', line)

        if my_match:
            process_dic['user'].append(my_match.group(1))
            process_dic['pid'].append(my_match.group(2))
            process_dic['cpu'].append(my_match.group(3))
            process_dic['mem'].append(my_match.group(4))
            process_dic['stat'].append(my_match.group(5))
            process_dic['started'].append(my_match.group(6))
            process_dic['command'].append(my_match.group(7))

    return process_dic, trace_error, trace_error_level


def trace_once(job='', pid=''):
    """Collect one process snapshot. Returns a JSON-serializable dict."""
    try:
        (job_dic, pid_list) = resolve_pid_list(job, pid)
    except ProcessTraceError as error:
        return {'ok': False, 'job': job, 'pid': pid, 'processes': [], 'error': str(error)}

    (process_dic, trace_error, _level) = collect_process_info(job, pid, job_dic, pid_list)

    processes = []

    for i in range(len(process_dic['pid'])):
        processes.append({key: process_dic[key][i] for key in
                          ('user', 'pid', 'cpu', 'mem', 'stat', 'started', 'command')})

    return {'ok': bool(processes) or not trace_error, 'job': job, 'pid': pid, 'processes': processes, 'error': trace_error}


def format_trace_text(snapshot):
    """Render a trace snapshot as plain text (one line per process, TAB-separated)."""
    return '\n'.join(common_process_render.format_process_lines(snapshot))


class ProcessTracer(QMainWindow):
    def __init__(self, job, pid):
        super().__init__()
        self.job = job
        self.pid = pid
        # Populated by get_process_info when bsub/ps fails so gen_main_table can
        # show a warning dialog instead of a silently empty table
        self.trace_error = ''
        # Detached xterm/strace children, reaped by the refresh timer
        self.trace_processes = []

        self.preprocess()
        self.init_ui()

    def preprocess(self):
        self.job_dic = {}
        self.pid_list = []

        try:
            (self.job_dic, self.pid_list) = resolve_pid_list(self.job, self.pid)
        except ProcessTraceError as error:
            common.bprint(str(error), level='Error')
            sys.exit(1)

    def get_process_info(self):
        (process_dic, self.trace_error, trace_error_level) = collect_process_info(
            self.job, self.pid, self.job_dic, self.pid_list)

        if self.trace_error:
            common.bprint(self.trace_error, level=trace_error_level)

        return process_dic

    def get_bsub_command(self):
        (bsub_command, warning) = build_bsub_command(self.job, self.job_dic)

        if warning:
            common.bprint(warning, level='Warning')

        return bsub_command

    def init_ui(self):
        self.gen_menubar()

        self.main_tab = QTabWidget(self)
        self.setCentralWidget(self.main_tab)

        self.main_frame = QFrame(self.main_tab)

        main_grid = QGridLayout()
        main_grid.addWidget(self.main_frame, 0, 0)
        self.main_tab.setLayout(main_grid)

        self.gen_main_frame()

        if self.job:
            self.setWindowTitle('Process Tracer (job:' + str(self.job) + ')')
        elif self.pid:
            self.setWindowTitle('Process Tracer (pid:' + str(self.pid) + ')')

        common_pyqt5.auto_resize(self, 1200, 300)
        common_pyqt5.center_window(self)

    def gen_menubar(self):
        menubar = self.menuBar()

        exit_action = QAction('Exit', self)
        exit_action.triggered.connect(qApp.quit)

        file_menu = menubar.addMenu('File')
        file_menu.addAction(exit_action)

        fresh_action = QAction('Refresh', self)
        fresh_action.triggered.connect(self.gen_main_table)
        self.periodic_fresh_timer = QTimer(self)
        self.periodic_fresh_timer.timeout.connect(self.gen_main_table)
        periodic_fresh_action = QAction('Periodic Fresh (1 min)', self, checkable=True)
        periodic_fresh_action.triggered.connect(self.periodic_fresh)

        setup_menu = menubar.addMenu('Setup')
        setup_menu.addAction(fresh_action)
        setup_menu.addAction(periodic_fresh_action)

        about_action = QAction('About process_tracer', self)
        about_action.triggered.connect(self.show_about)

        help_menu = menubar.addMenu('Help')
        help_menu.addAction(about_action)

    def periodic_fresh(self, state):
        """
        Fresh the GUI every 60 seconds.
        """
        # Connect once: re-connecting on every check with Qt.UniqueConnection
        # raises TypeError (not unique) and aborts the whole process.
        if state:
            self.periodic_fresh_timer.start(60000)
        else:
            self.periodic_fresh_timer.stop()

    def show_about(self):
        """
        Show process_tracer about information.
        """
        about_message = 'process_tracer is used to get process tree and trace pid status.'
        QMessageBox.about(self, 'About process_tracer', about_message)

    def gen_main_frame(self):
        self.main_table = QTableWidget(self.main_frame)

        main_frame_grid = QGridLayout()
        main_frame_grid.addWidget(self.main_table, 0, 0)
        self.main_frame.setLayout(main_frame_grid)

        # Connect once here: gen_main_table runs on every refresh and a
        # reconnect there would fire the handler once per refresh on each click
        self.main_table.itemClicked.connect(self.main_tab_check_click)

        self.gen_main_table()

    def gen_main_table(self):
        self.trace_processes = [process for process in self.trace_processes if process.poll() is None]
        self.main_table.setShowGrid(True)
        self.main_table.setColumnCount(0)
        self.main_table.setColumnCount(7)
        self.main_table.setHorizontalHeaderLabels(['USER', 'PID', '%CPU', '%MEM', 'STAT', 'STARTED', 'COMMAND'])

        # Widths/auto-sizing are the table's defaults: apply them once only, a
        # re-run would bake the user's dragged widths in as the new defaults
        if not getattr(self, '_main_table_built', False):
            self.main_table.setColumnWidth(1, 70)
            self.main_table.setColumnWidth(2, 60)
            self.main_table.setColumnWidth(3, 60)
            self.main_table.setColumnWidth(4, 60)
            self.main_table.setColumnWidth(5, 80)
            self.main_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
            common_pyqt5.auto_size_table_columns(self.main_table)
            self._main_table_built = True

        self.process_dic = self.get_process_info()
        self.main_table.setRowCount(len(self.process_dic['pid']))

        # Pop a warning dialog instead of a silently black window with empty pid info
        if not self.process_dic['pid'] and self.trace_error:
            error_msg = self.trace_error
            QTimer.singleShot(0, lambda: QMessageBox.warning(self, 'Process Tracer', error_msg))

        title_list = ['user', 'pid', 'cpu', 'mem', 'stat', 'started', 'command']

        for (row, pid) in enumerate(self.process_dic['pid']):
            for (column, title) in enumerate(title_list):
                item = QTableWidgetItem()
                item.setText(self.process_dic[title][row])
                self.main_table.setItem(row, column, item)

    def main_tab_check_click(self, item=None):
        if item is not None:
            if item.column() == 1:
                current_row = self.main_table.currentRow()
                pid = self.main_table.item(current_row, 1).text()

                if not re.match(r'^\d+$', str(pid)):
                    return

                command = 'xterm -e "strace -tt -p ' + str(pid) + '"'

                if self.job:
                    bsub_command = self.get_bsub_command()

                    if bsub_command:
                        command = str(bsub_command) + ' ' + shlex.quote(command)
                    else:
                        return

                self.trace_processes.append(
                    subprocess.Popen(command, shell=True, start_new_session=True))


################
# Main Process #
################
def main():
    (job, pid, output_format) = read_args()

    if output_format:
        if output_format == 'json':
            # Keep stdout pure JSON: any upstream bprint warning goes to stderr
            with contextlib.redirect_stdout(sys.stderr):
                snapshot = trace_once(job, pid)

            print(json.dumps(snapshot, ensure_ascii=False))
        else:
            snapshot = trace_once(job, pid)
            print(format_trace_text(snapshot))

        sys.exit(0 if snapshot['ok'] else 1)

    app = QApplication(sys.argv)
    my_process_tracer = ProcessTracer(job, pid)
    my_process_tracer.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
