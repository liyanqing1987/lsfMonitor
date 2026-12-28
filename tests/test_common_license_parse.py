# -*- coding: utf-8 -*-
################################
# File Name   : test_common_license_parse.py
# Author      : liyanqing.1987
# Created On  : 2026-11-08
# Description : lmstat parsing tests for common_license.GetLicenseInfo /
#               FilterLicenseDic.
################################

import datetime
import os
import unittest
from unittest import mock

from common import common_license

LMSTAT_FIXTURE = '''License server status: 27000@lic1
    License file(s) on lic1: /opt/lic/lic1.dat:
    lic1: license server UP (MASTER) v11.19

Vendor daemon status (on lic1):
   snpslmd: UP v11.19

Users of PrimeTime:  (Total of 10 licenses issued;  Total of 2 licenses in use)
  "PrimeTime" v2023.03, vendor: snpslmd
  floating license

    alice cmp01 dev01 (v2023.03) (lic1/27000 123), start Mon 10/27 10:00
    bob cmp02 dev02 (v2023.03) (lic1/27000 124), start Mon 10/27 11:00

Users of Virtuoso:  (Uncounted, node-locked)
    carol cmp03 dev03 (v1.0) (lic1/27000 125), start Mon 10/27 12:00
1 RESERVATION for USER alice (lic1/27000 123)

Users of Calibre:  (Total of 5 licenses issued;  Total of 0 licenses in use)

Feature                         Version     #licenses    Vendor        Expires
PrimeTime 2023.03 10 snpslmd 31-Dec-2026
Virtuoso 1.0 1 snpslmd permanent(no expiration date)

License server status: 27000@lic2
    License file(s) on lic2: /opt/lic/lic2.dat:
    lic2: license server DOWN v11.19

Vendor daemon status (on lic2):
   cdslmd: UP v11.18
   snpslmd: The desired vendor daemon is down. Check lmgrd

Users of Innovus:  (Total of 4 licenses issued;  Total of 1 license in use)
    dave cmp04 dev04 (v21.1) (lic2/27000 200), start Mon 10/27 13:00

Feature                         Version     #licenses    Vendor        Expires
Innovus 21.1 4 cdslmd 31-Dec-2027
PrimeTime 2023.03 10 snpslmd 30-Jun-2027
FakeFeature 1.0 1 mgcld 31-Dec-2026
'''


class LicenseParseTests(unittest.TestCase):
    def setUp(self):
        self.env_backup = os.environ.pop('LM_LICENSE_FILE', None)
        self.warnings = []

        def bprint(message, *args, **kwargs):
            if kwargs.get('level') == 'Warning':
                self.warnings.append(str(message))

        self.bprint_patch = mock.patch.object(common_license.common, 'bprint', side_effect=bprint)
        self.bprint_patch.start()

        self.run_patch = mock.patch.object(
            common_license.common, 'run_command',
            return_value=(0, LMSTAT_FIXTURE.encode('utf-8'), b''))
        self.run_patch.start()

        self.license_dic = common_license.GetLicenseInfo(
            lmstat_path='lmstat', bsub_command='').get_license_info()

    def tearDown(self):
        self.run_patch.stop()
        self.bprint_patch.stop()

        if self.env_backup is not None:
            os.environ['LM_LICENSE_FILE'] = self.env_backup
        else:
            os.environ.pop('LM_LICENSE_FILE', None)

    def test_two_servers_and_statuses(self):
        self.assertEqual(set(self.license_dic), {'27000@lic1', '27000@lic2'})

        lic1 = self.license_dic['27000@lic1']
        self.assertEqual(lic1['license_server_status'], 'UP')
        self.assertEqual(lic1['license_server_version'], 'v11.19')
        self.assertEqual(lic1['license_files'], '/opt/lic/lic1.dat')
        self.assertEqual(lic1['vendor_daemon']['snpslmd']['vendor_daemon_status'], 'UP')

        lic2 = self.license_dic['27000@lic2']
        self.assertEqual(lic2['license_server_status'], 'DOWN')
        self.assertEqual(lic2['vendor_daemon']['cdslmd']['vendor_daemon_status'], 'UP')
        self.assertEqual(lic2['vendor_daemon']['snpslmd']['vendor_daemon_status'], 'DOWN')

    def test_counted_feature_and_in_use_details(self):
        prime_time = self.license_dic['27000@lic1']['vendor_daemon']['snpslmd']['feature']['PrimeTime']

        self.assertEqual(prime_time['issued'], '10')
        self.assertEqual(prime_time['in_use'], '2')
        self.assertEqual([row['user'] for row in prime_time['in_use_info']], ['alice', 'bob'])
        self.assertEqual([row['execute_host'] for row in prime_time['in_use_info']], ['cmp01', 'cmp02'])
        self.assertEqual(prime_time['in_use_info'][0]['license_server'], 'lic1/27000')
        self.assertEqual(prime_time['in_use_info'][0]['start_time'], 'Mon 10/27 10:00')
        self.assertEqual(len(prime_time['in_use_info_string']), 2)

    def test_uncounted_feature_and_reservation(self):
        virtuoso = self.license_dic['27000@lic1']['vendor_daemon']['snpslmd']['feature']['Virtuoso']

        self.assertEqual(virtuoso['issued'], 'Uncounted')
        # Uncounted starts at 0 and is incremented by each checkout's license_num
        self.assertEqual(virtuoso['in_use'], '1')
        self.assertEqual(virtuoso['in_use_info'][0]['user'], 'carol')

        reservation = virtuoso['in_use_info'][1]
        self.assertEqual(reservation['start_time'], 'RESERVATION')
        self.assertEqual(reservation['user'], 'alice')
        self.assertEqual(reservation['license_num'], '1')

    def test_unused_feature(self):
        calibre = self.license_dic['27000@lic1']['vendor_daemon']['snpslmd']['feature']['Calibre']

        self.assertEqual(calibre['issued'], '5')
        self.assertEqual(calibre['in_use'], '0')
        self.assertEqual(calibre['in_use_info'], [])

    def test_expires_attached_to_owning_vendor(self):
        snpslmd_expires = self.license_dic['27000@lic1']['vendor_daemon']['snpslmd']['expires']

        self.assertEqual(snpslmd_expires['PrimeTime'][0]['expires'], '31-Dec-2026')
        self.assertEqual(snpslmd_expires['PrimeTime'][0]['vendor'], 'snpslmd')
        self.assertEqual(snpslmd_expires['Virtuoso'][0]['expires'], 'permanent(no expiration date)')

    def test_down_vendor_expires_is_not_moved_to_another_vendor(self):
        lic2 = self.license_dic['27000@lic2']

        # The DOWN snpslmd daemon keeps its own expires ...
        self.assertIn('PrimeTime', lic2['vendor_daemon']['snpslmd']['expires'])
        self.assertEqual(lic2['vendor_daemon']['snpslmd']['expires']['PrimeTime'][0]['expires'],
                         '30-Jun-2027')
        # ... and cdslmd only carries its own feature.
        self.assertEqual(set(lic2['vendor_daemon']['cdslmd']['expires']), {'Innovus'})

    def test_expires_of_absent_vendor_is_dropped_with_warning(self):
        for server_info in self.license_dic.values():
            for vendor_info in server_info['vendor_daemon'].values():
                self.assertNotIn('FakeFeature', vendor_info['expires'])

        self.assertTrue(any('mgcld' in message and 'dropped' in message
                            for message in self.warnings))


class _SyncExecutor:
    """Runs submitted callables inline; the real pool forks and would not see
    the patched run_command."""

    def __init__(self, max_workers=None):
        pass

    def submit(self, fn, *args, **kwargs):
        future = mock.MagicMock()
        future.result.return_value = fn(*args, **kwargs)
        return future

    def shutdown(self, wait=True, cancel_futures=False):
        pass


def _sync_as_completed(jobs):
    return list(jobs)


class HostnameAliasTests(unittest.TestCase):
    """A host alias resolving to a server already UP on the same port is the
    same lmgrd: drop it instead of adding a false DOWN placeholder."""

    ALIAS_FIXTURE = '''License server status: 5280@real-host
    License file(s) on real-host: /opt/lic/cadence.dat:
    real-host: license server UP (MASTER) v11.19

Vendor daemon status (on real-host):
   cdslmd: UP v11.19
'''

    def setUp(self):
        self.env_backup = os.environ.pop('LM_LICENSE_FILE', None)
        self.warnings = []

        def bprint(message, *args, **kwargs):
            if kwargs.get('level') == 'Warning':
                self.warnings.append(str(message))

        self.patches = [
            mock.patch.object(common_license.common, 'bprint', side_effect=bprint),
            mock.patch.object(common_license.common, 'run_command',
                              return_value=(0, self.ALIAS_FIXTURE.encode('utf-8'), b'')),
            mock.patch.object(common_license, 'ProcessPoolExecutor', _SyncExecutor),
            mock.patch.object(common_license, 'as_completed', _sync_as_completed),
            # alias and real name share an IP; the unrelated port does not
            mock.patch.object(common_license, '_port_ip',
                              side_effect=lambda server: {
                                  '5280@alias-a': ('5280', '10.0.0.1'),
                                  '5280@alias-b': ('5280', '10.0.0.1'),
                                  '5280@real-host': ('5280', '10.0.0.1'),
                                  '1055@alias-a': ('1055', '10.0.0.1'),
                              }.get(str(server))),
        ]

        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

        if self.env_backup is not None:
            os.environ['LM_LICENSE_FILE'] = self.env_backup
        else:
            os.environ.pop('LM_LICENSE_FILE', None)

    def test_alias_on_up_port_is_dropped(self):
        os.environ['LM_LICENSE_FILE'] = '5280@alias-a:5280@alias-b:5280@real-host'
        license_dic = common_license.GetLicenseInfo(
            lmstat_path='lmstat', bsub_command='').get_license_info()

        self.assertEqual(set(license_dic), {'5280@real-host'})
        self.assertFalse(any('alias' in message for message in self.warnings))

    def test_alias_on_dead_port_still_reports_down(self):
        os.environ['LM_LICENSE_FILE'] = '1055@alias-a:5280@real-host'
        license_dic = common_license.GetLicenseInfo(
            lmstat_path='lmstat', bsub_command='').get_license_info()

        self.assertEqual(license_dic['1055@alias-a']['license_server_status'], 'DOWN')
        self.assertTrue(any('1055@alias-a' in message for message in self.warnings))

    def test_unresolvable_host_label_does_not_raise(self):
        # getaddrinfo raises UnicodeError (a ValueError) for an empty or
        # over-long label, which is neither gaierror nor OSError.
        self.patches[4].stop()
        os.environ['LM_LICENSE_FILE'] = '1055@.'

        with mock.patch.object(common_license.socket, 'getaddrinfo',
                               side_effect=UnicodeError('label empty or too long')):
            license_dic = common_license.GetLicenseInfo(
                lmstat_path='lmstat', bsub_command='').get_license_info()

        self.assertEqual(license_dic['1055@.']['license_server_status'], 'DOWN')


class FilterLicenseDicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env_backup = os.environ.pop('LM_LICENSE_FILE', None)

        def restore_env():
            if cls.env_backup is not None:
                os.environ['LM_LICENSE_FILE'] = cls.env_backup

        cls.addClassCleanup(restore_env)

        with mock.patch.object(common_license.common, 'run_command',
                               return_value=(0, LMSTAT_FIXTURE.encode('utf-8'), b'')), \
                mock.patch.object(common_license.common, 'bprint'):
            cls.license_dic = common_license.GetLicenseInfo(
                lmstat_path='lmstat', bsub_command='').get_license_info()

    def test_filter_by_server(self):
        filtered = common_license.FilterLicenseDic().run(
            self.license_dic, server_list=['27000@lic1'])

        self.assertEqual(set(filtered), {'27000@lic1'})

    def test_filter_by_feature_keeps_expires(self):
        filtered = common_license.FilterLicenseDic().run(
            self.license_dic, feature_list=['PrimeTime'])

        lic1 = filtered['27000@lic1']['vendor_daemon']['snpslmd']
        self.assertEqual(set(lic1['feature']), {'PrimeTime'})
        self.assertEqual(set(lic1['expires']), {'PrimeTime'})
        self.assertNotIn('27000@lic2', filtered)

    def test_filter_by_user(self):
        filtered = common_license.FilterLicenseDic().run(
            self.license_dic, user_list=['alice'])

        prime_time = filtered['27000@lic1']['vendor_daemon']['snpslmd']['feature']['PrimeTime']
        self.assertEqual([row['user'] for row in prime_time['in_use_info']], ['alice'])

    def test_filter_show_mode_not_used(self):
        filtered = common_license.FilterLicenseDic().run(
            self.license_dic, show_mode='NOT_USED')

        features = filtered['27000@lic1']['vendor_daemon']['snpslmd']['feature']
        self.assertIn('Calibre', features)
        self.assertNotIn('PrimeTime', features)


class DateHelperTests(unittest.TestCase):
    def test_switch_start_time_passthrough(self):
        self.assertEqual(common_license.switch_start_time('N/A'), 'N/A')
        self.assertEqual(common_license.switch_start_time('RESERVATION'), 'RESERVATION')

    def test_parse_start_time_shared_contract(self):
        # Both public converters delegate here; None is the "not parsed"
        # sentinel so each caller keeps its own failure value (original value
        # vs 0).
        for value in ('', None, 'N/A', 'RESERVATION', 'garbage'):
            self.assertIsNone(common_license._parse_start_time(value), value)

        # A real time parses either in this year or (when it lands in the
        # future relative to compare_second) in the previous one.
        self.assertIsInstance(common_license._parse_start_time('Thu 11/13 20:00'), float)
        first_of_jan = common_license._parse_start_time('Mon 01/01 00:00', compare_second=1)
        self.assertEqual(
            datetime.datetime.fromtimestamp(first_of_jan).year,
            datetime.date.today().year - 1)

    def test_switch_start_time_future_falls_back_to_previous_year(self):
        # compare_second=1 (truthy, so it is not replaced by "now") makes any
        # parsed time "in the future", forcing the previous-year retry.
        current_year = datetime.date.today().year
        result = common_license.switch_start_time(
            'Mon 01/01 00:00', compare_second=1, format='%Y')

        self.assertEqual(result, str(current_year - 1))

    def test_switch_start_time_leap_day_previous_year_does_not_raise(self):
        # A 02/29 checkout whose start_second lands in the future triggers the
        # previous-year retry. The previous year is never a leap year, so the
        # second strptime can fail — it must degrade, not raise, or the GUI
        # USAGE tab / license sampler dies on every refresh. Pin "today" to a
        # leap year so the first parse succeeds and the retry is reached.
        fake_datetime = mock.MagicMock()
        fake_datetime.date.today.return_value = datetime.date(2028, 1, 1)

        with mock.patch.object(common_license, 'datetime', fake_datetime):
            for start_time in ('Tue 02/29 23:00', 'Sat 02/29 23:00'):
                # Degrades to the original string, the same contract the
                # first-parse failure path already uses.
                self.assertEqual(common_license.switch_start_time(start_time, compare_second=1), start_time)

    def test_switch_start_time_to_seconds_leap_day_does_not_raise(self):
        fake_datetime = mock.MagicMock()
        fake_datetime.date.today.return_value = datetime.date(2028, 1, 1)

        with mock.patch.object(common_license, 'datetime', fake_datetime), \
                mock.patch.object(common_license.time, 'time', return_value=1):
            result = common_license.switch_start_time_to_seconds('Tue 02/29 23:00')

        self.assertIsInstance(result, int)

    def test_switch_expires_date(self):
        self.assertEqual(common_license.switch_expires_date('31-Dec-2026'), '2026-12-31')
        self.assertEqual(common_license.switch_expires_date('N/A'), 'N/A')
        self.assertEqual(
            common_license.switch_expires_date('permanent(no expiration date)'),
            'permanent(no expiration date)')

    def test_switch_expires_date_impossible_date_degrades(self):
        # "1-jan-0000" is FlexNet's permanent-licence spelling and 31-Apr /
        # 29-Feb-non-leap are vendor typos; all pass the upstream regex, so
        # the Expires tab must not raise on them.
        for value in ('1-jan-0000', '29-feb-2026', '31-Apr-2026'):
            self.assertEqual(common_license.switch_expires_date(value), value)

    def test_check_expire_date_permanent(self):
        self.assertEqual(
            common_license.check_expire_date('permanent(no expiration date)'), 0)


class LongRuntimeTests(unittest.TestCase):
    def test_non_checkout_values_are_never_long_running(self):
        # switch_start_time_to_seconds returns 0 for these, which used to mean
        # "held since 1970" and painted reservation rows red
        for value in ('RESERVATION', 'N/A', '', None):
            self.assertFalse(common_license.check_long_runtime(value), value)

    def test_recent_checkout_is_not_long_running(self):
        recent = datetime.datetime.now().strftime('%a %m/%d %H:%M')

        self.assertFalse(common_license.check_long_runtime(recent))

    def test_old_checkout_is_long_running(self):
        # Relative to now: a fixed "01/01" would fall inside the 3-day
        # threshold when the suite runs on Jan 1-3
        old = (datetime.datetime.now() - datetime.timedelta(days=10)).strftime('%a %m/%d %H:%M')
        self.assertTrue(common_license.check_long_runtime(old))


if __name__ == '__main__':
    unittest.main()
