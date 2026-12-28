# lsfMonitor tests

A test suite built on the Python standard library `unittest` for the
lsfMonitor core, with a focus on the JSON CLI used by scripts and AI agents.
Some GUI/ML cases import project runtime dependencies from `requirements.txt`
(PyQt5, matplotlib, pandas, numpy).

## Run

```bash
# from the repository root
./tests/run_tests.sh

# or run both suites directly
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s jobMine/tests -v
```

`run_tests.sh` sets `LSFMONITOR_INSTALL_PATH` to the repository root and runs
both `tests/` and `jobMine/tests/`, so no installation is required for unit
tests. CLI tests build a temporary install tree and fake scheduler/FlexNet
commands in a temporary `PATH`; they never touch a real cluster and do not
require the local machine to run LSF.

`tests/` and `jobMine/tests/` together form the suite. The suite is plain
`unittest`; check the current collection instead of a hard-coded count.

## What is covered

| File | Coverage |
|---|---|
| `test_common_lsf.py` | bjobs/bhosts/bqueues/busers/lsid/bmgroup/lsload parsers, exec-host parsing; LSF/volclava/OpenLava `lsid` detection, unit fallback (MB vs KB), UF parser dispatch and both UF formats, `interactive` / `interactive pseudo-terminal shell` mode detection |
| `test_common_sqlite3.py` | create/insert/query/update, read-only connection behavior, malformed-db recovery keeps quoted table names, a healed db keeps its original file mode |
| `test_common_license.py` | lmstat command construction; LM_LICENSE_FILE server extraction and validation (injection payloads rejected); a stale usage sample never overrides fresher utilization data |
| `test_common.py` | `run_command` timeout bound; `run_command_stream` line handling (blank/trailing lines, LF-only split, invalid UTF-8 replacement); `safe_eval_expr` allowlist and rejection of `__import__` |
| `test_common_config.py` | cluster-specific config override naming and merge order (base < install cluster < user < user cluster), top-level vs panel rules, missing-file fallbacks, unsafe cluster-name rejection, `resolve_db_path` |
| `test_common_pyqt5.py` | matplotlib `NavigationToolbar` hover with lines of differing x ranges renders N/A instead of raising `IndexError`; bisection picks the nearest point |
| `test_installers.py` | `install.py` writes into the current directory; `--clean` removes generated tools and keeps directories |
| `test_common_api.py` | contract layer: multi-list summary, unit/timestamp normalization, field canonicalization, columnar detection, envelope, projection, pagination/cursor, summary, byte budget (a single oversized row is omitted without a cursor), freshness, `--fields` keeps stale, `idle_factor` is a ratio |
| `test_cli_contract.py` | `bmonitor_cli --envelope` end-to-end: legacy output unchanged, fields/summary/pagination/compact, source truncation markers, DB contract, and CLI runs without PyQt5/numpy |
| `test_bmonitor_mcp.py` | MCP protocol (initialize/list/call/errors), argument validation, cursor/fields/page_size/budget, stdout purity, end-to-end tool calls, and a guard that MCP tools and CLI subcommands stay 1:1 in both commands and flags |
| `test_mcp_cli_parity.py` | every MCP tool produces the same envelope as the equivalent `bmonitor_cli` invocation (36 tools, synthetic scheduler + sampling DBs) |
| `test_skill_layout.py` | merged diagnosis skill exists, old skill dirs/names removed, shared semantics block is loadable by `common_ai` |
| `test_skill_loading.py` | progressive-disclosure skill loading: frontmatter carries `name`/`description` only (no tags/keywords), catalog lists name+description, `load_skill` returns body and records the source, `skills=[]` keeps the catalog and tool absent |
| `test_bmonitor_cli.py` | pending-reasons failure surfacing (exception and non-zero rc), mixed host + host-group scope expansion, db jobs limit/truncation, db license in_use, hosts --status help values; end-to-end CLI JSON contract: cluster-info/jobs/hosts/queues/users/host-groups/job-output, invalid input, DB subcommands, array-index leading-zero normalization (job / db job / db job-mem lookups); cluster-info tool detection for LSF/volclava/OpenLava |
| `test_run_executor.py` | RUN executor ssh command shlex quoting; host classification treats ssh connect failures as unreachable but not a remote command that legitimately exits 255 |
| `test_memprediction_fixes.py` | train DONE-only filtering before column trim; model publish gate (baseline from config.predict_model, 30% tolerance, first publication, broken-baseline fail-closed, atomic latest/config with rollback and temp cleanup, bounded lock wait instead of an endless flock); memory_web.run_flask |
| `test_recent_changes.py` | process-group timeout (grandchildren), SQLite read-only/retry helpers, internal-table filtering, bsample finished-date guard, akill exact matching and array-job ids, LM_LICENSE_FILE generation and per-cluster selection, patch site-config protection, cluster config reload in every panel, CLI status filters, GUI import + offscreen startup/close, RunThread stop |
| `test_show_message_orphan.py` | persistent ShowMessage windows are terminated on the exception path (loading/filter/table-render methods across license_panel and lsf_panel) |
| `test_ai_collect_timeout.py` | every `common.run_command` call in `common_ai` passes a timeout; `_render_command_output` default timeout |
| `test_ai_chat_flush.py` | AI panel intermediate reasoning blocks are flushed once the final answer arrives; single-block turns, error turns and reset/invalidation leave them untouched |
| `test_common_ai_safety.py` | AI `execute_command` safety gate: quote/separator de-obfuscation, dangerous-command confirmation, ssh/scp/sftp hard block, timeout and output truncation |
| `test_rules.py` | evidence-based diagnosis rules engine and counterfactual; select/span constraints add caveats; rule-file loading rejects a top-level list and non-UTF-8 YAML |
| `test_common_license_parse.py` | lmstat parser fixtures: multi-server/vendor UP/DOWN, counted/Uncounted, reservations, expires ownership, date helpers |
| `test_common_utils.py` | memory unit conversion, idempotent `get_logger`, `timer`, print/file formatter level prefixes |
| `test_bsample_cleanup.py` | bsample retention boundaries, job_data/load/utilization cleanup, read-only degradation |
| `test_bsample_writers.py` | bsample load/host/queue/utilization writer schema and unit/clamp handling |
| `test_memprediction_regressions.py` | predict_web request-body cap, report sqlite time parsing, ES setup script, install cleanup list, esub job_name, alloc-memory prefixes |
| `test_patch_upgrade.py` | upgrade keeps install-generated wrappers (including `tools/seedb`); a config-only upgrade backs up nothing; a missing template makes the single-config migration a no-op |
| `test_common_ai_report.py` | queue snapshot uses wide `lsload`; job-history default row cap and truncation notes (including the huge-limit OOM guard); report dir is owner-only (0o700) and refuses a symlinked owner dir; report writes stay 0o600 and refuse to follow a symlink; report nav anchors cover h3 subsections; job snapshot carries CWD; finished-job history fallback keeps fields on old and new schemas |
| `test_common_app_log.py` | shared log dir fallback creates `~/.lsfMonitor/db/log` |
| `test_license_panel.py` | CURVE summary aggregation |
| `test_lsf_panel.py` | HOSTS MaxMem `-` filter, QUEUES detail command drops `ALL`, LOG sorted-row click shows the clicked record, array history ids/matching, drilldown filter reset, array base-id history alias, private runtime dir fallback |
| `test_lsf_panel_refresh.py` | LSF info cache refresh (`update_second == 0`), lazy inner-tab build (including the already-current entry tab) |
| `test_main_window.py` | `--jobid` accepts `123[5]` and rejects injected values |
| `test_process_tracer.py` | detached `Popen(start_new_session=True)` and no blocking wait |
| `test_run_panel.py` | LOG view opens only regular files; RUN timeout 0/negative/garbage falls back to the configured default; partial re-run keeps other hosts' results; table rebuild restores Result/Output |
| `test_seedb.py` | empty table still honours the `-k` column selection |

`jobMine/tests/` covers the knowledge-store pipeline: CLI split, incremental mining,
snapshot NFS isolation, session parsing, diagnose, corrupt-store degradation, source
parsing, view handlers, `resolve` keyword/pending filtering and fold-vs-limit
interaction (`test_resolve.py`), and briefing revision selection (`test_briefing.py`).

Per-module files worth knowing about: `test_deconstruct.py` (session markers,
truncated archives, bash/make/session chain resolution, methodology collection),
`test_profile.py` (invalid regexes, broken JSON, site-over-auto layering),
`test_mine.py` (log excerpts, submit origins, variable expansion, failure
signature refinement), `test_rootcause.py` (locale-independent timestamps,
flow-scoped rebuilds, snapshot evidence kinds, recovery aggregation, vendor
error patterns), and `test_report.py` (table rendering).

## Adding a fixture

CLI tests live in `test_bmonitor_cli.py`. Fake command outputs are plain shell
scripts under the temporary `fakebin/` directory created by
`support.make_install_tree(root, scheduler=...)`; pass `scheduler="lsf"`,
`"volclava"` or `"openlava"` to select the `lsid` fixture. Add an entry to
`make_fake_bin()`'s `outputs` dict (or a fixture in `support.py`) and assert on
the JSON returned by `bmonitor_cli`.

## Design notes

- Only the standard-library test framework is used, but some modules import
  project runtime dependencies from `requirements.txt` (PyQt5, matplotlib,
  pandas, numpy).
- Tests never call real `bjobs`/`bhosts`/`lmstat`; the fakebin directory is
  prepended to `PATH` only inside the temporary environment.
- All three supported schedulers are covered by fixtures: LSF, volclava and
  OpenLava. Tests do not assume the machine running them is an LSF client.
- The CLI is executed as a subprocess so stdout purity, exit codes and
  `common.bprint` redirection are tested exactly as users see them.
