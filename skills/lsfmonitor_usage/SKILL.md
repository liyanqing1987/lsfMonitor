---
name: lsfmonitor_usage
description: 使用 lsfMonitor（bmonitor_cli / bmonitor）查询 LSF/OpenLava/Volclava 集群与 EDA License 状态：实时作业/主机/队列/用户/License 占用，历史趋势（利用率、内存曲线、排队时长与原因、失败率、命令聚合、License 到期），以及启动 bmonitor GUI。回答「集群整体怎么样、为什么都在排队、某作业内存曲线、license 谁在用/何时到期、哪些作业浪费资源」类问题的核心数据工具
version: 5.1.1
---

# lsfMonitor 数据查询技能（bmonitor_cli / bmonitor）

## 核心原则

1. **数据优先 `bmonitor_cli`**（stdout 纯 JSON，用当前可用的命令执行工具直接执行）：能拿到的数据不用 GUI、不堆裸 LSF 命令；读不到或不够细再 fallback 原生 `bjobs/bhist/bqueues/bhosts/lsload/lmstat`。命令执行工具：ICMate/Claude Code 等外部客户端用 `Bash`；`run_command` 是本工具 GUI 内置 AI 面板专用，外部环境没有该工具。
2. 仅当用户**明确要求看图/可视化**时才启动 `bmonitor` GUI（带参数直达目标页），且务必加 `&` 后台启动，如 `nohup bmonitor -j 12345 >/dev/null 2>&1 &`。
3. 作业 PEND/SLOW/FAIL 根因诊断优先用专用技能 `lsf_job_diagnosis`；本技能提供数据查询（历史曲线、License 占用等）。
4. RUN panel 跨主机批量执行需 ssh 免密权限，普通用户通常没有——仅当用户主动要批量查多台机器时才提；单机可用 `bsub -q <queue> -m <exec_host> -Is "命令"` 替代，不要建议直接 ssh。
5. 宽问题（"集群整体怎么样""为什么都在排队"）首选一次调用 `cluster-summary` / `pending-reasons`，不要拆成多个查询自己算。

## 环境准备

调用工具前需保证 LSF 环境可用（`lsid` 可正常执行），并按以下顺序定位 `bmonitor_cli`：

1. `command -v bmonitor_cli`——PATH 中已就绪（如 wrapper 已加入 PATH 的环境），直接使用。
2. 找不到时，使用本文件尾部「本机安装信息」生成块中 `bmonitor_cli` 的绝对路径（由 lsfMonitor 的 `install.py` 自动生成）。若尾部没有该块或路径已失效，说明 lsfMonitor 未安装或安装目录被移动——提醒用户重跑 `python install.py`，或按项目 README 安装。
3. 以上都不可用时，回退到原生 `bjobs/bhist/bqueues/bhosts/lsload/lmstat` 命令回答。

`bmonitor_cli` 输出约定：stdout 仅 JSON（失败/无数据为 `{"error": "..."}`）；stderr 是日志可忽略（`2>/dev/null`）；查询失败时输出 `{"error": ...}` 且退出码非 0；调用方必须同时检查退出码和 `error` 字段。

需要稳定字段名/单位/时间格式，或需要分页、摘要、数据新鲜度时，加 `--envelope`：

- 统一信封：`{ok, schema_version, command, cluster, source, reported_at, collected_at, data_age_seconds, stale, data, ...}`
- `data` 已归一：字段小写 snake_case、内存 MB、百分比数值、时间 ISO-8601、缺失值 `null`
- 不静默截断：分页有剩余给 `next_cursor`；命令自身有上限给 `source_truncated` + `hint`；趋势降采样给 `downsampled` / `original_points`
- 超预算单行：先压缩该行并给 `row_compacted` + `compacted_fields`（列表字段附 `<字段>_total` / `<字段>_truncated`），压不进则跳过该行给 `data_omitted` + `skipped_rows`。**`next_cursor` 非空就必须继续取，即使 `data_omitted: true`**
- 常用组合：`--envelope --compact`（单行、便于解析）、`--fields job_id,status`（字段投影）、`--summary`（聚合摘要）、`--page-size N` + `--cursor`（分页）
- 回答涉及"实时/历史"判断时，先看 `stale` 和 `data_age_seconds`，不要把陈旧采样当实时数据

如果环境提供 MCP 工具（`bmonitor` server，旧名 `lsfmonitor`），优先直接调用对应工具，无需再 shell 调用 CLI；两者输出契约一致。工具名与 CLI 子命令基本一一对应，但有两处不是简单拼接，用错会找不到工具：

| CLI | MCP 工具 |
|---|---|
| `job <id>` | `job_detail`（**不是** `job`） |
| `job <id> --diagnose X` | `job_diagnose` |
| `queue <name>` | `queue_detail`（**不是** `queue`） |
| `db queue <name>` | `db_queue` |

其余对应关系为下划线化，如 `cluster-summary` → `cluster_summary`、`db license-util` → `db_license_util`。

## AI 输出纪律

> 以下是给 AI 的行为规则，按需体现为行动，不要主动向用户复述。

- 结论直接引用 JSON 字段值，不臆测；数据缺失时说明"无采样数据/需开 bsample crontab"，不编造。
- 用户要"生成报告/巡检集群"时引导用 ANALYZE（GUI AI→ANALYZE）；普通查询不复述 ANALYZE 能力。

## 实时查询速查（走 LSF 命令 / lmstat，不需要采样数据）

| 用户问 | 命令 |
|-------|------|
| 集群版本/名称/master | `bmonitor_cli cluster-info` |
| **集群整体画像（一次拿全：主机分布 + 利用率 + 作业计数 + per-queue + 排队原因 Top + 活跃用户 Top）** | **`bmonitor_cli cluster-summary`** |
| **全集群排队原因 Top-N** | **`bmonitor_cli pending-reasons [--top N]`** |
| host group 列表及成员 | `bmonitor_cli host-groups` |
| 单个作业详情 | `bmonitor_cli job <jobid>`（数组作业用 `123[5]` 元素号；只给基号返回元素汇总 `{job, array, member_count, members, truncated}`） |
| 作业历史事件流水（已完成作业，bjobs 已查不到时；大集群 bhist 可能慢） | `bmonitor_cli job-hist <jobid>` |
| 运行中作业的实时 stdout（= bpeek，排"卡住/无输出"第一手线索） | `bmonitor_cli job-output <jobid>` |
| 诊断 job 为什么排队/慢/失败 | `bmonitor_cli job <jobid> --diagnose pend\|slow\|fail` |
| 当前作业列表（多条件组合） | `bmonitor_cli jobs [--user X] [--status RUN/PEND/DONE/EXIT/...] [--queue X] [--host X]` |
| 主机状态 | `bmonitor_cli hosts [--status X] [--queue X] [--group X] [--sort-load]` |
| 队列总览 / 单队列调度约束+成员主机 | `bmonitor_cli queues` / `bmonitor_cli queue <queue>` |
| 用户级作业计数（谁占 slot/排队最多） | `bmonitor_cli users [--sort <列>]`，列可选 `JL/P`、`MAX`、`NJOBS`、`PEND`、`RUN`、`SSUSP`、`USUSP`、`RSV`（默认 RUN） |
| 单主机调度负载详情（= bhosts -l） | `bmonitor_cli host-detail <host>` |
| License feature 实时占用 / 到期时间 / 谁在用 | `bmonitor_cli license [--feature X] [--user X]`（优先）/ `license-expires [--feature X]` / `license-usage [--feature X] [--user X]` |

## 历史趋势查询（读采样 SQLite 库，需 crontab 采样已开启；返回时序数组，自动降采样 ≤100 点）

> **主机数据源（V3.2 拆库）**：`host-load` → `host_load.db`（`bsample -Hl`）；`db host-jobs` → `host_dynamic.db`（`bsample -Hd`）；`db host-util` → `utilization.db`/`utilization_day.db`（`bsample -U`/`-UD`，不是 `host_load.db`）。`host_static.db`（`bsample -Hs`）目前只写不被 CLI/GUI 读取。详见 `reference.md`「趋势类」。缺对应采样项时命令返回 `xxx.db not found` 的 `error`，需先确认 crontab。

| 用户问 | 命令 |
|-------|------|
| 先看哪些集群/日期有采样数据（历史查询报 No data 时的自检） | `bmonitor_cli db clusters` |
| **指定 job 的内存变化曲线（mem/idle_factor 时序）** | **`bmonitor_cli db job-mem <jobid> [--days N]`** |
| 主机历史负载曲线（ut/tmp/swp/mem） | `bmonitor_cli host-load <host> [--days N]` |
| 主机利用率趋势（slot/cpu/mem） | `bmonitor_cli db host-util <host> [--days N] [--daily]` |
| **集群/队列/组级利用率趋势（= GUI UTILIZATION 页口径）** | **`bmonitor_cli db cluster-util [--queue X] [--group X] [--days N] [--daily]`** |
| 主机作业数趋势（是否被压垮） | `bmonitor_cli db host-jobs <host> [--days N]` |
| 队列 PEND/RUN 趋势 | `bmonitor_cli db queue <queue> [--days N]` |
| 队列/主机组成员历史（排查成员变化；返回成员变更点 `changes`，不是时序降采样） | `bmonitor_cli db queue-hosts <queue>` / `db group-hosts <group>` |
| 历史已完成 job / 作业列表 / 用户汇总 | `bmonitor_cli db job <jobid>` / `db jobs [--user X] [--status X] [--queue X] [--project X] [--host X] [--exit-code N] [--days N] [--date YYYYMMDD] [--limit N]` / `db user <user> [--days N] [--date YYYYMMDD]`；注意 `--exit-code 0` 不匹配 DONE 作业（exit_code 为空），筛成功作业用 `--status DONE`；`--host` 是对 `started_on` 的子串匹配 |
| **作业 CPU 效率与内存超配（哪些作业在浪费资源）** | **`bmonitor_cli db efficiency [--days N] [--user X] [--project X] [--queue X] [--low-cpu 0.3] [--low-mem 0.5] [--top N]`**；`cpu_efficiency = cpu_time/(槽位×运行时长)`，`mem_used_ratio = max_mem/rusage_mem`，返回分位数与低效榜 |
| **排队时长统计（等了多久、哪些队列最堵）** | **`bmonitor_cli db wait-time [--days N] [--user X] [--project X] [--queue X] [--top N]`**；`wait = started_time - submitted_time`，返回 p50/p90/max、排队超 1 小时的作业数与 `by_queue` 分组 |
| **按启动命令聚合（哪些流程失败率高/占资源多）** | **`bmonitor_cli db commands [--days N] [--user X] [--project X] [--queue X] [--top N]`**；每条命令返回 `jobs`、`fail_rate`、`avg_slots`、`cpu_efficiency`、`mem_used_ratio` |
| 已采样的 license server / vendor / feature 清单 | `bmonitor_cli db license-servers [--feature X]` |
| License 历史占用 / **feature 利用率曲线** | `bmonitor_cli db license-usage [--feature X] [--user X] [--days N]` / **`db license-util --feature X [--days N] [--daily]`** |

> 安全上限：`db jobs` 每天最多返回 5000 条（`--limit N` 时每天 2N 条，合并后截断为 N）；`db license-usage` 每个 feature 最多 5000 条（`--limit N` 时每 feature 2N 条）。需要更全的数据时用 `--user/--status/--queue/--project/--host/--feature/--date/--days` 收窄范围或提高 `--limit`，不存在真正无上限的查询。
>
> **历史日期带 `--user/--status/--queue/--project` 的查询走 `user/<date>.db` 分区表**（`bsample -u` 写入），`db jobs --user <自己> --date <昨天>` 实测 1.6s。查询当天、`user/<date>.db` 缺失或落后、匹配行数过大、带 `--host`/`--exit-code` 时自动回退全表扫描——**结果一致，只是变慢**，不影响正确性。小选择比过滤不再有 300s+ 的最坏情况。
>
> `db efficiency` / `db wait-time` / `db commands` 的 `--max-jobs N`（默认 2000000）是**单日读取的内存安全阀**，命中后返回 `truncated: true` 并在 `note` 里说明"取的是物理顺序前 N 行、非随机样本"，此时统计不可信——要么调高 `--max-jobs`，要么用 `--user/--project/--queue` 收窄范围。
>
> 这三条命令都是**基于历史采样库的聚合**，不是实时数据：`--envelope` 下给 `collected_at` 但 `stale` 为 `null`（已完成作业的正常滞后，不是数据陈旧）。`collected_at` 反映的是「数据覆盖到哪一天」，不是作业提交时间：`db efficiency`/`db wait-time` 取行内 `finished_date`，`db commands` 的行是跨日聚合、没有时间字段，取顶层 `date_range` 的最后一天。据此判断数据是否够新，不要用 `submitted_time` 推断。

## GUI 启动（仅用户要求可视化时）

`bmonitor -j <jobid>`（定位作业，支持 `123[5]`）/ `-u <user>`（用户作业）/ `-H <host>`（负载曲线）/ `-f <feature>`（license 联动）/ `-p lsf -t HOSTS`（指定面板子页）/ 加 `-d` 暗黑模式；多值空格分隔（`-u alice bob`）。

## 异常处理

- 查询失败统一输出 `{"error": "..."}` 且退出码非 0，必须同时检查退出码和 `error` 字段。常见真实前缀：`No cluster DB found.`、`No load data for host "..."`、`queue.db not found or no data...`、`Job ... not found.`。采样类错误通常是采样 crontab 未开或数据已清理，提示用户部署 `bsample/license_sample`；实时命令 error 通常是 LSF 环境问题（先确认 `lsid`、`bjobs` 能跑）。
- GUI 启动失败：让用户检查 `echo $DISPLAY`，远程 SSH 需 X 转发或 VNC。
- `bmonitor_cli` 不存在：按「环境准备」三级链定位；找不到且版本过旧则升级。

## 参考资料（按需查阅，不必预先读取）

本技能目录下 `reference.md`（安装后位于 lsfMonitor 安装根目录 `skills/lsfmonitor_usage/reference.md`，根路径见本文件尾部「本机安装信息」）包含：

- 典型场景与命令模板（11 个完整场景含返回 JSON 示例）
- 各命令输出 JSON 关键字段速查（含诊断/趋势类字段表）
- RUN panel 跨主机批量运维详情、ANALYZE 四类健康报告说明
- 辅助工具（seedb 直查 SQLite / akill / bsample / license_sample / process_tracer）
