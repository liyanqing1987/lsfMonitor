# -*- coding: utf-8 -*-
################################
# File Name   : test_gui_new_columns.py
# Author      : liyanqing.1987
# Created On  : 2026-11-24
# Description : The V3.2 host-database GUI changes: HOSTS drops Swp and
#               gains r1m/Pg, QUEUES gains the NCPUS/MEM(GB) member-host
#               totals, and the queue sampler writes NCPUS/MEM columns that
#               the RESOURCE chart reads.
################################

import atexit
import os
import shutil
import sys
import tempfile
import time
import unittest

from support import make_install_tree

_TEMP_ROOT = tempfile.mkdtemp()
atexit.register(shutil.rmtree, _TEMP_ROOT, True)
_INSTALL_DIR, _, _ = make_install_tree(_TEMP_ROOT)
_OLD_INSTALL_ENV = os.environ.get('LSFMONITOR_INSTALL_PATH')
os.environ['LSFMONITOR_INSTALL_PATH'] = _INSTALL_DIR
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from gui import lsf_panel  # noqa: E402

if _OLD_INSTALL_ENV is None:
    os.environ.pop('LSFMONITOR_INSTALL_PATH', None)
else:
    os.environ['LSFMONITOR_INSTALL_PATH'] = _OLD_INSTALL_ENV

for _module_name in [name for name in sys.modules if name == 'config' or name.startswith('config.')]:
    sys.modules.pop(_module_name, None)

import re  # noqa: E402


class QueueResourceSumTests(unittest.TestCase):
    def setUp(self):
        self.panel = lsf_panel.LsfPanel.__new__(lsf_panel.LsfPanel)
        self.panel.lshosts_dic = {
            'HOST_NAME': ['h1', 'h2', 'h3'],
            'ncpus': ['64', '60', '-'],
            'maxmem': ['1.9T', '992.1G', '-'],
        }
        self.panel.queue_host_dic = {'q1': ['h1', 'h2', 'h3']}
        self.index_dic = {'h1': 0, 'h2': 1, 'h3': 2}

    def test_sums_member_hosts(self):
        (ncpus, mem_gb) = self.panel.queue_resource_sum('q1', self.index_dic)

        # h3 reports '-' for both, so it contributes nothing;
        # 1.9T -> 1945.6 + 992.1 = 2937.7 GB
        self.assertEqual(ncpus, 124)
        self.assertAlmostEqual(mem_gb, 2937.7, places=1)

    def test_all_sums_every_lshosts_host(self):
        (ncpus, _mem_gb) = self.panel.queue_resource_sum('ALL', self.index_dic)

        self.assertEqual(ncpus, 124)

    def test_unknown_queue_is_zero(self):
        (ncpus, mem_gb) = self.panel.queue_resource_sum('nope', {'h1': 0})

        self.assertEqual((ncpus, mem_gb), (0, 0.0))


class QueueJobNumMemPrecisionTests(unittest.TestCase):
    """The queue MEM average must keep the sampler's one decimal, not int()-floor.

    The sampler writes MEM as round(gb, 1) (e.g. 1053043.4); the GUI averaged
    it with int(), which dropped the fraction before the /1024 TB conversion.
    """

    def setUp(self):
        import sqlite3

        self.panel = lsf_panel.LsfPanel.__new__(lsf_panel.LsfPanel)
        self.panel.dark_mode = False
        self.panel.enable_queue_detail = False
        self.panel.cluster_db_path = tempfile.mkdtemp(dir=_TEMP_ROOT)

        class _Date(object):
            def toString(self, _fmt):
                return '2026-11-24'

        class _Edit(object):
            def date(self):
                return _Date()

        self.panel.queues_tab_begin_date_edit = _Edit()
        self.panel.queues_tab_end_date_edit = _Edit()

        db_file = os.path.join(self.panel.cluster_db_path, 'queue.db')
        sample_second = int(time.mktime(time.strptime('2026-11-24 12:00:00', '%Y-%m-%d %H:%M:%S')))
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE "queue_q1" (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
                     ' TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT, PRIO TEXT,'
                     ' STATUS TEXT, PJOBS TEXT, RSV TEXT, NCPUS TEXT, MEM TEXT)')
        conn.execute('INSERT INTO "queue_q1" VALUES (?, "20261124_120000", "10", "1", "0", "1", "0", "40", "Open:Active", "1", "0", "8", "1053043.4")',
                     (sample_second, ))
        conn.commit()
        conn.close()

    def test_mem_average_keeps_decimal(self):
        result = self.panel.get_queue_job_num_list(['q1'])

        self.assertEqual(result['20261124']['q1']['mem'], 1053043.4)
        # NCPUS stays integer (core count has no fraction)
        self.assertEqual(result['20261124']['q1']['ncpus'], 8)


class QueueNullDayKeepsGapTests(unittest.TestCase):
    """A day whose NCPUS/MEM rows are all NULL must stay None, not 0.

    queue.db gains NCPUS/MEM via ALTER TABLE ADD COLUMN (no DEFAULT), so rows
    written before the migration are NULL. Averaging them as 0 drew a
    "resources grew from 0" curve across the migration point; keeping None lets
    the plot layer leave a gap instead.
    """

    def setUp(self):
        import sqlite3

        self.panel = lsf_panel.LsfPanel.__new__(lsf_panel.LsfPanel)
        self.panel.dark_mode = False
        self.panel.enable_queue_detail = False
        self.panel.cluster_db_path = tempfile.mkdtemp(dir=_TEMP_ROOT)

        class _Date(object):
            def __init__(self, text):
                self.text = text

            def toString(self, _fmt):
                return self.text

        class _Edit(object):
            def __init__(self, text):
                self.text = text

            def date(self):
                return _Date(self.text)

        # Window spans both days so the NULL pre-migration day is queried too
        self.panel.queues_tab_begin_date_edit = _Edit('2026-11-23')
        self.panel.queues_tab_end_date_edit = _Edit('2026-11-24')

        db_file = os.path.join(self.panel.cluster_db_path, 'queue.db')
        old_second = int(time.mktime(time.strptime('2026-11-23 12:00:00', '%Y-%m-%d %H:%M:%S')))
        new_second = int(time.mktime(time.strptime('2026-11-24 12:00:00', '%Y-%m-%d %H:%M:%S')))
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE "queue_q1" (sample_second INTEGER PRIMARY KEY, sample_time TEXT,'
                     ' TOTAL TEXT, NJOBS TEXT, PEND TEXT, RUN TEXT, SUSP TEXT, PRIO TEXT,'
                     ' STATUS TEXT, PJOBS TEXT, RSV TEXT, NCPUS TEXT, MEM TEXT)')
        # Pre-migration row: NCPUS/MEM are NULL
        conn.execute('INSERT INTO "queue_q1" VALUES (?, "20261123_120000", "10", "1", "0", "1", "0", "40", "Open:Active", "1", "0", NULL, NULL)',
                     (old_second, ))
        # Post-migration row: real values
        conn.execute('INSERT INTO "queue_q1" VALUES (?, "20261124_120000", "10", "1", "0", "1", "0", "40", "Open:Active", "1", "0", "8", "512.0")',
                     (new_second, ))
        conn.commit()
        conn.close()

    def test_null_day_is_none_not_zero(self):
        result = self.panel.get_queue_job_num_list(['q1'])

        self.assertIsNone(result['20261123']['q1']['ncpus'])
        self.assertIsNone(result['20261123']['q1']['mem'])
        self.assertEqual(result['20261124']['q1']['ncpus'], 8)
        self.assertEqual(result['20261124']['q1']['mem'], 512.0)

    def test_mem_curve_gaps_on_none(self):
        # draw_queues_tab_mem_curve must map None to a gap, not raise on None/1024
        canvas_calls = []

        class _Canvas(object):
            figure = None

            def draw(self):
                canvas_calls.append(1)

        fig = lsf_panel.common_pyqt5.FigureCanvasQTAgg().figure
        self.panel.queues_tab_resource_canvas = _Canvas()

        import datetime
        date_list = [datetime.datetime(2026, 11, 23), datetime.datetime(2026, 11, 24)]
        self.panel.draw_queues_tab_mem_curve(fig, date_list, [None, 512.0])

        self.assertEqual(len(canvas_calls), 1)


class LoadExtraListTests(unittest.TestCase):
    """get_load_extra_list must degrade quietly and align to sample_time_list."""

    def setUp(self):
        self.panel = lsf_panel.LsfPanel.__new__(lsf_panel.LsfPanel)
        self.panel.cluster_db_path = tempfile.mkdtemp(dir=_TEMP_ROOT)

    def test_empty_sample_time_returns_empty(self):
        self.assertEqual(self.panel.get_load_extra_list('h1', []), ([], []))

    def test_missing_db_returns_empty(self):
        self.assertEqual(self.panel.get_load_extra_list('h1', ['20261124_000000']), ([], []))

    def test_extra_lists_never_outgrow_sample_time(self):
        # A row written between the two queries must be truncated, not plotted:
        # plot(x, y) with a longer y would raise and quit the GUI.
        import sqlite3

        db_file = os.path.join(self.panel.cluster_db_path, 'host_load.db')
        sample_second = int(time.mktime(time.strptime('2026-11-24 12:00:00', '%Y-%m-%d %H:%M:%S')))
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE "load_h1" (sample_second INTEGER PRIMARY KEY, sample_time TEXT, r1m TEXT, pg TEXT)')
        conn.execute('INSERT INTO "load_h1" VALUES (?, "20261124_120000", "1.5", "0")', (sample_second, ))
        conn.execute('INSERT INTO "load_h1" VALUES (?, "20261124_120100", "2.5", "3")', (sample_second + 60, ))
        conn.commit()
        conn.close()

        class _Date(object):
            def toString(self, _fmt):
                return '2026-11-24'

        class _Edit(object):
            def date(self):
                return _Date()

        self.panel.load_tab_begin_date_edit = _Edit()
        self.panel.load_tab_end_date_edit = _Edit()

        (r1m_list, pg_list) = self.panel.get_load_extra_list('h1', ['20261124_000000'])

        self.assertEqual(len(r1m_list), 1)
        self.assertEqual(len(pg_list), 1)


class HostsColumnSemanticsTests(unittest.TestCase):
    """Cross-check the title lists against the fill blocks that write them.

    The title list alone only proves the header text; the cells are written by
    `self.<table>.setItem(i, j, item)` blocks that advance `j` positionally.
    Parsing the ordered `# Fill "<name>"` markers between two defs ties the two
    together: a column added, dropped or reordered in one but not the other
    fails here (a pure literal assertion would stay green).
    """

    @classmethod
    def setUpClass(cls):
        source_path = os.path.join(os.path.dirname(lsf_panel.__file__), 'lsf_panel.py')
        cls.source = open(source_path, encoding='utf-8').read()

    def _title_list(self, attribute):
        match = re.search(attribute + r"\s*=\s*\[([^\]]+)\]", self.source)

        if not match:
            self.fail(f'{attribute} not found in lsf_panel.py')

        return [item.strip().strip("'\"") for item in match.group(1).split(',')]

    def _fill_order(self, start_def):
        start = self.source.index(start_def)
        end = self.source.index('\n    def ', start + 1)
        body = self.source[start:end]

        # One "# Fill "<a>"/"<b>" items" marker can cover two columns, so pull
        # every quoted name out of each marker, then normalise to the bare
        # column word (drop units/parentheticals) to compare with the titles.
        fill_names = []

        for marker in re.findall(r'# Fill ([^\n]*?) items?', body):
            fill_names.extend(re.findall(r'"([^"]+)"', marker))

        return [re.split(r'[\s(]', name)[0].lower() for name in fill_names]

    def _title_words(self, attribute):
        return [re.split(r'[\s(]', title)[0].lower() for title in self._title_list(attribute)]

    def _def_body(self, start_def):
        start = self.source.index(start_def)
        end = self.source.index('\n    def ', start + 1)

        return self.source[start:end]

    def _fill_block(self, start_def, name):
        # Split on the "# Fill" markers and return the block whose quoted name
        # matches; the block ends where the next marker starts.
        for part in re.split(r'\n(?=\s*# Fill )', self._def_body(start_def)):
            match = re.match(r'\s*# Fill "([^"]+)"', part)

            if match and match.group(1) == name:
                return part

        self.fail(f'# Fill "{name}" block not found in {start_def}')

    def _fill_units(self, start_def):
        """Map bare column word -> parenthesised unit from Fill markers.

        `_fill_order` drops everything from the first whitespace or paren, so a
        unit drift (title MEM(TB) vs fill "MEM(GB)") slips through: both
        normalise to `mem`. This keeps the paren unit so the two can be tied.
        """
        start = self.source.index(start_def)
        end = self.source.index('\n    def ', start + 1)
        body = self.source[start:end]
        units = {}

        for marker in re.findall(r'# Fill ([^\n]*?) items?', body):
            for name in re.findall(r'"([^"]+)"', marker):
                match = re.match(r'^([^(\s]+)\s*\(([^)]+)\)$', name)

                if match:
                    units[match.group(1).lower()] = match.group(2)

        return units

    def test_hosts_titles_match_fill_blocks(self):
        titles = self._title_list('self.hosts_tab_table_title_list')

        # R1m before Ut, Pg after it; aMem precedes saMem; Swp stays gone
        self.assertEqual(
            titles,
            ['Host', 'Status', 'Queue', 'Group', 'MAX', 'Njobs', 'R1m', 'Ut (%)', 'Pg',
             'MaxMem (G)', 'aMem (G)', 'saMem (G)', 'MaxSwp (G)', 'Tmp (G)'],
        )
        self.assertEqual(self._fill_order('def gen_hosts_tab_table'),
                         self._title_words('self.hosts_tab_table_title_list'))

    def test_queues_titles_match_fill_blocks(self):
        titles = self._title_list('self.queues_tab_table_title_list')

        # NCPUS after SLOTS, then RUN/PEND as a pair, MEM(TB) trailing
        self.assertEqual(titles, ['QUEUE', 'SLOTS', 'NCPUS', 'RUN', 'PEND', 'MEM(TB)'])
        self.assertEqual(self._fill_order('def gen_queues_tab_table'),
                         self._title_words('self.queues_tab_table_title_list'))

    def test_hosts_fill_blocks_advance_j_one_per_column(self):
        # F21102: the fill markers only prove the *comments* line up with the
        # headers. The cells go in via setItem(i, j, ...) with a positional
        # j, so a missing or extra "j = j + 1" would shift values into the
        # wrong column while every marker still matches. Tie the counters to
        # the header length: N columns = N setItem calls and N-1 increments.
        body = self._def_body('def gen_hosts_tab_table')
        titles = self._title_list('self.hosts_tab_table_title_list')

        self.assertEqual(len(re.findall(r'setItem\(i, j, item\)', body)), len(titles))
        self.assertEqual(len(re.findall(r'^\s+j = j \+ 1\s*$', body, re.M)), len(titles) - 1)

    def test_hosts_amem_reads_lsload_mem(self):
        # F41743: aMem must come from lsload's OS-available "mem" column, not
        # from lshosts maxmem (that is MaxMem) — otherwise the two columns
        # silently show the same number and the header lies about the source.
        block = self._fill_block('def gen_hosts_tab_table', 'aMem')

        self.assertIn("self.lsload_dic.get('mem'", block)
        self.assertNotIn('lshosts_dic', block)

    def test_queues_mem_unit_matches_title(self):
        # The MEM column stores the value in the unit its header advertises:
        # the sampler writes GB, the fill divides by 1024 for the TB header.
        # A drift (header MEM(TB) vs fill "MEM(GB)") would mislabel the scale,
        # and `_fill_order`'s unit stripping cannot see it, so check the unit
        # explicitly.
        units = self._fill_units('def gen_queues_tab_table')

        self.assertEqual(units.get('mem'), 'TB')


if __name__ == '__main__':
    unittest.main()


class LoadExtraListShorterPadTests(unittest.TestCase):
    """F21057: the cleanup task can delete rows between the two queries too —
    a shorter extra list must be padded to len(sample_time_list), not returned
    short (plot(x, y) with mismatched lengths raises and quits the GUI)."""

    def setUp(self):
        self.panel = lsf_panel.LsfPanel.__new__(lsf_panel.LsfPanel)
        self.panel.cluster_db_path = tempfile.mkdtemp(dir=_TEMP_ROOT)

    def test_extra_lists_never_shorter_than_sample_time(self):
        import sqlite3

        db_file = os.path.join(self.panel.cluster_db_path, 'host_load.db')
        sample_second = int(time.mktime(time.strptime('2026-11-24 12:00:00', '%Y-%m-%d %H:%M:%S')))
        conn = sqlite3.connect(db_file)
        conn.execute('CREATE TABLE "load_h1" (sample_second INTEGER PRIMARY KEY, sample_time TEXT, r1m TEXT, pg TEXT)')
        conn.execute('INSERT INTO "load_h1" VALUES (?, "20261124_120000", "1.5", "0")', (sample_second, ))
        conn.commit()
        conn.close()

        class _Date(object):
            def toString(self, _fmt):
                return '2026-11-24'

        class _Edit(object):
            def date(self):
                return _Date()

        self.panel.load_tab_begin_date_edit = _Edit()
        self.panel.load_tab_end_date_edit = _Edit()

        # sample_time_list longer than the db rows: the second query deleted
        # rows in between — the extra lists must be padded, not short
        (r1m_list, pg_list) = self.panel.get_load_extra_list(
            'h1', ['20261124_120000', '20261124_120100', '20261124_120200'])

        self.assertEqual(len(r1m_list), 3)
        self.assertEqual(len(pg_list), 3)
        self.assertEqual(r1m_list, [1.5, 0, 0])
