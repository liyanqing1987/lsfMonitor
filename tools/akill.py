# -*- coding: utf-8 -*-
################################
# File Name   : akill.py
# Author      : liyanqing.1987
# Created On  : 2026-09-02
# Description : Batch bkill helper: select jobs by id / name / user / host /
#               queue, with '*' as the only wildcard. All conditions share
#               one intersection path over the bjobs result: a single
#               condition kills only the current user's matching jobs; to
#               kill another user's jobs pass that user explicitly with -u.
################################

import os
import re
import sys
import getpass
import argparse

sys.path.insert(0, str(os.environ['LSFMONITOR_INSTALL_PATH']))
from common import common
from common import common_lsf

os.environ['PYTHONUNBUFFERED'] = '1'


def jobid_match_pattern(jobid):
    """Return the regex matching bjobs keys for one user-supplied jobid.

    Array ids: '101[3]' matches exactly that element (bkill 101[3] kills one
    element); a plain base id '101' matches the base row and every element of
    that array (bkill 101 kills the whole array) and never any other base id.
    """
    match = re.fullmatch(r'(\d+)(\[\d+\])?', str(jobid))

    if not match:
        return None

    if match.group(2):
        return '^' + re.escape(match.group(1) + match.group(2)) + '$'

    return '^' + re.escape(match.group(1)) + r'(\[\d+\])?$'


def read_args():
    """
    Read in arguments.
    """
    parser = argparse.ArgumentParser(
        description="""
akill — LSF 作业批量删除工具

按 jobid/job_name/command/submit_time/execute_host/queue/user 等条件批量删除当前用户的 LSF 作业，
支持模糊匹配和 jobid 范围（如 "10200-10450"）；多条件取交集。
要删除其他用户的作业，必须显式用 -u 指定该用户。
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument('-j', '--jobid',
                        nargs='+',
                        default=[],
                        help='按 jobid 删除作业，支持模糊匹配，也支持 jobid 范围如 "10200-10450"')
    parser.add_argument('-J', '--job_name',
                        nargs='+',
                        default=[],
                        help='按 job_name 删除作业，支持 * 通配；不含 * 时精确匹配')
    parser.add_argument('-c', '--command',
                        nargs='+',
                        default=[],
                        help='按 command 删除作业，支持 * 通配；不含 * 时精确匹配')
    parser.add_argument('-s', '--submit_time',
                        nargs='+',
                        default=[],
                        help='按 submit_time 删除作业，支持模糊匹配')
    parser.add_argument('-m', '--execute_host',
                        nargs='+',
                        default=[],
                        help='按执行主机删除当前用户的作业')
    parser.add_argument('-q', '--queue',
                        nargs='+',
                        default=[],
                        help='按队列删除当前用户的作业')
    parser.add_argument('-u', '--user',
                        nargs='+',
                        default=[],
                        help='按用户删除作业（删他人作业必须显式指定）')

    args = parser.parse_args()

    return args.jobid, args.job_name, args.command, args.submit_time, args.execute_host, args.queue, args.user


class AutoKill():
    def __init__(self, jobid_list, job_name_list, command_list, submit_time_list, execute_host_list, queue_list, user_list):
        self.jobid_list = jobid_list
        self.job_name_list = job_name_list
        self.command_list = command_list
        self.submit_time_list = submit_time_list
        self.execute_host_list = execute_host_list
        self.queue_list = queue_list
        self.user_list = user_list

    def parse_jobid_range(self, start_jobid, end_jobid):
        """
        Get jobid list based on start_jobid ~ end_jobid.
        """
        if start_jobid >= end_jobid:
            common.bprint(f'Start jobid "{start_jobid}" must be smaller than end jobid "{end_jobid}".', level='Error')
            sys.exit(1)
        else:
            jobid_list = []

            for jobid in range(start_jobid, end_jobid + 1):
                jobid_list.append(str(jobid))

            return jobid_list

    def get_real_jobid_list(self):
        orig_jobid_list = list(self.jobid_list)
        self.jobid_list = []

        for jobid in orig_jobid_list:
            if re.fullmatch(r'\d+(\[\d+\])?', jobid):
                # Plain ids and array-element ids ('101[3]'); the bjobs keys
                # carry the array index, so both forms must be accepted
                self.jobid_list.append(jobid)
            elif re.search(r'\*', jobid):
                # Keep the raw pattern with '*'; conversion to '.*' happens once
                # in _jobid_pattern to avoid double-conversion (123* -> 123.* -> 123..*)
                self.jobid_list.append(jobid)
            elif my_match := re.match(r'^(\d+)-(\d+)$', jobid):
                start_jobid = int(my_match.group(1))
                end_jobid = int(my_match.group(2))
                jobid_range_list = self.parse_jobid_range(start_jobid, end_jobid)
                self.jobid_list.extend(jobid_range_list)
            else:
                common.bprint(f'"{jobid}": Invalid jobid format.', level='Error')
                sys.exit(1)

    def run_command(self, command):
        common.bprint('* ' + str(command))

        (return_code, stdout, stderr) = common.run_command(command)

        for line in str(stdout, 'utf-8').split('\n'):
            if line:
                common.bprint('  ' + str(line))

        for line in str(stderr, 'utf-8').split('\n'):
            if line:
                common.bprint('  ' + str(line))

        return return_code

    @staticmethod
    def _jobid_pattern(jobid):
        """Return the match pattern for one jobid, or None when invalid."""

        if re.search(r'\*', jobid):
            # Glob semantics with '*' as the only wildcard: escape everything
            # else first so array ids ('101[*' = every element of array 101)
            # don't break the regex
            return '^' + re.escape(jobid).replace(r'\*', '.*') + '$'

        return jobid_match_pattern(jobid)

    def _job_matches_all(self, job, job_dic, expected_users=None):
        """Return True only when the job satisfies every supplied condition.

        expected_users: the user set bjobs was queried with (current user when
        -u is absent). Checked as a second line of defense so a malformed
        bjobs answer can never leak another user's job into the kill list.
        """
        if expected_users is not None and str(job_dic.get('user') or '') not in expected_users:
            return False

        if self.jobid_list:
            matched = False

            for jobid in self.jobid_list:
                pattern = self._jobid_pattern(jobid)

                if pattern and re.match(pattern, str(job)):
                    matched = True
                    break

            if not matched:
                return False

        if self.job_name_list:
            if not any(re.fullmatch(re.escape(name).replace(r'\*', '.*'), job_dic.get('job_name') or '') for name in self.job_name_list):
                return False

        if self.command_list:
            if not any(re.fullmatch(re.escape(command).replace(r'\*', '.*'), job_dic.get('command') or '') for command in self.command_list):
                return False

        if self.submit_time_list:
            if not any(re.search(re.escape(submit_time).replace(r'\*', '.*'), job_dic.get('submitted_time') or '') for submit_time in self.submit_time_list):
                return False

        if self.execute_host_list:
            started_hosts = common_lsf.get_exec_host_list(job_dic.get('started_on'))

            if not any(host in started_hosts for host in self.execute_host_list):
                return False

        if self.queue_list:
            if str(job_dic.get('queue') or '') not in self.queue_list:
                return False

        if self.user_list:
            if str(job_dic.get('user') or '') not in self.user_list:
                return False

        return True

    def run(self):
        # Normalize -j once so every condition below shares the same jobid
        # semantics
        if self.jobid_list:
            self.get_real_jobid_list()

        condition_names = ('jobid_list', 'job_name_list', 'command_list', 'submit_time_list',
                           'execute_host_list', 'queue_list', 'user_list')
        active = [name for name in condition_names if getattr(self, name)]

        if not active:
            return

        # All conditions share one intersection path over the bjobs result:
        # a "bkill <condition> 0" would hand the match-all placeholder "0" to
        # bkill and kill every user's job in that queue/host. To kill another
        # user's jobs, pass that user explicitly with -u (then bjobs is run
        # with -u for that user).
        current_user = getpass.getuser()
        users = ','.join(self.user_list) if self.user_list else current_user

        if not re.fullmatch(r'[A-Za-z0-9_,.\-]+', users):
            common.bprint(f'Invalid user list: {users}', level='Error')
            sys.exit(1)

        command = 'bjobs -u ' + users + ' -r -p -UF'
        jobs_dic = common_lsf.get_bjobs_uf_info(command=command)
        expected_users = set(users.split(','))

        for (job, job_dic) in jobs_dic.items():
            if self._job_matches_all(job, job_dic, expected_users):
                self.run_command('bkill ' + str(job))


################
# Main Process #
################
def main():
    (jobid_list, job_name_list, command_list, submit_time_list, execute_host_list, queue_list, user_lise) = read_args()
    my_auto_kill = AutoKill(jobid_list, job_name_list, command_list, submit_time_list, execute_host_list, queue_list, user_lise)
    my_auto_kill.run()


if __name__ == '__main__':
    main()
