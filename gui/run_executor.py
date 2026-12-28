# -*- coding: utf-8 -*-
################################
# File Name   : run_executor.py
# Author      : liyanqing.1987
# Created On  : 2026-08-24
# Description : Background executor for the Run panel: runs a shell command on
#               many hosts concurrently with a per-host timeout, streaming
#               results
################################

import re
import shlex
import threading
import time
from PyQt5.QtCore import QThread, pyqtSignal

try:
    import pexpect

    HAS_PEXPECT = True
except ImportError:
    pexpect = None
    HAS_PEXPECT = False


# ssh itself returns 255 when it fails to resolve/connect/authenticate (a
# remote command can also return 255, so the message must match too). These
# keywords come from OpenSSH's client-side error messages.
_SSH_UNREACH_PATTERN = re.compile(
    r'(connection refused|connection timed out|could not resolve|'
    r'name or service not known|no route to host|network is unreachable|'
    r'permission denied|host key verification failed)',
    re.IGNORECASE)


def _looks_unreachable(exit_code, output):
    """True when ssh (not the remote command) failed to reach the host.

    ``expect(pexpect.EOF)`` returns on EOF instead of raising, so a host-level
    ssh failure surfaces as exit status 255 rather than a pexpect exception.
    Require both the 255 status and a known ssh error message so a remote
    command that legitimately exits 255 is not misclassified.
    """
    return exit_code == 255 and bool(_SSH_UNREACH_PATTERN.search(output or ''))


def _ssh_command(host, command, ssh_command_base):
    """Build the ssh command string used to run `command` on `host`.

    ``ssh_command_base`` is the configurable base ssh command from config_run.py
    (default_ssh_command). It is expected to already include options such as
    ConnectTimeout. The host and the shlex-quoted command are appended.
    """
    return f'{ssh_command_base} {host} ' + shlex.quote(command)


def _run_on_host(host, command, timeout, ssh_command_base):
    """
    Run `command` on `host` via ssh+pexpect.

    Returns a result dict: {host, output, status, exit_code, duration}.
    status is one of: OK / TIMEOUT / FAIL / UNREACH / NO_PEXPECT.
    """
    start = time.time()
    result = {
        'host': host,
        'output': '',
        'status': 'FAIL',
        'exit_code': -1,
        'duration': 0.0,
    }

    if not HAS_PEXPECT:
        result['status'] = 'NO_PEXPECT'
        result['output'] = 'pexpect is not installed.'
        result['duration'] = time.time() - start

        return result

    cmd = _ssh_command(host, command, ssh_command_base)

    child = None

    try:
        # codec_errors='replace': remote output is not guaranteed to be UTF-8
        # (GBK logs, binary content). With the strict default one bad byte
        # aborts expect() and turns a successful command into FAIL with the
        # real output discarded
        child = pexpect.spawn(cmd, timeout=timeout, use_poll=True,
                              encoding='utf-8', codec_errors='replace')
        child.expect(pexpect.EOF)
        output = (child.before or '').rstrip()
        child.close()
        result['output'] = output
        result['exit_code'] = child.exitstatus if child.exitstatus is not None else -1

        # expect(EOF) returns instead of raising, so host-level ssh failures are
        # classified here from the exit status + message (see _looks_unreachable)
        if _looks_unreachable(result['exit_code'], output):
            result['status'] = 'UNREACH'
        else:
            result['status'] = 'OK' if result['exit_code'] == 0 else 'FAIL'
    except pexpect.exceptions.TIMEOUT:
        result['status'] = 'TIMEOUT'
        result['output'] = f'Timeout after {timeout}s.'
    except Exception as error:
        result['status'] = 'FAIL'
        result['output'] = f'{type(error).__name__}: {error}'
    finally:
        if child is not None and child.isalive():
            child.close(force=True)

        result['duration'] = time.time() - start

    return result


class RunThread(QThread):
    """
    Run a shell command across a list of hosts concurrently.

    Signals:
        host_finished(str, dict): (host, result) emitted as each host completes.
        progress(int, int): (done, total) emitted as each host completes.
        all_finished(): emitted after every host has been processed.
    """

    host_finished = pyqtSignal(str, dict)
    progress = pyqtSignal(int, int)
    all_finished = pyqtSignal()

    def __init__(self, hosts_list, command, timeout, max_parallel, ssh_targets=None, ssh_command_base=None, parent=None):
        super().__init__(parent)
        self.hosts_list = list(hosts_list)
        self.command = command
        self.timeout = timeout
        self.max_parallel = max(1, int(max_parallel))
        # Configurable base ssh command from config_run.py (default_ssh_command)
        self.ssh_command_base = ssh_command_base or 'ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o GSSAPIAuthentication=no -t -q'
        # {display_name: ssh_connect_addr}. When a host is absent, ssh to the
        # display name itself (hostname sourced from LSF has no separate addr)
        self.ssh_targets = ssh_targets or {}
        self._lock = threading.Lock()
        self._done = 0
        self._stop_event = threading.Event()

    def stop(self):
        """Stop starting new hosts; hosts already running finish on their own timeout."""

        self._stop_event.set()

    def run(self):
        # all_finished is the panel's only way to re-enable the Run button and
        # hide the progress overlay, so it must fire even when spawning a worker
        # fails (e.g. RuntimeError "can't start new thread" at the OS thread
        # cap) — an unhandled exception here would leave the panel stuck on
        # "running" forever, or abort the GUI via Qt's virtual-override
        # qFatal.
        try:
            self._run_hosts()
        finally:
            self.all_finished.emit()

    def _run_hosts(self):
        total = len(self.hosts_list)

        if total == 0:
            return

        semaphore = threading.Semaphore(self.max_parallel)
        threads_list = []

        for host in self.hosts_list:
            if self._stop_event.is_set():
                break

            while not semaphore.acquire(timeout=0.2):
                if self._stop_event.is_set():
                    break

            if self._stop_event.is_set():
                break

            t = threading.Thread(target=self._worker, args=(host, semaphore))
            t.start()
            threads_list.append(t)

        for t in threads_list:
            t.join()

    def _worker(self, host, semaphore):
        try:
            # Connect to the ssh target address but report results under the
            # display name so the GUI row matches the Host column
            ssh_target = self.ssh_targets.get(host, host)
            result = _run_on_host(ssh_target, self.command, self.timeout, self.ssh_command_base)
            result['host'] = host

            with self._lock:
                self._done += 1
                done = self._done

            self.host_finished.emit(host, result)
            self.progress.emit(done, len(self.hosts_list))
        finally:
            semaphore.release()
