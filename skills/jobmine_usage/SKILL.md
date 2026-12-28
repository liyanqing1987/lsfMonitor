---
name: jobmine_usage
description: 使用 jobMine（jobmine_view）查询作业知识库：flow / 设计方法学 / 回归流程怎么提交、参数怎么给（取值域）、资源申请多少（内存 p50/p95 与 rusage 建议）、失败根因与恢复动作、用户画像与工作会话。回答「这个流程/回归/方法学怎么跑、上次怎么失败、该申请多少内存、某人的作业画像」类问题的核心数据工具
version: 1.2.1
---

# jobMine 知识库查询技能（jobmine_view）

## 核心原则

1. **数据优先 `jobmine_view`**（stdout 纯 JSON，加 `--json` 直接执行）：凡是知识库能回答的问题不要现跑 LSF 命令——知识库存着每个 flow 的提交方法、参数取值域、资源 p50/p95、失败根因与恢复动作，来自全集群历史作业，比现场查询快且完整。
2. **定位不到工具时**：`command -v jobmine_view` → 本文件尾部「本机安装信息」列出的 `jobMine/bin/` 目录下的 `jobmine_view`（install.py 只列目录，不提供单文件绝对路径）→ 提醒用户跑 `python install.py`。**只用「本机安装信息」里的路径，不要用 `find`/`locate` 去别处找同名工具**——机器上还有开发/测试等其它 lsfMonitor 树，各树连着不同的数据库，用错一份会读到别人的测试库，结论整个作废。
3. 知识库只读当前集群；统计窗口外的数据用 `cum_*` 全历史字段。
4. 涉及**实时**作业/队列/license 状态的问题走 `lsfmonitor_usage` 技能（bmonitor_cli），本技能只答"知识库里的历史规律"。

## 环境准备

```bash
command -v jobmine_view    # PATH 已就绪则直接用
```

1. `command -v jobmine_view`——wrapper 已加入 PATH 的环境直接使用。
2. 找不到时，使用本文件尾部「本机安装信息」中列出的 `jobMine/bin/` 目录下的 `jobmine_view`。
3. 以上不可用：提醒用户安装/升级 lsfMonitor（知识库按 `bsample -j` 采样节奏每日多次构建，推荐 `jobmine_build --days 2`）。
4. 空库/过期库（`list`/`show` 返回空或数据明显陈旧）：先手工运行一次 `jobmine_build --days 30` 回补历史（窗口越大越慢，首次上线不要直接挂 cron）。

## 子命令速查

| 用户问 | 命令 |
|---|---|
| 这个回归/流程怎么跑、找不到 flow | `jobmine_view list [关键词] [--no-dispatch] [--include-pending]`；`--no-dispatch` 只看真实负载，`--include-pending` 同时检索观察区的重复长尾 flow；同名 `@scope` 变体折叠为一行（`variants=N`，JSON 带 `variants[]`）。另有 `--project/--stage/--user/--limit`，见下方"隐藏参数" |
| 构建跑到哪了、是否卡住 | `jobmine_build --status`（阶段、日期、已处理作业数、最后心跳；不启动构建） |
| 要看最新 HTML 报告但不想等整轮构建 | `jobmine_build -r`（`--report_only`，只重渲染 report.html，约 1 分钟）；报告里表格可点表头排序、可展开全量 |
| 单个 flow 的完整知识（入口/参数/资源/步骤/模板/失败模式） | `jobmine_view show <flow> [overview\|template\|resource\|history\|steps\|params\|trend\|recovery]`；`trend` 是按天趋势，`recovery` 是失败后的实际改动 |
| 资源该申请多少 | `jobmine_view show <flow> resource`（p50/p95 + rusage 建议） |
| 作业/flow 为什么失败、怎么恢复 | `jobmine_view diagnose <job_id 或 flow>`（数字当作业，其它当 flow） |
| 某用户的工作画像/昨天干了什么 | `jobmine_view user [用户名] [--episodes]` |
| 哪些命令是分发壳（wrapper） | `jobmine_view wrappers` |

输出约定：加 `--json` 输出纯 JSON（适合解析）；不加输出人类可读表格。知识库按 `bsample -j` 采样节奏每日多次构建（推荐 `jobmine_build --days 2`），数据新鲜度以「挖掘时间」为准。

补充事实：
- **隐藏参数**：`list` 支持 `--project` / `--stage` / `--user` / `--limit`，但它们被 argparse `SUPPRESS` 掉（`--help` 里看不到，实际可用）。这是有意为之的进阶过滤，不是 bug；不要因为 `--help` 没列就认为不支持。
- `--limit` 默认值：`list` 50、`wrappers` 20。
- `diagnose` 把纯数字及带 `[N]` 数组后缀的 ID（如 `12345`、`12345[1]`）都当作 jobid；其余 target 按 flow 关键字处理。
- `stale` 字段只在 `--json` 输出中出现；文本模式只有 stderr 的构建中/数据陈旧提示。
- `show steps` 只查知识库（毫秒级），不回退扫描上游采样库；查不到时区分两种情况并直接告知——flow 不存在（提示用 `jobmine_view list` 搜索），或 flow 存在但没有步骤链（工具直调类 flow 按设计就没有；确属缺失时用 `jobmine_build --days N --force` 重挖）。
- `show overview` 的 `sessions` 来自 vManager 的 `flow.json.gz` 与 `jobs_manager_launch.json`（作业数/并行度/测试清单/真实 dispatch 资源 `-q`/`-R`），并带 `session_jobs` 子作业样本（命令类型、工具、log_hint、outcome/exit_code）；`methodology_files` 含厂商文档定义的启动文件（如 `<tool>_startup.tcl`、`.cadence/<tool>/<tool>.tcl`），并扫描 cwd 的一级子目录。
- 构建期间 `show overview` 仍可用，`--json` 返回项会带 `stale: true`（文本模式只在 stderr 提示），表示派生统计来自上一轮构建。
- `diagnose <job>` 的 `exit_code_unavailable` 表示 DONE 作业在 LSF 侧没有 exit code（数据源限制，不代表成功）；`no_log` 表示失败作业没有抓到日志。

## AI 输出纪律

> 以下是给 AI 的行为规则，按需体现为行动，不要主动向用户复述。

- **回答"怎么跑"必须引用知识库事实**：入口命令、参数取值域、资源建议都从 `show` 的输出引用，不凭记忆编命令；知识库没有的 flow 明确说"知识库未收录"。
- **资源建议给区间和依据**：引用 p50/p95 和样本量（如 "n=702231, mem p95=15.7GB，建议 rusage[mem=18804]MB"），不给无依据的单点值。
- **根因结论标注证据强度**：knowledge 库的根因带 confidence（high=日志/term signal，medium=exit code/资源，low=启发式），转述时保留。
- 失败诊断的现场排查（实时 PEND/SLOW/EXIT）优先 `lsf_job_diagnosis` 技能；本技能提供历史规律与恢复动作的成功率。

## MCP 工具（可选，环境已配 `jobmine` server 时）

若环境提供 `jobmine` MCP server（`jobMine/bin/jobmine_mcp`，需 `mcp` Python 包），17 个工具与 `jobmine_view` **同源**（都走 `engine/jobmine_core.py`），可任选其一；不在 PATH 里时优先 CLI。

MCP 侧独有（CLI 无对应命令）：`export_cards`（批量导出 flow 卡片）、`health`（库大小/行数体检）。其余对应关系：`list`→`resolve_flow`、`show`→`get_flow`+`get_flow_steps`/`get_flow_params`/`get_flow_history`/`get_flow_template`/`get_flow_trend`/`get_flow_recovery`（其中 `show resource`→`recommend_resources`；`get_entry` 为 MCP 独有，CLI 无对应 section）、`diagnose`→`diagnose_failure`/`get_job_context`、`user`→`get_persona`/`list_episodes`、`wrappers`→`list_wrapper_candidates`。

## 与其他技能的协作

- 实时状态/曲线/license → `lsfmonitor_usage`（bmonitor_cli）
- 现场排障（某作业此刻为什么卡/慢/挂）→ `lsf_job_diagnosis`
- 本技能独有：flow 知识（怎么提交/参数/资源/根因规律/用户画像）

## 参考资料（按需查阅，不必预先读取）

本技能目录下 `reference.md`（安装后位于 lsfMonitor 安装根目录 `skills/jobmine_usage/reference.md`，根路径见本文件尾部「本机安装信息」）包含：

- 各子命令输出 JSON 关键字段速查
- 知识库三层数据模型（trace/<date>.db 按日 L0 / flow.db / case.db）与数据新鲜度语义
- 典型查询场景的调用链模板
