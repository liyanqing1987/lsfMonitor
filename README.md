# lsfMonitor

An open-source HPC cluster monitoring tool for **LSF**, **volclava**, and **OpenLava**. It collects, analyzes, and visualizes cluster metrics (jobs, queues, hosts, load, utilization, licenses) via a PyQt5 desktop GUI. Also includes an ML-based job memory prediction subsystem and an LLM-powered AI helpdesk. Ships a JSON-output **CLI** (`bmonitor_cli`) for scripts and AI assistants.

**Author:** liyanqing1987@163.com

**Version:** V3.2

**License:** GPL-3.0


## Features

The GUI has four sidebar panels, each with its own inner tabs:

| Panel | Tab | Description |
|-------|-----|-------------|
| **LSF** | JOB | Single job details + memory usage and idle_factor (cputime/runtime) curves |
| | JOBS | Batch view of running jobs with filtering by Status/Queue/Group/Host/User (multi-value, exact-preferred fuzzy match) |
| | HOSTS | Server status and resource overview with alert highlighting (queue/group filter); Host filter supports multi-value |
| | LOAD | Historical CPU/memory load curves per host (single host) |
| | USERS | User-level job statistics (pass rate, memory waste); User filter supports multi-value |
| | QUEUES | Queue slot/pend/run trends over time |
| | UTILIZATION | Cluster-wide slot/cpu/mem utilization rates (queue/group dimensions) |
| **LICENSE** | SERVER | License server status/version and vendor daemon status/version |
| | FEATURE | Feature-level totals: Total_License / In_Use_License |
| | EXPIRES | License expiration dates with ahead-of-time alerts |
| | USAGE | Current occupancy snapshot: user, submit/execute host, count, start time |
| | CURVE | Historical feature in-use curves per server/feature (administrators) |
| | UTILIZATION | Feature utilization rates across servers (administrators) |
| **RUN** | RUN | Run shell commands across many hosts concurrently (ssh + pexpect, per-host timeout), filter hosts by status/queue/group |
| | LOG | Command history log (per-user table, date/user/login_user/command/log) |
| **AI** | AI | LLM-powered helpdesk with tool execution |
| | ANALYZE | One-shot health reports (cluster / user / job / queue), self-contained HTML |

All data tables support header-click sorting, drag-resizable columns with per-column minimum widths (widths persist across refresh), and a right-click "Reset column widths" menu.

Beyond the GUI:

- **bmonitor_cli** — Command-line tool that outputs structured **JSON**. Real-time queries (jobs/hosts/queues/license) plus a `db` subcommand group for historical sampling data (finished jobs, load/utilization trends, license history). Covers bjobs/bhist/bpeek/bhosts/bqueues/busers/lmstat with structured output. Designed for scripts and AI agents. `--envelope` adds a stable contract (schema version, source, freshness, pagination, truncation markers) while the default output stays backward compatible.
- **bmonitor_mcp** — Dependency-free stdio **MCP server** exposing all 36 read-only queries as MCP tools. Each tool is a thin adapter over `bmonitor_cli --envelope --compact`, so CLI and AI clients share one contract.
- **memPrediction** — ML-based job memory prediction subsystem (XGBoost), with a Flask + React web app.

## Quick Start

### 1. Install dependencies

Requires **Python 3.12.12**. All Python dependencies are listed in `requirements.txt`. jobMine is used through the `skills/jobmine_usage` skill and the `jobmine_view` CLI.

```bash
pip install -r requirements.txt
```

### 2. Install

```bash
python3 install.py
```

The install path is the current working directory; `cd` to the target directory first. Options: `-c` (cleanup shell tools & configs before install), `-f` (force reinstall, overwrites config).

`jobMine` and `memPrediction` are optional sub-projects: each is installed automatically when its source directory (with its own `install.py`) is present, and skipped with a warning otherwise.

### 3. Configure

lsfMonitor uses **per-panel config files** under `config/`, one per sidebar tab. A user can override any of them by placing a same-named file under `~/.lsfMonitor/config/` (higher priority, merge-loaded).

| File | Panel | Key settings |
|------|-------|--------------|
| `config/config.py` | top-level | `db_path` (root data dir shared by all subsystems; each panel config's empty `db_path` falls back to `<db_path>/<name>`) |
| `config/config_lsf.py` | LSF | `db_path`, `cleanup_expire_days` |
| `config/config_license.py` | LICENSE | `license_administrators`, `lmstat_path`, `lmstat_bsub_command`, `cleanup_expire_days`, `db_path` |
| `config/config_run.py` | RUN | `default_ssh_command`, `parallel_timeout`, `max_parallel` |
| `config/config_ai.py` | AI | `ai_api_base_url`, `ai_api_key`, `ai_model_name`, `ai_dangerous_commands` |

Every config file can be overridden per cluster as `config_<name>_<CLUSTER>.py` (top-level: `config_<CLUSTER>.py`); panels and samplers reload the config for the current cluster reported by `lsid`. License servers can differ per cluster: put them in `config/license/LM_LICENSE_FILE_<CLUSTER>`, which takes precedence over `config/license/LM_LICENSE_FILE` and falls back to it when empty. In the GUI, this platform file is applied only for administrators (the `license_administrators` list in `config_license.py`); regular users keep their own shell `LM_LICENSE_FILE`. `license_sample` and `bmonitor_cli license*` always use the platform rule. Site-specific `config_*_<CLUSTER>.py` and `LM_LICENSE_FILE_*` files are never removed by `tools/patch`.

Generated file permissions: all install-generated config files (`config.py`, `config_lsf.py`, `config_license.py`, `config_run.py`, `config_ai.py`) are `0o755` (owner-writable, others read-only) so every user can read the shared config — including `config_ai.py`, whose `ai_api_key` is treated as a shared team key. User-owned overrides under `~/.lsfMonitor/config/` are managed by the user.

### 4. Sample data

Set up crontab for periodic data collection:

```bash
# Example crontab (crontab -e)
# Remember to set PATH and LSF_* environment variables in crontab header

# Cleanup: off the 5/10/30-minute boundaries so it never writes a db that a
# sampler is writing in the same minute
7 3 * * * <INSTALL_PATH>/bin/bsample -c
17 3 * * * <INSTALL_PATH>/bin/license_sample -c

# Jobs + users share one full bjobs scan
10 8,12,16,20 * * * <INSTALL_PATH>/bin/bsample -j -u
*/5 * * * * <INSTALL_PATH>/bin/bsample -m -q -Hd -Hl # memory/queues/host dynamic/host load
*/30 * * * * <INSTALL_PATH>/bin/bsample -qH -gH -Hs  # queue/group mappings + host static spec
*/10 * * * * <INSTALL_PATH>/bin/bsample -U           # utilization
47 23 * * * <INSTALL_PATH>/bin/bsample -UD           # daily utilization (off :50/:00)

# License sampling (config_license.py db_path, defaults to <db_path>/license)
*/30 * * * * <INSTALL_PATH>/bin/license_sample -u -U  # feature usage + utilization
```

Rules: `-c` must never share a minute with a sampler; `-U` and `-UD` must not
be adjacent; one writer per database at a time; if a sampler can exceed its
interval, lengthen the interval instead of stacking jobs.

### 5. Launch GUI

```bash
bmonitor                          # default (light mode, LSF panel → JOBS tab)
bmonitor -d                       # dark mode
bmonitor -j 12345                 # jump to LSF JOB tab for a specific job
bmonitor -u liyanqing             # LSF JOBS tab for a user (also fills USERS + LICENSE-USAGE)
bmonitor -u alice bob             # multiple users (space-separated)
bmonitor -H n019-123-001          # LSF LOAD tab for a host (also fills HOSTS)
bmonitor -H h1 h2 h3              # multiple hosts: HOSTS gets all, LOAD takes the first (warns)
bmonitor -f calibre               # LICENSE FEATURE tab for a feature (also fills EXPIRES/USAGE/CURVE)
bmonitor -f calibre vcs           # multiple features (space-separated)
bmonitor -f calibre -u someone    # LICENSE FEATURE tab, filtered (also fills USAGE by user)
bmonitor -p lsf -t HOSTS          # explicitly set panel + tab (overrides auto-inference)
bmonitor -p license -t CURVE -f calibre

# license_monitor: same unified GUI, focused on the License panel (= bmonitor --panel license)
license_monitor
license_monitor -f calibre        # FEATURE tab, filtered
license_monitor -u someone        # USAGE tab for a user
license_monitor -d
```

`--panel`/`--tab` auto-inferred from `-j`/`-u`/`-H`/`-f` when not given; no args → LSF panel, JOBS tab. Requires an X11/graphical display.

### 6. Query via CLI (`bmonitor_cli`)

`bmonitor_cli` is a read-only JSON CLI that wraps live LSF/volclava commands (`bjobs`/`bhist`/`bpeek`/`bhosts`/`bqueues`/`busers`/`lsid`/`bmgroup`/`lsload`) and `lmstat` for license data, plus a `db` group that reads the SQLite sampling databases written by `bsample`/`license_sample`. It captures: **cluster identity & summary, job lists/details/history/output + pend/slow/fail diagnosis, host status/load/detail + host groups, queue overview/detail, user job counts, pending-reason Top-N, and license feature usage/expiration/user-occupancy** — both in real time (parsed live from the scheduler) and historically (from sampled DBs). Designed for scripts and AI agents.

Run `bmonitor_cli --help` or `bmonitor_cli db --help` for the full list.

```bash
# Real-time (parsed live from LSF / lmstat)
bmonitor_cli cluster-info                        # lsid: scheduler type/version/cluster/master
bmonitor_cli cluster-summary                     # slot/cpu/mem utilization + job counts (jobs_* = job rows, tasks_* = bqueues task/slot) + queue/user/pending-reason tops
bmonitor_cli host-groups                         # bmgroup: host groups → hosts
bmonitor_cli jobs --status RUN --user someone    # bjobs -w with filters (status/queue/host/limit)
bmonitor_cli job 12345                           # bjobs -UF: full job fields
bmonitor_cli job 12345 --diagnose pend           # diagnose pend / slow / fail
bmonitor_cli job-hist 12345                      # bhist -l (completed jobs bjobs can't see)
bmonitor_cli job-output 12345                    # bpeek: running job stdout
bmonitor_cli hosts --status unavail --sort-load  # bhosts + lsload, filter by status/queue/group, sort by ut
bmonitor_cli host-detail n019-028-184            # bhosts -l scheduling-load detail (r15s/ut/mem/slots ...)
bmonitor_cli queues                              # bqueues -w overview
bmonitor_cli queue normal                        # bqueues -l: real limits (RUNLIMIT/USERS/HOSTS/RES_REQ/SCHEDULING POLICIES/USER_SHARES) + member hosts
bmonitor_cli users --sort PEND                   # busers all job counts, sorted
bmonitor_cli pending-reasons --top 20            # bjobs -u all -p: top pending reasons
bmonitor_cli license --feature calibre           # lmstat: issued/in_use/available + holders
bmonitor_cli license-expires --feature calibre   # lmstat: feature expiration dates
bmonitor_cli license-usage --user someone        # lmstat: per-record user usage

# Historical sampling data (db subcommand group, read-only)
bmonitor_cli host-load n019-028-184 --days 30    # host load history (top-level command, reads host_load.db)
bmonitor_cli db clusters                         # sampled clusters + date ranges
bmonitor_cli db job 12345                        # completed job detail from DB
bmonitor_cli db jobs --status EXIT --days 7 --limit 100   # historical finished jobs (user/status/queue/exit-code/date/limit)
bmonitor_cli db job-mem 12345 --days 1           # job memory/idle_factor time series
bmonitor_cli db user liyanqing --days 7          # user's finished-jobs summary
bmonitor_cli db efficiency --days 7              # CPU efficiency / memory over-request stats
bmonitor_cli db wait-time --days 7               # queue wait-time distribution
bmonitor_cli db commands --days 7 --top 20       # jobs grouped by launch command
bmonitor_cli db queue normal --days 30           # queue load trend (slot/pend/run over time)
bmonitor_cli db queue-hosts normal --days 30     # queue member-host history
bmonitor_cli db group-hosts IC_ETX --days 30     # host-group member history
bmonitor_cli db host-jobs n019-123-001 --days 7  # host job-count trend
bmonitor_cli db host-util n019-028-184 --daily   # host utilization trend (daily with --daily)
bmonitor_cli db cluster-util --queue normal --days 30   # cluster/queue/host-group utilization trend (--daily)
bmonitor_cli db license --feature calibre                 # latest sampled license snapshot (issued/in_use/available)
bmonitor_cli db license-servers --feature calibre          # sampled license server/vendor/feature
bmonitor_cli db license-usage --feature calibre --days 7   # sampled feature occupancy over time
bmonitor_cli db license-util --feature calibre --daily     # feature utilization trend (daily with --daily)
```

Behavior: all commands are read-only; trend queries are down-sampled to ≤100 points; missing data returns `{"error": ...}` instead of crashing; `bprint` warnings go to stderr so stdout stays pure JSON.

**Stable output contract (`--envelope`).** Default output is unchanged for existing scripts. With `--envelope`, every command returns one envelope:

```json
{"ok": true, "schema_version": "1.0", "command": "jobs", "cluster": "adamd",
 "source": "bjobs -w", "reported_at": "...", "collected_at": "...",
 "data_age_seconds": 0, "stale": false, "data": [...],
 "fields": {"JOBID": "job_id"}, "units": {"job_id": "integer"},
 "offset": 0, "returned": 1, "total": 1, "truncated": false, "next_cursor": null}
```

`data` is normalized (lowercase snake_case field names, MB/percent/ISO-8601 values, `null` for missing), and no loss is silent: pagination returns `next_cursor`, command-level caps set `source_truncated` (with `total_exact: false` because the true total is unknown), trend down-sampling sets `downsampled`/`original_points`. Output controls: `--fields`, `--summary`, `--page-size`, `--cursor`, `--compact`, `--budget-bytes`.

**MCP server.** `bin/bmonitor_mcp` speaks MCP over stdio (hand-written JSON-RPC, no extra Python dependency) and exposes all 36 read-only queries as tools. Point any MCP client at it:

```json
{"mcpServers": {"bmonitor": {"command": "<INSTALL_PATH>/bin/bmonitor_mcp", "args": []}}}
```

## Demo

**AI panel (job analyze + helpdesk):**

![AI demo](data/demo/ai_demo.gif)

**Server load:**

![load demo](data/demo/load_demo.gif)

**Batch run across hosts (RUN panel):**

![run demo](data/demo/run_demo.gif)

## Auxiliary Tools

Located under `tools/`:

| Tool | Description |
|------|-------------|
| `akill` | Enhanced bkill — kill jobs by jobid/name/command/host/queue/user |
| `gen_LM_LICENSE_FILE` | Generate the LM_LICENSE_FILE config from module config |
| `lmstat` | Bundled full lmstat binary (FlexNet) for license queries |
| `message.py` | Non-blocking card-style loading/result prompt (PyQt5, spinner + busy bar, auto-close 5s; `--kind result --icon ok/fail` for completion notices), invoked as `python3 tools/message.py` by the GUI's ShowMessage (internal helper, no wrapper) |
| `patch` | Apply incremental updates from a new install package (config migration) |
| `process_tracer` | Trace job process tree on execution hosts (GUI; `--json`/`--text` for one-shot CLI output used by AI) |
| `seedb` | Inspect sqlite3 sampling database contents |

## Documentation

- [User Manual](docs/lsfMonitor_user_manual.md) — installation, config, GUI panels, bmonitor_cli, auxiliary tools (§5), FAQ, exit codes, db_path permission spec (附3)
- [memPrediction Manual](memPrediction/docs/memPrediction_user_manual.md) — ML subsystem
- [jobMine Manual](jobMine/docs/jobMine_user_manual.md) — job-history → flow knowledge subsystem

> Auxiliary tool usage (all tools listed above) is documented inside the User Manual §5, not as standalone files.

## Update History

| Version | Date    | Highlights |
|---------|---------|------------|
| V1.0    | 2017    | Initial release as "openlavaMonitor" |
| V1.1    | 2020    | Renamed to lsfMonitor, added LSF support |
| V1.2    | 2022    | Added LICENSE tab |
| V1.3    | 2023.05 | Added UTILIZATION tab, patch tool, optimized DB format |
| V1.3.1  | 2023.06 | Optimized utilization sampling; multi-process license sampling |
| V1.3.2  | 2023.06 | Added host/license filtering on HOSTS and LICENSE tabs |
| V1.3.3  | 2023.09 | Feature-job association on LICENSE tab; added akill tool |
| V1.4    | 2023.11 | Checkbox multi-select; detailed QUEUES/UTILIZATION curves |
| V1.4.1  | 2023.12 | Logo, table export, curve display optimization |
| V1.4.2  | 2024.03 | Multi LSF/openlava cluster support |
| V1.5    | 2024.06 | UI auto-resize, kill job, right-click menus, memPrediction tool |
| V1.5.1  | 2024.08 | DONE/EXIT job sampling; memPrediction json data source |
| V1.6    | 2024.09 | USERS tab, dark mode, volclava support |
| V1.7    | 2025.03 | Faster sampling, aMem/saMem split, excluded_license_servers |
| V1.8    | 2025.10 | Fuzzy matching, queue aggregation, license_administrators |
| V2.0    | 2026.01 | Python 3.12.12, logging, code optimization |
| V2.1    | 2026.03 | Queue-host mapping, dynamic utilization, lazy loading, Modify Rusage Mem |
| V2.2    | 2026.05 | AI tab with LLM helpdesk |
| V2.3    | 2026.06 | IDLE_FACTOR sampling & chart; AI ANALYZE one-shot reports (cluster/user/job/queue) |
| V2.4    | 2026.08 | Host group support: `bsample -gH` sampling; HOSTS/UTILIZATION tabs add Group filter for Queue/Group dual-dimension stats |
| V3.0    | 2026.09 | `bmonitor_cli` JSON CLI (real-time + `db` historical, for scripts/AI) with a stable output contract (`--envelope`/`--fields`/`--summary`/pagination/`stale`/truncation markers); `lsfmonitor_mcp` MCP server (33 read-only tools); GUI column-width rework and RUN header sorting; CLI no longer implicitly depends on PyQt5/numpy; assorted query/parsing bugfixes |
| V3.1    | 2026.11 | jobMine subsystem (job history -> flow knowledge base); MCP server renamed `bmonitor_mcp` |
| V3.2    | 2026.12 | Host DB split (`host_dynamic`/`host_load`/`host_static`, auto-migrated on first sample, old DB kept as `<name>.<date>`); GUI: r1m/Pg, queue NCPUS/MEM + SLOT/MEM sub-tabs, LOAD four charts |
