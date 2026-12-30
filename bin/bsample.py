# -*- coding: utf-8 -*-
################################
# File Name   : bsample.py
# Author      : liyanqing.1987
# Created On  : 2026-09-02
# Description : LSF data sampler: collects jobs / job memory / host static &
#               dynamic state / queues / queue-host and group-host mappings /
#               load / user stats / utilization into SQLite for bmonitor and
#               bmonitor_cli
################################

import os
import re
import sys
import time
import datetime
import argparse
from multiprocessing import Process

sys.path.append(str(os.environ['LSFMONITOR_INSTALL_PATH']))
from common import common
from common import common_db_path
from common import common_db_migrate
from common import common_lsf
from common import common_sqlite3
from common import common_config

config_lsf = common_config.load_config_required('lsf')

os.environ["PYTHONUNBUFFERED"] = '1'

# host_static.db columns in table order, paired with their lshosts header key.
# The last header is uppercase "RESOURCES" while every stored column is
# lowercase, so the two cannot be the same string.
HOST_STATIC_KEYS = [
    ('type', 'type'),
    ('model', 'model'),
    ('cpuf', 'cpuf'),
    ('ncpus', 'ncpus'),
    ('maxmem', 'maxmem'),
    ('maxswp', 'maxswp'),
    ('server', 'server'),
    ('resources', 'RESOURCES'),
]

# Cleanup VACUUMs a db file only when its dead-page share (freelist_count /
# page_count, both O(1) reads) is at or above this ratio. Steady-state sampling
# reuses freed pages so the share stays ~0 and VACUUM never runs; a retention
# shortening or a fleet shrink frees a large share at once and only then pays
# the exclusive-lock rewrite.
VACUUM_FREELIST_RATIO = 0.25

# job_data cleanup progress: the per-file DELETE scans the whole PK index even
# when nothing expires, so the loop can run minutes without emitting a line
# (only "deleted > 0" logged). Report every N files or T seconds, whichever
# comes first, so a long silent tail is visible instead of looking hung.
JOB_DATA_PROGRESS_FILE_INTERVAL = 50
JOB_DATA_PROGRESS_SECOND_INTERVAL = 30


def _format_bytes(size):
    """Human-readable size that keeps small values meaningful (KB/MB/GB)."""
    if size >= 1e9:
        return f'{size / 1e9:.1f} GB'

    if size >= 1e6:
        return f'{size / 1e6:.0f} MB'

    return f'{size / 1e3:.0f} KB'


def _freelist_ratio(db_conn):
    """Return dead-page share of an open db, 0.0 when it cannot be read."""
    freelist = db_conn.execute('PRAGMA freelist_count').fetchone()[0]
    page_count = db_conn.execute('PRAGMA page_count').fetchone()[0]

    return (freelist / page_count) if page_count else 0.0


def _vacuum_if_bloated(db_conn, db_file_name):
    """VACUUM one cleaned db file when its dead-page share is high enough."""
    ratio = _freelist_ratio(db_conn)

    if ratio >= VACUUM_FREELIST_RATIO:
        common.bprint(f'Vacuuming "{db_file_name}" (dead pages {ratio:.0%} >= {VACUUM_FREELIST_RATIO:.0%}).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        db_conn.execute('VACUUM')


def _load_column(command_dic, key, index):
    """Return command_dic[key][index], or '' when the column is absent.

    openlava/LSF versions differ in which columns "lsload"/"lshosts" print; a
    missing column must leave its own cell empty instead of shifting values left.
    """
    values = command_dic.get(key)

    if values is None or index >= len(values):
        return ''

    return values[index]


def read_args():
    """
    Read arguments.
    """
    parser = argparse.ArgumentParser(
        description="""
bsample — LSF 数据采样工具

采集 LSF 集群数据并存入 SQLite 数据库，供 bmonitor GUI 和 bmonitor_cli 查询。
支持同时指定多个采样项（并行执行），至少需指定一项。-j 与 -u 同给时共享一次
bjobs 扫描（单进程双写），单独指定各自独立执行。
数据存储在 config_lsf.py 的 db_path 下（为空时回退到 config.py 的 db_path/lsf，
默认 <install>/db/lsf/<cluster>/）。
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
推荐 crontab 配置：
  */5  * * * * bsample -m -q -Hd -Hl               # 高频：内存/队列/主机/负载
  */30 * * * * bsample -qH -gH -Hs                 # 中频：队列/group 映射 + 主机静态规格
  10   8,12,16,20 * * * bsample -j -u              # 白天加密：已完成作业+用户统计（一次扫描双写）
  */10 * * * * bsample -U                          # 中频：利用率
  47   23 * * * bsample -UD                        # 每日：日利用率
  7    3 * * * bsample -c                          # 每日：清理
""",
    )

    parser.add_argument("-c", "--cleanup",
                        action="store_true",
                        default=False,
                        help='清理过期数据（按 config_lsf.py 的 cleanup_expire_days 配置）')
    parser.add_argument("-j", "--job",
                        action="store_true",
                        default=False,
                        help='采集已完成作业信息（bjobs -u all -d -UF）')
    parser.add_argument("-m", "--job_mem",
                        action="store_true",
                        default=False,
                        help='采集运行中作业的内存和 idle_factor（bjobs -u all -r -UF）')
    parser.add_argument("-q", "--queue",
                        action="store_true",
                        default=False,
                        help='采集队列状态（bqueues）')
    parser.add_argument("-qH", "--queue_host_mapping",
                        action="store_true",
                        default=False,
                        help='采集队列-主机映射（bqueues -l）')
    parser.add_argument("-gH", "--group_host_mapping",
                        action="store_true",
                        default=False,
                        help='采集 host group-主机映射（bmgroup -w -r）')
    parser.add_argument("-Hd", "--host_dynamic", "-H", "--host",
                        dest='host',
                        action="store_true",
                        default=False,
                        help='采集主机动态状态（bhosts → host_dynamic.db）；-H 为兼容旧写法的别名')
    parser.add_argument("-Hl", "--host_load", "-l", "--load",
                        dest='load',
                        action="store_true",
                        default=False,
                        help='采集主机负载 ut/tmp/swp/mem/r15s/r1m/r15m/pg/ls/it/io（lsload → host_load.db）；-l 为兼容旧写法的别名')
    parser.add_argument("-Hs", "--host_static",
                        action="store_true",
                        default=False,
                        help='采集主机静态规格（lshosts → host_static.db，仅变化时写入）')
    parser.add_argument("-u", "--user",
                        action="store_true",
                        default=False,
                        help='采集用户作业统计（bjobs -u all -d -UF）')
    parser.add_argument("-U", "--utilization",
                        action="store_true",
                        default=False,
                        help='采集集群利用率 slot/cpu/mem（lsload/bhosts/lshosts）')
    parser.add_argument("-UD", "--utilization_day",
                        action="store_true",
                        default=False,
                        help='计算并保存日利用率统计（基于 -U 数据）')

    args = parser.parse_args()

    if not any([args.cleanup, args.job, args.job_mem, args.queue, args.queue_host_mapping, args.group_host_mapping, args.host, args.load, args.host_static, args.user, args.utilization, args.utilization_day]):
        common.bprint('At least one argument of "cleanup/job/job_mem/queue/queue_host_mapping/group_host_mapping/host/load/host_static/user/utilization/utilization_day" must be selected.', level='Error')
        sys.exit(1)

    return args.cleanup, args.job, args.job_mem, args.queue, args.queue_host_mapping, args.group_host_mapping, args.host, args.load, args.host_static, args.user, args.utilization, args.utilization_day


def get_finished_date(job_info):
    """Return the job's finished date as YYYYMMDD, '' when it cannot be parsed."""
    date_text = common_lsf.switch_bjobs_uf_time(job_info.get('finished_time', ''), '%Y%m%d')

    return date_text if re.match(r'^\d{8}$', str(date_text)) else ''


def _cleanup_child(target, args):
    """Run one cleanup target in its child process.

    The child exits with the target's failed-cleanups count (0 = clean), so
    the parent's exitcode check in cleanup_db turns per-db cleanup failures
    into cleanup_failures for sampling()'s exit decision. A target that
    returns None/0 exits 0 (unchanged legacy behaviour).
    """

    failed = target(*args)

    if failed:
        sys.exit(min(int(failed), 125))


class Sampling:
    """
    Sample LSF basic information with LSF bjobs/bqueues/bhosts/lshosts/lsload/bmgroup commands.
    Save the information into sqlite3 DB.
    """
    def __init__(self, cleanup, job_sampling, job_mem_sampling, queue_sampling, queue_host_mapping_sampling, group_host_mapping_sampling, host_sampling, load_sampling, host_static_sampling, user_sampling, utilization_sampling, utilization_day_sampling):
        self.cleanup = cleanup
        self.job_sampling = job_sampling
        self.job_mem_sampling = job_mem_sampling
        self.queue_sampling = queue_sampling
        self.queue_host_mapping_sampling = queue_host_mapping_sampling
        self.group_host_mapping_sampling = group_host_mapping_sampling
        self.host_sampling = host_sampling
        self.load_sampling = load_sampling
        self.host_static_sampling = host_static_sampling
        self.user_sampling = user_sampling
        self.utilization_sampling = utilization_sampling
        self.utilization_day_sampling = utilization_day_sampling

        # Get sample time (use single datetime to avoid midnight race)
        now = datetime.datetime.now()
        self.sample_second = int(now.timestamp())
        self.sample_date = now.strftime('%Y%m%d')
        self.sample_time = now.strftime('%Y%m%d_%H%M%S')

        # Update self.db_path with cluster information
        # resolve_db_path: config_lsf.db_path if set, else config.py db_path/lsf
        global config_lsf
        self.db_path = common_db_path.resolve_db_path(config_lsf, 'lsf')
        (self.tool, cluster) = self.check_cluster_info()
        self.cluster = cluster

        # Reload cluster-specific config_lsf if exists; rebind the module-level
        # config_lsf so downstream reads (db_path, cleanup_expire_days) pick up
        # the cluster-specific overrides. lmstat settings are not in config_lsf
        # (they live in config_license.py).
        reloaded = common_config.reload_config_for_cluster(cluster)

        if reloaded is not None:
            config_lsf = reloaded

        if cluster:
            self.db_path = common_db_path.resolve_db_path(config_lsf, 'lsf', cluster) + '/' + str(cluster)

        # Data retention days for cleanup (after cluster config_lsf reload)
        default_cleanup_expire_days = {
            'job': 30,
            'job_data': 30,
            'user': 365,
            'queue': 365,
            'queue_host_mapping': 365,
            'group_host_mapping': 365,
            'host_dynamic': 365,
            'host_load': 365,
            'host_static': 365,
            'utilization': 365,
            'utilization_day': 365,
        }

        if hasattr(config_lsf, 'cleanup_expire_days') and isinstance(config_lsf.cleanup_expire_days, dict):
            # Old configs still name the pre-rename keys 'host'/'load'; map them
            # so a site-customized retention is not silently ignored
            legacy_keys = {'host': 'host_dynamic', 'load': 'host_load'}
            custom_days = {}

            for (key, value) in config_lsf.cleanup_expire_days.items():
                custom_days[legacy_keys.get(key, key)] = value

            default_cleanup_expire_days.update(custom_days)

        self.cleanup_expire_days = default_cleanup_expire_days

        # Define db paths for job/job_data/user (created just below)
        self.job_db_path = str(self.db_path) + '/job'
        self.job_data_db_path = str(self.db_path) + '/job_data'
        self.user_db_path = str(self.db_path) + '/user'

        # Sampling data is written by the dedicated sampler (owner) and only
        # read by others via the GUI, so these dirs are 0o755 (owner-writable)
        common.create_dir(self.db_path, 0o755)
        common.create_dir(self.job_db_path, 0o755)
        common.create_dir(self.job_data_db_path, 0o755)
        common.create_dir(self.user_db_path, 0o755)

    def check_cluster_info(self):
        """
        Make sure LSF or Openlava environment exists.
        """
        (tool, tool_version, cluster, master) = common_lsf.get_lsid_info()

        if tool == '':
            common.bprint('Not find any LSF or Openlava environment!', date_format='%Y-%m-%d %H:%M:%S', level='Error')
            sys.exit(1)

        return tool, cluster

    def cleanup_db(self):
        """
        Clean up sqlite3 databases based on time-based expiration (self.cleanup_expire_days).
        """
        # Each child exits with the number of its failed cleanups (0 = clean)
        # so the parent's exitcode check below turns per-db failures into
        # cleanup_failures — the loud-failure contract the class docstring
        # promises ("record failures so sampling() decides the exit code").
        # _cleanup_child (module level) is the Process target: its sys.exit
        # runs in the child and becomes the child's exitcode, never a
        # parent-side exit that would skip sampling.
        process_list = []

        for target, args in ((self._cleanup_single_db_files, ()),
                             (self._cleanup_date_dir, (self.user_db_path, 'user')),
                             (self._cleanup_job_data_db, ()),
                             (self._cleanup_date_dir, (self.job_db_path, 'job'))):
            p = Process(target=_cleanup_child, args=(target, args))
            p.start()
            process_list.append(p)

        cleanup_failures = 0

        for p in process_list:
            p.join(timeout=600)

            if p.is_alive():
                common.bprint(f'Cleanup process {p.name} timed out, terminating ...', date_format='%Y-%m-%d %H:%M:%S', level='Warning')
                cleanup_failures += 1
                p.terminate()
                p.join(timeout=10)
            elif p.exitcode not in (0, None):
                common.bprint(f'Cleanup process {p.name} exited with code {p.exitcode}.', date_format='%Y-%m-%d %H:%M:%S', level='Error')
                cleanup_failures += 1

        # Sweep stale/orphaned malformed-suspect counter files left over from
        # the self-heal mechanism (db files deleted by -c, or ranges that
        # stopped sampling). Counter dir lives next to job_data dbs
        try:
            removed = common_sqlite3.cleanup_suspect_counters(self.job_data_db_path)

            if removed > 0:
                common.bprint(f'Removed {removed} stale malformed-suspect counter file(s) under "{self.job_data_db_path}".', date_format='%Y-%m-%d %H:%M:%S')
        except Exception as error:
            common.bprint(f'*Warning* Failed to sweep suspect counters under "{self.job_data_db_path}": {error}', date_format='%Y-%m-%d %H:%M:%S', level='Warning')

        # 清理子进程失败要上报，但不能在这里 sys.exit：cleanup 在采样前执行，
        # -c 与采样 flag 组合运行时提前退出会跳过整轮采样、造成数据断档。
        # 计数交给 sampling() 在采样跑完后统一决定退出码。
        if cleanup_failures > 0:
            common.bprint(f'{cleanup_failures} cleanup process(es) failed; cleanup is incomplete.',
                          date_format='%Y-%m-%d %H:%M:%S', level='Error')

        return cleanup_failures

    def _cleanup_date_dir(self, dir_path, item_name):
        """
        Clean up date-based db directory (job/ or user/).
        Remove YYYYMMDD.db files older than expire_days.
        Returns the number of failed removals (the parent counts them into
        the cleanup exit code).
        """
        failed_count = 0

        if not os.path.exists(dir_path):
            return failed_count

        expire_days = self.cleanup_expire_days.get(item_name, 30)
        today = datetime.datetime.today()
        common.bprint(f'>>> Clean up "{dir_path}" (remove data older than {expire_days} days) ...', date_format='%Y-%m-%d %H:%M:%S')

        removed_count = 0

        for db_file_name in os.listdir(dir_path):
            if not db_file_name.endswith('.db'):
                continue

            date_str = db_file_name.replace('.db', '')

            try:
                file_date = datetime.datetime.strptime(date_str, '%Y%m%d')
            except ValueError:
                continue

            if (today - file_date).days > expire_days:
                db_file = os.path.join(dir_path, db_file_name)

                try:
                    os.remove(db_file)
                    removed_count += 1
                except Exception as error:
                    failed_count += 1
                    common.bprint(f'Failed on removing "{db_file}": {error}', date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)

        if removed_count > 0:
            common.bprint(f'Removed {removed_count} expired db files.', date_format='%Y-%m-%d %H:%M:%S', indent=4)

        return failed_count

    def _cleanup_job_data_db(self):
        """
        Clean up job_data/ db files by deleting rows with sample_second older than expire_days.
        Remove empty db files after cleanup.
        Returns the number of failed files (the parent counts them into the
        cleanup exit code).
        """
        failed_count = 0

        if not os.path.exists(self.job_data_db_path):
            return failed_count

        expire_days = self.cleanup_expire_days.get('job_data', 30)
        expire_second = int(time.time()) - expire_days * 86400
        common.bprint(f'>>> Clean up "{self.job_data_db_path}" (remove data older than {expire_days} days) ...', date_format='%Y-%m-%d %H:%M:%S')

        # Size the work once: the progress line needs a denominator, and a
        # per-file getsize inside the loop would add an extra stat per file.
        name_list = []
        total_bytes = 0

        with os.scandir(self.job_data_db_path) as scan_iter:
            for entry in scan_iter:
                if not entry.name.endswith('.db'):
                    continue

                name_list.append(entry.name)

                try:
                    total_bytes += entry.stat().st_size
                except OSError:
                    pass

        scanned_files = 0
        scanned_bytes = 0
        deleted_rows = 0
        removed_files = 0
        started_second = time.time()
        last_report_second = started_second

        for db_file_name in name_list:
            scanned_files += 1

            db_file = os.path.join(self.job_data_db_path, db_file_name)

            try:
                scanned_bytes += os.path.getsize(db_file)
            except OSError:
                pass

            (result, db_conn) = common_sqlite3.connect_db_file(db_file, mode='write')

            if result == 'passed':
                try:
                    curs = db_conn.cursor()
                    curs.execute("DELETE FROM job_data WHERE sample_second < ?", (expire_second,))
                    deleted = curs.rowcount
                    curs.close()
                    db_conn.commit()
                    deleted_rows += deleted

                    if deleted > 0:
                        common.bprint(f'Deleted {deleted} expired rows from "{db_file_name}".', date_format='%Y-%m-%d %H:%M:%S', indent=4)

                    # Remove empty db file; non-empty ones keep their freed
                    # pages for reuse, except when too many pages are dead.
                    # Emptiness only needs one row: COUNT(*) walks the whole
                    # PK index, which dominated this cleanup on NFS.
                    curs = db_conn.cursor()
                    curs.execute("SELECT 1 FROM job_data LIMIT 1")
                    is_empty = curs.fetchone() is None
                    curs.close()

                    if is_empty:
                        try:
                            db_conn.close()
                            os.remove(db_file)
                            removed_files += 1
                            common.bprint(f'Removed empty file "{db_file_name}".', date_format='%Y-%m-%d %H:%M:%S', indent=4)
                        except Exception as error:
                            common.bprint(f'Failed on removing empty file "{db_file_name}": {error}', date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                    else:
                        _vacuum_if_bloated(db_conn, db_file_name)
                except Exception as error:
                    failed_count += 1
                    common.bprint(f'Failed on cleaning up "{db_file_name}": {error}', date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
                finally:
                    db_conn.close()
            else:
                # A db that exists but cannot be opened is a cleanup failure,
                # not a silent skip: the retention policy is not being
                # applied to it (same loud-failure contract as above).
                failed_count += 1
                common.bprint(f'Failed on connecting "{db_file_name}" for cleanup ({result}).', date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)

            now = time.time()

            if (scanned_files % JOB_DATA_PROGRESS_FILE_INTERVAL == 0
                    or now - last_report_second >= JOB_DATA_PROGRESS_SECOND_INTERVAL):
                common.bprint(f'job_data cleanup progress: {scanned_files}/{len(name_list)} files, '
                              f'{_format_bytes(scanned_bytes)}/{_format_bytes(total_bytes)}, {now - started_second:.0f}s elapsed.',
                              date_format='%Y-%m-%d %H:%M:%S', indent=4)
                last_report_second = now

        common.bprint(f'job_data cleanup done: {scanned_files} files scanned, {_format_bytes(total_bytes)}, '
                      f'{deleted_rows} expired rows deleted, {removed_files} empty file(s) removed, '
                      f'{time.time() - started_second:.0f}s.',
                      date_format='%Y-%m-%d %H:%M:%S', indent=4)

        return failed_count

    def _cleanup_single_db_files(self):
        """
        Clean up single-file databases (queue.db, queue_host_mapping.db,
        group_host_mapping.db, host_dynamic.db, host_load.db, utilization.db,
        utilization_day.db) by deleting rows older than expire_days.
        Uses sample_second (INTEGER PK) for most dbs, sample_date (TEXT PK) for utilization_day.

        host_static.db is intentionally excluded: it is a change-point table
        (only writes when a host's spec changes) and stays at a few hundred
        rows. Deleting old rows would drop the only record still in effect for
        a host whose spec has not changed within the retention window.
        Returns the number of failed dbs (the parent counts them into the
        cleanup exit code).
        """
        failed_count = 0
        item_list = ['queue', 'queue_host_mapping', 'group_host_mapping', 'host_dynamic', 'host_load', 'utilization', 'utilization_day']

        for item in item_list:
            item_db_file = str(self.db_path) + '/' + str(item) + '.db'

            if not os.path.exists(item_db_file):
                continue

            expire_days = self.cleanup_expire_days.get(item, 365)
            common.bprint(f'>>> Clean up "{item_db_file}" (remove data older than {expire_days} days) ...', date_format='%Y-%m-%d %H:%M:%S')

            (result, item_db_conn) = common_sqlite3.connect_db_file(item_db_file, mode='write')

            if result == 'passed':
                try:
                    item_table_list = common_sqlite3.get_sql_table_list(item_db_file, item_db_conn)
                    total_deleted = 0

                    if item == 'utilization_day':
                        expire_date = (datetime.datetime.today() - datetime.timedelta(days=expire_days)).strftime('%Y%m%d')

                        for item_table_name in item_table_list:
                            curs = item_db_conn.cursor()
                            curs.execute(f"DELETE FROM '{item_table_name}' WHERE sample_date < ?", (expire_date,))
                            total_deleted += curs.rowcount
                            curs.close()
                    else:
                        expire_second = int(time.time()) - expire_days * 86400

                        for item_table_name in item_table_list:
                            curs = item_db_conn.cursor()
                            curs.execute(f"DELETE FROM '{item_table_name}' WHERE sample_second < ?", (expire_second,))
                            total_deleted += curs.rowcount
                            curs.close()

                    item_db_conn.commit()

                    if total_deleted > 0:
                        common.bprint(f'Deleted {total_deleted} expired rows from {len(item_table_list)} tables.', date_format='%Y-%m-%d %H:%M:%S', indent=4)
                        # Freed pages stay in the file for reuse; VACUUM only
                        # when too many are dead (see _vacuum_if_bloated)
                        _vacuum_if_bloated(item_db_conn, os.path.basename(item_db_file))
                except Exception as error:
                    failed_count += 1
                    common.bprint(f'Failed on cleaning up "{item_db_file}": {error}', date_format='%Y-%m-%d %H:%M:%S', level='Warning')
                finally:
                    item_db_conn.close()
            else:
                # Same loud-failure contract as the job_data cleanup: a db
                # that exists but cannot be opened is a real cleanup failure.
                failed_count += 1
                common.bprint(f'Failed on connecting "{item_db_file}" for cleanup ({result}).', date_format='%Y-%m-%d %H:%M:%S', level='Warning')

        return failed_count

    def scan_finished_jobs(self):
        """
        Scan all retained finished jobs once and group them by finished date.

        Returns (date_bjobs_dic, skipped_jobs, total_jobs).
        """
        bjobs_dic = common_lsf.get_bjobs_uf_info('bjobs -u all -d -UF', stream=True, strict=True)

        # Re-organize jobs_dic with finished_date
        date_bjobs_dic = {}
        skipped_jobs = 0

        for job in bjobs_dic.keys():
            finished_date = get_finished_date(bjobs_dic[job])

            if not finished_date:
                skipped_jobs += 1
                continue

            if finished_date not in date_bjobs_dic:
                date_bjobs_dic[finished_date] = {}

            date_bjobs_dic[finished_date][job] = bjobs_dic[job]

        return date_bjobs_dic, skipped_jobs, len(bjobs_dic.keys())

    def sample_job_info(self):
        """
        Sample (finished) job information.
        """
        common.bprint('>>> Sampling job info ...', date_format='%Y-%m-%d %H:%M:%S')
        common.bprint('* bjobs -u all -d -UF (all finished jobs still retained by mbatchd)', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        common.bprint('* Hint (job): scans all retained finished jobs; window = LSF CLEAN_PERIOD (site-configured, see "bparams -l").', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        t_start = time.time()
        (date_bjobs_dic, skipped_jobs, total_jobs) = self.scan_finished_jobs()

        common.bprint('* Saving finished job information ...', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        new_job_count = self._write_job_dbs(date_bjobs_dic)

        skipped_text = f', {skipped_jobs} without finished date' if skipped_jobs else ''
        common.bprint(f'Done (job: {total_jobs} jobs, {new_job_count} new{skipped_text}, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)

    def sample_job_user_info(self):
        """
        Sample (finished) job and user information with one shared bjobs scan.

        -j and -u need the same retained-window sweep, so when both are
        selected the scan/parse cost is paid once and both writers are fed
        from the same snapshot.
        """
        common.bprint('>>> Sampling job and user info (one shared scan) ...', date_format='%Y-%m-%d %H:%M:%S')
        common.bprint('* bjobs -u all -d -UF (all finished jobs still retained by mbatchd)', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        common.bprint('* Hint (job+user): one scan feeds both writers; window = LSF CLEAN_PERIOD (site-configured, see "bparams -l").', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        t_start = time.time()
        (date_bjobs_dic, skipped_jobs, total_jobs) = self.scan_finished_jobs()

        common.bprint('* Saving finished job information ...', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        job_write_error = None

        try:
            new_job_count = self._write_job_dbs(date_bjobs_dic)
        except Exception as error:
            # The job db and the user db are independent stores: a job write
            # failure must not skip the user write (the same scan feeds both);
            # the error is re-raised after the user write so the child process
            # still exits non-zero (loud-failure contract)
            job_write_error = error

        common.bprint('* Saving user job information ...', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        new_user_job_count = self._write_user_dbs(date_bjobs_dic)

        if job_write_error is not None:
            raise job_write_error

        skipped_text = f', {skipped_jobs} without finished date' if skipped_jobs else ''
        common.bprint(f'Done (job: {total_jobs} jobs, {new_job_count} new{skipped_text}, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        common.bprint(f'Done (user: {total_jobs} jobs, {new_user_job_count} new, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)

    def _write_job_dbs(self, date_bjobs_dic):
        """
        Write finished job information into job/<finished_date>.db.
        Returns the number of newly written rows.
        """
        key_list = ['job', 'job_name', 'job_description', 'user', 'project', 'status', 'interactive_mode', 'queue', 'command', 'submitted_from', 'submitted_time', 'cwd', 'processors_requested', 'requested_resources', 'span_hosts', 'rusage_mem', 'specified_hosts', 'started_on', 'started_time', 'finished_time', 'exit_code', 'term_signal', 'cpu_time', 'idle_factor', 'mem', 'swap', 'run_limit', 'pids', 'max_mem', 'avg_mem', 'pending_reasons', 'job_info']
        key_type_list = ['PRIMARY KEY', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT']
        key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)
        new_job_count = 0
        failed_job_db_list = []

        for finished_date in date_bjobs_dic.keys():
            finished_date_db_file = str(self.job_db_path) + '/' + str(finished_date) + '.db'
            common.bprint(f'Writing {finished_date_db_file} ...', date_format='%Y-%m-%d %H:%M:%S', indent=6)
            (result, finished_date_db_conn) = common_sqlite3.connect_db_file(finished_date_db_file, mode='write')

            if result != 'passed':
                # Connect failure must reach the exit code without skipping the
                # other dates: collect and raise after the loop.
                failed_job_db_list.append(finished_date_db_file)
                continue

            if result == 'passed':
                try:
                    create_ok = common_sqlite3.create_sql_table(finished_date_db_file, finished_date_db_conn, 'job', key_string, commit=False)

                    # A False return means the write did not land (locked conn,
                    # unrecoverable heal); commit() would be a silent no-op and
                    # the run would still exit 0 without any rows
                    if not create_ok:
                        raise RuntimeError(f'Failed to create table "job" on db file "{finished_date_db_file}".')

                    # Incremental write: jobs already stored in this date db skip
                    # the value-string build and the per-row INSERT. A re-run
                    # only pays for newly finished jobs; self-healing is kept —
                    # a job missed by an earlier run is not in the set and is
                    # inserted as usual
                    existing_job_set = {row[0] for row in finished_date_db_conn.execute('SELECT job FROM job')}

                    for job in date_bjobs_dic[finished_date].keys():
                        if job in existing_job_set:
                            continue

                        value_list = [job, date_bjobs_dic[finished_date][job]['job_name'], date_bjobs_dic[finished_date][job]['job_description'], date_bjobs_dic[finished_date][job]['user'], date_bjobs_dic[finished_date][job]['project'], date_bjobs_dic[finished_date][job]['status'], date_bjobs_dic[finished_date][job]['interactive_mode'], date_bjobs_dic[finished_date][job]['queue'], date_bjobs_dic[finished_date][job]['command'], date_bjobs_dic[finished_date][job]['submitted_from'], date_bjobs_dic[finished_date][job]['submitted_time'], date_bjobs_dic[finished_date][job]['cwd'], date_bjobs_dic[finished_date][job]['processors_requested'], date_bjobs_dic[finished_date][job]['requested_resources'], date_bjobs_dic[finished_date][job]['span_hosts'], date_bjobs_dic[finished_date][job]['rusage_mem'], date_bjobs_dic[finished_date][job]['specified_hosts'], date_bjobs_dic[finished_date][job]['started_on'], date_bjobs_dic[finished_date][job]['started_time'], date_bjobs_dic[finished_date][job]['finished_time'], date_bjobs_dic[finished_date][job]['exit_code'], date_bjobs_dic[finished_date][job]['term_signal'], date_bjobs_dic[finished_date][job]['cpu_time'], date_bjobs_dic[finished_date][job]['idle_factor'], date_bjobs_dic[finished_date][job]['mem'], date_bjobs_dic[finished_date][job]['swap'], ' '.join(date_bjobs_dic[finished_date][job]['run_limit']), ' '.join(date_bjobs_dic[finished_date][job]['pids']), date_bjobs_dic[finished_date][job]['max_mem'], date_bjobs_dic[finished_date][job]['avg_mem'], ' '.join(date_bjobs_dic[finished_date][job]['pending_reasons']), date_bjobs_dic[finished_date][job]['job_info']]
                        value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                        insert_ok = common_sqlite3.insert_into_sql_table(finished_date_db_file, finished_date_db_conn, 'job', value_string, commit=False)

                        if not insert_ok:
                            raise RuntimeError(f'Failed to insert job {job} into db file "{finished_date_db_file}".')

                        new_job_count += 1

                    finished_date_db_conn.commit()
                except Exception as error:
                    common.bprint(f'Failed on sampling job info for {finished_date}: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                    # A failed sampler must not exit 0: re-raise so the child
                    # process exits non-zero and the parent counts sampler_failures
                    raise
                finally:
                    finished_date_db_conn.close()

        if failed_job_db_list:
            raise RuntimeError(f'Failed to connect job db: {", ".join(failed_job_db_list)}')

        return new_job_count

    def get_bjobs_mem_idle_factor_info(self):
        """
        Get running job mem and idle_factor with "bjobs -u all -r -UF".
        Returns dict: {jobid: {'mem': <MB>, 'idle_factor': <float>}, ...}
        The mem field from get_bjobs_uf_info() is already converted to MB.
        """
        bjobs_dic = common_lsf.get_bjobs_uf_info('bjobs -u all -r -UF', strict=True)

        my_dic = {}

        for job, info in bjobs_dic.items():
            mem = info.get('mem', '')
            idle_factor = info.get('idle_factor', '')

            if mem == '':
                mem = 0

            if idle_factor:
                try:
                    idle_factor = round(float(idle_factor), 2)
                except (ValueError, TypeError):
                    idle_factor = ''

            my_dic[job] = {'mem': mem, 'idle_factor': idle_factor}

        return my_dic

    def _write_job_data_db(self, job_range_dic, bjobs_dic):
        """
        Write job mem and idle_factor data to job_data DB files using single-table schema.
        Detects recycled job IDs by checking time gap and removes stale data.
        """
        # A 24h idle gap is a conservative recycled-job-ID heuristic; it is
        # independent of LSF CLEAN_PERIOD (the bjobs -d retention window).
        stale_gap = 24 * 3600
        batch_size = 500
        failed_job_data_db_list = []

        for job_range in job_range_dic.keys():
            db_file = str(self.job_data_db_path) + '/' + str(job_range) + '.db'

            (result, db_conn) = common_sqlite3.connect_db_file(db_file, mode='write')

            if result != 'passed':
                # Connect failure must reach the exit code without skipping the
                # other ranges: collect and raise after the loop.
                failed_job_data_db_list.append(db_file)
                continue

            if result == 'passed':
                try:
                    db_conn.execute('PRAGMA synchronous=NORMAL')
                    curs = db_conn.cursor()
                    curs.execute("CREATE TABLE IF NOT EXISTS job_data (job_id TEXT, sample_second INTEGER, sample_time TEXT, mem TEXT, idle_factor TEXT, PRIMARY KEY (job_id, sample_second))")

                    # Detect and remove stale data from recycled job IDs (batched to avoid SQLite variable limit)
                    job_list = job_range_dic[job_range]
                    stale_jobs = []

                    for i in range(0, len(job_list), batch_size):
                        batch = job_list[i:i + batch_size]
                        placeholders = ','.join(['?'] * len(batch))
                        curs.execute(f"SELECT job_id, MAX(sample_second) FROM job_data WHERE job_id IN ({placeholders}) GROUP BY job_id", batch)
                        stale_jobs.extend([row[0] for row in curs.fetchall() if self.sample_second - row[1] > stale_gap])

                    if stale_jobs:
                        for i in range(0, len(stale_jobs), batch_size):
                            batch = stale_jobs[i:i + batch_size]
                            placeholders = ','.join(['?'] * len(batch))
                            curs.execute(f"DELETE FROM job_data WHERE job_id IN ({placeholders})", batch)

                    rows = [(job, self.sample_second, self.sample_time, str(bjobs_dic[job]['mem']), str(bjobs_dic[job]['idle_factor'])) for job in job_list]
                    curs.executemany("INSERT OR IGNORE INTO job_data VALUES (?, ?, ?, ?, ?)", rows)

                    curs.close()
                    db_conn.commit()
                except Exception as error:
                    common.bprint(f'Failed on writing job data to "{db_file}": {error}', date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)

                    # A failed sampler must not exit 0: re-raise so the child
                    # process exits non-zero and the parent counts sampler_failures
                    raise
                finally:
                    db_conn.close()

        if failed_job_data_db_list:
            raise RuntimeError(f'Failed to connect job_data db: {", ".join(failed_job_data_db_list)}')

    def sample_job_mem_info(self):
        """
        Sample (running) job mem and idle_factor, save to job_data/ with single-table schema.
        """
        common.bprint('>>> Sampling job mem/idle_factor info ...', date_format='%Y-%m-%d %H:%M:%S')
        common.bprint('* bjobs -u all -r -UF (running jobs: memory/idle scan)', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        common.bprint('* Hint (job_mem): usually 1-2 minutes.', date_format='%Y-%m-%d %H:%M:%S', indent=4)

        t0 = time.time()
        bjobs_dic = self.get_bjobs_mem_idle_factor_info()
        t1 = time.time()
        job_list = list(bjobs_dic.keys())
        job_range_dic = common.get_job_range_dic(job_list, range_size=100000)
        self._write_job_data_db(job_range_dic, bjobs_dic)
        t2 = time.time()

        common.bprint(f'Done (job_mem: {len(job_list)} jobs, bjobs {t1 - t0:.1f}s, db_write {t2 - t1:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)

    def sample_queue_info(self):
        """
        Sample queue info and save it into sqlite db.
        """
        common.bprint('>>> Sampling queue info ...', date_format='%Y-%m-%d %H:%M:%S')
        t_start = time.time()

        # Each sampler migrates only its own db, so queues and utilization
        # migrate in parallel instead of serially before the forks. Gated by
        # PRAGMA user_version: a migrated file costs one pragma read.
        common_db_migrate.migrate_columns_if_needed(str(self.db_path), 'queue.db')

        queue_db_file = str(self.db_path) + '/queue.db'
        (result, queue_db_conn) = common_sqlite3.connect_db_file(queue_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect queue db "{queue_db_file}".')

        if result == 'passed':
            try:
                queue_table_list = common_sqlite3.get_sql_table_list(queue_db_file, queue_db_conn)
                bhosts_dic = common_lsf.get_bhosts_info(strict=True)
                queue_host_dic = common_lsf.get_queue_host_info(strict=True)
                bqueues_dic = common_lsf.get_bqueues_info(strict=True)
                lshosts_dic = common_lsf.get_lshosts_info(strict=True)
                queue_list = bqueues_dic.get('QUEUE_NAME', []) + ['ALL']

                # Member-host lookups for the NCPUS/MEM totals: same
                # aggregation basis as the TOTAL slot sum (host name -> index)
                lshosts_index_dic = {host: index for (index, host) in enumerate(lshosts_dic.get('HOST_NAME', []))}
                # host name -> first row index. The per-queue slot sum below used
                # to call list.index() once per member host (O(Q*H^2)); the dict
                # keeps the first occurrence, matching list.index().
                bhosts_index_dic = {}

                for (index, host) in enumerate(bhosts_dic['HOST_NAME']):
                    bhosts_index_dic.setdefault(host, index)

                def _queue_resource(queue):
                    """(ncpus, maxmem_gb) summed over the queue's member hosts.

                    lshosts prints ncpus/maxmem for every host; a host that is
                    missing or reports no value contributes 0, matching how the
                    slot total skips unparsable MAX values. 'ALL' is not a real
                    queue name in the mapping, so it sums every lshosts host —
                    the same basis as the ALL slot total.
                    """
                    member_hosts = queue_host_dic.get(queue, []) if queue != 'ALL' else list(lshosts_index_dic.keys())
                    ncpus = 0
                    maxmem_gb = 0.0

                    for queue_host in member_hosts:
                        if queue_host in lshosts_index_dic:
                            k = lshosts_index_dic[queue_host]
                            ncpus_value = lshosts_dic.get('ncpus', [''])[k] if k < len(lshosts_dic.get('ncpus', [])) else ''
                            maxmem_value = lshosts_dic.get('maxmem', [''])[k] if k < len(lshosts_dic.get('maxmem', [])) else ''

                            if re.match(r'^\d+$', str(ncpus_value)):
                                ncpus += int(ncpus_value)

                            maxmem_match = re.match(r'^(\d+(?:\.\d+)?)[_]?([MGTmgt])$', str(maxmem_value))

                            if maxmem_match:
                                value = float(maxmem_match.group(1))
                                unit = maxmem_match.group(2).upper()

                                if unit == 'M':
                                    maxmem_gb += value / 1024
                                elif unit == 'G':
                                    maxmem_gb += value
                                elif unit == 'T':
                                    maxmem_gb += value * 1024

                    return (ncpus, round(maxmem_gb, 1))

                # PRIO/STATUS/PJOBS/RSV are appended after the counters.
                # MAX / JL/U / JL/P / JL/H are skipped on purpose: nearly every
                # queue reports "-" for them (configuration, not per-sample
                # state). The column order matches common_db_migrate's
                # COLUMN_MIGRATIONS so the in-place ALTER matches positional
                # INSERTs written by a fresh sampler.
                # NCPUS/MEM: member-host physical totals (same aggregation as
                # TOTAL slots) so the RESOURCE curves can show a queue's real
                # cores and GB without re-joining lshosts history.
                key_list = ['sample_second', 'sample_time', 'TOTAL', 'NJOBS', 'PEND', 'RUN',
                            'SUSP', 'PRIO', 'STATUS', 'PJOBS', 'RSV', 'NCPUS', 'MEM']
                key_type_list = ['INTEGER PRIMARY KEY', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT',
                                 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT']
                key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)

                def _bq(key, index):
                    """One bqueues cell by name, '' when the column is absent."""
                    values = bqueues_dic.get(key)

                    if not values or index >= len(values):
                        return ''

                    return values[index]

                for i in range(len(queue_list)):
                    queue = queue_list[i]
                    queue_table_name = 'queue_' + str(queue)

                    if queue_table_name not in queue_table_list:
                        common_sqlite3.must_write(common_sqlite3.create_sql_table(queue_db_file, queue_db_conn, queue_table_name, key_string, commit=False), 'create_sql_table queue_db_file')

                    # An existing table that predates PRIO/STATUS/PJOBS/RSV is
                    # already extended by migrate_columns_if_needed at the top
                    # of this sampler (gated by user_version). Re-walking every
                    # table here would undo that gate and cost ~13s/run on a
                    # 1400-host cluster, so the per-table ALTER was removed.

                    total_slots = 0

                    if queue == 'ALL':
                        for host_max in bhosts_dic['MAX']:
                            if re.match(r'^\d+$', host_max):
                                total_slots += int(host_max)

                        total = total_slots
                        njobs = sum([int(i) for i in bqueues_dic['NJOBS'] if re.match(r'^\d+$', str(i))])
                        pend = sum([int(i) for i in bqueues_dic['PEND'] if re.match(r'^\d+$', str(i))])
                        run = sum([int(i) for i in bqueues_dic['RUN'] if re.match(r'^\d+$', str(i))])
                        susp = sum([int(i) for i in bqueues_dic['SUSP'] if re.match(r'^\d+$', str(i))])
                        pjobs = sum([int(i) for i in bqueues_dic.get('PJOBS', []) if re.match(r'^\d+$', str(i))])
                        rsv = sum([int(i) for i in bqueues_dic.get('RSV', []) if re.match(r'^\d+$', str(i))])
                        prio = ''
                        status = ''
                        (ncpus, mem_gb) = _queue_resource('ALL')
                    elif queue == 'lost_and_found':
                        total = 'N/A'
                        njobs, pend = _bq('NJOBS', i), _bq('PEND', i)
                        run, susp = _bq('RUN', i), _bq('SUSP', i)
                        prio, status = _bq('PRIO', i), _bq('STATUS', i)
                        pjobs, rsv = _bq('PJOBS', i), _bq('RSV', i)
                        ncpus, mem_gb = 'N/A', 'N/A'
                    else:
                        for queue_host in queue_host_dic.get(queue, []):
                            if queue_host in bhosts_index_dic:
                                host_index = bhosts_index_dic[queue_host]
                                host_max = bhosts_dic['MAX'][host_index]

                                if re.match(r'^\d+$', host_max):
                                    total_slots += int(host_max)

                        total = total_slots
                        njobs, pend = _bq('NJOBS', i), _bq('PEND', i)
                        run, susp = _bq('RUN', i), _bq('SUSP', i)
                        prio, status = _bq('PRIO', i), _bq('STATUS', i)
                        pjobs, rsv = _bq('PJOBS', i), _bq('RSV', i)
                        (ncpus, mem_gb) = _queue_resource(queue)

                    value_list = [self.sample_second, self.sample_time, total, njobs, pend, run,
                                  susp, prio, status, pjobs, rsv, ncpus, mem_gb]

                    value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                    common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(queue_db_file, queue_db_conn, queue_table_name, value_string, commit=False), 'insert_into_sql_table queue_db_file')

                queue_db_conn.commit()
                common.bprint(f'Done (queue: {len(queue_list)} queues, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on sampling queue info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                queue_db_conn.close()

    def sample_host_info(self):
        """
        Sample host dynamic info and save it into sqlite db.
        """
        common.bprint('>>> Sampling host info ...', date_format='%Y-%m-%d %H:%M:%S')
        t_start = time.time()

        # First run after upgrade: migrate the legacy host.db to host_dynamic.db
        # (no-op once migrated, or when there was no legacy file).
        # A failed migration must NOT fall through to creating an empty
        # host_dynamic.db: the next run would then see the empty file as
        # "exists" and the legacy history would be stranded forever.
        migration = common_db_migrate.migrate_if_needed(str(self.db_path), 'host.db')

        if migration == 'failed':
            raise RuntimeError('host.db migration failed; refusing to create an empty'
                               ' host_dynamic.db (legacy history would be stranded)')

        host_db_file = str(self.db_path) + '/host_dynamic.db'
        (result, host_db_conn) = common_sqlite3.connect_db_file(host_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect db "{host_db_file}".')

        if result == 'passed':
            try:
                host_table_list = common_sqlite3.get_sql_table_list(host_db_file, host_db_conn)
                bhosts_dic = common_lsf.get_bhosts_info(strict=True)
                host_list = bhosts_dic['HOST_NAME']

                key_list = ['sample_second', 'sample_time', 'STATUS', 'JL/U', 'MAX', 'NJOBS', 'RUN', 'SSUSP', 'USUSP', 'RSV']
                key_type_list = ['INTEGER PRIMARY KEY', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT']
                key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)

                for i in range(len(host_list)):
                    host = host_list[i]
                    host_table_name = 'host_' + str(host)

                    if host_table_name not in host_table_list:
                        common_sqlite3.must_write(common_sqlite3.create_sql_table(host_db_file, host_db_conn, host_table_name, key_string, commit=False), 'create_sql_table host_db_file')

                    value_list = [self.sample_second, self.sample_time, bhosts_dic['STATUS'][i], bhosts_dic['JL/U'][i], bhosts_dic['MAX'][i], bhosts_dic['NJOBS'][i], bhosts_dic['RUN'][i], bhosts_dic['SSUSP'][i], bhosts_dic['USUSP'][i], bhosts_dic['RSV'][i]]
                    value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                    common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(host_db_file, host_db_conn, host_table_name, value_string, commit=False), 'insert_into_sql_table host_db_file')

                host_db_conn.commit()
                common.bprint(f'Done (host: {len(host_list)} hosts, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on sampling host info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                host_db_conn.close()

    def sample_load_info(self):
        """
        Sample host load info and save it into sqlite db.
        """
        common.bprint('>>> Sampling host load info ...', date_format='%Y-%m-%d %H:%M:%S')
        t_start = time.time()

        # First run after upgrade: migrate the legacy load.db to host_load.db
        # (no-op once migrated, or when there was no legacy file).
        # Same rule as host: never create an empty host_load.db after a failed
        # migration, or the legacy load history is stranded.
        migration = common_db_migrate.migrate_if_needed(str(self.db_path), 'load.db')

        if migration == 'failed':
            raise RuntimeError('load.db migration failed; refusing to create an empty'
                               ' host_load.db (legacy history would be stranded)')

        load_db_file = str(self.db_path) + '/host_load.db'
        (result, load_db_conn) = common_sqlite3.connect_db_file(load_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect db "{load_db_file}".')

        if result == 'passed':
            try:
                load_table_list = common_sqlite3.get_sql_table_list(load_db_file, load_db_conn)

                if self.tool == 'openlava':
                    lsload_dic = common_lsf.get_lsload_info(command='lsload -l', strict=True)
                else:
                    lsload_dic = common_lsf.get_lsload_info(strict=True)

                host_list = lsload_dic['HOST_NAME']

                # Only the columns we keep are stored; the license-feature
                # columns that "lsload -l" appends are intentionally dropped
                # (license_sample already covers them, and their count varies
                # with the enabled EDA tools, which would break the schema).
                load_keys = ['ut', 'r15s', 'r1m', 'r15m', 'pg', 'ls', 'it', 'io', 'tmp', 'swp', 'mem']
                key_list = ['sample_second', 'sample_time'] + load_keys
                key_type_list = ['INTEGER PRIMARY KEY', 'TEXT'] + ['TEXT'] * len(load_keys)
                key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)

                for i in range(len(host_list)):
                    host = host_list[i]
                    load_table_name = 'load_' + str(host)

                    if load_table_name not in load_table_list:
                        common_sqlite3.must_write(common_sqlite3.create_sql_table(load_db_file, load_db_conn, load_table_name, key_string, commit=False), 'create_sql_table load_db_file')

                    # Update "ut" value
                    if not lsload_dic['ut'][i]:
                        lsload_dic['ut'][i] = '0%'
                    else:
                        ut = re.sub(r'%', '', lsload_dic['ut'][i])

                        if re.match(r'^\d+\.\d+$', ut):
                            ut = str(int(float(ut)))

                        if not re.match(r'^\d+$', str(ut)):
                            ut = '0'
                        elif int(ut) > 100:
                            ut = '100'

                        lsload_dic['ut'][i] = str(ut) + '%'

                    # A dialect that omits a column stores '' rather than
                    # shifting the remaining values into the wrong columns
                    load_values = [_load_column(lsload_dic, key, i) for key in load_keys]
                    value_list = [self.sample_second, self.sample_time] + load_values
                    value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                    common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(load_db_file, load_db_conn, load_table_name, value_string, commit=False), 'insert_into_sql_table load_db_file')

                load_db_conn.commit()
                common.bprint(f'Done (load: {len(host_list)} hosts, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on sampling host load info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                load_db_conn.close()

    def sample_host_static_info(self):
        """
        Sample host static info (lshosts) into host_static.db.

        This is a change-point table: one row per host per spec change, so a
        host that never changes keeps exactly one row. Reading "the config in
        effect at time T" means picking the newest row with sample_second <= T,
        which keeps historical capacity curves truthful after a memory/CPU
        upgrade on a host whose name did not change.
        """
        common.bprint('>>> Sampling host static info ...', date_format='%Y-%m-%d %H:%M:%S')
        t_start = time.time()

        host_db_file = str(self.db_path) + '/host_static.db'
        (result, host_db_conn) = common_sqlite3.connect_db_file(host_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect db "{host_db_file}".')

        if result == 'passed':
            try:
                lshosts_dic = common_lsf.get_lshosts_info(strict=True)
                host_list = lshosts_dic['HOST_NAME']

                # Read-only aggregation is not needed here; the table is one row
                # per change and stays tiny, so we read the current snapshot and
                # diff against it
                host_db_conn.execute('CREATE TABLE IF NOT EXISTS host_config (host TEXT, sample_second INTEGER, sample_time TEXT, "type" TEXT, model TEXT, cpuf TEXT, ncpus TEXT, maxmem TEXT, maxswp TEXT, server TEXT, resources TEXT, PRIMARY KEY (host, sample_second))')

                last_dic = {}

                # Double quotes: "type" is the column, a single-quoted 'type'
                # would be the string literal and the diff would never match
                for row in host_db_conn.execute('SELECT host, "type", model, cpuf, ncpus, maxmem, maxswp, server, resources FROM host_config hc WHERE sample_second = (SELECT MAX(sample_second) FROM host_config h2 WHERE h2.host = hc.host)'):
                    last_dic[row[0]] = tuple(row[1:])

                saved_count = 0

                for i in range(len(host_list)):
                    host = host_list[i]
                    current = tuple(_load_column(lshosts_dic, header_key, i)
                                    for (_column, header_key) in HOST_STATIC_KEYS)

                    if last_dic.get(host) == current:
                        continue

                    value_list = [host, self.sample_second, self.sample_time] + list(current)
                    value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                    common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(host_db_file, host_db_conn, 'host_config', value_string, commit=False), 'insert_into_sql_table host_static.db')
                    saved_count += 1

                host_db_conn.commit()
                common.bprint(f'Done (host_static: {len(host_list)} hosts, {saved_count} changed, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on sampling host static info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                host_db_conn.close()

    def sample_user_info(self):
        """
        Sample user info.
        """
        common.bprint('>>> Sampling user info ...', date_format='%Y-%m-%d %H:%M:%S')
        common.bprint('* bjobs -u all -d -UF (all finished jobs still retained by mbatchd)', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        common.bprint('* Hint (user): same retained finished-job scan; window = LSF CLEAN_PERIOD (site-configured, see "bparams -l").', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        t_start = time.time()
        (date_bjobs_dic, skipped_jobs, total_jobs) = self.scan_finished_jobs()

        common.bprint('* Saving user job information ...', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        new_job_count = self._write_user_dbs(date_bjobs_dic)

        skipped_text = f', {skipped_jobs} without finished date' if skipped_jobs else ''
        common.bprint(f'Done (user: {total_jobs} jobs, {new_job_count} new{skipped_text}, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)

    def _write_user_dbs(self, date_bjobs_dic):
        """
        Write per-user finished job information into user/<finished_date>.db.
        Returns the number of newly written rows.
        """
        key_list = ['job', 'status', 'queue', 'project', 'rusage_mem', 'max_mem']
        key_type_list = ['PRIMARY KEY', 'TEXT', 'TEXT', 'TEXT', 'TEXT', 'TEXT']
        key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)
        new_job_count = 0
        failed_user_db_list = []

        for finished_date in date_bjobs_dic.keys():
            finished_date_db_file = str(self.user_db_path) + '/' + str(finished_date) + '.db'
            common.bprint(f'Writing {finished_date_db_file} ...', date_format='%Y-%m-%d %H:%M:%S', indent=6)
            (result, finished_date_db_conn) = common_sqlite3.connect_db_file(finished_date_db_file, mode='write')

            if result != 'passed':
                # Connect failure must reach the exit code without skipping the
                # other dates: collect and raise after the loop.
                failed_user_db_list.append(finished_date_db_file)
                continue

            if result == 'passed':
                try:
                    user_table_list = common_sqlite3.get_sql_table_list(finished_date_db_file, finished_date_db_conn)

                    # Incremental write (same pattern as the job writer): jobs
                    # already stored in any user table of this date db skip the
                    # value-string build and the per-row INSERT; a job missed by
                    # an earlier run is not in the set and is inserted as usual
                    existing_job_set = set()

                    for user_table_name in user_table_list:
                        existing_job_set.update(row[0] for row in finished_date_db_conn.execute(
                            'SELECT job FROM "' + str(user_table_name) + '"'))

                    # Group this date's jobs by user
                    user_bjobs_dic = {}

                    for job, job_info in date_bjobs_dic[finished_date].items():
                        user_bjobs_dic.setdefault(job_info['user'], {})[job] = job_info

                    for user in user_bjobs_dic:
                        user_table_name = 'user_' + str(user)

                        # Generate sql table (user) if not exitst
                        if user_table_name not in user_table_list:
                            create_ok = common_sqlite3.create_sql_table(finished_date_db_file, finished_date_db_conn, user_table_name, key_string, commit=False)

                            # A False return means the write did not land; the
                            # following inserts would fail per row or land on a
                            # locked conn and the run would still exit 0
                            if not create_ok:
                                raise RuntimeError(f'Failed to create table "{user_table_name}" on db file "{finished_date_db_file}".')

                        for job in user_bjobs_dic[user]:
                            if job in existing_job_set:
                                continue

                            job_info = user_bjobs_dic[user][job]
                            value_list = [job, job_info['status'], job_info['queue'], job_info['project'], job_info['rusage_mem'], job_info['max_mem']]
                            value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                            insert_ok = common_sqlite3.insert_into_sql_table(finished_date_db_file, finished_date_db_conn, user_table_name, value_string, commit=False)

                            if not insert_ok:
                                raise RuntimeError(f'Failed to insert job {job} into table "{user_table_name}" on db file "{finished_date_db_file}".')

                            new_job_count += 1

                    finished_date_db_conn.commit()
                except Exception as error:
                    common.bprint(f'Failed on sampling user info for {finished_date}: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                    # A failed sampler must not exit 0: re-raise so the child
                    # process exits non-zero and the parent counts sampler_failures
                    raise
                finally:
                    finished_date_db_conn.close()

        if failed_user_db_list:
            raise RuntimeError(f'Failed to connect user db: {", ".join(failed_user_db_list)}')

        return new_job_count

    def sample_queue_host_mapping_info(self):
        """
        Sample queue-host mapping info and save into sqlite db.
        Each queue has its own table named 'queue_<queue_name>'.
        Only saves if the mapping is different from the last recorded entry for that queue.
        """
        common.bprint('>>> Sampling queue-host mapping info ...', date_format='%Y-%m-%d %H:%M:%S')
        t_start = time.time()

        # Get current queue-host mapping info; the LSF parsers return {} on
        # command failure, so an empty result must fail loudly instead of
        # reporting a successful "0 saved" run (F9001)
        current_queue_host_dic = common_lsf.get_queue_host_info(strict=True)

        if not current_queue_host_dic:
            raise RuntimeError(f'Failed on sampling queue-host mapping info: "{current_queue_host_dic}" from bqueues/bmgroup, no queue-host mapping found.')

        queue_host_mapping_db_file = str(self.db_path) + '/queue_host_mapping.db'
        (result, queue_host_mapping_db_conn) = common_sqlite3.connect_db_file(queue_host_mapping_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect db "{queue_host_mapping_db_file}".')

        if result == 'passed':
            try:
                queue_host_mapping_table_list = common_sqlite3.get_sql_table_list(queue_host_mapping_db_file, queue_host_mapping_db_conn)

                saved_count = 0
                skipped_count = 0

                for queue, host_list in current_queue_host_dic.items():
                    table_name = 'queue_' + str(queue)
                    hosts_string = ' '.join(host_list)

                    if table_name not in queue_host_mapping_table_list:
                        key_list = ['sample_second', 'sample_time', 'hosts']
                        key_type_list = ['INTEGER PRIMARY KEY', 'TEXT', 'TEXT']
                        key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)
                        common_sqlite3.must_write(common_sqlite3.create_sql_table(queue_host_mapping_db_file, queue_host_mapping_db_conn, table_name, key_string, commit=False), 'create_sql_table queue_host_mapping_db_file')

                    # Check if current mapping is same as last recorded mapping for this queue
                    skip_save = False

                    # Get the last recorded entry for this queue
                    last_data = common_sqlite3.get_sql_table_data(queue_host_mapping_db_file, queue_host_mapping_db_conn, table_name, ['hosts'], 'ORDER BY sample_second DESC LIMIT 1')

                    if last_data and 'hosts' in last_data and len(last_data['hosts']) > 0:
                        last_hosts_string = last_data['hosts'][0]
                        last_hosts = sorted(last_hosts_string.split())
                        current_hosts = sorted(host_list)

                        if current_hosts == last_hosts:
                            skip_save = True
                            skipped_count += 1

                    # Insert sql table value only if mapping changed or no previous data
                    if not skip_save:
                        value_list = [self.sample_second, self.sample_time, hosts_string]
                        value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                        common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(queue_host_mapping_db_file, queue_host_mapping_db_conn, table_name, value_string, commit=False), 'insert_into_sql_table queue_host_mapping_db_file')
                        saved_count += 1

                queue_host_mapping_db_conn.commit()

                common.bprint(f'Done (queue-host mapping: {saved_count} saved, {skipped_count} unchanged queues, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on sampling queue-host mapping info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                queue_host_mapping_db_conn.close()

    def sample_host_group_mapping_info(self):
        """
        Sample host group-host mapping info and save into sqlite db.
        Each host group has its own table named 'group_<group_name>'.
        Only saves if the mapping is different from the last recorded entry for that group.
        """
        common.bprint('>>> Sampling host group-host mapping info ...', date_format='%Y-%m-%d %H:%M:%S')
        t_start = time.time()

        # Get current host group-host mapping info; same loud-failure contract
        # as the queue-host mapping sampler (F9002)
        current_group_host_dic = common_lsf.get_bmgroup_info(strict=True)

        if not current_group_host_dic:
            raise RuntimeError(f'Failed on sampling host group mapping info: "{current_group_host_dic}" from bmgroup, no host group mapping found.')

        host_group_mapping_db_file = str(self.db_path) + '/group_host_mapping.db'
        (result, host_group_mapping_db_conn) = common_sqlite3.connect_db_file(host_group_mapping_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect db "{host_group_mapping_db_file}".')

        if result == 'passed':
            try:
                host_group_mapping_table_list = common_sqlite3.get_sql_table_list(host_group_mapping_db_file, host_group_mapping_db_conn)

                saved_count = 0
                skipped_count = 0

                for group, host_list in current_group_host_dic.items():
                    # Generate table name for this group
                    table_name = 'group_' + str(group)
                    hosts_string = ' '.join(host_list)

                    if table_name not in host_group_mapping_table_list:
                        key_list = ['sample_second', 'sample_time', 'hosts']
                        key_type_list = ['INTEGER PRIMARY KEY', 'TEXT', 'TEXT']
                        key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)
                        common_sqlite3.must_write(common_sqlite3.create_sql_table(host_group_mapping_db_file, host_group_mapping_db_conn, table_name, key_string, commit=False), 'create_sql_table host_group_mapping_db_file')

                    # Check if current mapping is same as last recorded mapping for this group
                    skip_save = False

                    # Get the last recorded entry for this group
                    last_data = common_sqlite3.get_sql_table_data(host_group_mapping_db_file, host_group_mapping_db_conn, table_name, ['hosts'], 'ORDER BY sample_second DESC LIMIT 1')

                    if last_data and 'hosts' in last_data and len(last_data['hosts']) > 0:
                        last_hosts_string = last_data['hosts'][0]
                        # Sort hosts for comparison
                        last_hosts = sorted(last_hosts_string.split())
                        current_hosts = sorted(host_list)

                        if current_hosts == last_hosts:
                            skip_save = True
                            skipped_count += 1

                    # Insert sql table value only if mapping changed or no previous data
                    if not skip_save:
                        value_list = [self.sample_second, self.sample_time, hosts_string]
                        value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                        common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(host_group_mapping_db_file, host_group_mapping_db_conn, table_name, value_string, commit=False), 'insert_into_sql_table host_group_mapping_db_file')
                        saved_count += 1

                host_group_mapping_db_conn.commit()

                common.bprint(f'Done (host group mapping: {saved_count} saved, {skipped_count} unchanged groups, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on sampling host group-host mapping info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                host_group_mapping_db_conn.close()

    def sample_utilization_info(self):
        """
        Sample host resource utilization info and save it into sqlite db.
        """
        common.bprint('>>> Sampling utilization info ...', date_format='%Y-%m-%d %H:%M:%S')
        common.bprint('* per-host slot/cpu/mem utilization from bhosts/lsload/lshosts', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        common.bprint('* Hint (utilization): usually 30-60 seconds for a few hundred hosts.', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        t_start = time.time()

        # Self-migration keeps this in the utilization fork, parallel with the
        # queue fork; PRAGMA user_version makes the steady state free.
        common_db_migrate.migrate_columns_if_needed(str(self.db_path), 'utilization.db')

        utilization_db_file = str(self.db_path) + '/utilization.db'
        (result, utilization_db_conn) = common_sqlite3.connect_db_file(utilization_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect db "{utilization_db_file}".')

        if result == 'passed':
            try:
                utilization_table_list = common_sqlite3.get_sql_table_list(utilization_db_file, utilization_db_conn)
                bhosts_dic = common_lsf.get_bhosts_info(strict=True)
                lshosts_dic = common_lsf.get_lshosts_info(strict=True)

                if self.tool == 'openlava':
                    lsload_dic = common_lsf.get_lsload_info(command='lsload -l', strict=True)
                else:
                    lsload_dic = common_lsf.get_lsload_info(strict=True)

                host_list = lsload_dic['HOST_NAME']
                invalid_utilization_list = []

                # Host name -> first row index. The slot/mem lookups below used
                # to scan the whole bhosts/lshosts host list once per host
                # (O(H^2)); the dict keeps the first occurrence, matching the
                # enumerate()+break it replaces.
                bhosts_index_dic = {}

                for (index, host_name) in enumerate(bhosts_dic['HOST_NAME']):
                    bhosts_index_dic.setdefault(host_name, index)

                lshosts_index_dic = {}

                for (index, host_name) in enumerate(lshosts_dic['HOST_NAME']):
                    lshosts_index_dic.setdefault(host_name, index)

                # slot/cpu/mem are the percentages the GUI already reads. The
                # raw absolutes (slot_max/slot_used/maxmem_mb/mem_used_mb) are
                # appended so history keeps the denominator: "80% used" can
                # still be shown as "410 of 512 GB", and a future formula can
                # be replayed. Column order matches common_db_migrate.
                key_list = ['sample_second', 'sample_time', 'slot', 'cpu', 'mem',
                            'slot_max', 'slot_used', 'maxmem_mb', 'mem_used_mb']
                key_type_list = ['INTEGER PRIMARY KEY', 'TEXT', 'TEXT', 'TEXT', 'TEXT',
                                 'TEXT', 'TEXT', 'TEXT', 'TEXT']
                key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)

                for i in range(len(host_list)):
                    host = host_list[i]
                    utilization_table_name = 'utilization_' + str(host)

                    if utilization_table_name not in utilization_table_list:
                        common_sqlite3.must_write(common_sqlite3.create_sql_table(utilization_db_file, utilization_db_conn, utilization_table_name, key_string, commit=False), 'create_sql_table utilization_db_file')

                    # Old tables are already extended by migrate_columns_if_needed
                    # at the top of this sampler (user_version gated); a per-table
                    # PRAGMA walk here would defeat that gate (see queue sampler).

                    # Get slot_utilization
                    slot_utilization = 0
                    slot_max = ''
                    slot_used = ''

                    j = bhosts_index_dic.get(host)

                    if j is not None:
                        if re.match(r'^\d+$', bhosts_dic['NJOBS'][j]) and re.match(r'^\d+$', bhosts_dic['MAX'][j]) and (int(bhosts_dic['MAX'][j]) != 0):
                            slot_utilization = round(int(bhosts_dic['NJOBS'][j]) / int(bhosts_dic['MAX'][j]) * 100, 1)
                            slot_max = bhosts_dic['MAX'][j]
                            slot_used = bhosts_dic['NJOBS'][j]

                            if slot_utilization > 100:
                                invalid_utilization_list.append(f'{host} slot={slot_utilization}%')

                                if bhosts_dic['STATUS'][j] == 'unavail':
                                    slot_utilization = 0.0
                                else:
                                    slot_utilization = 100.0

                    # Get cpu_utilization
                    cpu_utilization = 0

                    if re.match(r'^\d+(\.\d+)?%$', lsload_dic['ut'][i]):
                        cpu_utilization = re.sub('%', '', lsload_dic['ut'][i])

                    # Get mem_utilization
                    mem_utilization = 0
                    maxmem_mb = ''
                    mem_used_mb = ''

                    k = lshosts_index_dic.get(host)

                    if k is not None:
                        if re.match(r'^(\d+(\.[0-9]+)?)[_]?([MGTmgt])$', lshosts_dic['maxmem'][k]) and re.match(r'^(\d+(\.[0-9]+)?)[_]?([MGTmgt])$', lsload_dic['mem'][i]):
                            # Get maxmem with MB
                            maxmem_match = re.match(r'^(\d+(\.[0-9]+)?)[_]?([MGTmgt])$', lshosts_dic['maxmem'][k])
                            maxmem = float(maxmem_match.group(1))
                            maxmem_unit = maxmem_match.group(3).upper()

                            if maxmem_unit == 'G':
                                maxmem = maxmem * 1024
                            elif maxmem_unit == 'T':
                                maxmem = maxmem * 1024 * 1024

                            # Get mem with MB
                            mem_match = re.match(r'^(\d+(\.[0-9]+)?)[_]?([MGTmgt])$', lsload_dic['mem'][i])
                            mem = float(mem_match.group(1))
                            mem_unit = mem_match.group(3).upper()

                            if mem_unit == 'G':
                                mem = mem * 1024
                            elif mem_unit == 'T':
                                mem = mem * 1024 * 1024

                            mem_utilization = round((maxmem - mem) * 100 / maxmem, 1) if maxmem > 0 else 0.0

                            # mem is the free memory lsload reports, so used = max - free
                            maxmem_mb = round(maxmem, 1)
                            mem_used_mb = round(maxmem - mem, 1)

                            if mem_utilization > 100:
                                invalid_utilization_list.append(f'{host} mem={mem_utilization}%')
                                mem_utilization = 100.0

                    value_list = [self.sample_second, self.sample_time, slot_utilization,
                                  cpu_utilization, mem_utilization,
                                  slot_max, slot_used, maxmem_mb, mem_used_mb]
                    value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                    common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(utilization_db_file, utilization_db_conn, utilization_table_name, value_string, commit=False), 'insert_into_sql_table utilization_db_file')

                if invalid_utilization_list:
                    common.bprint('Clamped utilization >100% for: ' + ', '.join(invalid_utilization_list[:10])
                                  + (f' (+{len(invalid_utilization_list) - 10} more)' if len(invalid_utilization_list) > 10 else ''),
                                  date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)

                utilization_db_conn.commit()
                common.bprint(f'Done (utilization: {len(host_list)} hosts, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on sampling utilization info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                utilization_db_conn.close()

    def get_utilization_day_info(self):
        """
        Get current day slot/cpu/mem utilizaiton info from sqlite3 database.
        Return slot/cpu/mem average utilization info with utilization_day_dic.
        """
        utilization_day_dic = {}
        begin_time = f'{self.sample_date} 00:00:00'
        begin_second = time.mktime(time.strptime(begin_time, '%Y%m%d %H:%M:%S'))
        end_time = f'{self.sample_date} 23:59:59'
        end_second = time.mktime(time.strptime(end_time, '%Y%m%d %H:%M:%S'))
        select_condition = f"WHERE sample_second BETWEEN {int(begin_second)} AND {int(end_second)}"

        utilization_db_file = str(self.db_path) + '/utilization.db'

        # Read-only: this function only aggregates rows the utilization sampler
        # wrote. A 'write' connection is wrong twice here: it gets locked out by
        # the sampler's live -journal (yielding an empty day for ALL hosts), and
        # it needlessly creates the db file when it does not exist yet
        (result, utilization_db_conn) = common_sqlite3.connect_db_file(utilization_db_file, mode='read')

        if result == 'passed':
            try:
                utilization_table_list = common_sqlite3.get_sql_table_list(utilization_db_file, utilization_db_conn)
                invalid_day_list = []

                for utilization_table_name in utilization_table_list:
                    # Get current day slot/cpu/mem from sqlite3 database.
                    # The absolute columns may not exist yet on a db that has
                    # not been migrated; read them best-effort so the day
                    # aggregate never fails on a legacy file.
                    day_columns = ['slot', 'cpu', 'mem']
                    available = [row[1] for row in utilization_db_conn.execute(
                        f'PRAGMA table_info("{utilization_table_name}")')]

                    for extra in ('slot_max', 'slot_used', 'maxmem_mb', 'mem_used_mb'):
                        if extra in available:
                            day_columns.append(extra)

                    utilization_db_data_dic = common_sqlite3.get_sql_table_data(utilization_db_file, utilization_db_conn, utilization_table_name, day_columns, select_condition)

                    if utilization_db_data_dic:
                        count = len(utilization_db_data_dic['slot'])

                        def _avg(key):
                            """Mean of one optional column, '' when it is absent or blank."""
                            values = utilization_db_data_dic.get(key)

                            if not values:
                                return ''

                            numeric = []

                            for value in values:
                                try:
                                    numeric.append(float(value))
                                except (TypeError, ValueError):
                                    continue

                            return round(sum(numeric) / len(numeric), 1) if numeric else ''

                        slot_avg_utilization = _avg('slot')
                        cpu_avg_utilization = _avg('cpu')
                        mem_avg_utilization = _avg('mem')

                        if slot_avg_utilization > 100:
                            invalid_day_list.append(f'{utilization_table_name} slot={slot_avg_utilization}%')
                            slot_avg_utilization = 100.0

                        if cpu_avg_utilization > 100:
                            invalid_day_list.append(f'{utilization_table_name} cpu={cpu_avg_utilization}%')
                            cpu_avg_utilization = 100.0

                        if mem_avg_utilization > 100:
                            invalid_day_list.append(f'{utilization_table_name} mem={mem_avg_utilization}%')
                            mem_avg_utilization = 100.0

                        utilization_day_dic[utilization_table_name] = {
                            'slot': slot_avg_utilization, 'cpu': cpu_avg_utilization,
                            'mem': mem_avg_utilization,
                            'slot_max_avg': _avg('slot_max'), 'slot_used_avg': _avg('slot_used'),
                            'maxmem_mb': _avg('maxmem_mb'), 'mem_used_mb': _avg('mem_used_mb'),
                            'count': count,
                        }

                if invalid_day_list:
                    common.bprint('Clamped daily average utilization >100% for: ' + ', '.join(invalid_day_list[:10])
                                  + (f' (+{len(invalid_day_list) - 10} more)' if len(invalid_day_list) > 10 else ''),
                                  date_format='%Y-%m-%d %H:%M:%S', level='Warning', indent=4)
            except Exception as error:
                common.bprint(f'Failed on getting utilization day info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Warning')
            finally:
                utilization_db_conn.close()

        return utilization_day_dic

    def count_utilization_day_info(self):
        """
        Count host resource utilization day average info and save it into sqlite db.
        """
        common.bprint('>>> Counting utilization (day average) info ...', date_format='%Y-%m-%d %H:%M:%S')
        common.bprint('* Hint (utilization_day): computes per-host daily averages; usually 3-6 minutes.', date_format='%Y-%m-%d %H:%M:%S', indent=4)
        t_start = time.time()

        # The day db is a separate file with its own version marker.
        common_db_migrate.migrate_columns_if_needed(str(self.db_path), 'utilization_day.db')

        utilization_day_db_file = str(self.db_path) + '/utilization_day.db'
        (result, utilization_day_db_conn) = common_sqlite3.connect_db_file(utilization_day_db_file, mode='write')

        if result != 'passed':
            raise RuntimeError(f'Failed to connect db "{utilization_day_db_file}".')

        if result == 'passed':
            try:
                utilization_day_table_list = common_sqlite3.get_sql_table_list(utilization_day_db_file, utilization_day_db_conn)
                utilization_day_dic = self.get_utilization_day_info()

                # The day db keeps the percentage averages plus the averaged
                # absolutes, so a daily row can still be read as GB, not only %.
                key_list = ['sample_date', 'slot', 'cpu', 'mem',
                            'slot_max_avg', 'slot_used_avg', 'maxmem_mb', 'mem_used_mb']
                key_type_list = ['TEXT PRIMARY KEY', 'TEXT', 'TEXT', 'TEXT',
                                 'TEXT', 'TEXT', 'TEXT', 'TEXT']
                key_string = common_sqlite3.gen_sql_table_key_string(key_list, key_type_list)

                def _row_values(table_dic):
                    return [self.sample_date, table_dic['slot'], table_dic['cpu'], table_dic['mem'],
                            table_dic.get('slot_max_avg', ''), table_dic.get('slot_used_avg', ''),
                            table_dic.get('maxmem_mb', ''), table_dic.get('mem_used_mb', '')]

                total_hosts = len(utilization_day_dic)
                progress_step = max(total_hosts // 10, 1)

                for index, (utilization_day_table_name, utilization_day_table_dic) in enumerate(utilization_day_dic.items()):
                    if (index + 1) % progress_step == 0 or (index + 1) == total_hosts:
                        common.bprint(f'* Progress (utilization_day): {index + 1}/{total_hosts} hosts ...', date_format='%Y-%m-%d %H:%M:%S', indent=4)

                    # Generate sql table
                    if utilization_day_table_name not in utilization_day_table_list:
                        common_sqlite3.must_write(common_sqlite3.create_sql_table(utilization_day_db_file, utilization_day_db_conn, utilization_day_table_name, key_string, commit=False), 'create_sql_table utilization_day_db_file')

                        value_list = _row_values(utilization_day_table_dic)
                        value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                        common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(utilization_day_db_file, utilization_day_db_conn, utilization_day_table_name, value_string, commit=False), 'insert_into_sql_table utilization_day_db_file')
                    else:
                        # Old tables are already extended by
                        # migrate_columns_if_needed at the top of this sampler;
                        # a per-table ALTER walk here would defeat its
                        # user_version gate (see the queue sampler).
                        select_condition = "WHERE sample_date='" + str(self.sample_date) + "'"
                        utilization_day_db_data_dic = common_sqlite3.get_sql_table_data(utilization_day_db_file, utilization_day_db_conn, utilization_day_table_name, ['slot'], select_condition)

                        if utilization_day_db_data_dic:
                            # Replace sql table value (percentages and absolutes)
                            set_condition = ("SET slot='" + str(utilization_day_table_dic['slot'])
                                             + "', cpu='" + str(utilization_day_table_dic['cpu'])
                                             + "', mem='" + str(utilization_day_table_dic['mem'])
                                             + "', slot_max_avg='" + str(utilization_day_table_dic.get('slot_max_avg', ''))
                                             + "', slot_used_avg='" + str(utilization_day_table_dic.get('slot_used_avg', ''))
                                             + "', maxmem_mb='" + str(utilization_day_table_dic.get('maxmem_mb', ''))
                                             + "', mem_used_mb='" + str(utilization_day_table_dic.get('mem_used_mb', '')) + "'")
                            where_condition = "WHERE sample_date='" + str(self.sample_date) + "'"
                            common_sqlite3.must_write(common_sqlite3.update_sql_table_data(utilization_day_db_file, utilization_day_db_conn, utilization_day_table_name, set_condition, where_condition, commit=False), 'update_sql_table_data utilization_day_db_file')
                        else:
                            value_list = _row_values(utilization_day_table_dic)
                            value_string = common_sqlite3.gen_sql_table_value_string(value_list)
                            common_sqlite3.must_write(common_sqlite3.insert_into_sql_table(utilization_day_db_file, utilization_day_db_conn, utilization_day_table_name, value_string, commit=False), 'insert_into_sql_table utilization_day_db_file')

                utilization_day_db_conn.commit()
                common.bprint(f'Done (utilization_day: {total_hosts} hosts, {time.time() - t_start:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            except Exception as error:
                common.bprint(f'Failed on counting utilization day info: {error}', date_format='%Y-%m-%d %H:%M:%S', level='Error')

                # A failed sampler must not exit 0: re-raise so the child
                # process exits non-zero and the parent counts sampler_failures
                raise
            finally:
                utilization_day_db_conn.close()

    def sampling(self):
        start_time = time.time()
        heal_since = start_time

        cleanup_failures = 0

        if self.cleanup:
            common.bprint('>>> Cleaning up expired data ...', date_format='%Y-%m-%d %H:%M:%S')
            common.bprint('* Hint (cleanup): deletes expired rows/files, VACUUMs only files with >=25% dead pages; usually under 1 minute.', date_format='%Y-%m-%d %H:%M:%S', indent=4)
            t_cleanup = time.time()
            cleanup_failures = self.cleanup_db() or 0
            common.bprint(f'Done (cleanup: {time.time() - t_cleanup:.1f}s).', date_format='%Y-%m-%d %H:%M:%S', indent=4)

        # One deadline for the whole sampling round, measured from when the
        # samplers start (cleanup above must not eat the budget), not a fresh
        # 600s per child: with N samplers a sequential p.join(timeout=600) would
        # let a stuck child (or a chain of slow ones) hold the cron slot for
        # N*600s.
        sampling_deadline = time.time() + 600

        process_list = []

        if self.job_sampling and self.user_sampling:
            # -j and -u need the same retained-window bjobs sweep, so when both
            # are selected one shared-scan process feeds both writers instead
            # of two processes each paying the full scan+parse cost
            p = Process(target=self.sample_job_user_info)
            p.start()
            process_list.append(p)
        elif self.job_sampling:
            p = Process(target=self.sample_job_info)
            p.start()
            process_list.append(p)

        if self.job_mem_sampling:
            p = Process(target=self.sample_job_mem_info)
            p.start()
            process_list.append(p)

        if self.queue_sampling:
            p = Process(target=self.sample_queue_info)
            p.start()
            process_list.append(p)

        if self.queue_host_mapping_sampling:
            p = Process(target=self.sample_queue_host_mapping_info)
            p.start()
            process_list.append(p)

        if self.group_host_mapping_sampling:
            p = Process(target=self.sample_host_group_mapping_info)
            p.start()
            process_list.append(p)

        if self.host_sampling:
            p = Process(target=self.sample_host_info)
            p.start()
            process_list.append(p)

        if self.load_sampling:
            p = Process(target=self.sample_load_info)
            p.start()
            process_list.append(p)

        if self.host_static_sampling:
            p = Process(target=self.sample_host_static_info)
            p.start()
            process_list.append(p)

        if self.user_sampling and not self.job_sampling:
            # Combined -j -u runs in one shared-scan process above; only spawn
            # the standalone user sampler when -j is not selected
            p = Process(target=self.sample_user_info)
            p.start()
            process_list.append(p)

        utilization_process = None

        if self.utilization_sampling:
            p = Process(target=self.sample_utilization_info)
            p.start()
            process_list.append(p)
            utilization_process = p

        if self.utilization_day_sampling:
            # utilization_day aggregates what the utilization sampler has just
            # written; starting them in parallel reads a half-written
            # utilization.db (partial host coverage). Wait for the utilization
            # process to finish first
            if utilization_process is not None:
                # Share the round's deadline with the utilization sampler
                # instead of a fresh 600s wait for this join.
                utilization_process.join(timeout=max(0, sampling_deadline - time.time()))

                if utilization_process.is_alive():
                    common.bprint('Utilization sampling process timed out, terminating ...', date_format='%Y-%m-%d %H:%M:%S', level='Warning')
                    utilization_process.terminate()
                    utilization_process.join(timeout=10)

            p = Process(target=self.count_utilization_day_info)
            p.start()
            process_list.append(p)

        sampler_failures = 0

        for p in process_list:
            p.join(timeout=max(0, sampling_deadline - time.time()))

            if p.is_alive():
                common.bprint(f'Sampling process {p.name} timed out, terminating ...', date_format='%Y-%m-%d %H:%M:%S', level='Warning')
                sampler_failures += 1
                p.terminate()
                p.join(timeout=10)
            elif p.exitcode not in (0, None):
                common.bprint(f'Sampling process {p.name} exited with code {p.exitcode}.', date_format='%Y-%m-%d %H:%M:%S', level='Error')
                sampler_failures += 1

        # A healed/quarantined db means this run was not a clean sample; make it
        # visible to cron without changing the general failure policy
        healed = common_sqlite3.consume_heal_markers(self.db_path, heal_since)

        if healed > 0:
            common.bprint(f'{healed} database file(s) were healed/quarantined during this run; see malformed_event.log.',
                          date_format='%Y-%m-%d %H:%M:%S', level='Error')
            sys.exit(1)

        if sampler_failures > 0:
            common.bprint(f'{sampler_failures} sampling process(es) failed; this run is incomplete.',
                          date_format='%Y-%m-%d %H:%M:%S', level='Error')
            sys.exit(1)

        # 采样已跑完，此时才把清理失败反映到退出码：cron 能感知，
        # 但不会因为清理失败丢掉整轮采样数据。
        if cleanup_failures > 0:
            common.bprint(f'{cleanup_failures} cleanup process(es) failed; this run is incomplete.',
                          date_format='%Y-%m-%d %H:%M:%S', level='Error')
            sys.exit(1)

        elapsed = time.time() - start_time
        common.bprint('', date_format='%Y-%m-%d %H:%M:%S')

        if elapsed >= 60:
            common.bprint(f'Total elapsed time: {elapsed / 60:.1f}m.', date_format='%Y-%m-%d %H:%M:%S')
        else:
            common.bprint(f'Total elapsed time: {elapsed:.1f}s.', date_format='%Y-%m-%d %H:%M:%S')


#################
# Main Function #
#################
def main():
    (cleanup, job, job_mem, queue, queue_host_mapping, group_host_mapping, host, load, host_static, user, utilization, utilization_day) = read_args()

    # Ensure db_path root is 0o1777 before Sampling.__init__ creates lsf/
    # subdirs under it. For a custom db_path created on first run, makedirs
    # would otherwise leave the root at 0o755 (umask) and lock out other
    # sampler accounts from creating their own subsystem subdirs
    try:
        lsf_root = common_db_path.resolve_db_path(config_lsf, 'lsf')
        common_db_path.ensure_db_root(os.path.dirname(lsf_root))
    except Exception:
        pass

    my_sampling = Sampling(cleanup, job, job_mem, queue, queue_host_mapping, group_host_mapping, host, load, host_static, user, utilization, utilization_day)
    my_sampling.sampling()


if __name__ == '__main__':
    main()
