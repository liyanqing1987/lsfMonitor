# -*- coding: utf-8 -*-
################################
# File Name   : common_license.py
# Author      : liyanqing.1987
# Created On  : 2026-09-02
# Description : Parse lmstat output into the license dictionary (servers,
#               vendor daemons, features, usage)
################################

import os
import re
import shlex
import socket
import sys
import time
import datetime
from concurrent.futures import ProcessPoolExecutor, as_completed

if 'LSFMONITOR_INSTALL_PATH' in os.environ:
    sys.path.append(str(os.environ['LSFMONITOR_INSTALL_PATH']))

from common import common

os.environ['PYTHONUNBUFFERED'] = '1'

LICENSE_FILE_NAME = 'LM_LICENSE_FILE'
_SAFE_CLUSTER_PATTERN = re.compile(r'^[A-Za-z0-9_.-]+$')


def get_license_file_candidates(install_path='', cluster=''):
    """Return LM_LICENSE_FILE paths, cluster-specific first."""
    if not install_path:
        install_path = os.environ.get('LSFMONITOR_INSTALL_PATH', '')

    config_dir = os.path.join(install_path, 'config', 'license')
    candidates = []

    if cluster and _SAFE_CLUSTER_PATTERN.match(str(cluster)):
        candidates.append(os.path.join(config_dir, f'{LICENSE_FILE_NAME}_{cluster}'))

    candidates.append(os.path.join(config_dir, LICENSE_FILE_NAME))

    return candidates


def read_license_file(file_path):
    """Return non-empty, non-comment lines from an LM_LICENSE_FILE."""
    servers = []

    if not file_path or not os.path.exists(file_path):
        return servers

    try:
        # License files are hand-maintained; tolerate non-UTF-8 bytes (e.g. a
        # GBK comment) instead of failing the whole license load
        with open(file_path, 'r', errors='ignore') as handle:
            for line in handle:
                line = line.strip()

                if line and not line.startswith('#'):
                    servers.append(line)
    except OSError as error:
        common.bprint(f'Failed to read "{file_path}": {error}', level='Warning')

    return servers


def _find_license_servers(install_path='', cluster=''):
    """Return (file_path, servers) for the first candidate with entries."""
    for file_path in get_license_file_candidates(install_path, cluster):
        servers = read_license_file(file_path)

        if servers:
            return file_path, servers

    return '', []


def resolve_license_file(install_path='', cluster=''):
    """Return the first candidate that yields server entries, else ''."""
    (file_path, _servers) = _find_license_servers(install_path, cluster)

    return file_path


def apply_license_file(install_path='', cluster=''):
    """Point LM_LICENSE_FILE at the best platform file.

    Returns the file used. '' means no platform file had servers, so the
    shell's LM_LICENSE_FILE is left untouched.
    """
    (file_path, servers) = _find_license_servers(install_path, cluster)

    if file_path:
        os.environ['LM_LICENSE_FILE'] = ':'.join(servers)

    return file_path


LICENSE_SERVER_PATTERN = re.compile(r'^\d+@[A-Za-z0-9._-]+$')
LICENSE_SERVER_TOKEN = re.compile(r'\d+@[A-Za-z0-9._-]+')


def valid_license_server(value):
    """True when a license server token is a plain port@host string."""

    return bool(LICENSE_SERVER_PATTERN.match(str(value or '').strip()))


def _port_ip(server):
    """Return (port, ip) for a port@host entry, or None if it cannot resolve.

    Two hostnames sharing an IP on the same port are the same lmgrd.
    """

    value = str(server or '')

    if not valid_license_server(value):
        return None

    (port, host) = value.split('@', 1)

    try:
        ip = socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0]
    except (socket.gaierror, OSError, UnicodeError) as error:
        common.bprint(f'Cannot resolve "{host}" for "{value}": {error}. Alias dedupe is skipped for it.', level='Debug')
        return None

    return (port, ip)


def extract_license_servers(text):
    """Split a module/env line into single port@host tokens.

    Module files commonly write colon-separated lists
    ('27020@ic-lic7:27020@ic-lic9'); the token regex stops at ':' so every
    server is validated individually instead of dropping the whole list.
    """

    return LICENSE_SERVER_TOKEN.findall(str(text or ''))


class GetLicenseInfo():
    """
    Get license information with tool "lmstat".
    Save it into a dictionary and return.
    """
    def __init__(self, specified_servers=None, specified_feature='', lmstat_path='lmstat', bsub_command='bsub -q normal -Is'):
        if specified_servers is None:
            specified_servers = []

        self.specified_feature = specified_feature
        self.lmstat_path = lmstat_path
        self.bsub_command = bsub_command
        self.specified_servers = specified_servers

        if specified_servers:
            server_list = os.environ.get('LM_LICENSE_FILE', '').split(':')

            for specified_server in specified_servers:
                if specified_server not in server_list:
                    server_list.append(specified_server)

            os.environ['LM_LICENSE_FILE'] = ':'.join(server_list)

    def get_lmstat_command(self, specified_server=''):
        """
        Get reasonable lmstat command, it is used to get license usage information.
        """
        lmstat_command = str(self.lmstat_path) + ' -a -i'

        if specified_server and valid_license_server(specified_server):
            lmstat_command = str(lmstat_command) + ' -c ' + shlex.quote(str(specified_server))

        if self.specified_feature:
            lmstat_command = str(lmstat_command) + ' ' + shlex.quote(str(self.specified_feature))

        if self.bsub_command:
            lmstat_command = str(self.bsub_command) + ' "' + str(lmstat_command) + '"'
        elif 'lmstat_bsub_command' in os.environ:
            lmstat_command = str(os.environ['lmstat_bsub_command']) + ' "' + str(lmstat_command) + '"'

        return lmstat_command

    def get_license_info(self):
        """
        Get EDA liecnse feature usage and expires information on license_dic.
        license_dic format is like below:
        license_dic = {license_server: {
                                        'license_files': '',
                                        'license_server_status': 'UNKNOWN',
                                        'license_server_version': '',
                                        'vendor_daemon': { vendor_daemon: {'vendor_daemon_status': 'UP',
                                                                           'vendor_daemon_version': '',
                                                                           'feature': {feature: {'issued': '0',
                                                                                                 'in_use': '0',
                                                                                                 'in_use_info_string': [],
                                                                                                 'in_use_info': [],
                                                                                                },
                                                                                      },
                                                                           'expires': {feature: [{'version': '',
                                                                                                  'license': '',
                                                                                                  'vendor': '',
                                                                                                  'expires': '',
                                                                                                },]
                                                                                      },
                                                                          },
                                                         },
                                       },
                      }
        """
        # Get lmstat output message
        if 'LM_LICENSE_FILE' in os.environ:
            stdout_list = []
            lm_license_file_list = os.environ.get('LM_LICENSE_FILE', '').split(':')

            # Each server is an independent "bsub ... -Is lmstat" call. Keep
            # the burst bounded at 16: raising it further did not help in
            # testing because 1-2 slow servers set the tail latency
            executor = ProcessPoolExecutor(max_workers=min(len(lm_license_file_list), 16))
            job_list = []

            try:
                for lm_license_file in lm_license_file_list:
                    if lm_license_file:
                        lmstat_command = self.get_lmstat_command(specified_server=lm_license_file)
                        job_list.append(executor.submit(common.run_command, lmstat_command, timeout=120))

                # Each lmstat job already carries its own 120s timeout (above), so
                # do NOT impose a global as_completed timeout: with a bounded
                # worker pool and N servers, a 150s total cap would abandon every future that
                # had not yet been iterated — silently dropping the majority of
                # servers' results (with a systematic bias toward the fastest
                # respondents). Iterate without a total deadline so each server's
                # output is collected once its own per-job timeout fires.
                try:
                    for job in as_completed(job_list):
                        try:
                            (return_code, stdout, stderr) = job.result()

                            if isinstance(stdout, bytes):
                                stdout_list.extend(stdout.decode('utf-8', errors='replace').split('\n'))
                        except Exception as error:
                            common.bprint(f'lmstat job failed: {error}', level='Warning')
                except Exception as error:
                    common.bprint(f'lmstat result collection failed: {error}', level='Warning')
            finally:
                # Each lmstat carries its own 120s timeout, so do not block the
                # caller on a stuck worker while shutting the pool down
                executor.shutdown(wait=False, cancel_futures=True)
        else:
            lmstat_command = self.get_lmstat_command()
            (return_code, stdout, stderr) = common.run_command(lmstat_command, timeout=120)
            stdout_list = stdout.decode('utf-8', errors='replace').split('\n')

        # Parse lmstat output message
        license_dic = {}
        license_server = ''
        vendor_daemon = ''
        feature = ''
        expires_mark = False
        vendor_daemon_status_mark = False
        dropped_expires = {}

        license_compile_dic = {'empty_line': re.compile(r'^\s*$'),
                               'license_server_status': re.compile(r'^\s*License server status: (\S+)\s*$'),
                               'license_files': re.compile(r'^\s*License file\(s\) on (\S+): (\S+):\s*$'),
                               # lmgrd status line: "<host>: license server UP|DOWN",
                               # optionally followed by "(MASTER)" and a version.
                               # The old form required a middle token, so the common
                               # "UP v11.19" / "DOWN v11.19" lines never matched and
                               # the server status silently stayed UNKNOWN.
                               'license_server': re.compile(r'^\s*(\S+): license server (\S+)(?:\s+\(MASTER\))?(?:\s+(\S+))?\s*$'),
                               'vendor_daemon_status': re.compile(r'^\s*Vendor daemon status \(on (.+)\):\s*$'),
                               'vendor_daemon_up': re.compile(r'^\s*(\S+): UP (\S+)\s*$'),
                               'vendor_daemon_down': re.compile(r'^\s*(\S+): (The desired vendor daemon is down|Cannot read data from license server system)\..*$'),
                               'users_of_feature': re.compile(r'^Users of (\S+):  \(Total of ([0-9]+) license(s?) issued;  Total of ([0-9]+) license(s?) in use\)\s*$'),
                               'users_of_feature_uncounted': re.compile(r'^Users of (\S+):  \(Uncounted,.*\)\s*$'),
                               'in_use_info': re.compile(r'^\s*(\S+)\s+(\S+)\s+(\S+)?\s*(.+)?\s*\((\S+)\)\s+\((\S+)\s+(\d+)\), start (.+?)(,\s+(\d+)\s+licenses)?(\s*\(linger:.+\))?\s*$'),
                               'reservation': re.compile(r'^\s*(\d+)\s+RESERVATION(s)? for (\S+)\s+(\S+)\s+\((\S+)(\s+(\d+))?\)\s*$'),
                               'feature_expires': re.compile(r'^Feature .* Expires\s*$'),
                               'expire_info': re.compile(r'^(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(permanent\(no expiration date\)|[0-9]{1,2}-[a-zA-Z]{3}-[0-9]{4})\s*$')}

        for line in stdout_list:
            line = line.strip()

            if license_compile_dic['empty_line'].match(line):
                continue
            elif expires_mark and license_compile_dic['expire_info'].match(line):
                my_match = license_compile_dic['expire_info'].match(line)
                feature = my_match.group(1)
                expire_dic = {'version': my_match.group(2),
                              'license': my_match.group(3),
                              'vendor': my_match.group(4),
                              'expires': my_match.group(5)}

                # The expire_info line itself carries the vendor daemon name
                # (group(4) -> expire_dic['vendor']). Use it to place the record
                # on exactly that vendor, instead of iterating every vendor on
                # the server and appending to each one that happens to carry the
                # same feature name (which duplicated expires and mislabeled the
                # vendor when two vendor daemons share a feature name). This does
                # not depend on the `vendor_daemon` cursor variable, so it is
                # correct regardless of whether lmstat prints the expires section
                # per-vendor or as one global block.
                expire_vendor = expire_dic['vendor']
                server_vendor_daemon_dic = license_dic[license_server]['vendor_daemon']

                if expire_vendor in server_vendor_daemon_dic:
                    server_vendor_daemon_dic[expire_vendor]['expires'].setdefault(feature, [])
                    server_vendor_daemon_dic[expire_vendor]['expires'][feature].append(expire_dic)
                else:
                    # The vendor daemon is not in the status section. This happens
                    # when the daemon is fully down: lmstat -a -i still lists its
                    # feature expires (sourced from the license file), but the
                    # "Vendor daemon status" block only names the daemons it could
                    # probe. Drop the record but count it so we can warn once per
                    # (server, vendor) instead of silently losing expiry data at
                    # the exact moment a renewal alert matters most.
                    dropped_expires.setdefault((license_server, expire_vendor), 0)
                    dropped_expires[(license_server, expire_vendor)] += 1
            elif license_compile_dic['users_of_feature'].match(line):
                my_match = license_compile_dic['users_of_feature'].match(line)
                feature = my_match.group(1)
                issued_num = my_match.group(2)
                in_use_num = my_match.group(4)

                license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].setdefault(feature, {'issued': issued_num,
                                                                                                            'in_use': in_use_num,
                                                                                                            'in_use_info_string': [],
                                                                                                            'in_use_info': []})
            elif license_compile_dic['users_of_feature_uncounted'].match(line):
                my_match = license_compile_dic['users_of_feature_uncounted'].match(line)
                feature = my_match.group(1)
                issued_num = 'Uncounted'
                in_use_num = '0'

                license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].setdefault(feature, {'issued': issued_num,
                                                                                                            'in_use': in_use_num,
                                                                                                            'in_use_info_string': [],
                                                                                                            'in_use_info': []})
            elif license_compile_dic['in_use_info'].match(line):
                my_match = license_compile_dic['in_use_info'].match(line)
                usage_dic = {'user': my_match.group(1),
                             'execute_host': my_match.group(2),
                             'submit_host': 'N/A',
                             'version': my_match.group(5),
                             'license_server': my_match.group(6),
                             'start_time': my_match.group(8),
                             'license_num': '1'}

                # Update submit_host
                display_setting = my_match.group(3)

                if display_setting:
                    if re.match(r'^(.+):.+$', display_setting):
                        display_match = re.match(r'^(.+):.+$', display_setting)
                        usage_dic['submit_host'] = display_match.group(1)

                # Update start_time
                if re.match(r'^(.+?)\s*\(.*\)\s*$', usage_dic['start_time']):
                    start_time_match = re.match(r'^(.+?)\s*\(.*\)\s*$', usage_dic['start_time'])
                    usage_dic['start_time'] = start_time_match.group(1)

                # Update license_num
                if my_match.group(9):
                    usage_dic['license_num'] = my_match.group(10)

                license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info_string'].append(line.strip())
                license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info'].append(usage_dic)

                # Update in_use num with "Uncounted" issued num
                if license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['issued'] == 'Uncounted':
                    license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use'] = str(int(license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use']) + int(usage_dic['license_num']))
            elif license_compile_dic['reservation'].match(line):
                my_match = license_compile_dic['reservation'].match(line)
                reservation_type = my_match.group(3)
                user = 'N/A'
                execute_host = 'N/A'

                if (reservation_type == 'USER') or (reservation_type == 'GROUP'):
                    user = my_match.group(4)
                elif (reservation_type == 'HOST') or (reservation_type == 'HOST_GROUP'):
                    execute_host = my_match.group(4)

                usage_dic = {'user': user,
                             'execute_host': execute_host,
                             'submit_host': 'N/A',
                             'version': 'N/A',
                             'license_server': my_match.group(5),
                             'start_time': 'RESERVATION',
                             'license_num': my_match.group(1)}

                license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info_string'].append(line.strip())
                license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info'].append(usage_dic)
            elif license_compile_dic['license_server_status'].match(line):
                my_match = license_compile_dic['license_server_status'].match(line)
                license_server = my_match.group(1)
                license_dic.setdefault(license_server, {'license_files': '',
                                                        'license_server_status': 'UNKNOWN',
                                                        'license_server_version': '',
                                                        'vendor_daemon': {}})
                expires_mark = False
                vendor_daemon_status_mark = False
                vendor_daemon = ''
            elif license_compile_dic['license_files'].match(line):
                my_match = license_compile_dic['license_files'].match(line)
                license_dic[license_server]['license_files'] = my_match.group(2)
            elif license_compile_dic['license_server'].match(line):
                # License server manager status line, e.g.
                # "<server>: license server UP v11.19"; group(2) is the status
                # (UP/DOWN/UNKNOWN), group(3) the server version
                my_match = license_compile_dic['license_server'].match(line)
                license_dic[license_server]['license_server_status'] = my_match.group(2)
                license_dic[license_server]['license_server_version'] = my_match.group(3) or ''
            elif license_compile_dic['vendor_daemon_status'].match(line):
                vendor_daemon_status_mark = True
            elif vendor_daemon_status_mark and license_compile_dic['vendor_daemon_up'].match(line):
                my_match = license_compile_dic['vendor_daemon_up'].match(line)
                vendor_daemon = my_match.group(1)
                license_dic[license_server]['vendor_daemon'].setdefault(vendor_daemon, {'vendor_daemon_status': 'UP',
                                                                                        'vendor_daemon_version': my_match.group(2),
                                                                                        'feature': {},
                                                                                        'expires': {}})
            elif license_compile_dic['feature_expires'].match(line):
                expires_mark = True

                if vendor_daemon:
                    license_dic[license_server]['vendor_daemon'][vendor_daemon].setdefault('expires', {})
            elif vendor_daemon_status_mark and license_compile_dic['vendor_daemon_down'].match(line):
                my_match = license_compile_dic['vendor_daemon_down'].match(line)
                down_vendor_daemon = my_match.group(1)
                license_dic[license_server]['vendor_daemon'].setdefault(down_vendor_daemon, {'vendor_daemon_status': 'DOWN',
                                                                                             'vendor_daemon_version': '',
                                                                                             'feature': {},
                                                                                             'expires': {}})

        for (server, vendor), count in dropped_expires.items():
            common.bprint(f'{count} expire record(s) of vendor "{vendor}" on "{server}" dropped: vendor daemon not in status section (daemon down?).', level='Warning')

        # A server whose lmstat ran but produced no "License server status:"
        # section (lmgrd down / unreachable) vanishes from license_dic with
        # no other trace — its features read as nonexistent everywhere. Keep
        # it visible with a DOWN placeholder and a warning instead. Only
        # port@host entries qualify (same gate as get_lmstat_command's -c):
        # for host-only or path entries lmstat runs without -c and reports
        # every configured server, so a placeholder keyed on the raw entry
        # would never match and read as a permanent false DOWN.
        if 'LM_LICENSE_FILE' in os.environ:
            # A hostname alias (e.g. ic-lic02 -> ic-lic26 on the same IP)
            # makes lmgrd report its real name, so the configured alias never
            # matches a key. When another entry on that same port+IP already
            # answered, this alias is the same server and is simply skipped.
            up_port_ip = set()

            for key, info in license_dic.items():
                if info['license_server_status'] == 'UP':
                    port_ip = _port_ip(key)

                    if port_ip:
                        up_port_ip.add(port_ip)

            for lm_license_file in os.environ.get('LM_LICENSE_FILE', '').split(':'):
                if not lm_license_file or not valid_license_server(lm_license_file):
                    continue

                if lm_license_file in license_dic:
                    continue

                port_ip = _port_ip(lm_license_file)

                if port_ip and port_ip in up_port_ip:
                    continue

                license_dic[lm_license_file] = {'license_files': '',
                                                 'license_server_status': 'DOWN',
                                                 'license_server_version': '',
                                                 'vendor_daemon': {}}
                common.bprint(f'License server "{lm_license_file}" has no lmstat data (server down or unreachable).', level='Warning')

        return license_dic


def match_exact_or_fuzzy(keywords, items):
    """
    Match keywords against items with exact-preferred semantics.

    Thin wrapper around common.match_exact_or_fuzzy (kept here so existing
    common_license.match_exact_or_fuzzy callers keep working).
    """
    return common.match_exact_or_fuzzy(keywords, items)


class FilterLicenseDic():
    """
    Filter license_dic with server/vendor/feature/submit_host/execute_host/user/show_mode specification.
    Get a new license_dic.
    """
    def __init__(self):
        pass

    def filter_by_server(self, license_dic, server_list):
        """
        Filter license_dic with specified license_server(s).
        """
        new_license_dic = {}

        for license_server in license_dic.keys():
            if (license_server in server_list) or ('ALL' in server_list):
                new_license_dic.setdefault(license_server, license_dic[license_server])

        return new_license_dic

    def filter_by_vendor(self, license_dic, vendor_list):
        """
        Filter license_dic with specified vendor_daemon(s).
        """
        new_license_dic = {}

        for license_server in license_dic.keys():
            for vendor_daemon in license_dic[license_server]['vendor_daemon'].keys():
                if (vendor_daemon in vendor_list) or ('ALL' in vendor_list):
                    new_license_dic.setdefault(license_server, {'license_files': license_dic[license_server]['license_files'],
                                                                'license_server_status': license_dic[license_server]['license_server_status'],
                                                                'license_server_version': license_dic[license_server]['license_server_version'],
                                                                'vendor_daemon': {}})
                    new_license_dic[license_server]['vendor_daemon'].setdefault(vendor_daemon, license_dic[license_server]['vendor_daemon'][vendor_daemon])

        return new_license_dic

    def filter_by_feature(self, license_dic, feature_list):
        """
        Filter license_dic with specified feature(s).

        Each keyword is matched exact-preferred (exact match wins; fuzzy only
        when no exact match). 'ALL' means no filter.
        """
        if 'ALL' in feature_list:
            return license_dic

        # Collect all feature names, then match exact-preferred
        all_feature_list = []

        for license_server in license_dic.keys():
            for vendor_daemon in license_dic[license_server]['vendor_daemon'].keys():
                for feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].keys():
                    if feature not in all_feature_list:
                        all_feature_list.append(feature)

        filtered_feature_list = match_exact_or_fuzzy(feature_list, all_feature_list)

        # Filter by feature
        new_license_dic = {}

        if filtered_feature_list:
            for license_server in license_dic.keys():
                for vendor_daemon in license_dic[license_server]['vendor_daemon'].keys():
                    for feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].keys():
                        if feature in filtered_feature_list:
                            new_license_dic.setdefault(license_server, {'license_files': license_dic[license_server]['license_files'],
                                                                        'license_server_status': license_dic[license_server]['license_server_status'],
                                                                        'license_server_version': license_dic[license_server]['license_server_version'],
                                                                        'vendor_daemon': {}})
                            new_license_dic[license_server]['vendor_daemon'].setdefault(vendor_daemon, {'vendor_daemon_status': license_dic[license_server]['vendor_daemon'][vendor_daemon]['vendor_daemon_status'],
                                                                                                        'vendor_daemon_version': license_dic[license_server]['vendor_daemon'][vendor_daemon]['vendor_daemon_version'],
                                                                                                        'feature': {},
                                                                                                        'expires': {}})
                            new_license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].setdefault(feature, license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature])

                            if feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires']:
                                new_license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires'].setdefault(feature, license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires'][feature])

        return new_license_dic

    def filter_by_feature_usage_attribute(self, license_dic, feature_usage_attribute, feature_usage_attribute_value_list):
        """
        Filter license_dic with specified feature_usage_attribute (user/execute_host/submit_host/version/license_server/start_time/license_num).

        Each keyword is matched exact-preferred (exact match wins; fuzzy only
        when no exact match). 'ALL' means no filter.
        """
        if 'ALL' in feature_usage_attribute_value_list:
            return license_dic

        # Collect all values for this attribute, then match exact-preferred
        all_value_list = []

        for license_server in license_dic.keys():
            for vendor_daemon in license_dic[license_server]['vendor_daemon'].keys():
                for feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].keys():
                    for (i, usage_dic) in enumerate(license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info']):
                        if usage_dic[feature_usage_attribute] not in all_value_list:
                            all_value_list.append(usage_dic[feature_usage_attribute])

        filtered_feature_usage_attribute_value_list = match_exact_or_fuzzy(feature_usage_attribute_value_list, all_value_list)

        # Filter by usage attribute
        new_license_dic = {}

        if filtered_feature_usage_attribute_value_list:
            for license_server in license_dic.keys():
                for vendor_daemon in license_dic[license_server]['vendor_daemon'].keys():
                    for feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].keys():
                        for (i, usage_dic) in enumerate(license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info']):
                            if (usage_dic[feature_usage_attribute] in filtered_feature_usage_attribute_value_list) or ('ALL' in filtered_feature_usage_attribute_value_list):
                                new_license_dic.setdefault(license_server, {'license_files': license_dic[license_server]['license_files'],
                                                                            'license_server_status': license_dic[license_server]['license_server_status'],
                                                                            'license_server_version': license_dic[license_server]['license_server_version'],
                                                                            'vendor_daemon': {}})
                                new_license_dic[license_server]['vendor_daemon'].setdefault(vendor_daemon, {'vendor_daemon_status': license_dic[license_server]['vendor_daemon'][vendor_daemon]['vendor_daemon_status'],
                                                                                                            'vendor_daemon_version': license_dic[license_server]['vendor_daemon'][vendor_daemon]['vendor_daemon_version'],
                                                                                                            'feature': {},
                                                                                                            'expires': license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires']})
                                new_license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].setdefault(feature, {'issued': license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['issued'],
                                                                                                                                'in_use': license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use'],
                                                                                                                                'in_use_info_string': [],
                                                                                                                                'in_use_info': []})
                                new_license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info_string'].append(license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info_string'][i])
                                new_license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use_info'].append(usage_dic)

        return new_license_dic

    def filter_by_submit_host(self, license_dic, submit_host_list):
        """
        Filter license_dic with specified submit_host(s).
        """
        new_license_dic = self.filter_by_feature_usage_attribute(license_dic, 'submit_host', submit_host_list)
        return new_license_dic

    def filter_by_execute_host(self, license_dic, execute_host_list):
        """
        Filter license_dic with specified execute_host(s).
        """
        new_license_dic = self.filter_by_feature_usage_attribute(license_dic, 'execute_host', execute_host_list)
        return new_license_dic

    def filter_by_user(self, license_dic, user_list):
        """
        Filter license_dic with specified user(s).
        """
        new_license_dic = self.filter_by_feature_usage_attribute(license_dic, 'user', user_list)
        return new_license_dic

    def filter_show_mode_feature(self, license_dic, show_mode):
        """
        Filter license_dic with show_mode.

        show_mode can be a single mode string OR a list of mode strings (for
        multi-select combos). When it's a list, a record is kept if it matches
        ANY of the selected modes (OR semantics). Modes: "IN_USE/NOT_USED" or
        "Expired/Nearly_Expired/Unexpired". 'ALL' / empty means no filtering.
        """
        # Normalize to a list of modes; drop ALL / empties (they mean no filter)
        if isinstance(show_mode, str):
            mode_list = [show_mode]
        else:
            mode_list = list(show_mode)

        mode_list = [m for m in mode_list if m and m != 'ALL']

        if not mode_list:
            return license_dic

        new_license_dic = {}

        for license_server in license_dic.keys():
            for vendor_daemon in license_dic[license_server]['vendor_daemon'].keys():
                for feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].keys():
                    expire_dic_list = []

                    if any(m in ['IN_USE', 'NOT_USED'] for m in mode_list):
                        in_use = license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature]['in_use']

                        # Keep the feature's expires records only if the feature
                        # matches at least one selected IN_USE/NOT_USED mode
                        if (('IN_USE' in mode_list) and (in_use != '0')) or (('NOT_USED' in mode_list) and (in_use == '0')):
                            if feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires']:
                                for expire_dic in license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires'][feature]:
                                    expire_dic_list.append(expire_dic)
                        else:
                            continue
                    elif any(m in ['Expired', 'Nearly_Expired', 'Unexpired'] for m in mode_list):
                        if feature in license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires']:
                            for expire_dic in license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires'][feature]:
                                expire_mark = check_expire_date(expire_dic['expires'])

                                # OR semantics: keep if it matches any selected mode
                                keep = False

                                if ('Expired' in mode_list) and (expire_mark == -1):
                                    keep = True
                                elif ('Nearly_Expired' in mode_list) and (expire_mark != -1) and (expire_mark != 0):
                                    keep = True
                                elif ('Unexpired' in mode_list) and (expire_mark == 0):
                                    keep = True

                                if keep:
                                    expire_dic_list.append(expire_dic)

                        if not expire_dic_list:
                            continue

                    new_license_dic.setdefault(license_server, {'license_files': license_dic[license_server]['license_files'],
                                                                'license_server_status': license_dic[license_server]['license_server_status'],
                                                                'license_server_version': license_dic[license_server]['license_server_version'],
                                                                'vendor_daemon': {}})
                    new_license_dic[license_server]['vendor_daemon'].setdefault(vendor_daemon, {'vendor_daemon_status': license_dic[license_server]['vendor_daemon'][vendor_daemon]['vendor_daemon_status'],
                                                                                                'vendor_daemon_version': license_dic[license_server]['vendor_daemon'][vendor_daemon]['vendor_daemon_version'],
                                                                                                'feature': {},
                                                                                                'expires': {}})
                    new_license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'].setdefault(feature, license_dic[license_server]['vendor_daemon'][vendor_daemon]['feature'][feature])
                    new_license_dic[license_server]['vendor_daemon'][vendor_daemon]['expires'].setdefault(feature, expire_dic_list)

        return new_license_dic

    def run(self, license_dic, server_list=None, vendor_list=None, feature_list=None, submit_host_list=None, execute_host_list=None, user_list=None, show_mode: str | list = 'ALL'):
        """
        Main function for class FilterLicenseDic.
        """
        if server_list is None:
            server_list = []

        if vendor_list is None:
            vendor_list = []

        if feature_list is None:
            feature_list = []

        if submit_host_list is None:
            submit_host_list = []

        if execute_host_list is None:
            execute_host_list = []

        if user_list is None:
            user_list = []

        filtered_license_dic = license_dic

        if server_list:
            filtered_license_dic = self.filter_by_server(filtered_license_dic, server_list)

        if vendor_list:
            filtered_license_dic = self.filter_by_vendor(filtered_license_dic, vendor_list)

        if feature_list:
            filtered_license_dic = self.filter_by_feature(filtered_license_dic, feature_list)

        if submit_host_list:
            filtered_license_dic = self.filter_by_submit_host(filtered_license_dic, submit_host_list)

        if execute_host_list:
            filtered_license_dic = self.filter_by_execute_host(filtered_license_dic, execute_host_list)

        if user_list:
            filtered_license_dic = self.filter_by_user(filtered_license_dic, user_list)

        # show_mode may be a single string (legacy) or a list (multi-select)
        # Filter only when there's at least one non-ALL mode selected
        if isinstance(show_mode, str):
            do_filter = show_mode and show_mode != 'ALL'
        else:
            do_filter = any(m and m != 'ALL' for m in show_mode)

        if do_filter:
            filtered_license_dic = self.filter_show_mode_feature(filtered_license_dic, show_mode)

        return filtered_license_dic


_DATETIME_TYPE = datetime.datetime

ENGLISH_MONTHS = {name: index for index, name in enumerate(
    ('jan', 'feb', 'mar', 'apr', 'may', 'jun',
     'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), 1)}

START_TIME_PATTERN = re.compile(
    r'^(?:[A-Za-z]{3}\s+)?(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})$')

EXPIRES_DATE_PATTERN = re.compile(r'^(\d{1,2})-([A-Za-z]{3})-(\d{4})$')


def _strptime_epoch(year, month, day, hour=0, minute=0, second=0):
    """Build epoch seconds without depending on the process LC_TIME.

    Bound to a module-load alias so tests that patch ``common_license.datetime``
    still exercise a real constructor.
    """

    try:
        return time.mktime(_DATETIME_TYPE(year, month, day, hour, minute, second).timetuple())
    except ValueError:
        return None


def _expires_epoch(expire_date):
    """Parse a "%d-%b-%Y" expiry into epoch seconds, LC_TIME independent."""

    matched = EXPIRES_DATE_PATTERN.match(str(expire_date or '').strip())

    if not matched:
        common.bprint(f'Failed to parse expire_data "{expire_date}": not follow the time format "%d-%b-%Y".', level='Warning')
        return None

    month = ENGLISH_MONTHS.get(matched.group(2).lower())

    if not month:
        common.bprint(f'Failed to parse expire_data "{expire_date}": unknown month "{matched.group(2)}".', level='Warning')
        return None

    return _strptime_epoch(int(matched.group(3)), month, int(matched.group(1)))


def _parse_start_time(start_time, compare_second=None):
    """
    Parse an lmstat start_time ("%a %m/%d %H:%M", no year) into epoch seconds.

    The year is taken from today; when that lands after compare_second the
    checkout belongs to the previous year, so it is retried with year-1.
    Returns None when the value is not parsed (placeholder or bad format) so
    each caller can apply its own failure sentinel.

    Qt calls setlocale(LC_ALL, "") when QApplication starts, so strptime with
    %a/%b would silently fail for English lmstat output under a non-English
    LANG; parse the numeric fields explicitly instead.
    """
    if (not start_time) or (start_time == 'N/A') or (start_time == 'RESERVATION'):
        return None

    if compare_second is None:
        compare_second = time.time()

    matched = START_TIME_PATTERN.match(str(start_time).strip())

    if not matched:
        common.bprint(f'Value of variable "start_time" is "{start_time}", not follow the time format "%a %m/%d %H:%M".', level='Error')
        return None

    month, day, hour, minute = (int(item) for item in matched.groups())
    current_year = datetime.date.today().year
    start_second = _strptime_epoch(current_year, month, day, hour, minute)

    if start_second is None:
        common.bprint(f'Value of variable "start_time" is "{start_time}" with year {current_year}, not a valid date.', level='Error')
        return None

    if int(start_second) > int(compare_second):
        # The previous year is not a leap year, so a 02/29 checkout fails
        # here; degrade instead of raising (callers render the GUI table and
        # write the sampler db without a try around this).
        start_second = _strptime_epoch(current_year - 1, month, day, hour, minute)

        if start_second is None:
            common.bprint(f'Value of variable "start_time" is "{start_time}" with year {current_year - 1}, not a valid date.', level='Error')
            return None

    return start_second


def switch_start_time(start_time, compare_second='', format=''):
    """
    Switch start_time format from "%a %m/%d %H:%M" to specified format (or start_second by default).
    """
    start_second = _parse_start_time(start_time, compare_second or None)

    if start_second is None:
        return start_time

    if format:
        return time.strftime(format, time.localtime(start_second))

    return start_second


def switch_expires_date(expires_date):
    """
    Switch expires_date format to "%Y-%m-%d".
    """
    if not expires_date:
        return expires_date

    new_expires_date = expires_date

    if re.match(r'\d+-[a-zA-Z]+-\d{4}$', expires_date):
        # FlexNet writes permanent licences as "1-jan-0000" and vendors do
        # typo dates (31-Apr); both pass the regex but fail strptime, and the
        # Expires tab renders without a try. Parse the month name explicitly
        # because %b follows LC_TIME.
        matched = EXPIRES_DATE_PATTERN.match(expires_date)

        if matched:
            month = ENGLISH_MONTHS.get(matched.group(2).lower())

            if month:
                try:
                    new_expires_date = datetime.datetime(
                        int(matched.group(3)), month, int(matched.group(1))).strftime('%Y-%m-%d')
                except ValueError:
                    return expires_date

    return new_expires_date


def sync_usage_rows(conn, table_name, license_server, vendor_daemon, feature, usage_list, sample_second, sample_time):
    """Update existing checkouts and insert new ones for one feature table.

    Matching uses the same identity as the legacy per-checkout SELECT
    (user/submit_host/execute_host/num/version/start_time; the table itself
    already scopes server/vendor/feature). Candidate rows are fetched in
    start_time chunks, so a feature with thousands of checkouts costs a few
    queries instead of one full table scan per checkout.

    Returns (updated_entries, inserted_entries).
    """
    if not usage_list:
        return (0, 0)

    quoted_table = str(table_name).replace('"', '""')
    start_times = sorted({str(usage.get('start_time', '')) for usage in usage_list})
    existing_ids = {}

    for offset in range(0, len(start_times), 400):
        chunk = start_times[offset:offset + 400]
        placeholders = ','.join(['?'] * len(chunk))
        rows = conn.execute(f'SELECT id, server, vendor, feature, user, submit_host, execute_host, num, version, start_time FROM "{quoted_table}" WHERE start_time IN ({placeholders})', chunk).fetchall()

        for row in rows:
            key = tuple(str(value) for value in row[1:])
            existing_ids.setdefault(key, []).append(row[0])

    updated = 0
    inserted = 0

    for usage in usage_list:
        user = str(usage.get('user', ''))
        submit_host = str(usage.get('submit_host', ''))
        execute_host = str(usage.get('execute_host', ''))
        license_num = str(usage.get('license_num', ''))
        version = str(usage.get('version', ''))
        start_time = str(usage.get('start_time', ''))
        row_ids = existing_ids.get((str(license_server), str(vendor_daemon), str(feature), user, submit_host, execute_host, license_num, version, start_time))

        if row_ids:
            for row_id in row_ids:
                conn.execute(f'UPDATE "{quoted_table}" SET sample_second=?, sample_time=? WHERE id=?', [sample_second, sample_time, row_id])

            updated += 1
        else:
            start_second = switch_start_time(start_time, compare_second=sample_second)
            conn.execute(f'INSERT INTO "{quoted_table}" (sample_second, sample_time, server, vendor, feature, user, submit_host, execute_host, num, version, start_second, start_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                         [sample_second, sample_time, license_server, vendor_daemon, feature, user, submit_host, execute_host, license_num, version, start_second, start_time])
            inserted += 1

    return (updated, inserted)


def switch_start_time_to_seconds(start_time):
    """
    Switch start_time (on lmstat output) into seconds format from 1970.
    """
    start_seconds = _parse_start_time(start_time)

    if start_seconds is None:
        return 0

    return int(start_seconds)


def check_long_runtime(start_time, second_threshold=259200):
    """
    Runtime is more than second_threshold (default is 3 days), return True.
    Runtime is less than second_threshold (default is 3 days), return False.

    RESERVATION / N/A / unparsable values are not a checkout and must never be
    reported as a 3-day-old zombie (switch_start_time_to_seconds returns 0).
    """
    if not start_time or start_time in ('N/A', 'RESERVATION'):
        return False

    start_seconds = switch_start_time_to_seconds(start_time)

    if not start_seconds:
        return False

    current_seconds = int(time.time())

    if current_seconds - start_seconds >= second_threshold:
        return True
    else:
        return False


def check_expire_date(expire_date, second_threshold=1209600):
    """
    Expired, return -1.
    Expire in second_threshold (default is 14 days), return day number.
    Expire later than second_threshold (default is 14 days), return 0.
    """
    if not expire_date:
        return 0

    if re.search(r'permanent', expire_date):
        return 0
    else:
        expiry_second = _expires_epoch(expire_date)

        if expiry_second is None:
            return 0

        expire_seconds = expiry_second + 86400
        current_seconds = int(time.time())

        if expire_seconds < current_seconds:
            return -1
        elif expire_seconds - current_seconds <= second_threshold:
            return ((expire_seconds - current_seconds) // 86400 + 1)
        else:
            return 0
