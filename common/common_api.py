# -*- coding: utf-8 -*-
################################
# File Name   : common_api.py
# Author      : liyanqing.1987
# Created On  : 2026-11-09
# Description : Shared data-contract layer for bmonitor_cli and bmonitor_mcp:
#               normalizes fields/units/timestamps and wraps a stable envelope
################################

import base64
import datetime
import json
import re

SCHEMA_VERSION = '1.0'

# Sampled data older than this is reported as stale. Daily aggregates are
# written once per day, so they get a wider window
DEFAULT_STALE_SECONDS = 3600
DEFAULT_DAILY_STALE_SECONDS = 36 * 3600

# Summary aggregation is capped so one query cannot emit an unbounded dict
SUMMARY_TOP_N = 20
SUMMARY_METRIC_FIELDS = 12

# Long strings are replaced by head/tail in summary mode
SUMMARY_STRING_LIMIT = 1000
SUMMARY_STRING_HEAD = 500
SUMMARY_STRING_TAIL = 200

# ---------------------------------------------------------------------------
# Command registry: source, freshness kind and default row cap per command
# ---------------------------------------------------------------------------

COMMANDS = {
    'cluster-info': {'source': 'lsid', 'kind': 'live'},
    'host-groups': {'source': 'bmgroup -w -r', 'kind': 'live'},
    'job': {'source': 'bjobs -UF', 'kind': 'live'},
    'job-diagnose': {'source': 'bjobs -UF / bqueues / lsload', 'kind': 'live'},
    'job-hist': {'source': 'bhist -l', 'kind': 'live'},
    'job-output': {'source': 'bpeek', 'kind': 'live'},
    'jobs': {'source': 'bjobs -w', 'kind': 'live'},
    'hosts': {'source': 'bhosts / lsload / lshosts', 'kind': 'live'},
    'queues': {'source': 'bqueues -w', 'kind': 'live'},
    'queue': {'source': 'bqueues -l', 'kind': 'live'},
    'users': {'source': 'busers all', 'kind': 'live'},
    'pending-reasons': {'source': 'bjobs -u all -p', 'kind': 'live'},
    'cluster-summary': {'source': 'lsid / bhosts / bqueues / lsload / busers / bjobs', 'kind': 'live'},
    'host-load': {'source': 'host_load.db', 'kind': 'sampled'},
    'host-detail': {'source': 'bhosts -l', 'kind': 'live'},
    'license': {'source': 'lmstat -a -i', 'kind': 'live'},
    'license-expires': {'source': 'lmstat -a -i', 'kind': 'live'},
    'license-usage': {'source': 'lmstat -a -i', 'kind': 'live'},
    'db:clusters': {'source': 'db/lsf/<cluster>', 'kind': 'static'},
    # Entity history: collected_at is still reported, but old samples are not
    # "stale" — a finished job's memory curve legitimately stops at its end
    'db:job': {'source': 'job/<date>.db', 'kind': 'history'},
    'db:jobs': {'source': 'job/<date>.db', 'kind': 'history'},
    # Aggregations over the same finished-job DBs as db:jobs; registering them
    # keeps them from falling back to kind='live' and reporting stale=false for
    # data that can be days old
    'db:efficiency': {'source': 'job/<date>.db', 'kind': 'history'},
    'db:wait-time': {'source': 'job/<date>.db', 'kind': 'history'},
    'db:commands': {'source': 'job/<date>.db', 'kind': 'history'},
    'db:job-mem': {'source': 'job_data/*.db', 'kind': 'history'},
    'db:user': {'source': 'user/<date>.db', 'kind': 'history'},
    'db:queue': {'source': 'queue.db', 'kind': 'sampled'},
    # Change-point tables only write on change, so age is not a liveness signal
    'db:queue-hosts': {'source': 'queue_host_mapping.db', 'kind': 'history'},
    'db:group-hosts': {'source': 'group_host_mapping.db', 'kind': 'history'},
    'db:host-jobs': {'source': 'host_dynamic.db', 'kind': 'sampled'},
    'db:host-util': {'source': 'utilization.db / utilization_day.db', 'kind': 'sampled'},
    'db:cluster-util': {'source': 'utilization.db / utilization_day.db', 'kind': 'sampled'},
    'db:license-servers': {'source': 'license usage.db', 'kind': 'static'},
    'db:license': {'source': 'license utilization.db / usage.db', 'kind': 'sampled'},
    'db:license-usage': {'source': 'license usage.db', 'kind': 'sampled'},
    'db:license-util': {'source': 'license utilization.db', 'kind': 'sampled'},
}

# ---------------------------------------------------------------------------
# Field canonicalization
# ---------------------------------------------------------------------------

# Aliases shared by every LSF text table. Ambiguous columns (MAX) are mapped
# per command because bhosts/bqueues use slots while busers uses job counts
LSF_FIELD_ALIASES = {
    'JOBID': 'job_id',
    'JOB': 'job_id',
    'jobid': 'job_id',
    'STAT': 'status',
    'STATUS': 'status',
    'USER': 'user',
    'USER/GROUP': 'user',
    'QUEUE': 'queue',
    'QUEUE_NAME': 'queue',
    'HOST_NAME': 'host',
    'PRIO': 'priority',
    'PJOBS': 'pjobs',
    'SUBMIT_TIME': 'submit_time',
    'EXEC_HOST': 'exec_host',
    'FROM_HOST': 'from_host',
    'JOB_NAME': 'job_name',
    'JL/U': 'jl_u',
    'JL/P': 'jl_p',
    'JL/H': 'jl_h',
    'SSUSP': 'ssusp',
    'USUSP': 'ususp',
    'RSV': 'rsv',
    'SUSP': 'susp',
    'PEND': 'pend',
    'RUN': 'run',
    'NJOBS': 'njobs',
    'TOTAL': 'total',
}

COMMAND_FIELD_ALIASES = {
    'queues': {'MAX': 'max_slots'},
    'queue': {'MAX': 'max_slots'},
    'hosts': {'MAX': 'max_slots'},
    'users': {'MAX': 'max_jobs'},
    'db:jobs': {'job': 'job_id'},
    'db:job': {'job': 'job_id'},
    'db:user': {'job': 'job_id'},
    'db:efficiency': {'job': 'job_id'},
    'db:wait-time': {'job': 'job_id'},
}

# Canonical field value types
MEMORY_FIELDS = {'mem', 'max_mem', 'avg_mem', 'maxmem', 'maxswp', 'rusage_mem',
                 'swap', 'swp', 'tmp'}
PERCENT_FIELDS = {'ut'}
# idle_factor is a 0~1 ratio (cputime/runtime), not a percentage: labeling it
# "percent" makes readers treat 0.9 (90% busy) as 0.9%
RATIO_FIELDS = {'idle_factor'}
FLOAT_FIELDS = {'cpu_time'}

TIME_FIELDS = {
    'submitted_time', 'started_time', 'finished_time', 'submit_time',
    'sample_time', 'sample_date', 'start_time', 'expires', 'date',
    'date_from', 'date_to',
}
INT_FIELDS = {
    'job_id', 'njobs', 'run', 'pend', 'susp', 'ssusp', 'ususp', 'rsv',
    'max_slots', 'max_jobs', 'ncpus', 'issued', 'in_use', 'available', 'num',
    'license_count', 'slots', 'processors_requested', 'exit_code', 'total',
    'data_points', 'count', 'priority', 'jl_u', 'jl_p', 'jl_h', 'pjobs',
    'queue_max_slots', 'queue_running', 'queue_pending', 'total_pending',
    'top_n', 'member_host_count', 'days', 'limit',
}

# Per-command type overrides: a field name means different things in different
# tables (mem is MB in hosts but a ratio in utilization rows)
COMMAND_TYPE_OVERRIDES = {
    'db:host-util': {'slot': 'percent', 'cpu': 'percent', 'mem': 'percent'},
    'db:cluster-util': {'slot': 'percent', 'cpu': 'percent', 'mem': 'percent'},
    'db:license-util': {'utilization': 'percent'},
    'hosts': {'mem': 'memory', 'maxmem': 'memory', 'maxswp': 'memory'},
    'host-detail': {'mem': 'memory', 'maxmem': 'memory', 'maxswp': 'memory', 'swp': 'memory'},
    # cluster-summary's per-host mem is a utilization percentage, not MB
    'cluster-summary': {'mem': 'percent'},
}

UNIT_NAMES = {
    'memory': 'MB',
    'percent': 'percent',
    'ratio': 'ratio',
    'float': 'number',
    'time': 'iso8601',
    'int': 'integer',
}

# Fields used by summary aggregation, in priority order
SUMMARY_GROUP_FIELDS = [
    'status', 'queue', 'user', 'host', 'feature', 'server', 'vendor',
    'exit_code', 'project', 'group',
]

# Identifier / counter fields whose sum or average carries no meaning
SUMMARY_METRIC_SKIP = {
    'job_id', 'sample_second', 'start_second', 'exit_code', 'data_points',
    'count', 'priority', 'total_pending', 'top_n',
}

# Numeric fields worth ranking, and the identifying fields shown for each row
SUMMARY_TOP_BY_FIELDS = [
    'pend', 'run', 'njobs', 'in_use', 'issued', 'utilization', 'mem',
    'cpu_time', 'idle_factor',
]
SUMMARY_TOP_BY_ROWS = 5
SUMMARY_ROW_ID_FIELDS = ['job_id', 'user', 'host', 'queue', 'feature', 'server', 'vendor', 'status']

# Preferred list keys when a payload wraps rows inside a dict
ROW_KEYS = [
    'jobs', 'users', 'usage', 'features', 'changes', 'trend', 'load',
    'data', 'reasons', 'vendors', 'rows', 'hosts', 'queues',
    'pending_reasons', 'active_users',
]


# ---------------------------------------------------------------------------
# Timestamp / unit helpers
# ---------------------------------------------------------------------------

_MEMORY_PATTERN = re.compile(r'^([0-9]*\.?[0-9]+)\s*_?\s*([KMGTP]?)', re.IGNORECASE)


def now_iso():
    """Return the current local time as an ISO-8601 string."""

    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def _local_iso(value):
    """Convert a naive/aware datetime to a local ISO-8601 string."""

    return value.astimezone().isoformat(timespec='seconds')


def to_iso(value):
    """Normalize an epoch / LSF / lmstat / FlexNet timestamp to ISO-8601.

    Returns None when the value cannot be interpreted, so consumers can tell
    'unknown' apart from a real timestamp
    """

    if value is None:
        return None

    if isinstance(value, (int, float)):
        return _local_iso(datetime.datetime.fromtimestamp(value))

    text = str(value).strip()

    if not text or text in ('-', 'N/A', 'NA', 'Never', 'Uncounted'):
        return None

    # Already ISO-8601
    if re.match(r'^\d{4}-\d{2}-\d{2}T', text):
        try:
            return _local_iso(datetime.datetime.fromisoformat(text.replace('Z', '+00:00')))
        except ValueError:
            return text

    now = datetime.datetime.now()

    # Epoch seconds
    if re.match(r'^\d{10}$', text):
        return _local_iso(datetime.datetime.fromtimestamp(int(text)))

    # %Y%m%d_%H%M%S
    for fmt in ('%Y%m%d_%H%M%S', '%Y%m%d'):
        try:
            return _local_iso(datetime.datetime.strptime(text, fmt))
        except ValueError:
            pass

    # %Y-%m-%d %H:%M:%S
    try:
        return _local_iso(datetime.datetime.strptime(text, '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        pass

    # LSF wide/UF formats have no year: infer the current year, and fall back
    # one year when the inferred date lands in the future (Dec seen in Jan)
    year_formats = ['%b %d %H:%M', '%a %b %d %H:%M:%S', '%a %m/%d %H:%M']

    for fmt in year_formats:
        try:
            parsed = datetime.datetime.strptime(text, fmt).replace(year=now.year)

            if parsed > now + datetime.timedelta(days=1):
                parsed = parsed.replace(year=now.year - 1)

            return _local_iso(parsed)
        except ValueError:
            pass

    for fmt in ('%d-%b-%Y', '%Y-%m-%d'):
        try:
            return _local_iso(datetime.datetime.strptime(text, fmt))
        except ValueError:
            pass

    return None


def to_mb(value):
    """Normalize a memory string ('931_m', '1.7_g', '48 Gbytes', 123) to MB.

    Bare numbers are treated as MB, matching LSF's default unit for limits
    """

    if value is None:
        return None

    if isinstance(value, (int, float)):
        return round(float(value), 1)

    text = str(value).strip()

    if not text or text in ('-', 'N/A', 'NA', 'Uncounted'):
        return None

    match = _MEMORY_PATTERN.match(text)

    if not match:
        return None

    number = float(match.group(1))
    unit = match.group(2).upper()
    factor = {'': 1.0, 'K': 1.0 / 1024, 'M': 1.0, 'G': 1024.0,
              'T': 1024.0 * 1024, 'P': 1024.0 * 1024 * 1024}[unit]

    return round(number * factor, 1)


def to_percent(value):
    """Normalize a percentage string ('2%', '12.5') to a float."""

    if value is None:
        return None

    if isinstance(value, (int, float)):
        return round(float(value), 2)

    text = str(value).strip().rstrip('%')

    if not text or text in ('-', 'N/A', 'NA', 'Uncounted'):
        return None

    try:
        return round(float(text), 2)
    except ValueError:
        return None


def to_float(value):
    """Normalize a numeric field to float; non-numeric values return None."""

    if value is None:
        return None

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 4)

    text = str(value).strip()

    if not text or text in ('-', 'N/A', 'NA', 'Uncounted'):
        return None

    try:
        return round(float(text), 4)
    except ValueError:
        return None


def to_int(value):
    """Normalize an integer field; non-numeric values are kept as strings."""

    if value is None:
        return None

    if isinstance(value, bool):
        return int(value)

    if isinstance(value, int):
        return value

    if isinstance(value, float):
        return int(value) if value.is_integer() else value

    text = str(value).strip()

    if not text or text in ('-', 'N/A', 'NA'):
        return None

    if text in ('Uncounted', 'unlimited'):
        return text

    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
            return int(number) if number.is_integer() else number
        except ValueError:
            return text


# ---------------------------------------------------------------------------
# Payload normalization
# ---------------------------------------------------------------------------

def _canonical_name(field, command):
    """Map an original field name to its canonical contract name."""

    override = COMMAND_FIELD_ALIASES.get(command, {})

    if field in override:
        return override[field]

    return LSF_FIELD_ALIASES.get(field, field)


def _field_type(field, command):
    """Return the contract type of a canonical field, or '' when unknown."""

    override = COMMAND_TYPE_OVERRIDES.get(command, {})

    if field in override:
        return override[field]

    if field in MEMORY_FIELDS:
        return 'memory'

    if field in PERCENT_FIELDS:
        return 'percent'

    if field in RATIO_FIELDS:
        return 'ratio'

    if field in FLOAT_FIELDS:
        return 'float'

    if field in TIME_FIELDS:
        return 'time'

    if field in INT_FIELDS:
        return 'int'

    return ''


def _normalize_value(field, value, field_type):
    """Normalize a single value according to its contract type."""

    if field_type == 'memory':
        return to_mb(value)

    if field_type == 'percent':
        return to_percent(value)

    if field_type == 'ratio':
        # A 0~1 ratio normalizes exactly like a percentage minus the '%' —
        # to_percent already leaves the scale untouched
        return to_percent(value)

    if field_type == 'float':
        return to_float(value)

    if field_type == 'time':
        return to_iso(value)

    if field_type == 'int':
        return to_int(value)

    return value


def _looks_columnar(value):
    """Return True when a dict is a column-oriented table.

    All values must be lists of the same non-zero length and at least one key
    must be a recognized field, which keeps dicts like {'hosts': [...],
    'queues': [...]} from being misread as a table
    """

    if not isinstance(value, dict) or not value:
        return False

    lengths = set()
    known = False

    for key, item in value.items():
        if not isinstance(item, list):
            return False

        lengths.add(len(item))

        if key in LSF_FIELD_ALIASES or key in TIME_FIELDS or key in MEMORY_FIELDS:
            known = True

    if len(lengths) != 1:
        return False

    if 0 in lengths:
        return False

    return known


def _columnar_to_rows(value, command):
    """Convert a column-oriented dict into a list of normalized row dicts."""

    keys = list(value.keys())
    row_count = len(value[keys[0]])
    rows = []

    for index in range(row_count):
        row = {}

        for key in keys:
            row[key] = value[key][index]

        rows.append(row)

    return normalize_rows(rows, command)


def normalize_rows(rows, command=''):
    """Canonicalize field names and normalize values for a list of rows.

    Returns (rows, fields, units) where fields maps original -> canonical and
    units maps canonical -> unit name
    """

    normalized = []
    field_map = {}
    units = {}

    for row in rows:
        if not isinstance(row, dict):
            normalized.append(row)
            continue

        new_row = {}

        for key, value in row.items():
            canonical = _canonical_name(key, command)

            if canonical != key:
                if canonical in new_row:
                    canonical = key
                else:
                    field_map[key] = canonical

            if isinstance(value, str):
                value = value.strip()
            elif isinstance(value, list) and value and isinstance(value[0], dict):
                value = normalize_rows(value, command)[0]
            elif isinstance(value, dict):
                value = normalize_payload(value, command)[0]

            field_type = _field_type(canonical, command)

            if field_type:
                units[canonical] = UNIT_NAMES.get(field_type, '')

            new_row[canonical] = _normalize_value(canonical, value, field_type)

        normalized.append(new_row)

    return normalized, field_map, units


def normalize_payload(payload, command=''):
    """Recursively canonicalize a payload while preserving its overall shape.

    Returns (payload, fields, units)
    """

    if isinstance(payload, list):
        return normalize_rows(payload, command)

    if not isinstance(payload, dict):
        return payload, {}, {}

    if _looks_columnar(payload):
        return _columnar_to_rows(payload, command)

    result = {}
    field_map = {}
    units = {}

    for key, value in payload.items():
        canonical = _canonical_name(key, command)

        if canonical != key:
            if canonical in result:
                canonical = key
            else:
                field_map[key] = canonical

        if isinstance(value, str):
            value = value.strip()

        if isinstance(value, list) and value and isinstance(value[0], dict):
            (normalized, child_fields, child_units) = normalize_rows(value, command)
            result[canonical] = normalized
            field_map.update({f'{key}.{k}': v for k, v in child_fields.items()})
            units.update(child_units)
        elif isinstance(value, dict):
            (normalized, child_fields, child_units) = normalize_payload(value, command)
            result[canonical] = normalized
            field_map.update({f'{key}.{k}': v for k, v in child_fields.items()})
            units.update(child_units)
        else:
            field_type = _field_type(canonical, command)

            if field_type:
                units[canonical] = UNIT_NAMES.get(field_type, '')

            result[canonical] = _normalize_value(canonical, value, field_type)

    return result, field_map, units


# ---------------------------------------------------------------------------
# Row extraction, pagination, projection and summary
# ---------------------------------------------------------------------------

def extract_rows(payload):
    """Return the row list of a payload, or None when it is not table-shaped.

    Returns (rows, key) where key is the dict key holding the rows, or None
    when the payload itself is the row list
    """

    if isinstance(payload, list):
        if payload and all(isinstance(item, dict) for item in payload):
            return payload, None

        return None, None

    if not isinstance(payload, dict):
        return None, None

    for key in ROW_KEYS:
        value = payload.get(key)

        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            return value, key

    return None, None


def extract_table_keys(payload):
    """Return every table-like key of a payload, in ROW_KEYS order."""

    if not isinstance(payload, dict):
        return []

    return [key for key in ROW_KEYS
            if isinstance(payload.get(key), list) and payload[key]
            and all(isinstance(item, dict) for item in payload[key])]


def encode_cursor(offset):
    """Encode a pagination offset as an opaque cursor string."""

    raw = json.dumps({'o': int(offset)}, separators=(',', ':')).encode('utf-8')

    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def decode_cursor(cursor):
    """Decode an opaque cursor into an offset; invalid cursors mean offset 0."""

    if not cursor:
        return 0

    try:
        padding = '=' * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(cursor + padding)
        value = int(json.loads(raw.decode('utf-8')).get('o', 0))

        return value if value > 0 else 0
    except Exception:
        return 0


def paginate_payload(payload, limit, cursor):
    """Apply offset/limit pagination to a table-shaped payload.

    Returns (payload, page_meta) where page_meta is None when the payload has
    no rows. Pagination never truncates silently: page_meta always carries
    total/returned/truncated/next_cursor.

    Multi-list payloads (cluster-summary style: hosts + queues + ...) are
    paginated per list with one shared offset/limit window, and page_meta
    describes every list — otherwise only the first ROW_KEYS hit would be
    sliced while the rest silently repeats in full on every page.
    """

    (rows, key) = extract_rows(payload)

    if rows is None:
        return payload, None

    table_keys = extract_table_keys(payload) if isinstance(payload, dict) else ([key] if key else [])

    if len(table_keys) > 1:
        return _paginate_multilist(payload, table_keys, limit, cursor)

    total = len(rows)
    offset = decode_cursor(cursor)

    if limit and limit > 0:
        end = offset + limit
    else:
        end = total

    page = rows[offset:end]
    truncated = end < total
    meta = {
        'offset': offset,
        'returned': len(page),
        'total': total,
        'truncated': truncated,
        'next_cursor': encode_cursor(end) if truncated else None,
    }

    if key is None:
        return page, meta

    new_payload = dict(payload)
    new_payload[key] = page

    # Keep a nested row count consistent with the page instead of the source
    if isinstance(new_payload.get('count'), int):
        new_payload['count'] = len(page)

    return new_payload, meta


def _paginate_multilist(payload, table_keys, limit, cursor):
    """Paginate every table-like list with one shared offset/limit window."""

    total = max(len(payload[key]) for key in table_keys)
    offset = decode_cursor(cursor)

    if limit and limit > 0:
        end = offset + limit
    else:
        end = total

    truncated = end < total
    new_payload = dict(payload)

    for key in table_keys:
        new_payload[key] = payload[key][offset:end]

    meta = {
        'offset': offset,
        # 与单列表路径的 len(page) 对齐：末页不满时不能高报，offset 越界时不能为负
        'returned': max(0, min(end, total) - offset),
        'total': total,
        'truncated': truncated,
        'next_cursor': encode_cursor(end) if truncated else None,
        'paginated_keys': list(table_keys),
    }

    return new_payload, meta


def _used_field_names(payload):
    """Return every field name that still appears in a payload."""

    names = set()

    for item in _iter_dicts(payload):
        names.update(item.keys())

    return names


def _project_fields(value, wanted):
    """Project wanted keys from one object, recursing into nested dicts/lists.

    Returns (projected, hit_fields) so the caller can report missing fields
    from the same traversal that produced the data.
    """

    projected = {}
    hits = set()

    for key, item in value.items():
        if key in wanted:
            projected[key] = item
            hits.add(key)
        elif isinstance(item, dict):
            child, child_hits = _project_fields(item, wanted)

            if child_hits:
                projected[key] = child
                hits |= child_hits
        elif isinstance(item, list):
            items = []
            list_hits = set()

            for element in item:
                if isinstance(element, dict):
                    child, child_hits = _project_fields(element, wanted)
                    items.append(child if child_hits else element)
                    list_hits |= child_hits
                else:
                    items.append(element)

            if items:
                projected[key] = items
                hits |= list_hits

    return projected, hits


def project_payload(payload, fields):
    """Keep only the requested fields in a table-shaped payload.

    Returns (payload, missing_fields)
    """

    wanted = [field.strip() for field in str(fields).split(',') if field.strip()]

    if not wanted:
        return payload, []

    (rows, key) = extract_rows(payload)

    if rows is None:
        # A flat dict (job/host-detail/job-output/...) is a single object:
        # project its own keys instead of returning it whole. Nested payloads
        # (db job keeps the record under a sub-key) must never be reduced to
        # an empty object.
        if isinstance(payload, dict) and not any(isinstance(payload.get(row_key), list) for row_key in ROW_KEYS):
            # Project top-level keys and sub-records (db job keeps the record
            # under a "job" key); missing fields come from the same traversal.
            # All-miss projections return the empty object, not the whole
            # payload — silently returning everything would defeat the point
            # of asking for specific fields.
            projected, hits = _project_fields(payload, wanted)
            missing = [field for field in wanted if field not in hits]

            return projected, missing

        return payload, wanted

    available = set()

    for row in rows:
        available.update(row.keys())

    missing = [field for field in wanted if field not in available]

    projected = []

    for row in rows:
        projected.append({field: row[field] for field in wanted if field in row})

    if key is None:
        return projected, missing

    new_payload = dict(payload)
    new_payload[key] = projected

    return new_payload, missing


def _top_counter(values):
    """Count values and keep the top N entries.

    Returns (top_counts, total_groups): total_groups is the distinct-group
    count BEFORE truncation, so a caller can tell "exactly N kept, nothing
    dropped" from "more than N existed".
    """

    counts = {}

    for value in values:
        if value is None or value == '':
            continue

        key = str(value)
        counts[key] = counts.get(key, 0) + 1

    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))

    return dict(ordered[:SUMMARY_TOP_N]), len(counts)


def summarize_payload(payload):
    """Build a bounded, deterministic summary of a table-shaped payload.

    Categorical fields become top-N counts; numeric fields become
    sum/avg/min/max. Non-table payloads only get long-string truncation
    """

    (rows, _key) = extract_rows(payload)

    if rows is None:
        return truncate_long_strings(payload)

    summary = {'row_count': len(rows), 'group_by': {}, 'metrics': {},
               'top': {}, 'truncated_groups': False}
    numeric_done = 0

    for field in SUMMARY_GROUP_FIELDS:
        values = [row.get(field) for row in rows if field in row]

        if not values:
            continue

        counts, total_groups = _top_counter(values)
        summary['group_by'][field] = counts

        if total_groups > SUMMARY_TOP_N:
            summary['truncated_groups'] = True

    for field in sorted({key for row in rows for key in row}):
        if numeric_done >= SUMMARY_METRIC_FIELDS:
            break

        if field in SUMMARY_METRIC_SKIP:
            continue

        numbers = []

        for row in rows:
            value = row.get(field)

            if isinstance(value, bool) or value is None:
                continue

            if isinstance(value, (int, float)):
                numbers.append(float(value))

        if not numbers:
            continue

        summary['metrics'][field] = {
            'sum': round(sum(numbers), 2),
            'avg': round(sum(numbers) / len(numbers), 2),
            'min': round(min(numbers), 2),
            'max': round(max(numbers), 2),
        }
        numeric_done += 1

    # "Who/what is consuming the most" is the question behind most summaries;
    # a plain group-by count cannot answer it (one row per user/host)
    for field in SUMMARY_TOP_BY_FIELDS:
        ranked = []

        for row in rows:
            value = row.get(field)

            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue

            entry = {key: row.get(key) for key in SUMMARY_ROW_ID_FIELDS if key in row}
            entry['value'] = value
            ranked.append(entry)

        if not ranked:
            continue

        ranked.sort(key=lambda item: item['value'], reverse=True)
        summary['top'][field] = ranked[:SUMMARY_TOP_BY_ROWS]

    return summary


def summarize_payload_multilist(payload):
    """Summarize every table-like list of a multi-list payload.

    cluster-summary style payloads carry several lists (hosts/queues/...)
    plus scalars; summarize_payload would replace the whole payload with the
    summary of the first ROW_KEYS hit and silently drop the rest. Payloads
    with a single list (or non-dict payloads) keep the flat summary.
    """
    if not isinstance(payload, dict):
        return summarize_payload(payload)

    summaries = {}

    for key in ROW_KEYS:
        value = payload.get(key)

        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            summaries[key] = summarize_payload(value)

    if len(summaries) < 2:
        return summarize_payload(payload)

    merged = {key: value for key, value in payload.items() if key not in summaries}
    merged.update(summaries)

    return merged


def truncate_long_strings(value, max_chars=SUMMARY_STRING_LIMIT,
                          head=SUMMARY_STRING_HEAD, tail=SUMMARY_STRING_TAIL):
    """Replace long strings with head/tail and a length marker."""

    if isinstance(value, str):
        if len(value) <= max_chars:
            return value

        return {
            '_truncated': True,
            'length': len(value),
            'head': value[:head],
            'tail': value[-tail:],
        }

    if isinstance(value, list):
        return [truncate_long_strings(item, max_chars, head, tail) for item in value]

    if isinstance(value, dict):
        return {key: truncate_long_strings(item, max_chars, head, tail)
                for key, item in value.items()}

    return value


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------

def _iter_dicts(value):
    """Yield every dict nested anywhere in a payload."""

    if isinstance(value, dict):
        yield value

        for item in value.values():
            yield from _iter_dicts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_dicts(item)


def _newest_from_date_range(date_range):
    """Newest epoch second in a top-level ['YYYYMMDD', ...] date range."""

    if not isinstance(date_range, (list, tuple)):
        return None

    newest = None

    for value in date_range:
        iso = to_iso(value)

        if not iso:
            continue

        try:
            timestamp = int(datetime.datetime.fromisoformat(iso).timestamp())
        except ValueError:
            continue

        if timestamp > (newest or 0):
            newest = timestamp

    return newest


def compute_freshness(payload, kind):
    """Return (collected_at, data_age_seconds, stale).

    live     : data is collected now
    sampled  : newest sample_second / sample_time found in the payload
    history  : collected_at is reported, but staleness does not apply
    static   : no time evidence, freshness unknown
    """

    if kind == 'live':
        return now_iso(), 0, False

    if kind not in ('sampled', 'history'):
        return None, None, None

    newest = None
    date_only = False
    keys_list = [('sample_second', False), ('sample_time', False), ('sample_date', True)]

    # History rows (job/user dbs) carry no sample_* columns; fall back to the
    # job's own finished/submitted time so collected_at is not always null.
    # finished_date (date-only) covers db user / db efficiency / db wait-time,
    # whose rows have no *_time column; without it the only visible field is
    # submitted_time, which for "slowest pending" rows can be days old.
    if kind == 'history':
        keys_list += [('finished_time', False), ('finished_date', True), ('submitted_time', False)]

    for item in _iter_dicts(payload):
        epoch = item.get('sample_second')
        found = False

        if isinstance(epoch, (int, float)):
            newest = max(newest or 0, int(epoch))
            found = True
        elif isinstance(epoch, str) and epoch.isdigit() and len(epoch) >= 10:
            newest = max(newest or 0, int(epoch))
            found = True

        if found:
            continue

        for (key, is_date_only) in keys_list:
            iso = to_iso(item.get(key))

            if not iso:
                continue

            try:
                parsed = datetime.datetime.fromisoformat(iso)
            except ValueError:
                continue

            timestamp = int(parsed.timestamp())

            if timestamp > (newest or 0):
                newest = timestamp
                date_only = is_date_only

    # Aggregated commands (db commands) carry no per-row timestamp at all: one
    # row merges several days, so only the top-level date_range can date the
    # payload. Take its newest day before giving up.
    if newest is None and isinstance(payload, dict):
        newest = _newest_from_date_range(payload.get('date_range'))

        if newest is not None:
            date_only = True

    if newest is None:
        return None, None, None

    age = max(0, int(datetime.datetime.now().timestamp()) - newest)

    if kind == 'history':
        stale = None
    else:
        threshold = DEFAULT_DAILY_STALE_SECONDS if date_only else DEFAULT_STALE_SECONDS
        stale = age > threshold

    return _local_iso(datetime.datetime.fromtimestamp(newest)), age, stale


# ---------------------------------------------------------------------------
# Envelope
# ---------------------------------------------------------------------------

def build_envelope(command, payload, *, cluster='', source='', kind='live',
                   page=None, summary=None, fields=None, units=None,
                   missing_fields=None, source_truncated=False, downsample=None,
                   freshness=None):
    """Wrap a payload in the stable contract envelope."""

    is_error = isinstance(payload, dict) and 'error' in payload

    if freshness is None:
        (collected_at, data_age_seconds, stale) = compute_freshness(payload, kind)
    else:
        (collected_at, data_age_seconds, stale) = freshness

    envelope = {
        'ok': not is_error,
        'schema_version': SCHEMA_VERSION,
        'command': command,
        'cluster': cluster or '',
        'source': source or '',
        'reported_at': now_iso(),
        'collected_at': collected_at,
        'data_age_seconds': data_age_seconds,
        'stale': stale,
    }

    if is_error:
        envelope['error'] = payload.get('error')
        return envelope

    envelope['data'] = payload

    if fields:
        envelope['fields'] = fields

    if units:
        envelope['units'] = units

    if missing_fields is not None:
        envelope['missing_fields'] = missing_fields

    if page:
        envelope.update(page)

    # total only describes rows known to this query; a command-level cap means
    # the true cluster total is larger and unknown
    if 'total' in envelope:
        envelope['total_exact'] = not source_truncated

    if source_truncated:
        envelope['source_truncated'] = True
        envelope['truncated'] = True

        if not envelope.get('next_cursor'):
            envelope['hint'] = '源查询已按上限截断，请用 --user/--queue/--status/--days 等条件收窄后重查'

    if downsample:
        envelope['downsampled'] = True

        if downsample.get('original_points') is not None:
            envelope['original_points'] = downsample['original_points']

        if downsample.get('max_points') is not None:
            envelope['downsample_max_points'] = downsample['max_points']

    if summary is not None:
        envelope['summary'] = summary

    return envelope


def _serialized_size(value, compact=True):
    """Return the JSON size of a value in bytes, matching the final encoding."""

    if compact:
        text = json.dumps(value, ensure_ascii=False, default=str, separators=(',', ':'))
    else:
        text = json.dumps(value, ensure_ascii=False, default=str, indent=2)

    return len(text.encode('utf-8'))


def _compact_row(row, envelope, budget_bytes, compact, key):
    """Shrink a single oversized row so it fits the byte budget.

    Bulk list fields (a license feature's user list is the common case) are
    sampled down to the largest prefix that still fits and annotated with
    ``<field>_total`` / ``<field>_truncated``; long strings get head/tail
    markers. Returns ``(row, truncated_fields)``, or ``(None, [])`` when
    nothing fits even after compaction
    """

    def envelope_with(candidate):
        trial = dict(envelope)

        if key:
            trial['data'] = dict(envelope.get('data') or {})
            trial['data'][key] = [candidate]

            if isinstance(trial['data'].get('count'), int):
                trial['data']['count'] = 1
        else:
            trial['data'] = [candidate]

        trial['returned'] = 1
        trial['truncated'] = True

        return trial

    candidate = dict(row)
    truncated_fields = []

    if _serialized_size(envelope_with(candidate), compact) <= budget_bytes:
        return candidate, truncated_fields

    # Sample the largest list fields down to a fitting prefix
    bulk = sorted(
        [(name, value) for name, value in candidate.items() if isinstance(value, list)],
        key=lambda item: len(json.dumps(item[1], ensure_ascii=False, default=str)),
        reverse=True)

    for (name, values) in bulk:
        if not values:
            continue

        total = len(values)
        low, high, best = 0, total, 0

        while low <= high:
            middle = (low + high) // 2
            trial = dict(candidate)
            trial[name] = values[:middle]

            if middle < total:
                trial[name + '_total'] = total
                trial[name + '_truncated'] = True

            if _serialized_size(envelope_with(trial), compact) <= budget_bytes:
                best = middle
                low = middle + 1
            else:
                high = middle - 1

        candidate[name] = values[:best]

        if best < total:
            candidate[name + '_total'] = total
            candidate[name + '_truncated'] = True
            truncated_fields.append(name)

        if _serialized_size(envelope_with(candidate), compact) <= budget_bytes:
            return candidate, truncated_fields

    # Long strings use the same head/tail marker as the page-level fallback
    compacted = truncate_long_strings(candidate, max_chars=400, head=200, tail=100)

    if _serialized_size(envelope_with(compacted), compact) <= budget_bytes:
        return compacted, truncated_fields

    return None, []


def fit_budget(envelope, budget_bytes, compact=True):
    """Shrink an envelope until it fits the byte budget, never silently.

    Order: summary aggregation -> row pagination -> string truncation ->
    summary-only fallback. Sizes are measured with the same encoding the
    caller will print (compact vs indented), otherwise the budget would pass
    while the printed output still overflows. Any loss is recorded
    """

    if not budget_bytes or _serialized_size(envelope, compact) <= budget_bytes:
        return envelope

    result = dict(envelope)
    result['budget_bytes'] = budget_bytes
    result['budget_applied'] = True

    if not result.get('summary_mode'):
        result['summary'] = summarize_payload(envelope.get('data'))

    if _serialized_size(result, compact) <= budget_bytes:
        return result

    (rows, key) = extract_rows(result.get('data'))

    if rows is not None:
        # The payload may already be a page from paginate_payload(); keep its
        # absolute offset and the original total instead of overwriting them
        base_offset = int(result.get('offset', 0) or 0)
        original_total = result.get('total', len(rows) + base_offset)
        low, high = 0, len(rows)

        while low < high:
            middle = (low + high + 1) // 2
            candidate = dict(result)
            candidate['data'] = dict(result['data']) if key else rows[:middle]

            if key:
                candidate['data'][key] = rows[:middle]

            candidate['returned'] = middle
            candidate['truncated'] = True

            if _serialized_size(candidate, compact) <= budget_bytes:
                low = middle
            else:
                high = middle - 1

        # The first row alone exceeds the budget. A zero-row page keeping the
        # same cursor would loop forever, so compact that row first (sampling
        # its bulk lists) and, if it still cannot fit, skip exactly one row and
        # always hand back a cursor that moves forward
        if low == 0 and rows:
            (compacted, truncated_fields) = _compact_row(
                rows[0], result, budget_bytes, compact, key)

            if compacted is not None:
                if key:
                    result['data'] = dict(result['data'] or {})
                    result['data'][key] = [compacted]

                    if isinstance(result['data'].get('count'), int):
                        result['data']['count'] = 1
                else:
                    result['data'] = [compacted]

                next_offset = base_offset + 1
                result['returned'] = 1
                result['total'] = original_total
                result['truncated'] = next_offset < original_total
                result['next_cursor'] = (encode_cursor(next_offset)
                                         if next_offset < original_total else None)
                result['row_compacted'] = True

                if truncated_fields:
                    result['compacted_fields'] = truncated_fields

                return result

            next_offset = base_offset + 1
            result['data'] = None
            result['data_omitted'] = True
            result['returned'] = 0
            result['total'] = original_total
            result['truncated'] = next_offset < original_total
            result['next_cursor'] = (encode_cursor(next_offset)
                                     if next_offset < original_total else None)
            result['skipped_rows'] = 1
            result['hint'] = ('budget_bytes is too small for a single record; '
                              'it was skipped (see skipped_rows) — '
                              'increase budget_bytes or narrow the query')
            return result

        result['data'] = dict(result['data']) if key else rows[:low]

        if key:
            result['data'][key] = rows[:low]

        next_offset = base_offset + low
        result['returned'] = low
        result['total'] = original_total
        result['truncated'] = next_offset < original_total
        result['next_cursor'] = encode_cursor(next_offset) if next_offset < original_total else None

        if key and isinstance(result['data'].get('count'), int):
            result['data']['count'] = low

    if _serialized_size(result, compact) <= budget_bytes:
        return result

    result['data'] = truncate_long_strings(result.get('data'), max_chars=400, head=200, tail=100)

    if _serialized_size(result, compact) <= budget_bytes:
        return result

    result['data'] = None
    result['data_omitted'] = True

    return result


# ---------------------------------------------------------------------------
# One-stop entry used by bmonitor_cli and bmonitor_mcp
# ---------------------------------------------------------------------------

def apply_contract(payload, command, *, cluster='', source='', kind='live',
                   fields='', summary=False, limit=0, cursor='',
                   budget_bytes=0, normalize=True, compact=False,
                   source_truncated=False, downsample=None):
    """Normalize, bound and wrap a payload.

    The envelope keeps the normalized payload under 'data' plus bounded
    metadata siblings, so consumers never have to guess whether output was
    truncated
    """

    if isinstance(payload, dict) and 'error' in payload:
        return build_envelope(command, payload, cluster=cluster, source=source, kind=kind)

    field_map = {}
    units = {}

    if normalize:
        (payload, field_map, units) = normalize_payload(payload, command)

    missing_fields = []

    # Freshness must be measured on the real rows, before the fields
    # projection drops the timestamp columns and before summary replaces them
    freshness = compute_freshness(payload, kind)

    if fields:
        (payload, missing_fields) = project_payload(payload, fields)

    # Keep fields/units focused on what survived projection
    used_names = _used_field_names(payload)
    field_map = {key: value for key, value in field_map.items() if value in used_names}
    units = {key: value for key, value in units.items() if key in used_names}

    if summary:
        # A summary describes the whole result; pagination would only describe
        # one page and is therefore not applied
        (rows, _key) = extract_rows(payload)
        page = {'total': len(rows)} if rows is not None else None
        payload = summarize_payload_multilist(payload)
    else:
        (payload, page) = paginate_payload(payload, limit, cursor)

    envelope = build_envelope(
        command, payload,
        cluster=cluster, source=source, kind=kind,
        page=page, fields=field_map or None, units=units or None,
        missing_fields=missing_fields if fields else None,
        source_truncated=source_truncated, downsample=downsample,
        freshness=freshness,
    )

    if summary:
        envelope['summary_mode'] = True

    return fit_budget(envelope, budget_bytes, compact=compact)
