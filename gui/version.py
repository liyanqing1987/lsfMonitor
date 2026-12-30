# -*- coding: utf-8 -*-
################################
# File Name   : version.py
# Author      : liyanqing.1987
# Created On  : 2026-08-25
# Description : Single source of truth for the application version, release
#               month and the current user. Imported by panels instead of each
#               defining its own VERSION/RELEASE_DATE/USER constant
################################

import getpass

VERSION = 'V3.2'
# Month granularity only (YYYY.MM): one release gathers many incremental
# changes, so the exact day would be misleading.
RELEASE_DATE = '2026.12.30'
USER = getpass.getuser()
