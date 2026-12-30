# -*- coding: utf-8 -*-
################################
# File Name   : common_lsf.py
# Author      : liyanqing.1987
# Created On  : 2026-09-02
# Description : All LSF command wrappers and their output parsers (bjobs / bhist /
#               bhosts / bqueues / lsload / lsid / bmgroup / busers / ...)
################################

import os
import re
import sys
import time
import datetime

if 'LSFMONITOR_INSTALL_PATH' in os.environ:
    sys.path.append(str(os.environ['LSFMONITOR_INSTALL_PATH']))

from common import common


def decode_output(stdout):
    """Decode scheduler output without failing on user-controlled bytes."""

    if stdout is None:
        return ''

    if isinstance(stdout, bytes):
        return stdout.decode('utf-8', 'replace')

    return str(stdout)


# LSF always prints English month names ("Mon Oct 26 17:46:17"), but
# strptime("%b") follows LC_TIME; Qt sets LC_ALL from the environment when
# QApplication starts, so under a non-English LANG the English months would
# silently fail to parse. Map them explicitly instead (same fix as
# jobMine/engine/util.py and common_license._parse_start_time).
ENGLISH_MONTHS = {name: index for index, name in enumerate(
    ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
     'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'), 1)}


def bjobs_uf_seconds(bjobs_uf_time):
    """Parse "Mon Oct 26 17:46:17" (no year) into epoch seconds or None.

    The year is taken from today; when that lands in the future the job
    actually started last year, so it is retried with year-1.
    """

    if (not bjobs_uf_time) or (bjobs_uf_time == 'N/A'):
        return None

    parts = str(bjobs_uf_time).split()

    if len(parts) < 4:
        return None

    month = ENGLISH_MONTHS.get(parts[1][:1].upper() + parts[1][1:].lower())

    if not month:
        return None

    try:
        day = int(parts[2])
        hour, minute, second = (int(value) for value in parts[3].split(':'))

        for year in (datetime.date.today().year, datetime.date.today().year - 1):
            seconds = datetime.datetime(year, month, day, hour, minute, second).timestamp()

            if seconds <= time.time():
                return int(seconds)

        return None
    except (ValueError, OverflowError):
        return None


# Process-level memo for lsid / LSF_UNIT_FOR_LIMITS. Both are cluster-static
# probes (lsid: scheduler type + cluster name; badmin/lsf.conf: unit) that the
# bjobs parser runs before every parse — without a cache every parse pays two
# extra subprocesses (several calls per GUI refresh / CLI run).
#
# The cache key includes the run_command callable itself. In production that is
# one stable function (a single entry); in tests each patched fixture gets its
# own key, so one fixture's answer cannot leak into the next case.
# Only a successful lsid is cached so a transient scheduler failure is retried.
_LSID_CACHE = {}
_LSF_UNIT_CACHE = {}


def clear_lsf_fact_cache():
    """Drop the cached lsid / unit answers (call after changing LSF env)."""
    _LSID_CACHE.clear()
    _LSF_UNIT_CACHE.clear()


class LsfCommandError(RuntimeError):
    """An LSF query failed (non-zero return code) and the caller asked to be told.

    Raised only when strict=True. The plain return of {} cannot carry this
    meaning: an empty result is also what a healthy command produces for a
    legitimately empty selection ("this user has no suspended jobs"), so a
    caller that treats {} as failure reports a healthy cluster as broken, and
    a caller that treats it as success misses a dead scheduler. strict makes
    the choice explicit at the call site instead of guessing from {}.
    """


def command_failed(command, return_code, stderr, strict):
    """Report a failed LSF query and either raise or return {} for the caller."""

    common.bprint(f'Failed on command "{command}" (return code {return_code}).', level='Error')
    common.bprint(decode_output(stderr).strip(), color='yellow', display_method=1, indent=11)

    if strict:
        raise LsfCommandError(f'Command "{command}" failed with return code {return_code}.')

    return {}


def get_command_dict(command, timeout=None, strict=False, rest_key=None):
    """
    Collect LSF command output message into a dict.

    Example: title <-> item tables.

    strict: raise LsfCommandError on a non-zero return code instead of
    returning {}, so a caller that must distinguish "failed" from "empty
    result" does not have to guess. Default False keeps the historical
    behaviour for readers that only display data.

    rest_key: the last column may itself contain spaces (lshosts RESOURCES is
    e.g. "(M1T volcengine rocky)"). When the header's last key equals
    rest_key, the row is split only up to that column and the remainder is
    kept whole; without it a plain split() would truncate the value to its
    first token and silently drop the rest.
    """
    my_dic = {}
    key_list = []
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    if return_code != 0:
        return command_failed(command, return_code, stderr, strict)

    i = -1

    for line in decode_output(stdout).split('\n'):
        line = line.strip()

        if line:
            i += 1

            # Some special preprocess
            if re.search(r'lsload', command):
                line = re.sub(r'\*', ' ', line)

            if i == 0:
                key_list = line.split()

                for key in key_list:
                    my_dic[key] = []
            else:
                if rest_key and key_list and (key_list[-1] == rest_key):
                    # Keep the last column intact: split at most len-1 times so
                    # a value like "(M1T volcengine rocky)" stays whole
                    command_info = line.split(None, len(key_list) - 1)
                else:
                    command_info = line.split()

                if (len(command_info) < len(key_list)) and ('unavail' not in command_info):
                    common.bprint(f'For command "{command}", below info line is incomplete/unexpected.', level='Warning')
                    common.bprint(line, color='yellow', display_method=1, indent=11)

                for j in range(len(key_list)):
                    key = key_list[j]

                    if j < len(command_info):
                        value = command_info[j]
                    else:
                        value = ''

                    my_dic[key].append(value)

    return my_dic


def get_bqueues_info(command='bqueues -w', timeout=None, strict=False):
    """
    Get bqueues info with command "bqueues".
    ====
    QUEUE_NAME      PRIO STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN  SUSP  RSV PJOBS
    normal           30  Open:Active       -    -    -    -     2     0     2     0    0     0
    ====
    """
    bqueues_dic = get_command_dict(command, timeout=timeout, strict=strict)
    return bqueues_dic


def get_bhosts_info(command='bhosts -w', timeout=None, strict=False):
    """
    Get bhosts info with command "bhosts".
    ====
    HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
    cmp01              ok              -       4    2        2    0      0        0
    ====
    """
    bhosts_dic = get_command_dict(command, timeout=timeout, strict=strict)
    return bhosts_dic


def get_bjobs_info(command='bjobs -u all -w', timeout=None, strict=False):
    """
    Get bjobs info with command "bjobs".
    ====
    JOBID   USER      STAT  QUEUE      FROM_HOST   EXEC_HOST   JOB_NAME            SUBMIT_TIME
    101     liyanqing RUN   normal     cmp01       2*cmp01     Tesf for lsfMonitor Oct 26 17:43
    ====

    strict: see get_command_dict. A healthy "no jobs" result (empty selection,
    e.g. a user or status with no match) also returns {}, so only a non-zero
    return code is a failure.
    """
    bjobs_dic = {}
    key_list = []
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    if return_code != 0:
        return command_failed(command, return_code, stderr, strict)

    i = -1

    for line in decode_output(stdout).split('\n'):
        line = line.strip()

        if line:
            i += 1

            if i == 0:
                key_list = line.split()

                for key in key_list:
                    bjobs_dic[key] = []
            else:
                if not re.match(r'^\s*(\d+(\[\d+\])?)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(.+)\s+((Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d+ \d+:\d+)\s*$', line):
                    common.bprint('Invalid bjobs information for below line.', level='Warning')
                    common.bprint(line, color='yellow', display_method=1, indent=11)
                else:
                    my_match = re.match(r'^\s*(\d+(\[\d+\])?)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(.+)\s+((Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d+ \d+:\d+)\s*$', line)
                    bjobs_dic['JOBID'].append(my_match.group(1))
                    bjobs_dic['USER'].append(my_match.group(3))
                    bjobs_dic['STAT'].append(my_match.group(4))
                    bjobs_dic['QUEUE'].append(my_match.group(5))
                    bjobs_dic['FROM_HOST'].append(my_match.group(6))
                    bjobs_dic['EXEC_HOST'].append(my_match.group(7))
                    bjobs_dic['JOB_NAME'].append(my_match.group(8))
                    bjobs_dic['SUBMIT_TIME'].append(my_match.group(9))

    return bjobs_dic


def get_bhosts_load_info(command='bhosts -l', timeout=None, fallback=True):
    """
    Get "CURRENT LOAD USED FOR SCHEDULING" information with command "bhosts".
    ====
    HOST  n212-206-212
    STATUS           CPUF  JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV DISPATCH_WINDOW
    ok              15.00     -     48      2      2      0      0      0      -

     CURRENT LOAD USED FOR SCHEDULING:
                    r15s   r1m  r15m    ut    pg    io   ls    it   tmp   swp   mem  slots
     Total           0.0   0.0   0.0    2%   0.0     8    0 14324 1667G 127.2G  683G     46
     Reserved        0.0   0.0   0.0    0%   0.0     0    0     0    0M    0M  178G      -
    ====
    """
    bhosts_load_dic = {}
    load_info_mark = False
    hostname = ''
    head_list = []
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    if return_code != 0:
        # bhosts -l failed (mbatchd dead / timeout, or a single unknown host
        # for the per-host detail query). An empty dict would render every host
        # as saMem=0 and flag them all red, so for a whole-cluster query rebuild
        # from lsload. A per-host query passes fallback=False: rebuilding the
        # whole cluster there would hand cmd_host_detail a payload for hosts it
        # never asked about, so it must stay empty.
        common.bprint(f'Failed on command "{command}" (return code {return_code}).', level='Error')
        common.bprint(decode_output(stderr).strip(), color='yellow', display_method=1, indent=11)

        if not fallback:
            return bhosts_load_dic

        lsload_dic = get_lsload_info(timeout=timeout)

        if not (lsload_dic and 'HOST_NAME' in lsload_dic):
            # Both commands failed. Returning the empty dict here is exactly the
            # "every host saMem=0, all red" outcome the rebuild above exists to
            # prevent, so mark the failure: the GUI keeps its previous cache
            # when it sees the marker instead of overwriting it with the failure.
            common.bprint('Both "bhosts -l" and the lsload fallback failed; keeping the previous load data.',
                          level='Error')

            return {'_fetch_failed': True}

        for name in lsload_dic['HOST_NAME']:
            bhosts_load_dic.setdefault(name, {})

        _patch_bhosts_load_from_lsload(bhosts_load_dic, list(bhosts_load_dic), lsload_dic)

        return bhosts_load_dic

    for line in decode_output(stdout).split('\n'):
        line = line.strip()

        if re.match(r'^\s*HOST\s+(.+?)\s*$', line):
            my_match = re.match(r'^\s*HOST\s+(.+?)\s*$', line)
            hostname = my_match.group(1)
            bhosts_load_dic.setdefault(hostname, {})
            load_info_mark = False
        elif re.match(r'^\s*CURRENT LOAD USED FOR SCHEDULING:\s*$', line):
            load_info_mark = True
        elif load_info_mark:
            if re.match(r'^\s*$', line):
                load_info_mark = False
            elif re.match(r'^\s*Total\s+(.+?)\s*$', line):
                bhosts_load_dic[hostname].setdefault('Total', {})

                my_match = re.match(r'^\s*Total\s+(.+?)\s*$', line)
                total_load_string = my_match.group(1)
                total_load_list = total_load_string.split()

                for (i, head_name) in enumerate(head_list):
                    if i >= len(total_load_list):
                        break

                    load = re.sub(r'\*', '', total_load_list[i])
                    bhosts_load_dic[hostname]['Total'].setdefault(head_name, load)
            elif re.match(r'^\s*Reserved\s+(.+?)\s*$', line):
                bhosts_load_dic[hostname].setdefault('Reserved', {})

                my_match = re.match(r'^\s*Reserved\s+(.+?)\s*$', line)
                reserved_load_string = my_match.group(1)
                reserved_load_list = reserved_load_string.split()

                for (i, head_name) in enumerate(head_list):
                    if i >= len(reserved_load_list):
                        break

                    load = re.sub(r'\*', '', reserved_load_list[i])
                    bhosts_load_dic[hostname]['Reserved'].setdefault(head_name, load)
            else:
                head_list = line.split()

    # A host whose parsed 'ut' is not a sane percentage had its Total row
    # mis-parsed (column shift), so rebuild only those hosts from 'lsload'
    # and leave every other host on its real bhosts -l values
    outlier_hosts = _bhosts_load_ut_outlier_hosts(bhosts_load_dic)

    if outlier_hosts:
        common.bprint(f'bhosts -l ut sanity check failed on {len(outlier_hosts)} host(s), likely column misalignment; using lsload for those hosts only.', level='Warning')

        lsload_dic = get_lsload_info(timeout=timeout)

        _patch_bhosts_load_from_lsload(bhosts_load_dic, outlier_hosts, lsload_dic)

    return bhosts_load_dic


def _bhosts_load_ut_outlier_hosts(bhosts_load_dic):
    """Return the set of hosts whose parsed 'ut' is suspect.

    'ut' is a percentage and may be printed with a decimal (e.g. "0.0%"), so it
    is parsed as float. A value that is not a number, or above 100, means the
    host's Total row was mis-parsed and every column of that host is untrusted.
    """
    outlier_hosts = set()

    for host in bhosts_load_dic:
        total = bhosts_load_dic[host].get('Total', {})

        if 'ut' not in total:
            continue

        ut = total['ut']

        if ut in ('', '-', None):
            continue

        ut_clean = re.sub(r'[%\*]', '', str(ut))

        try:
            ut_val = float(ut_clean)
        except ValueError:
            outlier_hosts.add(host)
            continue

        if ut_val > 100:
            outlier_hosts.add(host)

    return outlier_hosts


def _patch_bhosts_load_from_lsload(bhosts_load_dic, hosts, lsload_dic):
    """Replace the 'Total' block of ``hosts`` with values from lsload.

    Only the listed hosts are touched — their bhosts -l row was mis-parsed, so
    every column is suspect. Other hosts keep their bhosts -l values. 'Reserved'
    is left as parsed (lsload has no reserved row). Each patched host is flagged
    with 'Fallback': True so callers can mark the substituted values.
    """
    if not lsload_dic or 'HOST_NAME' not in lsload_dic:
        return

    host_names = lsload_dic['HOST_NAME']
    host_index = {name: idx for idx, name in enumerate(host_names)}

    # lsload_dic is {column_name: [values]}; map matching keys into the
    # bhosts_load 'Total' shape. ut is normalized (drop '%' and '*' high-load
    # marker) so the downstream percentage check doesn't trip on a '*'
    for host in hosts:
        idx = host_index.get(host)

        if (host not in bhosts_load_dic) or (idx is None):
            continue

        total = {}

        for key in ('r15s', 'r1m', 'r15m', 'ut', 'pg', 'ls', 'it', 'tmp', 'swp', 'mem'):
            if key in lsload_dic and idx < len(lsload_dic[key]):
                val = lsload_dic[key][idx]

                if key == 'ut':
                    val = re.sub(r'[%\*]', '', str(val))

                total[key] = val

        if total:
            bhosts_load_dic[host]['Total'] = total
            bhosts_load_dic[host]['Fallback'] = True


def get_lshosts_info(command='lshosts -w', timeout=None, strict=False):
    """
    Get lshosts info with command "lshosts".
    ====
    HOST_NAME                     type       model           cpuf     ncpus maxmem maxswp server RESOURCES
    cmp01                         X86_64     Intel_Platinum  15.0     4     1.7G   1.9G   Yes    (mg)
    ====
    """
    # RESOURCES is last and may contain spaces, e.g. "(M1T volcengine rocky)"
    lshosts_dic = get_command_dict(command, timeout=timeout, strict=strict, rest_key='RESOURCES')
    return lshosts_dic


def get_lsload_info(command='lsload -l', timeout=None, strict=False):
    """
    Get lsload info with command "lsload".
    ====
    HOST_NAME               status  r15s   r1m  r15m   ut    pg    ls    it   tmp    swp   mem
    cmp01                 ok      0.7    0.3  0.2    5%    0.0   1     0    7391M  1.9G  931M
    ====
    """
    lsload_dic = get_command_dict(command, timeout=timeout, strict=strict)
    return lsload_dic


def get_busers_info(command='busers all', timeout=None, strict=False):
    """
    Get busers info with command "busers".
    ====
    USER/GROUP          JL/P    MAX  NJOBS   PEND    RUN  SSUSP  USUSP    RSV
    liyanqing           -       -    2       0       2    0      0        0
    ====
    """
    busers_dic = get_command_dict(command, timeout=timeout, strict=strict)
    return busers_dic


def get_lsid_info(command='lsid', timeout=None):
    """
    Get "tool/tool_version/cluster/master" info with command "lsid".
    """
    cache_key = (common.run_command, command, timeout)

    if cache_key in _LSID_CACHE:
        return _LSID_CACHE[cache_key]

    tool = ''
    tool_version = ''
    cluster = ''
    master = ''
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    for line in decode_output(stdout).split('\n'):
        line = line.strip()

        if re.match(r'^\s*My\s+cluster\s+name\s+is\s+(\S+)\s*$', line):
            my_match = re.match(r'^\s*My\s+cluster\s+name\s+is\s+(\S+)\s*$', line)
            cluster = my_match.group(1)
        elif re.match(r'^\s*My\s+master\s+name\s+is\s+(\S+)\s*$', line):
            my_match = re.match(r'^\s*My\s+master\s+name\s+is\s+(\S+)\s*$', line)
            master = my_match.group(1)
        elif re.search(r'LSF', line) or re.search(r'volclava', line) or re.search(r'Open_lava', line) or re.search(r'openlava', line) or re.search(r'Openlava', line) or re.search(r'OpenLava', line):
            if re.search(r'LSF', line):
                tool = 'LSF'
            elif re.search(r'volclava', line):
                tool = 'volclava'
            elif re.search(r'Open_lava', line) or re.search(r'openlava', line) or re.search(r'Openlava', line) or re.search(r'OpenLava', line):
                tool = 'openlava'

            if re.match(r'^.*\s+([\d\.]+),.*$', line):
                my_match = re.match(r'^.*\s+([\d\.]+),.*$', line)
                tool_version = my_match.group(1)

    if tool:
        # Only a successful lsid is cached: an empty tool means the scheduler
        # probe failed, and the next caller must retry instead of inheriting it.
        _LSID_CACHE[cache_key] = (tool, tool_version, cluster, master)

    return tool, tool_version, cluster, master


def get_bjobs_uf_info(command='bjobs -u all -UF', get_lsid_info_command='lsid', pre_stdout=None, stream=False, timeout=None, strict=False):
    """
    Get job information with command "bjobs".

    pre_stdout: optional pre-fetched stdout (bytes) for the command. When
    provided, the parser reuses it instead of running the command again —
    used by callers that already batch-fetched several bjobs outputs in
    parallel (e.g. ANALYZE user report) to avoid running bjobs twice.

    stream: parse stdout line by line instead of buffering the full output.
    Use it for unbounded dumps such as "bjobs -u all -d -UF"; ignored when
    pre_stdout is given.

    strict: raise RuntimeError when the command itself failed (non-zero rc),
    so a failed read can never be mistaken for a legitimate empty result.
    An empty cluster (rc=0, no Job lines) still returns {} — samplers must
    treat that as "nothing to write", not as a failure.
    """
    (tool, tool_version, cluster, master) = get_lsid_info(get_lsid_info_command, timeout=timeout)
    my_dic = {}

    if not tool:
        # lsid failed, so the scheduler type is unknown. Returning {} here
        # would bypass every strict rc check below and turn a dead scheduler
        # into "zero jobs"; the caller explicitly asked to be told.
        common.bprint(f'Command "{get_lsid_info_command}" failed, cannot determine scheduler type.', level='Warning')

        if strict:
            raise LsfCommandError(f'Command "{get_lsid_info_command}" failed, cannot query jobs.')

        return my_dic

    if (tool == 'LSF') or (tool == 'volclava'):
        my_dic = get_lsf_bjobs_uf_info(command, pre_stdout=pre_stdout, stream=stream, timeout=timeout, strict=strict)
    elif tool == 'openlava':
        my_dic = get_openlava_bjobs_uf_info(command, pre_stdout=pre_stdout, stream=stream, timeout=timeout, strict=strict)

    return my_dic


def get_lsf_bjobs_uf_info(command='bjobs -u all -UF', get_lsf_unit_for_limits_command='badmin showconf mbd', pre_stdout=None, stream=False, timeout=None, strict=False):
    """
    Get job info with command "bjobs".
    ====
    Job <101>, Job Name <Tesf for lsfMonitor>, User <liyanqing>, Project <lsf_test>, Status <RUN>, Queue <normal>, Command <sleep 12345>, Share group charged </liyanqing>
    Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=123]>;
    Mon Oct 26 17:43:07: Started 2 Task(s) on Host(s) <2*cmp01>, Allocated 2 Slot(s) on Host(s) <2*cmp01>, Execution Home </home/liyanqing>, Execution CWD </home/liyanqing>;
    Mon Oct 26 17:46:17: Resource usage collected. The CPU time used is 13065 seconds. IDLE_FACTOR(cputime/runtime):   0.00; MEM: 2 Mbytes; SWAP: 238 Mbytes; NTHREAD: 4; PGID: 10643; PIDs: 10643 10644 10646;


     MEMORY USAGE:
     MAX MEM: 2 Mbytes;  AVG MEM: 2 Mbytes

     SCHEDULING PARAMETERS:
               r15s   r1m  r15m   ut      pg    io   ls    it    tmp    swp    mem
     load_sched   -     -     -     -       -     -    -     -     -      -      -
     load_stop    -     -     -     -       -     -    -     -     -      -      -

     RESOURCE REQUIREMENT DETAILS:
     Combined: select[type == local] order[r15s:pg] rusage[mem=123.00] span[hosts=1]
     Effective: select[type == local] order[r15s:pg] rusage[mem=123.00] span[hosts=1]
    ====
    """
    # The loop below guards each regex with a cheap substring test. Every
    # guard MUST remain a necessary condition of its regex: when widening a
    # regex to accept a new line format, update its guard in the same edit,
    # otherwise valid lines are silently skipped
    job_compile_dic = {'job_compile': re.compile(r'^Job <([0-9]+(\[[0-9]+\])?)>,'),
                       'job_name_compile': re.compile(r'.*Job Name <([^>]+)>.*'),
                       'user_compile': re.compile(r'.*User <([^>]+)>.*'),
                       'project_compile': re.compile(r'.*Project <([^>]+)>.*'),
                       'status_compile': re.compile(r'.*Status <([A-Z]+)>*'),
                       'queue_compile': re.compile(r'.*Queue <([^>]+)>.*'),
                       'interactive_mode_compile': re.compile(r'.*,\s*Interactive(?: pseudo-terminal(?: shell)?)? mode\s*,.*'),
                       'command_compile': re.compile(r'.*Command <(.+?\S|.+?\s>)>?(?:,\s*[A-Z][^<>]*<|$)'),
                       'job_description_compile': re.compile(r'.*Job Description <([^>]+)>.*'),
                       'submitted_from_compile': re.compile(r'(.*): Submitted from host <([^>]+)>.*'),
                       'cwd_compile': re.compile(r'.*CWD <([^>]+)>.*'),
                       'processors_requested_compile': re.compile(r'.* (\d+) Task\(s\).*'),
                       # Stop at the field's own closing '>' (end of line, ';', or the
                       # next ", <Field> <"): select[mem>20000] contains '>' inside the
                       # brackets, so [^>]+ would truncate it to "select[mem"
                       'requested_resources_compile': re.compile(r'.*Requested Resources <(.+?)>(?:;?\s*$|,\s*[A-Z][^<>]*<)'),
                       'span_hosts_compile': re.compile(r'.*Requested Resources <.*span\[hosts=([1-9][0-9]*).*>.*'),
                       'rusage_mem_compile': re.compile(r'.*Requested Resources <.*rusage\s*\[.*mem=([1-9][0-9]*).*>.*'),
                       'specified_hosts_compile': re.compile(r'.*Specified Hosts <([^>]+)>.*'),
                       'started_on_compile': re.compile(r'(.*): (\[\d+\] )?([sS]tarted|[dD]ispatched) \d+ Task\(s\) on Host\(s\) (.+?), Allocated (\d+) Slot\(s\) on Host\(s\).*'),
                       'resource_usage_collected_compile': re.compile(r'.*Resource usage collected.*'),
                       'cpu_time_compile': re.compile(r'.*The CPU time used is (\d+(\.\d+)?) seconds.*'),
                       'idle_factor_compile': re.compile(r'.*IDLE_FACTOR\(cputime/runtime\):\s*(\d+(\.\d+)?);.*'),
                       'mem_compile': re.compile(r'.*[\.\;]\s+MEM:\s*(\d+(\.\d+)?)\s*([KMGT]bytes).*'),
                       'swap_compile': re.compile(r'.*SWAP:\s*(\d+(\.\d+)?)\s*([KMGT]bytes).*'),
                       'pids_compile': re.compile(r'PIDs:\s+(.+?);'),
                       'finished_time_compile': re.compile(r'(.*): (Done successfully|Exited|Termination request issued).*'),
                       'exit_code_compile': re.compile(r'.*Exited with exit code (\d+)\..*'),
                       'term_signal_compile': re.compile(r'.*(TERM_.+?): (.+?\.).*'),
                       'run_limit_compile': re.compile(r'\s*RUNLIMIT\s*'),
                       'max_mem_compile': re.compile(r'\s*MAX MEM: (\d+(\.\d+)?) ([KMGT]bytes);\s*AVG MEM: (\d+(\.\d+)?) ([KMGT]bytes)\s*'),
                       'pending_reasons_compile': re.compile(r'\s*PENDING REASONS:\s*'),
                       'effective_rusage_mem_compile': re.compile(r'.*Effective:.*rusage\s*\[.*mem=([1-9][0-9]*).*')}

    my_dic = {}
    job = ''
    run_limit_mark = False
    pending_mark = False
    lsf_unit_for_limits = get_lsf_unit_for_limits(get_lsf_unit_for_limits_command, timeout=timeout)

    stream_rc = []

    if pre_stdout is not None:
        line_iter = decode_output(pre_stdout).split('\n')
    elif stream:
        line_iter = common.run_command_stream(command, on_exit=stream_rc.append)
    else:
        (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

        if return_code not in (0, None):
            common.bprint(f'Failed on command "{command}" (return code {return_code}).', level='Error')

            if strict:
                raise LsfCommandError(f'{command} failed with return code {return_code}.')

            return {}

        line_iter = decode_output(stdout).split('\n')

    for line in line_iter:
        line = line.strip()

        if line:
            # Cheap substring guards in front of each regex: this chain runs on
            # every output line (16M+ on a large cluster), and a failed `in`
            # test costs far less than a failed regex match. Each guard mirrors
            # its regex below — keep them in sync (see the note above the dict)
            # "Job <N> is not found" has no comma after the id, so the anchored
            # job_compile never matches it — it must be skipped here, before
            # the else branch would append it to the previous job's job_info.
            # The match() re-check keeps a real header whose Job Name/Command
            # happens to contain " is not found" from being skipped.
            if (line.startswith('Job <') and ' is not found' in line
                    and not job_compile_dic['job_compile'].match(line)):
                continue

            if line.startswith('Job <') and job_compile_dic['job_compile'].match(line):
                my_match = job_compile_dic['job_compile'].match(line)

                job = my_match.group(1)

                # Initialization for my_dic[job]
                my_dic[job] = {'job_info': '',
                               'job_id': job,
                               'job_name': '',
                               'job_description': '',
                               'user': '',
                               'project': '',
                               'status': '',
                               'interactive_mode': 'False',
                               'queue': '',
                               'command': '',
                               'submitted_from': '',
                               'submitted_time': '',
                               'cwd': '',
                               'processors_requested': '1',
                               'requested_resources': '',
                               'span_hosts': '',
                               'rusage_mem': '',
                               'specified_hosts': '',
                               'started_on': '',
                               'started_time': '',
                               'finished_time': '',
                               'exit_code': '',
                               'term_signal': '',
                               'cpu_time': '',
                               'idle_factor': '',
                               'mem': '',
                               'swap': '',
                               'run_limit': [],
                               'pids': [],
                               'max_mem': '',
                               'avg_mem': '',
                               'pending_reasons': []}

                if job_compile_dic['job_name_compile'].match(line):
                    my_match = job_compile_dic['job_name_compile'].match(line)
                    my_dic[job]['job_name'] = my_match.group(1)

                if job_compile_dic['job_description_compile'].match(line):
                    my_match = job_compile_dic['job_description_compile'].match(line)
                    my_dic[job]['job_description'] = my_match.group(1)

                if job_compile_dic['user_compile'].match(line):
                    my_match = job_compile_dic['user_compile'].match(line)
                    my_dic[job]['user'] = my_match.group(1)

                if job_compile_dic['project_compile'].match(line):
                    my_match = job_compile_dic['project_compile'].match(line)
                    my_dic[job]['project'] = my_match.group(1)

                if job_compile_dic['status_compile'].match(line):
                    my_match = job_compile_dic['status_compile'].match(line)
                    my_dic[job]['status'] = my_match.group(1)

                if job_compile_dic['queue_compile'].match(line):
                    my_match = job_compile_dic['queue_compile'].match(line)
                    my_dic[job]['queue'] = my_match.group(1)

                if job_compile_dic['interactive_mode_compile'].match(line):
                    my_dic[job]['interactive_mode'] = 'True'

                if job_compile_dic['command_compile'].match(line):
                    my_match = job_compile_dic['command_compile'].match(line)
                    my_dic[job]['command'] = my_match.group(1)
            elif ('Submitted from host <' in line) and job_compile_dic['submitted_from_compile'].match(line):
                my_match = job_compile_dic['submitted_from_compile'].match(line)
                my_dic[job]['submitted_time'] = my_match.group(1)
                my_dic[job]['submitted_from'] = my_match.group(2)

                if job_compile_dic['cwd_compile'].match(line):
                    my_match = job_compile_dic['cwd_compile'].match(line)
                    my_dic[job]['cwd'] = my_match.group(1)

                if job_compile_dic['processors_requested_compile'].match(line):
                    my_match = job_compile_dic['processors_requested_compile'].match(line)
                    my_dic[job]['processors_requested'] = my_match.group(1)

                if job_compile_dic['requested_resources_compile'].match(line):
                    my_match = job_compile_dic['requested_resources_compile'].match(line)
                    my_dic[job]['requested_resources'] = my_match.group(1)

                if job_compile_dic['span_hosts_compile'].match(line):
                    my_match = job_compile_dic['span_hosts_compile'].match(line)
                    my_dic[job]['span_hosts'] = my_match.group(1)

                if job_compile_dic['rusage_mem_compile'].match(line):
                    my_match = job_compile_dic['rusage_mem_compile'].match(line)
                    my_dic[job]['rusage_mem'] = my_match.group(1)

                    # Switch rusage_mem unit into "MB"
                    if lsf_unit_for_limits == 'KB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) / 1024, 1)
                    elif lsf_unit_for_limits == 'MB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']), 1)
                    elif lsf_unit_for_limits == 'GB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) * 1024, 1)
                    elif lsf_unit_for_limits == 'TB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) * 1024 * 1024, 1)

                if job_compile_dic['specified_hosts_compile'].match(line):
                    my_match = job_compile_dic['specified_hosts_compile'].match(line)
                    my_dic[job]['specified_hosts'] = my_match.group(1)
            elif (('Started' in line) or ('started' in line) or ('Dispatched' in line) or ('dispatched' in line)) and job_compile_dic['started_on_compile'].match(line):
                my_match = job_compile_dic['started_on_compile'].match(line)
                my_dic[job]['started_time'] = my_match.group(1)
                started_host = my_match.group(4)
                started_host = started_host.replace('<', '').replace('>', '')
                started_host = re.sub(r'\d+\*', '', started_host)
                my_dic[job]['started_on'] = started_host
            elif ('Resource usage collected' in line) and job_compile_dic['resource_usage_collected_compile'].match(line):
                if job_compile_dic['cpu_time_compile'].match(line):
                    my_match = job_compile_dic['cpu_time_compile'].match(line)
                    my_dic[job]['cpu_time'] = my_match.group(1)

                if job_compile_dic['idle_factor_compile'].match(line):
                    my_match = job_compile_dic['idle_factor_compile'].match(line)
                    my_dic[job]['idle_factor'] = my_match.group(1)

                if job_compile_dic['mem_compile'].match(line) and (not my_dic[job]['mem']):
                    my_match = job_compile_dic['mem_compile'].match(line)
                    my_dic[job]['mem'] = my_match.group(1)
                    unit = my_match.group(3)

                    # Switch mem unit into "MB"
                    if unit == 'Kbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']) / 1024, 1)
                    elif unit == 'Mbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']), 1)
                    elif unit == 'Gbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']) * 1024, 1)
                    elif unit == 'Tbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']) * 1024 * 1024, 1)

                if job_compile_dic['swap_compile'].match(line):
                    my_match = job_compile_dic['swap_compile'].match(line)
                    my_dic[job]['swap'] = my_match.group(1)
                    unit = my_match.group(3)

                    # Switch swap unit into "MB"
                    if unit == 'Kbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']) / 1024, 1)
                    elif unit == 'Mbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']), 1)
                    elif unit == 'Gbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']) * 1024, 1)
                    elif unit == 'Tbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']) * 1024 * 1024, 1)

                if job_compile_dic['pids_compile'].findall(line):
                    my_match = job_compile_dic['pids_compile'].findall(line)
                    my_string = ' '.join(my_match)
                    my_dic[job]['pids'] = my_string.split()
            elif (('Done successfully' in line) or ('Exited' in line) or ('Termination request issued' in line)) and job_compile_dic['finished_time_compile'].match(line):
                my_match = job_compile_dic['finished_time_compile'].match(line)
                my_dic[job]['finished_time'] = my_match.group(1)

                if job_compile_dic['exit_code_compile'].match(line):
                    my_match = job_compile_dic['exit_code_compile'].match(line)
                    my_dic[job]['exit_code'] = my_match.group(1)

                # DONE/EXIT jobs print CPU time on the finished line itself
                # ("... Done successfully. The CPU time used is 482.7 seconds."),
                # not under "Resource usage collected" (that section is RUN-only).
                # Without this the cpu_time column is empty for every finished job.
                if job_compile_dic['cpu_time_compile'].match(line):
                    my_match = job_compile_dic['cpu_time_compile'].match(line)
                    my_dic[job]['cpu_time'] = my_match.group(1)
            elif ('TERM_' in line) and job_compile_dic['term_signal_compile'].match(line):
                my_match = job_compile_dic['term_signal_compile'].match(line)
                my_dic[job]['term_signal'] = my_match.group(1)
            elif ('MAX MEM:' in line) and job_compile_dic['max_mem_compile'].match(line):
                my_match = job_compile_dic['max_mem_compile'].match(line)
                my_dic[job]['max_mem'] = my_match.group(1)
                unit = my_match.group(3)

                # Switch max_mem unit into "MB"
                if unit == 'Kbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']) / 1024, 1)
                elif unit == 'Mbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']), 1)
                elif unit == 'Gbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']) * 1024, 1)
                elif unit == 'Tbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']) * 1024 * 1024, 1)

                my_dic[job]['avg_mem'] = my_match.group(4)
                unit = my_match.group(6)

                # Switch avg_mem unit into "MB"
                if unit == 'Kbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']) / 1024, 1)
                elif unit == 'Mbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']), 1)
                elif unit == 'Gbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']) * 1024, 1)
                elif unit == 'Tbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']) * 1024 * 1024, 1)
            elif job and (not my_dic[job]['rusage_mem']) and ('Effective:' in line) and job_compile_dic['effective_rusage_mem_compile'].match(line):
                my_match = job_compile_dic['effective_rusage_mem_compile'].match(line)
                my_dic[job]['rusage_mem'] = my_match.group(1)

                # Switch rusage_mem unit into "MB"
                if lsf_unit_for_limits == 'KB':
                    my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) / 1024, 1)
                elif lsf_unit_for_limits == 'MB':
                    my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']), 1)
                elif lsf_unit_for_limits == 'GB':
                    my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) * 1024, 1)
                elif lsf_unit_for_limits == 'TB':
                    my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) * 1024 * 1024, 1)
            else:
                if run_limit_mark:
                    my_dic[job]['run_limit'].append(line.strip())

                if pending_mark:
                    my_dic[job]['pending_reasons'].append(line.strip())

                if job_compile_dic['run_limit_compile'].match(line):
                    run_limit_mark = True

                if job_compile_dic['pending_reasons_compile'].match(line):
                    pending_mark = True

        if job:
            if my_dic[job]['job_info']:
                my_dic[job]['job_info'] = str(my_dic[job]['job_info']) + '\n' + str(line)
            else:
                my_dic[job]['job_info'] = line

        if not line:
            run_limit_mark = False
            pending_mark = False

    # In stream mode the exit code only arrives after stdout is drained; a
    # non-zero rc means the dump failed mid-way and my_dic is incomplete
    if stream_rc and stream_rc[0] not in (0, None):
        common.bprint(f'Failed on command "{command}" (return code {stream_rc[0]}).', level='Error')

        if strict:
            raise LsfCommandError(f'{command} failed with return code {stream_rc[0]}.')

        return {}

    return my_dic


def get_openlava_bjobs_uf_info(command='bjobs -u all -UF', pre_stdout=None, stream=False, timeout=None, strict=False):
    """
    Get job info with command "bjobs".
    ====
    Job <305>, User <liyanqing.1987>, Project <default>, Status <RUN>, Queue <normal>, Interactive pseudo-terminal shell mode, Command <sleep 1000>, Job Description <this is a test>
    Sun Mar 23 10:08:18: Submitted from host <openlava4-test-cmp1>, CWD <$HOME>, 2 Processors Requested, Requested Resources <rusage[mem=123]>;
    Sun Mar 23 10:08:22: Started on 2 Hosts/Processors <openlava4-test-cmp1> <openlava4-test-cmp1>;
    Sun Mar 23 10:08:36: Resource usage collected. MEM: 3 Mbytes; SWAP: 247 Mbytes; PGID: 23518; PIDs: 23518 ; PGID: 23523; PIDs: 23523 23524;

     MEMORY USAGE:
     MAX MEM: N/A MBytes;  AVG MEM: N/A MBytes

     SCHEDULING PARAMETERS:
               r15s   r1m  r15m   ut      pg    io   ls    it    tmp    swp    mem
     loadSched   -    3.5    -     -    18.0     -   15     -     -      -      -
     loadStop    -    5.0    -     -       -     -    -     -     -      -      -

     RESOURCE REQUIREMENT DETAILS:
     Combined: rusage[mem=123]
     Effective: rusage[mem=123]
    ====
    """
    # The loop below guards each regex with a cheap substring test. Every
    # guard MUST remain a necessary condition of its regex: when widening a
    # regex to accept a new line format, update its guard in the same edit,
    # otherwise valid lines are silently skipped
    job_compile_dic = {'job_compile': re.compile(r'^Job <([0-9]+(\[[0-9]+\])?)>,'),
                       'job_name_compile': re.compile(r'.*Job Name <([^>]+)>.*'),
                       'user_compile': re.compile(r'.*User <([^>]+)>.*'),
                       'project_compile': re.compile(r'.*Project <([^>]+)>.*'),
                       'status_compile': re.compile(r'.*Status <([A-Z]+)>*'),
                       'queue_compile': re.compile(r'.*Queue <([^>]+)>.*'),
                       'interactive_mode_compile': re.compile(r'.*,\s*Interactive(?: pseudo-terminal(?: shell)?)? mode\s*,.*'),
                       'command_compile': re.compile(r'.*Command <(.+?\S|.+?\s>)>?(?:,\s*[A-Z][^<>]*<|$)'),
                       'job_description_compile': re.compile(r'.*Job Description <([^>]+)>.*'),
                       'submitted_from_compile': re.compile(r'(.*): Submitted from host <([^>]+)>.*'),
                       'cwd_compile': re.compile(r'.*CWD <([^>]+)>.*'),
                       'processors_requested_compile': re.compile(r'.* ([1-9][0-9]*) Processors Requested.*'),
                       # Same field-boundary rule as the LSF parser above: keep '>' and
                       # '<' that belong to select[...] expressions
                       'requested_resources_compile': re.compile(r'.*Requested Resources <(.+?)>(?:;?\s*$|,\s*[A-Z][^<>]*<)'),
                       'span_hosts_compile': re.compile(r'.*Requested Resources <.*span\[hosts=([1-9][0-9]*).*>.*'),
                       'rusage_mem_compile': re.compile(r'.*Requested Resources <.*rusage\s*\[.*mem=([1-9][0-9]*).*>.*'),
                       'specified_hosts_compile': re.compile(r'.*Specified Hosts <([^>]+)>.*'),
                       'started_on_compile': re.compile(r'(.*): ([sS]tarted|[dD]ispatched) on ([0-9]+ Hosts/Processors )?([^;,]+).*'),
                       'resource_usage_collected_compile': re.compile(r'.*Resource usage collected.*'),
                       'cpu_time_compile': re.compile(r'.*The CPU time used is (\d+(\.\d+)?) seconds.*'),
                       'idle_factor_compile': re.compile(r'.*IDLE_FACTOR\(cputime/runtime\):\s*(\d+(\.\d+)?);.*'),
                       'mem_compile': re.compile(r'.*[\.\;]\s+MEM:\s*(\d+(\.\d+)?)\s*([KMGT]bytes).*'),
                       'swap_compile': re.compile(r'.*SWAP:\s*(\d+(\.\d+)?)\s*([KMGT]bytes).*'),
                       'pids_compile': re.compile(r'PIDs:\s+(.+?);'),
                       'finished_time_compile': re.compile(r'(.*): (Done successfully|Exited|Termination request issued).*'),
                       'exit_code_compile': re.compile(r'.*Exited with exit code (\d+)\..*'),
                       'term_signal_compile': re.compile(r'.*TERM_OWNER: (.+?\.).*'),
                       'max_mem_compile': re.compile(r'\s*MAX MEM: (\d+(\.\d+)?) ([KMGT]bytes);\s*AVG MEM: (\d+(\.\d+)?) ([KMGT]bytes)\s*'),
                       'pending_reasons_compile': re.compile(r'\s*PENDING REASONS:\s*')}

    my_dic = {}
    job = ''
    pending_mark = False
    lsf_unit_for_limits = get_lsf_unit_for_limits(timeout=timeout)

    stream_rc = []

    if pre_stdout is not None:
        line_iter = decode_output(pre_stdout).split('\n')
    elif stream:
        line_iter = common.run_command_stream(command, on_exit=stream_rc.append)
    else:
        (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

        if return_code not in (0, None):
            common.bprint(f'Failed on command "{command}" (return code {return_code}).', level='Error')

            if strict:
                raise LsfCommandError(f'{command} failed with return code {return_code}.')

            return {}

        line_iter = decode_output(stdout).split('\n')

    for line in line_iter:
        line = line.strip()

        if line:
            # Each guard mirrors its regex below — keep them in sync (see the
            # note above the dict). "Job <N> is not found" has no comma after
            # the id so the anchored job_compile never matches it — skip it
            # here, before the else branch appends it to the previous job.
            # The match() re-check keeps a real header whose Job Name/Command
            # happens to contain " is not found" from being skipped.
            if (line.startswith('Job <') and ' is not found' in line
                    and not job_compile_dic['job_compile'].match(line)):
                continue

            if line.startswith('Job <') and job_compile_dic['job_compile'].match(line):
                my_match = job_compile_dic['job_compile'].match(line)

                job = my_match.group(1)

                # Initialization for my_dic[job]
                my_dic[job] = {'job_info': '',
                               'job_id': job,
                               'job_name': '',
                               'job_description': '',
                               'user': '',
                               'project': '',
                               'status': '',
                               'interactive_mode': 'False',
                               'queue': '',
                               'command': '',
                               'submitted_from': '',
                               'submitted_time': '',
                               'cwd': '',
                               'processors_requested': '1',
                               'requested_resources': '',
                               'span_hosts': '',
                               'rusage_mem': '',
                               'specified_hosts': '',
                               'started_on': '',
                               'started_time': '',
                               'finished_time': '',
                               'exit_code': '',
                               'term_signal': '',
                               'cpu_time': '',
                               'idle_factor': '',
                               'mem': '',
                               'swap': '',
                               'run_limit': [],
                               'pids': [],
                               'max_mem': '',
                               'avg_mem': '',
                               'pending_reasons': []}

                if job_compile_dic['job_name_compile'].match(line):
                    my_match = job_compile_dic['job_name_compile'].match(line)
                    my_dic[job]['job_name'] = my_match.group(1)

                if job_compile_dic['job_description_compile'].match(line):
                    my_match = job_compile_dic['job_description_compile'].match(line)
                    my_dic[job]['job_description'] = my_match.group(1)

                if job_compile_dic['user_compile'].match(line):
                    my_match = job_compile_dic['user_compile'].match(line)
                    my_dic[job]['user'] = my_match.group(1)

                if job_compile_dic['project_compile'].match(line):
                    my_match = job_compile_dic['project_compile'].match(line)
                    my_dic[job]['project'] = my_match.group(1)

                if job_compile_dic['status_compile'].match(line):
                    my_match = job_compile_dic['status_compile'].match(line)
                    my_dic[job]['status'] = my_match.group(1)

                if job_compile_dic['queue_compile'].match(line):
                    my_match = job_compile_dic['queue_compile'].match(line)
                    my_dic[job]['queue'] = my_match.group(1)

                if job_compile_dic['interactive_mode_compile'].match(line):
                    my_dic[job]['interactive_mode'] = 'True'

                if job_compile_dic['command_compile'].match(line):
                    my_match = job_compile_dic['command_compile'].match(line)
                    my_dic[job]['command'] = my_match.group(1)
            elif ('Submitted from host <' in line) and job_compile_dic['submitted_from_compile'].match(line):
                my_match = job_compile_dic['submitted_from_compile'].match(line)
                my_dic[job]['submitted_time'] = my_match.group(1)
                my_dic[job]['submitted_from'] = my_match.group(2)

                if job_compile_dic['cwd_compile'].match(line):
                    my_match = job_compile_dic['cwd_compile'].match(line)
                    my_dic[job]['cwd'] = my_match.group(1)

                if job_compile_dic['processors_requested_compile'].match(line):
                    my_match = job_compile_dic['processors_requested_compile'].match(line)
                    my_dic[job]['processors_requested'] = my_match.group(1)

                if job_compile_dic['requested_resources_compile'].match(line):
                    my_match = job_compile_dic['requested_resources_compile'].match(line)
                    my_dic[job]['requested_resources'] = my_match.group(1)

                if job_compile_dic['span_hosts_compile'].match(line):
                    my_match = job_compile_dic['span_hosts_compile'].match(line)
                    my_dic[job]['span_hosts'] = my_match.group(1)

                if job_compile_dic['rusage_mem_compile'].match(line):
                    my_match = job_compile_dic['rusage_mem_compile'].match(line)
                    my_dic[job]['rusage_mem'] = my_match.group(1)

                    # Switch rusage_mem unit into "MB"
                    if lsf_unit_for_limits == 'KB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) / 1024, 1)
                    elif lsf_unit_for_limits == 'MB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']), 1)
                    elif lsf_unit_for_limits == 'GB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) * 1024, 1)
                    elif lsf_unit_for_limits == 'TB':
                        my_dic[job]['rusage_mem'] = round(float(my_dic[job]['rusage_mem']) * 1024 * 1024, 1)

                if job_compile_dic['specified_hosts_compile'].match(line):
                    my_match = job_compile_dic['specified_hosts_compile'].match(line)
                    my_dic[job]['specified_hosts'] = my_match.group(1)
            elif (('Started' in line) or ('started' in line) or ('Dispatched' in line) or ('dispatched' in line)) and job_compile_dic['started_on_compile'].match(line):
                my_match = job_compile_dic['started_on_compile'].match(line)
                my_dic[job]['started_time'] = my_match.group(1)
                started_host = my_match.group(4)
                started_host = started_host.replace('<', '').replace('>', '')
                started_host = re.sub(r'\d+\*', '', started_host)
                my_dic[job]['started_on'] = started_host
            elif ('Resource usage collected' in line) and job_compile_dic['resource_usage_collected_compile'].match(line):
                if job_compile_dic['cpu_time_compile'].match(line):
                    my_match = job_compile_dic['cpu_time_compile'].match(line)
                    my_dic[job]['cpu_time'] = my_match.group(1)

                if job_compile_dic['idle_factor_compile'].match(line):
                    my_match = job_compile_dic['idle_factor_compile'].match(line)
                    my_dic[job]['idle_factor'] = my_match.group(1)

                if job_compile_dic['mem_compile'].match(line) and (not my_dic[job]['mem']):
                    my_match = job_compile_dic['mem_compile'].match(line)
                    my_dic[job]['mem'] = my_match.group(1)
                    unit = my_match.group(3)

                    # Switch mem unit into "MB"
                    if unit == 'Kbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']) / 1024, 1)
                    elif unit == 'Mbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']), 1)
                    elif unit == 'Gbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']) * 1024, 1)
                    elif unit == 'Tbytes':
                        my_dic[job]['mem'] = round(float(my_dic[job]['mem']) * 1024 * 1024, 1)

                if job_compile_dic['swap_compile'].match(line):
                    my_match = job_compile_dic['swap_compile'].match(line)
                    my_dic[job]['swap'] = my_match.group(1)
                    unit = my_match.group(3)

                    # Switch swap unit into "MB"
                    if unit == 'Kbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']) / 1024, 1)
                    elif unit == 'Mbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']), 1)
                    elif unit == 'Gbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']) * 1024, 1)
                    elif unit == 'Tbytes':
                        my_dic[job]['swap'] = round(float(my_dic[job]['swap']) * 1024 * 1024, 1)

                if job_compile_dic['pids_compile'].findall(line):
                    my_match = job_compile_dic['pids_compile'].findall(line)
                    my_string = ' '.join(my_match)
                    my_dic[job]['pids'] = my_string.split()
            elif (('Done successfully' in line) or ('Exited' in line) or ('Termination request issued' in line)) and job_compile_dic['finished_time_compile'].match(line):
                my_match = job_compile_dic['finished_time_compile'].match(line)
                my_dic[job]['finished_time'] = my_match.group(1)

                if job_compile_dic['exit_code_compile'].match(line):
                    my_match = job_compile_dic['exit_code_compile'].match(line)
                    my_dic[job]['exit_code'] = my_match.group(1)

                # DONE/EXIT jobs print CPU time on the finished line itself
                # ("... Done successfully. The CPU time used is 482.7 seconds."),
                # not under "Resource usage collected" (that section is RUN-only).
                # Without this the cpu_time column is empty for every finished job.
                if job_compile_dic['cpu_time_compile'].match(line):
                    my_match = job_compile_dic['cpu_time_compile'].match(line)
                    my_dic[job]['cpu_time'] = my_match.group(1)
            elif ('TERM_' in line) and job_compile_dic['term_signal_compile'].match(line):
                my_match = job_compile_dic['term_signal_compile'].match(line)
                my_dic[job]['term_signal'] = my_match.group(1)
            elif ('MAX MEM:' in line) and job_compile_dic['max_mem_compile'].match(line):
                my_match = job_compile_dic['max_mem_compile'].match(line)
                my_dic[job]['max_mem'] = my_match.group(1)
                unit = my_match.group(3)

                # Switch max_mem unit into "MB"
                if unit == 'Kbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']) / 1024, 1)
                elif unit == 'Mbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']), 1)
                elif unit == 'Gbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']) * 1024, 1)
                elif unit == 'Tbytes':
                    my_dic[job]['max_mem'] = round(float(my_dic[job]['max_mem']) * 1024 * 1024, 1)

                my_dic[job]['avg_mem'] = my_match.group(4)
                unit = my_match.group(6)

                # Switch avg_mem unit into "MB"
                if unit == 'Kbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']) / 1024, 1)
                elif unit == 'Mbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']), 1)
                elif unit == 'Gbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']) * 1024, 1)
                elif unit == 'Tbytes':
                    my_dic[job]['avg_mem'] = round(float(my_dic[job]['avg_mem']) * 1024 * 1024, 1)
            else:
                if pending_mark:
                    my_dic[job]['pending_reasons'].append(line.strip())
                    pending_mark = False

                if job_compile_dic['pending_reasons_compile'].match(line):
                    pending_mark = True

        if job:
            if my_dic[job]['job_info']:
                my_dic[job]['job_info'] = str(my_dic[job]['job_info']) + '\n' + str(line)
            else:
                my_dic[job]['job_info'] = line

    if stream_rc and stream_rc[0] not in (0, None):
        common.bprint(f'Failed on command "{command}" (return code {stream_rc[0]}).', level='Error')

        if strict:
            raise LsfCommandError(f'{command} failed with return code {stream_rc[0]}.')

        return {}

    return my_dic


def get_host_list(command='bhosts -w', timeout=None, strict=False):
    """
    Get host list with command "bhosts".
    """
    host_list = []
    bhosts_dic = get_bhosts_info(command, timeout=timeout, strict=strict)

    if 'HOST_NAME' in bhosts_dic:
        host_list = bhosts_dic['HOST_NAME']

    return host_list


def get_exec_host_list(exec_host_string):
    """
    Parse an LSF EXEC_HOST string into a de-duplicated list of host names.

    Handles "hostA", "2*hostA", "hostA hostB", "1*hostA:2*hostB", "hostA:hostB".
    The "N*" slot multiplier is stripped. Empty/None returns [].
    """
    if not exec_host_string:
        return []

    host_list = []

    for token in re.split(r'[\s,:]+', str(exec_host_string).strip()):
        if not token:
            continue

        host = re.sub(r'^\d+\*', '', token)

        if host and host not in host_list:
            host_list.append(host)

    return host_list


def get_bmgroup_info(command='bmgroup -w -r', timeout=None, strict=False):
    """
    Get host group members with command "bmgroup".
    ====
    [yanqing.li@nxnode03 lsfMonitor]$ bmgroup -w -r
    GROUP_NAME    HOSTS                     GROUP_ADMIN
    pd           dm006 dm007 dm010 dm009 dm002 dm003 dm005  ( - )
    [yanqing.li@nxnode03 lsfMonitor]$ bmgroup -w -r pd
    GROUP_NAME    HOSTS
    pd           dm006 dm007 dm010 dm009 dm002 dm003 dm005
    ====
    """
    bmgroup_dic = {}
    group_name_compile = re.compile(r'^\s*GROUP_NAME\s+HOSTS.*$')
    line_compile = re.compile(r'\s*(\S+)\s+(.+?)\s*(\(.*\))?\s*$')
    mark = False
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    if return_code != 0:
        return command_failed(command, return_code, stderr, strict)

    for line in decode_output(stdout).split('\n'):
        line = line.strip()

        if mark and line_compile.match(line):
            my_match = line_compile.match(line)
            group_name = my_match.group(1)
            hosts_string = my_match.group(2).strip()
            host_list = hosts_string.split()
            bmgroup_dic[group_name] = host_list
        elif group_name_compile.match(line):
            mark = True

    return bmgroup_dic


def get_queue_host_info(command='bqueues -l', get_hosts_list_command='bhosts -w', get_bmgroup_info_command='bmgroup -w -r', timeout=None, strict=False):
    """
    Get host info of specified queues with command "bqueues/bmgroup".
    """
    queue_host_dic = {}
    queue_compile = re.compile(r'^QUEUE:\s*(\S+)\s*$')
    hosts_compile = re.compile(r'^HOSTS:\s*(.*?)\s*$')
    hosts_all_compile = re.compile(r'\ball\b')
    queue = ''
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    if return_code != 0:
        return command_failed(command, return_code, stderr, strict)

    bmgroup_dic = get_bmgroup_info(get_bmgroup_info_command, timeout=timeout, strict=strict)

    for line in decode_output(stdout).split('\n'):
        line = line.strip()

        if queue_compile.match(line):
            my_match = queue_compile.match(line)
            queue = my_match.group(1)
            queue_host_dic[queue] = []

        if hosts_compile.match(line):
            my_match = hosts_compile.match(line)
            hosts_string = my_match.group(1)

            if hosts_all_compile.search(hosts_string):
                queue_host_dic[queue] = get_host_list(get_hosts_list_command, timeout=timeout, strict=strict)
            else:
                queue_host_dic.setdefault(queue, [])
                hosts_list = hosts_string.split()

                for hosts in hosts_list:
                    if re.match(r'\S+/', hosts):
                        host_group_name = re.sub(r'/$', '', hosts)
                        host_list = []

                        if host_group_name in bmgroup_dic.keys():
                            host_list = bmgroup_dic[host_group_name]

                        if host_list:
                            queue_host_dic[queue].extend(host_list)
                    elif re.match(r'^(\S+)\+\d+$', hosts):
                        my_match = re.match(r'^(\S+)\+\d+$', hosts)
                        host = my_match.group(1)

                        if host in bmgroup_dic.keys():
                            host_list = bmgroup_dic[host]

                            if host_list:
                                queue_host_dic[queue].extend(host_list)
                        else:
                            queue_host_dic[queue].append(host)
                    else:
                        queue_host_dic[queue].append(hosts)

    # HOSTS may reference overlapping host groups; keep one entry per host
    for queue in queue_host_dic:
        queue_host_dic[queue] = list(dict.fromkeys(queue_host_dic[queue]))

    return queue_host_dic


def get_host_queue_info(command='bqueues -l', get_hosts_list_command='bhosts -w', get_bmgroup_info_command='bmgroup -w -r', timeout=None):
    """
    Get queue info of specified hosts with command "bqueues/bmgroup".
    """
    host_queue_dic = {}
    queue_host_dic = get_queue_host_info(command, get_hosts_list_command, get_bmgroup_info_command, timeout=timeout)
    queue_list = list(queue_host_dic.keys())

    for queue in queue_list:
        host_list = queue_host_dic[queue]

        for host in host_list:
            if host in host_queue_dic.keys():
                host_queue_dic[host].append(queue)
            else:
                host_queue_dic[host] = [queue, ]

    return host_queue_dic


def get_host_group_info(get_bmgroup_info_command='bmgroup -w -r', timeout=None):
    """Get host group info of specified hosts with command "bmgroup".

    Returns a reverse mapping {host: [group1, group2, ...]} built from
    get_bmgroup_info(). A host may belong to multiple host groups.
    """
    host_group_dic = {}
    bmgroup_dic = get_bmgroup_info(get_bmgroup_info_command, timeout=timeout)
    group_list = list(bmgroup_dic.keys())

    for group in group_list:
        host_list = bmgroup_dic[group]

        for host in host_list:
            if host in host_group_dic.keys():
                host_group_dic[host].append(group)
            else:
                host_group_dic[host] = [group, ]

    return host_group_dic


def get_lsf_unit_for_limits(command='badmin showconf mbd', timeout=None):
    """
    Get the LSF_UNIT_FOR_LIMITS setting, it could be KB/MB/GB/TB.
    Try "badmin showconf mbd" first, fall back to reading lsf.conf via
    $LSF_ENVDIR / $LSF_CONFDIR, then fall back to the scheduler-type default.

    "mbd all" is rejected by volclava's badmin (it only takes operands after
    the "sbd" subcommand), so the portable form is plain "badmin showconf
    mbd"; LSF accepts it and returns the same output.

    Vendor defaults differ: LSF and volclava default to MB, openlava to KB.
    When lsid also fails the scheduler is unusable, so MB is used: it matches
    predict.py's fallback and every site here configures MB anyway.
    """
    unit_map = {'K': 'KB', 'M': 'MB', 'G': 'GB', 'T': 'TB',
                'KB': 'KB', 'MB': 'MB', 'GB': 'GB', 'TB': 'TB'}

    cache_key = (common.run_command, command, timeout)

    if cache_key in _LSF_UNIT_CACHE:
        return _LSF_UNIT_CACHE[cache_key]

    # Try badmin command (works in LSF)
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    for line in decode_output(stdout).split('\n'):
        line = line.strip()

        if re.match(r'^\s*LSF_UNIT_FOR_LIMITS\s*=\s*(\S+)\s*$', line):
            my_match = re.match(r'^\s*LSF_UNIT_FOR_LIMITS\s*=\s*(\S+)\s*$', line)
            value = my_match.group(1).upper()
            unit = unit_map.get(value, value)
            _LSF_UNIT_CACHE[cache_key] = unit

            return unit

    # Fallback: read lsf.conf from $LSF_ENVDIR or $LSF_CONFDIR
    lsf_conf = ''

    for env_var in ['LSF_ENVDIR', 'LSF_CONFDIR']:
        env_path = os.environ.get(env_var, '')

        if env_path:
            candidate = os.path.join(env_path, 'lsf.conf')

            if os.path.exists(candidate):
                lsf_conf = candidate
                break

    if lsf_conf:
        try:
            with open(lsf_conf, 'r') as f:
                for line in f:
                    line = line.strip()

                    if re.match(r'^\s*LSF_UNIT_FOR_LIMITS\s*=\s*(\S+)\s*$', line):
                        my_match = re.match(r'^\s*LSF_UNIT_FOR_LIMITS\s*=\s*(\S+)\s*$', line)
                        value = my_match.group(1).upper()
                        unit = unit_map.get(value, value)
                        _LSF_UNIT_CACHE[cache_key] = unit

                        return unit
        except Exception:
            pass

    # Fall back to the scheduler-type default. openlava ships KB; anything
    # else (LSF, volclava, or an empty tool when lsid failed) takes MB, which
    # matches predict.py's fallback and the MB every site here configures.
    (tool, tool_version, cluster, master) = get_lsid_info(timeout=timeout)

    unit = 'KB' if tool == 'openlava' else 'MB'

    if tool:
        # Only cache when the scheduler probe succeeded: an empty tool means
        # lsid failed transiently and the default is a guess, not an answer.
        _LSF_UNIT_CACHE[cache_key] = unit

    return unit


def switch_bjobs_uf_time(bjobs_uf_time, format=''):
    """
    Switch bjobs_uf_time (bjobs -UF format "%a %b %d %H:%M:%S", e.g.
    "Mon Oct 26 17:46:17"; the year is inferred) into the specified format.
    """
    new_bjobs_uf_time = bjobs_uf_time

    if bjobs_uf_time and (bjobs_uf_time != 'N/A'):
        start_seconds = bjobs_uf_seconds(bjobs_uf_time)

        if start_seconds is None:
            return new_bjobs_uf_time

        # Switch start_seconds to expected time format
        new_bjobs_uf_time = time.strftime(format, time.localtime(start_seconds))

    return new_bjobs_uf_time


def get_bhist_info(command='bhist -l', timeout=120):
    """Get job history with command "bhist -l <jobid>".
    bjobs -UF only sees jobs still in mbatchd memory; completed jobs need
    bhist. Output format (LSF standard):
    ====
    Summary of time in seconds spent in various states:
    JOBID  USER  JOB_NAME  QUEUE  WAIT  CPU_TIME  FINISH_TIME  EXIT_CODE
    ...

    Job <101>, Job Name <..>, User <..>, Project <..>, Queue <..>, Command <..>
    Mon Oct 26 17:43:07: Submitted from host <..>;
    Mon Oct 26 17:43:07: Dispatched .. on Host(s) <..>;
    Mon Oct 26 17:46:17: Done successfully;
    ====
    Returns a dict (single job). On timeout/error returns {'error': .., 'raw': ..}.
    """
    # Field-name regexes allow \s* before '<' as a fallback for LSF builds whose
    # continuation indent is not exactly 21 columns: the joiner only restores
    # the space for a 21-space indent, so a different indent yields
    # "Command<...>" and a fixed single space would never match.
    bhist_compile_dic = {'job_compile': re.compile(r'^Job <([0-9]+(\[[0-9]+\])?)>,'),
                         'job_name_compile': re.compile(r'.*Job Name\s*<([^>]+)>.*'),
                         'user_compile': re.compile(r'.*User\s*<([^>]+)>.*'),
                         'project_compile': re.compile(r'.*Project\s*<([^>]+)>.*'),
                         'queue_compile': re.compile(r'.*Queue\s*<([^>]+)>.*'),
                         # The real Command field lives on the "Job <...>" header
                         # line only; event lines carry Pre/Post-execution Command
                         # instead. Anchoring "Command <" at a field boundary
                         # (line start or after ", ") keeps field text before or
                         # after the real command (Job Name, Job Description,
                         # Esub) from matching; the caller-side header guard
                         # below is the backstop for the wrap-joined
                         # "Pre-executionCommand <" forms.
                         'command_compile': re.compile(r'(?:^|,\s*)Command\s*<(.+?\S)>?(?:,\s*[A-Z][^<>]*<|$)'),
                         'submitted_compile': re.compile(r'(\w+ \w+\s+\d+ [\d:]+): Submitted from host <([^>]+)>.*'),
                         'dispatched_compile': re.compile(r'(\w+ \w+\s+\d+ [\d:]+): Dispatched.*on Host\(s\) <([^>]+)>.*'),
                         'done_compile': re.compile(r'(\w+ \w+\s+\d+ [\d:]+): (Done successfully'
                                                    r'|Exited with exit code (\d+)'
                                                    r'|Exited by LSF signal \w+'
                                                    r'|Exited by signal \d+'
                                                    r'|Exited'
                                                    r'|Termination request issued).*'),
                         'cpu_time_compile': re.compile(r'.*The CPU time used is (\d+(\.\d+)?) seconds.*'),
                         'max_mem_compile': re.compile(r'.*MAX MEM: (\d+(\.\d+)?)\s*([KMGT]bytes).*'),
                         'avg_mem_compile': re.compile(r'.*AVG MEM: (\d+(\.\d+)?)\s*([KMGT]bytes).*')}

    my_dic = {}
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)

    if return_code != 0 and not stdout:
        error_str = str(stderr, 'utf-8', 'ignore') if stderr else f'bhist failed (return code {return_code})'

        if 'timed out' in error_str:
            error_str = f'bhist timed out after {timeout}s'

        return {'error': error_str, 'raw': ''}

    raw_text = stdout.decode('utf-8', 'ignore')
    events = []

    # bhist -l wraps output at 79 columns when piped (not a terminal).
    # Continuation lines are indented with spaces and do not start with a
    # "Mon Nov  2 12:19:23:" timestamp or a "Job <...>" header. Without
    # joining them, a long Job Name / Command / User field is split across
    # physical lines and every field-boundary regex misses, silently dropping
    # user/queue/command/started/finished for most real jobs.
    logical_lines = []
    new_record_start = re.compile(r'^\s*(Job <|\w{3} \w{3}\s+\d+ [\d:]+:)')

    for physical_line in raw_text.split('\n'):
        # Trailing report blocks ("MEMORY USAGE:", "PENDING TIME DETAILS:",
        # "Summary of time ...") start in column 0 and are not continuations.
        if (new_record_start.match(physical_line) or not logical_lines
                or not physical_line[:1].isspace()):
            logical_lines.append(physical_line)
        else:
            # bhist hard-truncates at column 79 and indents continuations by 21
            # spaces. A word cut mid-token must be rejoined with no separator
            # ("f" + "orce_release"), but a wrap landing on a space pushes that
            # space to the continuation (22 spaces): the extra indent is the
            # real space and must be kept ("-port" + " 45881").
            body = physical_line.lstrip(' ')
            extra_space = 0

            if logical_lines[-1].lstrip().startswith('Job <'):
                extra_space = max(0, len(physical_line) - len(body) - 21)

            logical_lines[-1] += ' ' * extra_space + body

    for line in logical_lines:
        line = line.strip()

        if not line:
            continue

        # Event line: "<Month> <Day> <HH:MM:SS>: <desc>"
        event_match = re.match(r'(\w{3} \w{3}\s+\d+ [\d:]+): (.+)', line)

        if event_match:
            events.append({'time': event_match.group(1), 'event': event_match.group(2)})

        for key, pattern in bhist_compile_dic.items():
            match = pattern.match(line)

            if not match and key != 'command_compile':
                continue

            if key == 'job_compile':
                my_dic['job'] = match.group(1)
            elif key == 'job_name_compile':
                my_dic['job_name'] = match.group(1)
            elif key == 'user_compile':
                my_dic['user'] = match.group(1)
            elif key == 'project_compile':
                my_dic['project'] = match.group(1)
            elif key == 'queue_compile':
                my_dic['queue'] = match.group(1)
            elif key == 'command_compile':
                # The boundary-anchored pattern must match from mid-line
                # (the Command field follows earlier fields on the header);
                # the loop's match() call above never reaches it.
                # Only the header line carries the real command; event lines
                # wrap Pre/Post-execution commands there (see above).
                match = pattern.search(line)

                if match and line.startswith('Job <'):
                    my_dic['command'] = match.group(1)
            elif key == 'submitted_compile':
                my_dic['submitted_time'] = match.group(1)
                my_dic['submitted_from'] = match.group(2)
            elif key == 'dispatched_compile':
                my_dic['started_time'] = match.group(1)
                my_dic['started_on'] = match.group(2)
            elif key == 'done_compile':
                my_dic['finished_time'] = match.group(1)
                my_dic['status'] = match.group(2)

                if match.group(3):
                    my_dic['exit_code'] = match.group(3)
            elif key == 'cpu_time_compile':
                my_dic['cpu_time'] = match.group(1)
            elif key == 'max_mem_compile':
                my_dic['max_mem'] = match.group(1) + ' ' + match.group(3)
            elif key == 'avg_mem_compile':
                my_dic['avg_mem'] = match.group(1) + ' ' + match.group(3)

    if not my_dic and not events:
        return {'error': 'No history found (job may not exist).', 'raw': raw_text}

    my_dic['events'] = events

    if raw_text:
        my_dic['raw'] = raw_text

    return my_dic


def get_bout_info(jobid, timeout=15):
    """Get running job stdout via "bpeek <jobid>".
    Output is raw log text (no structure to parse). Returns:
    {'jobid': .., 'output': .., 'error': .. (if any)}.
    """
    command = 'bpeek ' + str(jobid)
    (return_code, stdout, stderr) = common.run_command(command, timeout=timeout)
    output = stdout.decode('utf-8', 'ignore') if stdout else ''
    result = {'jobid': str(jobid), 'output': output}

    if return_code != 0:
        error_str = str(stderr, 'utf-8', 'ignore') if stderr else f'bpeek failed (return code {return_code})'

        if 'timed out' in error_str:
            error_str = f'bpeek timed out after {timeout}s'

        result['error'] = error_str

    return result
