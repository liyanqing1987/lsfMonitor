# -*- coding: utf-8 -*-
################################
# File Name   : defaults.py
# Author      : liyanqing.1987
# Created On  : 2026-11-16
# Description : Single source of truth for jobMine's built-in defaults;
#               deliberately dependency-free so install.py can load it by path
################################

# Snapshot evidence is consumed within days of the failure (diagnose/root-cause
# work on recent jobs), so 30 days is already generous; 90 kept ~6x the disk
# with no consumer. Failure cases keep one row per (flow, group, case, day) so
# the daily detail survives, so without a retention they accumulate ~6 MB/day
# forever; readers (report, view, mcp) collapse the days back into one row per
# case via util.merge_case_rows/merge_case_dicts and never look past the
# stats/root-cause windows, so 90 days is a safe bound. flow_day/flow_day_user
# stay keep-forever: the report trend chart reads them full-history.
CLEANUP_EXPIRE_DAYS = {'job': 30, 'pending': 7, 'flow_day': 0, 'flow_day_user': 0,
                       'episode': 30, 'snapshot': 30, 'flow': 0, 'case': 90}

# Automatic retention interval. A full cleanup scans every retained day file,
# so running it on each of several daily builds wastes most of a build's
# runtime. Only the build that finds the store older than this interval cleans;
# 20h keeps "at least once a day" while leaving room for a missed cron run to
# be picked up by the next build.
CLEANUP_INTERVAL_HOURS = 20

# Lifecycle: demote a weakly evidenced flow (single user and few jobs) to
# "dormant" after this many days without activity.
DORMANT_DAYS = 90
DORMANT_KEEP_JOBS = 50

# Display statistics window: parameters, queues, memory, users, failure rate
# and project mix are rebuilt from L0 over this many days by jobmine_build.
STATS_WINDOW_DAYS = 30

# Version retention: keep full details of the latest N revisions per flow and
# the latest K content versions per methodology/config path.
REVISION_KEEP = 12
CONTENT_KEEP = 8

# AI review default. The endpoint and API key always come from lsfMonitor's
# config_ai.py; jobMine never stores AI credentials.
AI_REVIEW = True
AI_REVIEW_DRY_RUN = False
