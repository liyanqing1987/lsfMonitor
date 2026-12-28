# lsfmonitor_usage 参考资料

> 本文件是 `lsfmonitor_usage` 技能的附属参考资料，不随技能注入上下文；AI 在需要时按需读取（路径：lsfMonitor 安装根目录下 `skills/lsfmonitor_usage/reference.md`，根路径见 SKILL.md 尾部「本机安装信息」生成块）。

## 典型场景与命令模板

### 场景 1：用户问"job 12345 的内存变化曲线 / 内存怎么跑的"

**这是最典型的需求，必须用 `db job-mem`**：

```bash
bmonitor_cli db job-mem 12345 --days 7
```

返回示例：
```json
{
  "jobid": "12345",
  "cluster": "IC_CLUSTER",
  "days": 7,
  "data_points": 42,
  "data": [
    {"sample_time": "20260831_100500", "mem": "45230.1", "idle_factor": "0.02"},
    {"sample_time": "20260831_101000", "mem": "78120.5", "idle_factor": "0.15"}
  ]
}
```

回答时：
- `mem`/`idle_factor` 在库里是 TEXT 字符串（示例中的数字带引号），读取后需按字符串转数值；`mem` 已统一换算为 MB，可换算成 GB 告诉用户
- 可统计 `max(mem)`、平均内存、OOM 风险（采样点接近用户预留的 rusage_mem 或节点物理内存）
- 结合 `bmonitor_cli job 12345` 拿到 rusage_mem、status、exec_host 一起分析
- `data_points` 为 0 或返回 error：job 可能未被采样（需 `bsample -m` 运行中，或 job 已过清理期）

### 场景 2：用户问"calibre license 现在还有吗/谁在用/够不够"

```bash
bmonitor_cli license --feature calibre
```

返回 feature 列表（含 `issued / in_use / available` 与 `users` 数组），可直接告诉用户总数、在用数、谁在用、还剩多少。`available = issued - in_use`；`available=null` 表示该 feature 为 uncounted（无固定数量，无法按数量判断是否占满）。

### 场景 3：用户问"calibre 最近一周的利用率/用得满吗"

```bash
bmonitor_cli db license-util --feature calibre --days 7
```

返回每个 vendor 下该 feature 的时序 `{sample_time, issued, in_use, utilization}`，可统计：峰值利用率、平均利用率、达到 100% 的时段（license 不够用的时间点）。

### 场景 4：用户问"我最近 3 天的作业有哪些失败的"

```bash
bmonitor_cli db jobs --user <当前用户> --status EXIT --days 3
```

`job --diagnose` 只对仍在 bjobs 中的作业有效；3 天前的 EXIT 历史作业改用 `bmonitor_cli db job <jobid>` 或 `jobmine_view diagnose <jobid>` 进一步诊断。

> 这条命令带 `--user`，历史日期会走 `user/<date>.db` 分区表（实测 7 天约 10s，改造前超时）。若结果为空且怀疑 `-u` 未配齐，可直接用 `--status EXIT` 单独查询（不带 `--user`）交叉验证。

### 场景 5：用户问"n019-123-001 这台机器最近负载/内存怎么样"

```bash
bmonitor_cli host-load n019-123-001 --days 7      # ut/tmp/swp/mem 时序
bmonitor_cli db host-util n019-123-001 --days 7   # slot/cpu/mem 利用率
```

### 场景 6：用户问"normal 队列排队情况"

```bash
bmonitor_cli queues                       # 实时
bmonitor_cli db queue normal --days 1     # PEND/RUN 趋势
```

### 场景 7：用户要求"打开 GUI 看一下 job 12345"

```bash
nohup bmonitor -j 12345 >/dev/null 2>&1 &
```

告诉用户已在 GUI 里打开了该作业详情页。

### 场景 8：宏观 / 集群级问题（首选一站式，不要拆分查询再自己算）

```bash
bmonitor_cli cluster-summary             # 一次拿全：主机分布+利用率+作业计数+per-queue+排队原因Top+活跃用户Top
bmonitor_cli pending-reasons --top 20    # 全集群排队原因 Top-20（聚合去重）
```

无需 hosts+queues+users 各查一遍再自己算。`cluster-summary` 的数据与 AI 集群分析报告的权威指标完全一致。

### 场景 9：用户问"我的作业是不是在浪费资源 / CPU 利用率高不高 / 内存申请多了吗"

```bash
bmonitor_cli db efficiency --user <当前用户> --days 7 --top 20
bmonitor_cli db efficiency --project adam --days 30 --low-cpu 0.3 --low-mem 0.5
```

返回 `cpu_efficiency` 与 `memory_overcommit` 两组统计，各含 `summary`（分位数）、`lowest` / `most_overcommitted`（低效榜）。

- `cpu_efficiency = cpu_time / (processors_requested × 运行时长)`，>1.0 按 1.0 计入分布（单槽多线程时 cpu_time 可超过 槽位×墙钟）
- `mem_used_ratio = max_mem / rusage_mem`（峰值 / 申请量），远小于 1 说明 `rusage[mem=...]` 申请过多
- `--low-cpu` / `--low-mem` 是低效判定阈值（0~1），默认均为 **0.5**；示例里的 0.3 是主动调严，用于抓出"哪怕不算太差但已偏低"的作业
- 回答时引用 `jobs_analyzed` 作为样本量，样本太小时（如 <100）要说明结论仅供参考

### 场景 10：用户问"为什么要等这么久 / 哪个队列最堵 / 排队能不能改善"

```bash
bmonitor_cli db wait-time --days 7 --top 10
bmonitor_cli db wait-time --queue orca2 --days 30
```

返回 `summary`（`p50`/`p90`/`max` 秒数、`jobs_waited_over_1h`）+ `slowest`（最慢作业）+ `by_queue`（按队列分组，字段同上）。

- 排队时长 = `started_time - submitted_time`；时间戳无年份时按当前年份推断，推导失败的样本直接丢弃（不计入 `jobs_analyzed`）
- 秒数回答时可换算成分钟/小时，便于用户理解
- 与 `pending-reasons` 互补：`pending-reasons` 是"此刻为什么在排队"，`db wait-time` 是"历史上实际等了多久"

### 场景 11：用户问"哪些流程/命令失败率高 / 哪些流程最占资源"

```bash
bmonitor_cli db commands --days 30 --top 20
bmonitor_cli db commands --user <当前用户> --days 7
```

每条聚合含 `command`、`jobs`、`fail_rate`（0~1）、`avg_slots`、`cpu_efficiency`、`mem_used_ratio`。

- 命令按启动命令归一化后分组（去掉路径等易变部分），不是逐字匹配
- `fail_rate` 的分母是该命令的作业数；样本量 `jobs` 很小时失败率波动大，引用时一并给出 `jobs`
- 适合回答"我的回归脚本哪些老是失败""哪个流程申请资源最多"

## 输出 JSON 关键字段速查

### 实时 `job <jobid>`

核心字段：`job_id, job_name, user, status, queue, project, submitted_from, started_on, started_time, finished_time, cwd, command, processors_requested, cpu_time, rusage_mem, mem, max_mem, avg_mem, idle_factor, exit_code, term_signal, interactive_mode`（另有 `job_info` 原文兜底、`pending_reasons`、`requested_resources`、`run_limit`（RUNLIMIT 原始行列表，非分钟数值）等）

### `job-hist <jobid>`（已完成作业的历史事件，= bhist -l）

结构化字段（user/queue/started/finished/cpu/mem 等）+ `events` 事件流水列表 + `raw` 原文兜底；大集群 bhist 可能慢或超时（返回 error 而非崩溃）。

### `job-output <jobid>`（运行中作业的实时 stdout，= bpeek）

返回 JSON（`jobid` + `output`，`output` 为 bpeek 原始日志文本）；"卡住/无输出"排障的第一手线索。

### `db clusters`（采样范围自检）

已采样集群与数据日期范围；历史查询报 `No data` 时先跑这个确认是"没采"还是"过期清理了"。

### 诊断 `job <jobid> --diagnose X`

- **pend**：`pending_reasons, queue_max_slots, queue_running, queue_pending, requested_resources` + `findings`（按 `config/lsf/pend.yaml` 规则匹配出的结论）+ `counterfactual`（当 finding 要求时，评估"换队列/换主机/放宽资源是否仍会 PEND"）
- **slow**：`idle_factor, cpu_time, mem, rusage_mem, max_mem, started_on, started_time, host_status, host_ut, host_mem` + `findings`（按 `slow.yaml` 规则匹配出的结论）
- **fail**：`exit_code, term_signal, finished_time, max_mem, rusage_mem, run_limit, cpu_time, exit_code_reason, term_signal_reason` + `findings`（按 `fail.yaml` 规则匹配出的结论；OOM/run-limit 的细分判断在 `lsf_job_diagnosis` 技能）

> `findings` 是**规则匹配结论**，不是原始事实：它可能为空（规则文件缺失时是 `{'matched': False, 'finding': None, 'note': ...}`）。引用时要把事实字段和 rules 结论分开表述。`queue_running` / `queue_pending` 是 bqueues 的 task（slot）数，不是作业行数，对应 `queue_running_unit` / `queue_pending_unit` 字段标注为 `tasks`。

### 趋势类（曲线数据）

统一包含 `sample_time`（字符串 `YYYYMMDD_HHMMSS`，`--daily` 时为 `YYYYMMDD`）和对应指标字段：

> **底层库（V3.2 起主机数据按类型拆库）**：`host-load` 读 `host_load.db`（`lsload`，`bsample -Hl`，旧写法 `-l`）；
> `db host-jobs` 读 `host_dynamic.db`（`bhosts`，`bsample -Hd`，旧写法 `-H`）；
> `db host-util` 仍读 `utilization.db` / `utilization_day.db`（`bsample -U` / `-UD`，**不是** `host_load.db`）。
> `host_static.db`（`lshosts`，`bsample -Hs`，仅规格变化时写、不参与清理）当前只由采样写入，
> CLI/GUI 尚未消费，回答主机规格问题时不要声称来自 `bmonitor_cli`。

| 命令 | 数组键 | 指标字段 | 数据源 |
|------|--------|---------|--------|
| `host-load` | `load` | `ut, tmp, swp, mem` | `host_load.db` |
| `db job-mem` | `data` | `mem, idle_factor` | `job_data/<head>_<tail>.db`（按 jobid 分片） |
| `db queue` | `trend` | `TOTAL, NJOBS, PEND, RUN, SUSP` | `queue.db` |
| `db host-jobs` | `trend` | `NJOBS, RUN, SSUSP, USUSP` | `host_dynamic.db` |
| `db host-util` | `trend` | `slot, cpu, mem` | `utilization.db`（`--daily`：`utilization_day.db`） |
| `db cluster-util` | `trend` | `slot, cpu, mem`（键 `sample_second`+`sample_time`；`--daily` 时为 `sample_date`；另有 `dimension`/`name`/`hosts`/`data_points`） | `utilization.db`（`--daily`：`utilization_day.db`）+ `queue_host_mapping.db`/`group_host_mapping.db` |
| `db license-util` | `features[].trend` | `issued, in_use, utilization`（utilization 为百分比 0-100） | license `utilization.db`（`--daily`：`utilization_day.db`，按 vendor 分目录） |

### 聚合类 `db efficiency` / `db wait-time` / `db commands`

这三条是**按作业集合聚合**，不是时序，公共外壳字段：

| 字段 | 含义 |
|---|---|
| `jobs_analyzed` | 实际参与统计的作业数（样本量，引用结论前先看它） |
| `date_range` | `[起始日期, 结束日期]`，实际读到数据的日期区间：请求窗口内没有 `job/<date>.db` 的日期被裁掉，窗口内全无数据时为 `[]` |
| `filters` | 回显生效的 `user` / `project` / `queue` 过滤条件 |
| `truncated` | 是否命中 `--max-jobs` 单日读取上限；命中则统计不可信，见 `note` |
| `unreadable_dates` | 存在但读失败的日库日期列表（升序）；出现时说明窗口数据不完整，`count`/`jobs_analyzed` 不是完整窗口的统计量 |
| `read_failed` | 与 `unreadable_dates` 同时出现，`true` 表示本次查询有日库读取失败（`db jobs`/`db efficiency`/`db commands` 三命令同此契约） |

各自独有字段：

| 命令 | 独有字段 |
|------|---------|
| `db efficiency` | `cpu_efficiency{summary,lowest,formula,note}`、`memory_overcommit{summary,most_overcommitted,formula,note}` |
| `db wait-time` | `summary{p50,p90,max,jobs_waited_over_1h}`、`slowest`、`by_queue[]`、`note` |
| `db commands` | `distinct_commands`（去重后的命令数）、`commands[]{command,jobs,fail_rate,avg_slots,cpu_efficiency,mem_used_ratio}`、`note` |

> 这三条给 `collected_at` 但 `stale` 为 `null`——已完成作业的采样本就停止，滞后是正常现象，不要当数据陈旧处理。
>
> `collected_at` 的取值来源：`db efficiency`/`db wait-time` 取行内 `finished_date`（日期粒度，最多 24 小时误差）；`db commands` 的行是跨日聚合、没有任何时间字段，取顶层 `date_range` 的最后一天（该字段只含实际有数据的日期）。它表示「数据覆盖到哪一天」，不是作业提交时间，不要用 `submitted_time` 反推；采样中断时报的是最后一个有数据的日期，不会假装是今天。

> 趋势数组按 `sample_time` 升序排列；数据点数由命令自动降采样至 ≤100。
>
> `db queue-hosts` / `db group-hosts` 返回的是成员**变更点**（数组键 `changes`，只在成员变化时记录一行），不是时序降采样；查询成员变化时不要按等间隔时序解读。

## 与其他技能的协作

| 场景 | 本技能提供 | 专用技能 |
|------|-----------|---------|
| 作业 PEND 排队原因 | `bmonitor_cli job <id> --diagnose pend`、`bmonitor_cli queues`、`db queue <q>` | `lsf_job_diagnosis` 的 PEND 分支做根因诊断与修复建议 |
| 作业跑得慢 | `bmonitor_cli job <id> --diagnose slow`、`db job-mem <id>`（内存/cpu 曲线）、`host-load <host>` | `lsf_job_diagnosis` 的 SLOW 分支做根因诊断 |
| 作业失败/退出 | `bmonitor_cli job <id> --diagnose fail`、`db jobs --status EXIT` | `lsf_job_diagnosis` 的 FAIL 分支做退出码/信号深度解读 |
| EDA License 问题（不够用/谁占着） | 实时 `license --feature` / `license-usage --user`；历史 `db license-usage --feature/--user`、`db license-util` | 可配合 `eda_license` 技能 |
| LSF 基础命令排障 | 作为补充数据源 | 可直接调用 `bjobs/bhist/bqueues/bhosts/lsload/lmstat` 交叉验证 |

## 跨主机批量运维（RUN panel）

RUN panel 能跨主机并行执行 shell 命令（ssh+pexpect，per-host 超时，按 Queue/Group 筛选主机），适合**一次查多台机器**的运维场景（需 ssh 免密权限，普通用户通常没有，见 SKILL.md 核心原则第 4 条）：

| 场景 | 做法 |
|------|------|
| normal 队列所有主机是否磁盘满 | RUN panel 选 Queue=normal，跑 `df -h` 并 grep 使用率 >= 90% 的行（命令见下方） |
| IC_ETX 组机器最近有无 OOM | RUN panel 选 Group=IC_ETX，跑 `dmesg \| grep -i oom \| tail -20` |
| 批量查某组机器 dmesg / 进程 / 负载 | RUN panel 选对应 Group，跑对应命令 |

磁盘检查命令：

```bash
df -h | grep -E '9[0-9]%|100%'
```

- RUN panel 是 **GUI 功能**（`bmonitor -p run` 打开），无命令行入口；AI 可代为启动 GUI：`nohup bmonitor -p run >/dev/null 2>&1 &`，并在面板里配置 Queue/Group 后执行。
- 节点已 closed/unavail 时无法 ssh，结果为 FAIL/UNREACH，改用 LSF 指标判断。
- **单机替代方案**：普通用户无 ssh 权限时，可用 `bsub -q <queue> -m <exec_host> -Is "命令"` 在单台执行节点上跑命令（机器未 closed、有 queue 权限时）。

## AI 健康分析报告（ANALYZE）

lsfMonitor 的 AI panel 能生成四种**一次性**健康报告（非对话式问答，是自包含 HTML 报告），适合**主动巡检**而非被动查询：

| 报告类型 | 覆盖 | 触发方式 |
|---------|------|---------|
| cluster | 集群整体（主机/队列/作业/排队/利用率） | GUI AI→ANALYZE→CLUSTER |
| user | 单用户作业（PEND/SLOW/FAIL 模式 + 内存浪费） | GUI AI→ANALYZE→USER |
| job | 单作业深度（状态分析 + 根因 + 修复建议） | GUI AI→ANALYZE→JOB |
| queue | 单队列负载/资源充裕度 | GUI AI→ANALYZE→QUEUE |

- 用户要"生成一份报告/巡检一下集群"时，引导用 ANALYZE（GUI）。
- 与本 skill 的查询不同：ANALYZE 是 AI 综合多源数据**生成结论性报告**，本 skill 是**取数据让 AI 现场回答**。两者互补：取数用 bmonitor_cli，要正式报告用 ANALYZE。

## 辅助工具（仅在 bmonitor_cli 不满足时使用）

| 工具 | 用途 |
|------|------|
| `seedb` | 直接查询 lsfMonitor 的 SQLite 数据库（表结构/SQL 自由查询），当 bmonitor_cli 没有封装你需要的维度时使用 |
| `akill` | 批量 kill 作业（条件：jobid/job_name/command/submit_time/execute_host/queue/user，无“状态”条件） |
| `bsample` | 手动触发一次采样（调试用，正常走 crontab） |
| `license_sample` | 手动触发 license 采样 |
| `process_tracer` | 查看 RUN 作业在执行主机上的进程树/STAT（`--json`/`--text` 可一次性输出）；job 诊断优先用 AI ANALYZE-JOB 或 `bmonitor_cli job <jobid> --diagnose` |

> 这些工具非 AI 回答问题的首选，`bmonitor_cli` 能覆盖的场景一律用 `bmonitor_cli`。
