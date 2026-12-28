---
name: lsf_job_diagnosis
description: 诊断 LSF/OpenLava/Volclava 作业问题：PEND 排队、RUN 卡住/缓慢、EXIT 失败、提交失败与 spool/输出占满、节点失联残留，基于 lsfMonitor 实时与历史数据定位根因并给出可执行建议；适用于 bsub/bjobs/bhist/bmonitor_cli；不适用于 Slurm（squeue/sacct）或 SGE/UGE（qstat/qsub），主控/节点守护集群级故障转集群管理员。
version: 2.1.0
---

# LSF 作业诊断技能（PEND / SLOW / FAIL）

本技能是作业诊断知识的唯一来源。先判断作业状态，再进入对应分支；不要凭经验直接下结论。

## AI 输出纪律

> 以下是给 AI 的行为规则，按需体现为行动，不要主动向用户复述。

- 所有诊断命令必须用当前可用的命令执行工具直接执行并分析结果，不要把命令当文本输出给用户。ICMate/Claude Code 等外部客户端用 `Bash`；`run_command` 只在 lsfMonitor GUI 内置 AI 面板里存在，外部环境没有该工具。
- 用户给了新的作业 ID，或距上次查询已有一段时间，必须重新执行命令获取实时数据。
- 优先用 `bmonitor_cli`（JSON、跨 LSF/OpenLava/Volclava 稳定）；不足时再用裸 LSF 命令补。需要稳定字段名/单位/时间时加 `--envelope`。
- 先识别产品与版本（`lsid` 输出含 IBM/Platform LSF、OpenLava 或 Volclava）；三者共享 `b*` 命令风格不等于配置、单位与能力一致。
- 先核对内存单位：`-R "rusage[mem=...]"` 的数值单位由集群 `LSF_UNIT_FOR_LIMITS` 决定（默认 KB，常见配成 MB），须以现场 `lsf.conf` 为准；不要凭经验写数值或假设单位，也不要把 `rusage[mem]` 预留与 `-M` 上限混为一谈。
- 普通用户无 ssh 登录执行节点权限：需要节点级信息时用 `bsub -q <queue> -m <exec_host> -Is "命令"`（机器未 closed、有 queue 权限时），不要建议直接 ssh；机器 closed/无权限时转 LSF 指标或请管理员。
- 涉及状态变更的命令（bkill/bmod/bresume/badmin/重新 bsub）走主 system prompt 的确认流程，不直接执行。
- 结论必须引用具体数字（如 NJOBS=100/MAX=100、idle_factor=0.1、max_mem 与 rusage_mem），推测用"可能/疑似"。

## 诊断流程总览

1. **确认身份与定位作业**：从 system prompt 获取当前用户；用户未给 Job ID 时按状态列出最近的作业（PEND/RUN/EXIT，`--limit 20`），只有 1 个就直接诊断，多个则逐个诊断。
2. **采集事实**：至少执行一次 `bmonitor_cli job <job_id> --diagnose <pend|slow|fail>`；必要时补 `bjobs -l`、`job-output`、`db job`。
3. **按状态进入分支**：PEND → 第 1 节；RUN → 第 2 节；EXIT → 第 3 节；SUSP/PSUSP/USUSP/SSUSP → 先确认是否被 `bstop` 或系统暂停，不要当 PEND 处理。
4. **输出结论**：使用文末统一模板，结论、证据、动作分开写。

<!-- SHARED_SEMANTICS_BEGIN -->
## 共享事实与语义

### 关键字段

| 字段 | 含义 |
|---|---|
| `status` | PEND/RUN/EXIT/DONE/SUSP 等；SUSP 类是被暂停，不是排队 |
| `pending_reasons` | LSF 原始 pending reason，引用原文，不要翻译或猜测 |
| `rusage_mem` | 作业请求的内存（MB）；`max_mem` 是运行峰值（MB） |
| `idle_factor` | cputime/runtime；接近 1 表示 CPU 一直忙，接近 0 表示 CPU 大量空闲 |
| `cpu_time` | 已消耗 CPU 秒数 |
| `exit_code` / `term_signal` | 退出码与 LSF 终止原因（TERM_*） |
| `run_limit` | bjobs -UF 的 RUNLIMIT 原始行列表（字符串数组，不是分钟数值；分钟数需从行文本解析） |

### 内存与资源

- 报告字段 `rusage_mem`/`max_mem`/`mem` 已统一换算为 MB；用户重新提交时，`rusage[mem=...]` 的数值单位必须与本集群的 `LSF_UNIT_FOR_LIMITS` 一致（默认 KB，常见配成 MB）。若当前报告未给出该单位，不要给具体数值，只给方向性建议。
- `rusage[mem=]` 是调度时的内存预留（决定调度器认为你需要多少），`-M`/`MEMLIMIT` 是运行上限（决定内核允许多少），两者不要混为一谈；默认 KB，均受 `LSF_UNIT_FOR_LIMITS` 影响。
- `max_mem` 接近 `rusage_mem` 或 MEMLIMIT（如 `max_mem ≥ rusage_mem × 0.95`），才说明可能触达内存上限；远低于上限时不要归因 OOM。
- `idle_factor` 不要用单一硬阈值：低值（如 <0.3）只能说明 CPU 空闲，根因可能是 license、IO、锁、网络或交互式等待。

### 状态与原因

- `closed_Busy` 是 LSF 自动负载控制：高负载时自动关闭、资源释放后自动重开，**不能用 `badmin hopen` 恢复**；只有 `closed_Admin` 才能 `badmin hopen`。
- 作业刚提交不到一个调度周期时，可能只是调度器还没轮到，不要过度诊断。
- PEND 与 SUSP 要区分：SUSP/PSUSP/USUSP/SSUSP 是被暂停，恢复手段不同。

### Exit Code 与信号

- 1~127：应用自身错误（1 通用、2 shell 语法、126 不可执行、127 命令未找到）。
- >=128：通常按 128+N 解释为信号终止，但无法仅凭数值区分主动 `exit(137)` 与信号终止，需结合 TERM_* 和日志。
- 高频：137=SIGKILL（OOM 最常见）、139=SIGSEGV、143=SIGTERM（bkill 默认）、130=Ctrl+C、134=SIGABRT、135=SIGBUS、152=SIGXCPU、153=SIGXFSZ。
- 255：通常是作业未正常跑起来或 shell/环境初始化失败（节点不可达、可执行文件/权限/PATH/module 问题）。
- 完整 TERM_* 清单：`cat <安装根>/config/lsf/term_signal.yaml`（LSF 官方 “Job termination reasons” 文档亦有说明）。
- 常见语义：`TERM_MEMLIMIT`/`TERM_RUNLIMIT`/`TERM_CPULIMIT`/`TERM_SWAP`=触达内存/墙钟/CPU 时间/swap 上限；`TERM_OWNER`/`TERM_ADMIN`（含 `TERM_FORCE_*`）=用户/管理员终止；`TERM_EXTERNAL_SIGNAL`=终止来自 LSF 之外（节点 OOM killer/清理脚本/宿主机故障）；`TERM_PREEMPT`=被高优先级作业抢占；`TERM_CWD_NOTEXIST`=工作目录不可访问；`TERM_LOAD`=节点负载超阈值；`TERM_THREADLIMIT`/`TERM_PROCESSLIMIT`=线程/进程数超限。
- RUNLIMIT 是运行时长，CPULIMIT 是 CPU 时间，二者不要混用（exit 152/SIGXCPU 通常属 CPULIMIT）。

### License

- `available = issued - in_use`；`available=null` 表示 Uncounted，不能按数量判断。
- `db license --feature <f>` 读最新采样快照（约 1s，最多陈旧一个采样周期）；只有需要确证此刻状态时才用实时 `license --feature <f>`（lmstat 经 bsub，15-30s）。
- License 等待是 RUN 作业"看起来卡住"的首要怀疑对象之一。
<!-- SHARED_SEMANTICS_END -->

## 一、PEND 分支

### 采集

```bash
bmonitor_cli job <job_id> --diagnose pend
bjobs -l <job_id>          # 补充资源请求、依赖、提交参数
bjobs -p <job_id>          # 补充 pending reason 原文
```

`--diagnose pend` 的输出已含两部分判断，优先使用再自行下钻：
- `findings`：规则引擎结论（按真实 reason 措辞匹配：队列关闭/作业数限额/资源限额/依赖/无合适主机/新作业等，含证据、置信度、建议动作；未匹配时明确说"未匹配到已知模式"，此时再按下方类型表排查）
- `counterfactual`：反事实试算（"把 slot/内存降到 X 现在能不能立即开始"；`result=maybe` 表示请求含 select[...] 等试算未覆盖的约束）

必须提取：Job ID、用户、队列、提交节点、资源请求（`-R`/`-n`/`-q`/`-M`）、pending reason 原文、提交时间、依赖条件。

### 按 pending reason 排查

| 类型 | 首选命令 | 判断 |
|---|---|---|
| 槽位/作业数上限 | `bmonitor_cli queue <q>`、`users --sort PEND` | `RUN>=MAX` → 队列满；用户 `NJOBS>=MAX_JOBS` → 用户限流；所有成员主机满 → 无空闲槽位 |
| 资源不满足 | `hosts --queue <q> --sort-load`、`lshosts`、`lsload` | 解析 `-R`，确认是否请求超过最大节点（如 mem>128G 但节点只有 64G）；检查 closed/unavail、主机组可用性 |
| License 不足（仅当集群把 license feature 配置成 LSF resource 时才导致 PEND） | `db license --feature <f>`（优先）、实时 `license`（确证） | 若集群未把 license 配成 LSF resource，license 不足表现为作业 RUN 后卡在 checkout（属 slow 路径），不会让作业 PEND |
| 队列/主机状态 | `bmonitor_cli queues`、`queue <q>`、`hosts --queue <q>` | 队列必须 Open 且 Active；成员主机可用；RUN_WINDOW 当前开放 |
| 依赖条件 | `bjobs -l <id>`、`bmonitor_cli job <dep_id>` 或 `db job <dep_id>` | 被依赖作业已 EXIT 时，条件可能永远无法满足 |
| 用户限制 | `users --sort PEND`、`busers -u <u>`、`blimits -u <u>` | 是否达用户作业数/资源上限；列出该用户运行中作业 |

### 进阶

Fairshare 排序、资源预约（`brsvs`）、刚提交不足一个调度周期、实际处于 SUSP 状态。

## 二、SLOW 分支（RUN 但卡住/缓慢）

### 采集

```bash
bmonitor_cli job <job_id> --diagnose slow
bmonitor_cli job-output <job_id>      # = bpeek，第一手线索
bjobs -l <job_id>
```

必须提取：执行节点、运行时长、CPU TIME、MAX MEM、idle_factor、RUNLIMIT/MEMLIMIT、CWD、命令、stdout/stderr 路径。

### idle_factor 解释

- 高（接近 1）：CPU 一直忙，作业在计算，可能只是数据量大/负载高。
- 低（如 <0.3）：CPU 大量空闲，**优先怀疑 license 等待**，其次 IO/NFS、锁/死锁、网络等待。
- 结合 run_time、cpu_time、max_mem vs rusage_mem、slots 综合解释，不要用单一阈值。

### 节点状态（条件执行）

```bash
bmonitor_cli host-detail <exec_host>          # 首选：r15s/ut/mem/slots
bmonitor_cli host-load <exec_host> --days N   # 历史趋势
lsload <exec_host>、bhosts -l <exec_host>     # 补充
```

| 指标 | 异常 |
|---|---|
| r15m | 远超 CPU 核数 → 过载 |
| ut | 持续 100% → CPU 争抢 |
| mem | 接近 0 → 内存耗尽/换页 |
| io | 持续 >30% → IO 瓶颈 |
| tmp | 接近 0 → 临时盘满 |

### IO / 进程状态

- idle_factor 很低 + 节点 io 高 → 可能在等 NFS/磁盘 IO。
- idle_factor 高 + ut 高 → 节点在算，不是卡住。
- 需要看进程时：`bsub -q <queue> -m <exec_host> -Is "ps -u <user> -o pid,stat,pcpu,pmem,etime,cmd"`；R=运行、S=睡眠、D=不可中断（NFS/IO）、Z=僵尸、T=暂停。
- 注意 `bsub -m` 需要排队，normal 繁忙时可能等数分钟；机器 closed/unavail 时不可用。

### 应用日志

从 `bjobs -l` 取 CWD 与 stdout/stderr 路径，检查最近日志：

```bash
ls -lt <cwd>/*.log 2>/dev/null | head -10
tail -50 <stderr_file>
ls -lt <cwd> | head -20
```

关注：大量重复 warning/error、timeout/connection refused/retry、waiting for license、日志长时间不更新、日志增长过快、segfault/assertion。

### 分场景

1. **输出停在某步/像卡住**：先查日志 license 关键词；再用 `db license --feature <f>` 看 available/占用者；必要时实时 `license`；历史占用用 `db license-usage --feature <f>`。确认后建议等待、联系占用者或检查 license server。
2. **完全无输出**：间隔 30 秒查两次 `job <id>`，CPU TIME 增长=在运行（输出被缓冲），不变=真卡住，MEM 增长=在加载数据。
3. **运行缓慢**：`hosts --status ok --sort-load`、`jobs --host <exec_host> --status RUN`；idle_factor 低先按 license 排查；节点过载建议换节点；Swap 高说明内存不足；日志大量 retry 说明命令本身有问题。
4. **被暂停**：USUSP=用户 `bstop`，可 `bresume`；SSUSP=系统暂停，等负载下降或联系管理员。

### 进阶

`strace -p <pid>`（在 exec_host 上，经 `bsub -Is`）、同节点复现、间隔 30 秒对比 CPU TIME/MEM。

## 三、FAIL 分支（EXIT）

### 采集

```bash
bmonitor_cli job <job_id> --diagnose fail
bjobs -l <job_id>                 # 作业仍在 bjobs 时
bmonitor_cli db job <job_id>      # 已离开 bjobs 时优先
bhist -l <job_id>                 # 仅当 db job 无数据时
jobmine_view diagnose <job_id>    # 前几项都查不到（数天前的作业）时的最后手段
```

必须提取：exit code、term_signal、MAX MEM、CPU TIME、MEMLIMIT/RUNLIMIT/CPULIMIT、CWD、命令、stdout/stderr、执行节点。

> **历史作业（已离开 bmonitor 采样窗口）**：`db job`/`bhist -l` 都查不到时，用
> `jobmine_view diagnose <job_id>` 查 jobMine 知识库里的 L0 事实 + 根因卡片 + 恢复动作。
> 这类查询命中历史规律而不仅是事后现场，详见 `jobmine_usage` 技能。

### Exit Code 分支

- **1~127 应用错误**：从 `bjobs -l` 的 OUTPUT/ERROR 或 CWD 下的 `.log/.err/.out` 取 stderr/stdout，不要臆测路径；1 查 stderr、2 查 shell 语法、126 查权限、127 查 PATH/module。
- **>=128 信号终止**：结合 TERM_* 与日志判断。137 深查：`TERM_OWNER/TERM_FORCE_OWNER/TERM_ADMIN` → 主动终止，**不要判 OOM**；`TERM_MEMLIMIT`，或 `term_signal` 为空且 `MAX MEM` 达预留 90% → LSF 内存限额；`TERM_EXTERNAL_SIGNAL` → LSF 外部信号（节点 OOM killer/管理员或清理脚本/宿主机故障），内存比例只能作辅助证据；`term_signal` 为空且 `MAX MEM` 远低于预留 → 其他 SIGKILL 源，需上节点查证据。
- **255**：节点不可达、可执行文件缺失/权限/PATH/module、bsub/环境初始化异常；查 `bjobs -l` 的 SUSPENSION/PENDING REASON 与 bhist 事件。

### 资源限制判断

- 内存：`max_mem >= rusage_mem * 0.95` 时优先怀疑触达内存上限；`max_mem` 接近节点物理内存时可能是系统 OOM killer；`max_mem` 远低于上限时不要归因 OOM。
- 运行时限：`cpu_time`（秒）与从 `run_limit` 原始行中解析出的时限比较（`run_limit` 是字符串数组，不能直接当分钟数值）；触达时结合 TERM_RUNLIMIT 确认。

### TERM_* 分支

`--diagnose fail` 已给出 `term_signal_reason`，优先以它为准：

- TERM_MEMLIMIT/TERM_RUNLIMIT/TERM_CPULIMIT：资源超限 → 增大对应限制。RUNLIMIT 是运行时长，CPULIMIT 是 CPU 时间，二者不要混用（exit 152/SIGXCPU 通常属 CPULIMIT）。
- TERM_OWNER/TERM_ADMIN：用户/管理员终止 → 确认误操作或联系管理员。
- TERM_EXTERNAL_SIGNAL：终止来自 LSF 之外 → 查节点 OOM/清理脚本/宿主机故障，不要直接归因 LSF 限额。
- TERM_PREEMPT：被高优先级作业抢占 → 换更高优先级队列。
- TERM_CWD_NOTEXIST：工作目录不可访问 → 检查 NFS；TERM_LOAD：节点负载超阈值 → 换节点。

### 进阶

完整 stdout/stderr、`module list`/`env | grep PATH`、节点 `dmesg | grep -i oom`（经 `bsub -Is`，无权限时请管理员）、交互式复现。

## 四、其他单作业场景

### 提交即失败 / bsub 不存在或客户端无法连接

没有返回作业号；`bsub: command not found`；`LSF_ENVDIR`/`LSF_SERVERDIR` 为空；`bjobs/bhosts` 报无法连接；只有 cron、CI 或非交互 Shell 提交失败。

| 证据 | 判读 | 下一步 |
|---|---|---|
| 交互 Shell 可用、cron/CI 不可用 | 调度环境文件未被加载，或 PATH/HOME 不同 | 在作业脚本中使用管理员提供的绝对路径加载该版本环境，不猜安装目录 |
| 所有用户、所有提交节点都失败 | 主控/网络/客户端配置共性问题 | 保留错误并转集群管理员（主控/守护故障不在单作业剧本内），不逐台重装客户端 |
| 单用户失败且输出路径不可写 | 配额、权限或 `-o/-e` 目录不存在 | 转配额/权限检查，改用已授权可写目录 |
| 仅某提交节点失败 | 节点未获提交权限、软件环境或解析配置不一致 | 与正常节点比较版本、环境和名称解析，由管理员修正 |

```bash
command -v bsub bjobs
printf 'PATH=%s\nLSF_ENVDIR=%s\nLSF_SERVERDIR=%s\n' "$PATH" "${LSF_ENVDIR-}" "${LSF_SERVERDIR-}"
bhosts      # 只读验证主控连通；失败时保存完整错误
ls -ld <authorized-output-dir>
```

验证：用本人已授权队列提交无外部依赖、输出到可写目录的短测试作业，确认返回作业号、进入 RUN 且输出可读。不要为验证而重启主控或切换未授权队列。

### 输出或 spool 写满配额

未显式指定输出文件时，LSF 把作业 stdout/stderr 缓冲在用户 spool 目录（默认在 `$HOME/.lsbatch` 一类路径）；EDA 工具海量输出会迅速吃光配额，反过来导致该用户所有作业与登录异常。

修复：先清理过期 spool（删前确认无在跑作业依赖）；提交时显式把输出重定向到大容量项目临时卷：

```bash
bsub -q <queue> "COMMAND > <projtmp>/<user>/<job>.log 2>&1"
bsub -q <queue> -o <projtmp>/<user>/<job>.out -e <projtmp>/<user>/<job>.err "COMMAND"
```

预防：提交规范禁止默认输出落家目录；监控 spool 目录增长率。

### 节点失联后作业卡在 RUN/UNKNOWN

`bhosts` 节点 `unavail`/`down`，作业仍 `RUN`/`UNKNOWN`，`bkill` 后仍不消失。

```bash
bjobs -l <jobid>; bhist -l <jobid> | tail -80
bhosts <host>; badmin showstatus | head -40
```

- 先区分“节点真的宕/网络断”与“节点只是 LIM 心跳丢失”，不要反复 `bkill -9` 制造僵尸；
- 节点可登录且进程仍在：核对作业 PID 与脚本，确认业务影响后由管理员清理；
- 节点不可达：交设施/硬件排查；确认长期不可恢复后才隔离主机；
- `bkill` 后仍 `UNKNOWN`：保留 `bhist`，按厂商支持的恢复流程处理；禁止批量 kill 所有作业；
- 节点恢复后 `badmin` 检查主机回到 `ok`，逐个确认并清理残留作业。

### 输出目录、环境与启动脚本导致的立即失败

提交成功但 1–2 秒内 `DONE`/`EXIT`，输出为空或只有 shell 错误；同一脚本在交互终端正常。

```bash
bjobs -l <jobid>                    # EXIT_CODE/TERM_*、EXEC_HOST、执行命令
ls -ld <output-dir> <output-file>
tail -50 <output-file>              # Permission denied / No space / not found
```

- `Permission denied` → 目录属主/ACL 或运行用户不一致；
- `No space left`/`EDQUOT` → 输出目录所在卷满或配额命中；
- `command not found`/模块缺失 → 登录 Shell 与作业 Shell 初始化不同，查 `~/.bashrc`/`~/.bash_profile` 与调度器传入环境；
- 相对路径在 `EXEC_HOST` 上不存在 → 改绝对路径或共享工作卷；
- 修正后重提小规模测试作业，验证返回码 0、输出非空。

## 统一输出模板

```
### <PEND|SLOW|EXIT> 诊断报告

- 作业ID：
- 提交用户：
- 所属队列：
- 执行节点：
- 已运行/排队时长：
- 关键指标：（pending reason 原文 / idle_factor / max_mem / exit_code / term_signal）

#### 一、根因分析
<引用具体数字和证据；推测标注"可能/疑似">

#### 二、立即修复操作
<可直接执行的命令或步骤；写清由用户还是管理员执行>

#### 三、长期预防建议
<可落地的规避方案>
```
