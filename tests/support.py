# -*- coding: utf-8 -*-
################################
# File Name   : support.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Shared fixtures for lsfMonitor tests.
################################

import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BJOBUS_W = """JOBID   USER      STAT  QUEUE      FROM_HOST   EXEC_HOST   JOB_NAME            SUBMIT_TIME
101     alice     RUN   normal     cmp01       2*cmp01     regression_top      Oct 26 17:43
102     bob       EXIT  normal     cmp01       cmp02       smoke_case          Oct 26 18:00
"""

BHOSTS_W = """HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
cmp01              ok              -       4    2        2    0      0        0
cmp02              closed_Full     -       4    1        0    0      0        0
"""

BQUEUES_W = """QUEUE_NAME      PRIO STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN  SUSP  RSV PJOBS
normal           30  Open:Active       -    -    -    -     2     0     2     0    0     0
"""

BQUEUES_L = """QUEUE: normal
  -- Default queue of the cluster.
  PARAMETERS/STATISTICS
  PRIO  NICE  STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN  SUSP
  30    0     Open:Active       -    -    -    -     2     0     2     0
  USERS: all
  HOSTS: cmp01 cmp02
"""

BHOSTS_L = """HOST  cmp01
STATUS           CPUF  JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV DISPATCH_WINDOW
ok              15.00     -     48      2      2      0      0      0      -

 CURRENT LOAD USED FOR SCHEDULING:
                r15s   r1m  r15m    ut    pg    io   ls    it   tmp   swp   mem  slots
 Total           0.0   0.0   0.0    2%   0.0     8    0 14324 1667_g 127.2_g  683_g     46
 Reserved        0.0   0.0   0.0    0%   0.0     0    0     0    0_m    0_m  178_g      -
"""

BHOSTS_L_TWO = """HOST  cmp01
STATUS           CPUF  JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV DISPATCH_WINDOW
ok              15.00     -     48      2      2      0      0      0      -

 CURRENT LOAD USED FOR SCHEDULING:
                r15s   r1m  r15m    ut    pg    io   ls    it   tmp   swp   mem  slots
 Total           0.0   0.0   0.0    2%   0.0     8    0 14324 1667_g 127.2_g  683_g     46
 Reserved        0.0   0.0   0.0    0%   0.0     0    0     0    0_m    0_m  178_g      -

HOST  cmp02
STATUS           CPUF  JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV DISPATCH_WINDOW
ok              15.00     -     48      2      2      0      0      0      -

 CURRENT LOAD USED FOR SCHEDULING:
                r15s   r1m  r15m    ut    pg    io   ls    it   tmp   swp   mem  slots
 Total           0.0   0.0   0.0  250%   0.0     8    0 14324 1667_g 127.2_g  683_g     46
 Reserved        0.0   0.0   0.0    0%   0.0     0    0     0    0_m    0_m  178_g      -
"""

BUSERS = """USER/GROUP          JL/P    MAX  NJOBS   PEND    RUN  SSUSP  USUSP    RSV
alice               -       -    2       0       2    0      0        0
bob                 -       -    1       1       0    0      0        0
"""

LSID = """IBM Spectrum LSF 10.1.0.12, Jan 01 2024
My cluster name is DEMO_CLUSTER
My master name is demo-master
"""

LSID_VOLCLAVA = """volclava 1.0.0, Jan 01 2024
My cluster name is DEMO_CLUSTER
My master name is demo-master
"""

LSID_OPENLAVA = """Open_lava 3.3.1, Jan 01 2024
My cluster name is DEMO_CLUSTER
My master name is demo-master
"""

LSID_FIXTURES = {'lsf': LSID, 'volclava': LSID_VOLCLAVA, 'openlava': LSID_OPENLAVA}

BJOBUS_UF_LSF = """Job <101>, Job Name <regression_top>, User <alice>, Project <demo>, Status <RUN>, Queue <normal>, Command <make run>, Share group charged </alice>
Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=123]>;
Mon Oct 26 17:43:07: Started 2 Task(s) on Host(s) <2*cmp01>, Allocated 2 Slot(s) on Host(s) <2*cmp01>, Execution Home </home/alice>, Execution CWD </home/alice>;
Mon Oct 26 17:46:17: Resource usage collected. The CPU time used is 13065 seconds. IDLE_FACTOR(cputime/runtime):   0.00; MEM: 2 Mbytes; SWAP: 238 Mbytes; NTHREAD: 4; PGID: 10643; PIDs: 10643 10644 10646;

 MEMORY USAGE:
 MAX MEM: 2 Mbytes;  AVG MEM: 2 Mbytes
"""

BJOBUS_UF_ARRAY = """Job <5001[1]>, Job Name <regression_top>, User <alice>, Project <demo>, Status <RUN>, Queue <normal>, Command <make run>, Share group charged </alice>
Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=123]>;
Mon Oct 26 17:43:07: Started 2 Task(s) on Host(s) <2*cmp01>, Allocated 2 Slot(s) on Host(s) <2*cmp01>, Execution Home </home/alice>, Execution CWD </home/alice>;

Job <5001[2]>, Job Name <regression_top>, User <alice>, Project <demo>, Status <RUN>, Queue <normal>, Command <make run>, Share group charged </alice>
Mon Oct 26 17:43:08: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=123]>;
Mon Oct 26 17:43:08: Started 2 Task(s) on Host(s) <2*cmp01>, Allocated 2 Slot(s) on Host(s) <2*cmp01>, Execution Home </home/alice>, Execution CWD </home/alice>;
"""

BJOBUS_UF_OPENLAVA = """Job <305>, User <alice>, Project <default>, Status <RUN>, Queue <normal>, Interactive pseudo-terminal shell mode, Command <sleep 1000>, Job Description <this is a test>
Sun Mar 23 10:08:18: Submitted from host <cmp01>, CWD <$HOME>, 2 Processors Requested, Requested Resources <rusage[mem=123]>;
Sun Mar 23 10:08:22: Started on 2 Hosts/Processors <cmp01> <cmp01>;
Sun Mar 23 10:08:36: Resource usage collected. MEM: 3 Mbytes; SWAP: 247 Mbytes; PGID: 23518; PIDs: 23518 ; PGID: 23523; PIDs: 23523 23524;

 MEMORY USAGE:
 MAX MEM: N/A MBytes;  AVG MEM: N/A MBytes
"""

LSLOAD = """HOST_NAME               status  r15s   r1m  r15m   ut    pg    ls    it   tmp    swp   mem
cmp01                 ok      0.7    0.3  0.2    5%    0.0   1     0    7391_m  1.9_g  931_m
cmp02                 ok      0.1    0.1  0.1    1%    0.0   0     0    7000_m  1.0_g  800_m
"""

LSHOSTS = """HOST_NAME type model cpuf ncpus maxmem maxswp server
cmp01 X86_64 Intel 100.0 8 16G 32G Yes
cmp02 X86_64 Intel 100.0 8 16G 32G Yes
"""

BMGROUP = """GROUP_NAME    HOSTS                     GROUP_ADMIN
pd           cmp01 cmp02                ( - )
"""

BJOBUS_UF_FAIL = """Job <201>, Job Name <oom_case>, User <alice>, Project <demo>, Status <EXIT>, Queue <normal>, Command <make run>, Share group charged </alice>
Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=1000]>;
Mon Oct 26 17:43:07: Started 2 Task(s) on Host(s) <2*cmp01>, Allocated 2 Slot(s) on Host(s) <2*cmp01>, Execution Home </home/alice>, Execution CWD </home/alice>;
Mon Oct 26 20:00:00: Exited with exit code 2. The CPU time used is 90000.0 seconds.
Mon Oct 26 20:00:00: TERM_MEMLIMIT: job killed after reaching LSF memory usage limit.

 MEMORY USAGE:
 MAX MEM: 1000 Mbytes;  AVG MEM: 900 Mbytes

 RUNLIMIT
 1440.0 min of cmp01
"""

BJOBUS_UF_PEND = """Job <202>, Job Name <pend_case>, User <bob>, Project <demo>, Status <PEND>, Queue <normal>, Command <make run>, Share group charged </bob>
Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=123]>;

 PENDING REASONS:
 Not enough slots currently available
"""

BJOBUS_UF_PEND_MISSING_QUEUE = """Job <204>, Job Name <pend_missing_queue>, User <bob>, Project <demo>, Status <PEND>, Queue <missing_queue>, Command <make run>, Share group charged </bob>
Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=123]>;

 PENDING REASONS:
 Queue is not open
"""

BJOBUS_UF_SLOW = """Job <203>, Job Name <slow_case>, User <carol>, Project <demo>, Status <RUN>, Queue <normal>, Command <make run>, Share group charged </carol>
Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1] rusage[mem=123]>;
Mon Oct 26 17:43:07: Started 2 Task(s) on Host(s) <2*cmp01>, Allocated 2 Slot(s) on Host(s) <2*cmp01>, Execution Home </home/carol>, Execution CWD </home/carol>;
Mon Oct 26 17:46:17: Resource usage collected. The CPU time used is 13065 seconds. IDLE_FACTOR(cputime/runtime):   0.00; MEM: 2 Mbytes; SWAP: 238 Mbytes; NTHREAD: 4; PGID: 10643; PIDs: 10643 10644 10646;
"""

BADMIN = """LSF_UNIT_FOR_LIMITS=MB
"""

BHIST = """Job <101>, Job Name <regression_top>, User <alice>, Project <demo>, Queue <normal>, Command <make run>, Share group charged </alice>
Mon Oct 26 17:43:07: Submitted from host <cmp01>, CWD <$HOME>, 2 Task(s), Requested Resources <span[hosts=1]>;
Mon Oct 26 17:43:07: Dispatched 2 Task(s) on Host(s) <2*cmp01>, Allocated 2 Slot(s) on Host(s) <2*cmp01>;
Mon Oct 26 17:46:17: Done successfully. The CPU time used is 13065 seconds.

 MEMORY USAGE:
 MAX MEM: 2 Mbytes;  AVG MEM: 2 Mbytes
"""

LMSTAT = """License server status: 27000@lic1
    License file(s) on lic1: /opt/lic/lic1.dat:
    lic1: license server UP (MASTER) v11.19

Vendor daemon status (on lic1):
   snpslmd: UP v11.19

Users of PrimeTime:  (Total of 10 licenses issued;  Total of 1 license in use)
    alice cmp01 dev01 (v2023.03) (lic1/27000 123), start Mon 10/27 10:00
"""

BPEEK = "hello from job 101\n"


def write_executable(path, content):
    """Write a small shell script and make it executable."""

    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(content)

    os.chmod(path, 0o755)


def make_fake_bin(bin_dir, scheduler='lsf'):
    """Create fake scheduler/FlexNet commands returning deterministic fixtures.

    scheduler selects the `lsid` output: lsf (default), volclava or openlava.
    """

    os.makedirs(bin_dir, exist_ok=True)

    outputs = {
        'lsid': LSID_FIXTURES.get(scheduler, LSID),
        'busers': BUSERS,
        'lsload': LSLOAD,
        'lshosts': LSHOSTS,
        'bmgroup': BMGROUP,
        'bpeek': BPEEK,
        'bhosts': BHOSTS_W,
        'bqueues': BQUEUES_W,
        'bhist': BHIST,
        'badmin': BADMIN,
        'lmstat': LMSTAT,
    }

    for name, text in outputs.items():
        script = '#!/bin/bash\ncat <<\'EOF\'\n' + text + 'EOF\n'
        write_executable(os.path.join(bin_dir, name), script)

    # bhosts -l / bqueues -l need different fixtures.
    write_executable(os.path.join(bin_dir, 'bhosts'), '''#!/bin/bash
if [[ "$*" == *"-l"* ]]; then
cat <<'EOF'
''' + BHOSTS_L + '''EOF
else
cat <<'EOF'
''' + BHOSTS_W + '''EOF
fi
''')

    write_executable(os.path.join(bin_dir, 'bqueues'), '''#!/bin/bash
if [[ "$*" == *"-l"* ]]; then
cat <<'EOF'
''' + BQUEUES_L + '''EOF
else
cat <<'EOF'
''' + BQUEUES_W + '''EOF
fi
''')

    # bjobs -UF detail output for the live `job`/`--diagnose` commands,
    # wide output otherwise. OpenLava's -UF format differs (job 305), so the
    # per-job diagnose fixtures are only wired into the LSF/volclava branch.
    bjobs_uf = BJOBUS_UF_OPENLAVA if scheduler == 'openlava' else BJOBUS_UF_LSF

    if scheduler == 'openlava':
        bjobs_uf_branch = '''cat <<'EOF'
''' + bjobs_uf + '''EOF
'''
    else:
        bjobs_uf_branch = '''case "$*" in
*201*) cat <<'EOF'
''' + BJOBUS_UF_FAIL + '''EOF
;;
*202*) cat <<'EOF'
''' + BJOBUS_UF_PEND + '''EOF
;;
*204*) cat <<'EOF'
''' + BJOBUS_UF_PEND_MISSING_QUEUE + '''EOF
;;
*5001*) cat <<'EOF'
''' + BJOBUS_UF_ARRAY + '''EOF
;;
*203*) cat <<'EOF'
''' + BJOBUS_UF_SLOW + '''EOF
;;
*) cat <<'EOF'
''' + bjobs_uf + '''EOF
;;
esac
'''

    write_executable(os.path.join(bin_dir, 'bjobs'), '''#!/bin/bash
if [[ "$*" == *"-UF"* ]]; then
''' + bjobs_uf_branch + '''else
cat <<'EOF'
''' + BJOBUS_W + '''EOF
fi
''')


def make_install_tree(root, scheduler='lsf'):
    """Build a temporary install tree usable by bmonitor_cli.

    Returns (install_dir, fake_bin_dir, db_dir).
    """

    install_dir = os.path.join(root, 'install')
    config_dir = os.path.join(install_dir, 'config')
    fake_bin = os.path.join(root, 'fakebin')
    db_dir = os.path.join(install_dir, 'db', 'lsf')
    os.makedirs(config_dir, exist_ok=True)
    os.makedirs(os.path.join(config_dir, 'lsf'), exist_ok=True)
    os.makedirs(os.path.join(config_dir, 'license'), exist_ok=True)
    os.makedirs(db_dir, exist_ok=True)

    # The CLI imports common/* from the install path.
    os.symlink(os.path.join(REPO_ROOT, 'common'), os.path.join(install_dir, 'common'))

    configs = {
        'config.py': f'db_path = "{os.path.join(install_dir, "db")}"\n',
        'config_lsf.py': 'db_path = ""\ncleanup_expire_days = {}\n',
        'config_license.py': ('db_path = ""\nlicense_administrators = "ALL"\n'
                              'lmstat_path = "lmstat"\nlmstat_bsub_command = ""\n'),
        'config_run.py': 'db_path = ""\nparallel_timeout = 20\nmax_parallel = 32\n',
        'config_ai.py': 'db_path = ""\nai_api_base_url = ""\nai_api_key = ""\n',
    }

    for name, text in configs.items():
        with open(os.path.join(config_dir, name), 'w', encoding='utf-8') as handle:
            handle.write(text)

    for name in ('exit_code.yaml', 'term_signal.yaml'):
        source = os.path.join(REPO_ROOT, 'config', 'lsf', name)
        target = os.path.join(config_dir, 'lsf', name)

        if os.path.isfile(source):
            with open(source, encoding='utf-8') as source_handle:
                with open(target, 'w', encoding='utf-8') as target_handle:
                    target_handle.write(source_handle.read())

    make_fake_bin(fake_bin, scheduler=scheduler)

    return install_dir, fake_bin, db_dir


def cli_env(install_dir, fake_bin, home_dir=None):
    """Return an environment for running bmonitor_cli against the fixtures."""

    env = dict(os.environ)
    env['LSFMONITOR_INSTALL_PATH'] = install_dir
    env['PATH'] = fake_bin + os.pathsep + env.get('PATH', '')
    env['PYTHONPATH'] = install_dir + os.pathsep + env.get('PYTHONPATH', '')

    if home_dir:
        env['HOME'] = home_dir

    env.pop('LM_LICENSE_FILE', None)

    return env


def repo_path(*parts):
    """Return a path inside the repository."""

    return os.path.join(REPO_ROOT, *parts)
