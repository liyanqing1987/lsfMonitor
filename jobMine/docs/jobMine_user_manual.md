# jobMine 用户手册

| 项目 | 内容 |
|------|------|
| Product Name | jobMine |
| Document Version | V1.0 |
| Release Date | 2026-12-01 |
| Contact | liyanqing1987@163.com |

> **一句话**：jobMine 把集群里每天几十万条一次性 EDA 作业，整理成「**这类任务怎么跑**」和「**它为什么失败 / 最近怎么变**」的可复用知识，供给人、CLI 和 AI 使用。
>
> **怎么读**：
> - 只想用：读「快速开始」→ 第六章「命令行」→ 第七章「应用场景」。
> - 要部署：读第二~五章。
> - 想弄懂原理：读[附录 A 名词与概念](#附录-a名词与概念)、[附录 B 原理与架构](#附录-b原理与架构)。
>
> **文档约定**：`demo`、`tb_chn`、`/proj/demo`、`IC1` 等为示例值；`<install>`、`<db_root>`、`<cluster>` 为占位符，按实际站点替换。标注「实测」的性能数字仅为量级参考。

## 目录

- [快速开始](#快速开始)
- [一、简介](#一简介)
- [二、环境依赖](#二环境依赖)
- [三、安装](#三安装)
- [四、配置](#四配置)
- [五、采样与构建](#五采样与构建)
- [六、命令行](#六命令行)
- [七、应用场景](#七应用场景)
- [八、常见问题](#八常见问题)
- [附录 A 名词与概念](#附录-a名词与概念)
- [附录 B 原理与架构](#附录-b原理与架构)
- [附录 C 配置全参（profile 键表）](#附录-c配置全参profile-键表)
- [附录 D 数据 schema 与 SQL](#附录-d数据-schema-与-sql)
- [附录 E 版本历史](#附录-e版本历史)

---

# 快速开始

假设已安装（见第三章），日常只需记住 `jobmine_build` 与 `jobmine_view` 两个命令：

```bash
# 1. 首次建库：手工跑一次（耗时视作业量，可能数小时；只做一次，不要直接挂 cron）
jobmine_build --days 2

# 2. 日常：始终用同一条命令；未变化的日期自动跳过
jobmine_build --days 2

# 3. 立即入库今天（默认不挖今天，需 --force）
jobmine_build --force

# 4. 查询
jobmine_view list ncrun_l                    # 找 flow
jobmine_view show "make ncrun_l @ tb_chn"    # 看这类任务怎么跑
jobmine_view diagnose 31440176               # 查某作业为什么失败
jobmine_view user                            # 看自己的画像
```

> 安装只把 wrapper 写到 `<install>/jobMine/bin/`，不自动进 PATH；报 `command not found` 时把该目录加入 PATH，或用绝对路径调用。

---

# 一、简介

## 1.1 jobMine 是什么

把 LSF 上每天几十万条**一次性作业记录**，变成**可复用的流程知识**：

- **这类任务怎么跑**：在哪、入口是什么、参数/环境/资源怎么给；
- **为什么失败**：根因、证据日志、别人失败后怎么修；
- **最近怎么变**：步骤、变量、配置、工具版本的变化。

知识同时服务人和 AI，可追溯到原始作业，且能从最底层的作业事实（L0）重新计算。

## 1.2 它不做什么

- **不采样**：作业采样由 lsfMonitor 的 `bsample` 完成，jobMine 只读采样库；
- **不执行用户代码**：解构是静态读取 Makefile/脚本；
- **不修改上游采样库**；**不遍历用户 home/任意目录**（只在作业 cwd 及其子目录受控查找，≤4 层）；
- **不猜默认值**：解析不出来就标 `unresolved` / `partial`。

## 1.3 三个关键词

日常只需记住 **流程指纹（flow_key）**：**这是哪一类任务**。

| 概念 | 一句话 |
|---|---|
| 作业 job | LSF 上的一条提交记录 |
| 流程指纹 flow_key | 一类可复用任务的身份，`flow_key = skeleton + scope` |
| skeleton | 去掉包装/选项/参数后的入口，如 `make ncrun_l` |
| scope | cwd 里区分测试平台的目录家族，如 `tb_chn` |
| stage | 流程类型注解（dv/syn/sta/pd…），不参与 flow 身份 |
| entry | 某个 cwd 下真正该执行的入口 |
| outcome | 比 exit code 更可用的结果分类 |

完整概念表、`flow_key` 推导、stage/outcome 边界见[附录 A](#附录-a名词与概念)。

---

# 二、环境依赖

| 项 | 要求 |
|---|---|
| **Python** | 3.12.12 或更高。低于该版本 `install.py` 不带 `-f` 直接退出，带 `-f` 仅警告继续 |
| **上游 lsfMonitor** | 必须已安装并运行 `bsample -j`（作业采样）；jobMine 是它的子项目，不能脱离主安装树单独运作 |
| **数据可读** | 当前账号能读上游采样库 `<db_path>/lsf/<cluster>/job/<date>.db`，及失败作业的 cwd 日志（通常在 `/scratch`） |
| **集群** | 只查询**当前集群**（集群名取自 `lsid`），不支持跨集群 |
| **磁盘** | 知识库规模与作业量成正比；示例：30 天约 1,480 万作业 ≈ **30GB**。按此量级预留，不要按 5~10GB 估 |

**数据流向**：

```
bsample（lsfMonitor 采样器，独立调度）
   │ 只读采集 LSF 作业
   ▼
<db_path>/lsf/<cluster>/job/<日期>.db   ← 上游采样库（30 天滚动，lsfMonitor 管理）
   ▼
jobmine_build                           ← 解析、归类、解构、聚合、写库
   ▼
<db_path>/lsf/<cluster>/jobmine/        ← jobMine 知识库
   ▼
消费端：jobmine_view / ICMate(jobmine_usage skill) / report.html
```

> jobMine 只消费 `job/<date>.db`，**不读** `user/<date>.db`（那是 lsfMonitor USERS 面板用的）。上游采样调度见 `docs/lsfMonitor_user_manual.md` 的「自动采样」。

---

# 三、安装

jobMine 是 lsfMonitor 的子项目：安装器假定自己在 `<lsfMonitor>/jobMine/` 下，wrapper 还要 import lsfMonitor 的 `common` 解析 `db_path`。所以可**单独安装**，但不能单独运作。

## 3.1 安装步骤

```bash
# 方式一（首次部署推荐）：在 lsfMonitor 源码树里装，自动带上 jobMine
cd <lsfMonitor 源码树>
python3 install.py

# 方式二（升级 / 只修 jobMine）：只跑子安装器，不影响 lsfMonitor 本体
cd <lsfMonitor>/jobMine
python3 install.py        # 缺什么生成什么，已有配置默认不覆盖
python3 install.py -f     # 强制重新生成 config/config.py（重置配置时用）
python3 install.py -c     # 先清理生成物再重装；删 config.py 前自动备份 .bak.<时间戳>
```

> ⚠️ **不要在源码树里直接跑 `install.py` 验证**：它会往树里写 wrapper 和站点专属 `config/config.py`，污染源码树。验证请用独立测试目录。

**安装后必须做的两件事**：

1. 填 `config/profile.site.json` 的 `project_roots`（如 `/ic/proj`），否则识别不到项目；
2. 确认 `config/config.py` 的 `db_path`（留空 = 复用 lsfMonitor 的 `db_path`，通常不用改）。

**验证安装**：

```bash
<install>/jobMine/bin/jobmine_build --help   # 打印用法即 wrapper 可执行
<install>/jobMine/bin/jobmine_view --help
# 自测，不读写线上库；需把 lsfMonitor 根目录加入 PYTHONPATH（engine 会 import 其 common）
cd <jobMine 安装目录> && PYTHONPATH=<lsfMonitor 安装目录> python3 tests/test_core.py
```

wrapper 里写死了安装时的 Python 路径；换机器或升级 Python 后必须重跑 `install.py` 刷新。

## 3.2 生成物、升级与卸载

`install.py` 在 `<install>/jobMine/` 下生成：

| 生成物 | 内容 | 已存在时 |
|---|---|---|
| `bin/jobmine_build` `bin/jobmine_view` `bin/jobmine_mcp` | shell wrapper（写死 Python 路径、安装路径、memPrediction 路径） | **无条件覆盖** |
| `config/config.py` | 三项部署策略：`db_path` / `cleanup_expire_days` / `ai_review` | 保留并警告，`-f` 才覆盖 |
| `config/profile.site.json` | 站点覆盖模板（`project_roots` / `scratch_roots`），首次为空，需自行填写 | 保留并警告 |
| `config/parsers/` | 解析插件空目录 | 缺则创建，不动已有文件 |
| `tests` | 符号链接到源码树 `tests/` | 保留并警告 |

- **升级**：小版本用 lsfMonitor 的 `tools/patch`（保护生成物与用户配置）；大版本建议重装并保留 `config/` 与 `<db_path>/`。
- **卸载**：没有独立卸载模式（`-c` 是"清理后重装"）。真正移除手工删：`rm -f bin/jobmine_* config/config.py tests`，`<db_path>` 知识库按第五章保留策略清理。

> `config/config.py` 与 `profile.site.json` 不进版本库（已在 `.gitignore`）。升级时已有配置不被覆盖，AI 审核需手动补 `ai_review = True`。

---

# 四、配置

> 日常只需配 `config/config.py` 的 `db_path` 和保留策略。profile 键表供管理员与跨站点部署参考，普通用户可跳过（完整键表见[附录 C](#附录-c配置全参profile-键表)）。

配置分两层：**工具级 `config.py`**（数据目录、保留策略）和**知识层 `profile`**（工具词表、flow 命名、准入规则）。

## 4.1 config.py（三项）

```python
db_path = ""                                       # 留空=复用 lsfMonitor 的 db_path
cleanup_expire_days = {'job': 30, 'pending': 7, 'flow_day': 0, 'flow_day_user': 0,
                       'episode': 30, 'snapshot': 30, 'flow': 0, 'case': 90}
ai_review = True                                   # 是否允许把命令样本发给模型（endpoint/key 读 lsfMonitor 的 config_ai.py）
```

其余为代码内置常量（`engine/defaults.py`，不提供配置项，站点间无需差异化）：

| 常量 | 值 | 说明 |
|---|---|---|
| `DORMANT_DAYS` | 90 | flow 无活动多久后降级为 dormant |
| `DORMANT_KEEP_JOBS` | 50 | 降级门槛：累计作业数低于此值才可能降级 |
| `STATS_WINDOW_DAYS` | 30 | 统计窗口；改动需 `--force` 立即重算 |
| `REVISION_KEEP` / `CONTENT_KEEP` | 12 / 8 | 每个 flow 保留的 revision / 内容版本数 |
| `CLEANUP_INTERVAL_HOURS` | 20 | build 收尾自动清理的最小间隔 |
| `AI_REVIEW_DRY_RUN` | `False` | True 时 AI 审核只看不落盘 |

`ai_review` 是唯一 AI 开关；端点和 Key 始终只读 lsfMonitor 的 `config_ai.py`，未配置时为空操作（仅打 warning，不阻断）。

## 4.2 profile（知识层）

profile 按顺序合并，后者覆盖前者（列表取并集，字典递归合并）：

| 顺序 | 文件 | 作用 | 用户是否改 |
|---|---|---|---|
| 1 | `<install>/jobMine/config/profile.json` | 内置通用词表与规则 | 否 |
| 2 | `<db_path>/lsf/<cluster>/jobmine/profile_auto.json` | `tune` / AI 审核自动学习 | 否 |
| 3 | `<db_path>/lsf/<cluster>/jobmine/profile.json` | 可选的集群人工规则 | 可选 |

站点级覆盖（`project_roots` / `scratch_roots` 等）写在 `config/profile.site.json`。**改人工层中影响挖掘的键后，下次 `jobmine_build` 会自动重算全部历史日期**；只改解析器代码不会使历史失效，需显式 `--force`。完整键表见附录 C。

## 4.3 解析插件

`config/parsers/` 用来扩展厂商工具的日志/配置解析（安装时创建为空目录）。插件文件永远不被 install 覆盖，按需放入。

---

# 五、采样与构建

## 5.1 首次全量构建

把生产 30 天采样库完整分析成知识库（不是采样）。

**前提**：① `--db-root` 可写；② 用**一次** `jobmine_build --days 30` 完成，不要逐天循环（或在 `profile.site.json` 设 `"auto_scope": false` 固定 scope 模式）；③ 预留约 30GB。

```bash
<install>/jobMine/bin/jobmine_build --days 30
```

**耗时**：约 15 分钟/天，30 天约 7~8 小时（首次）。**验收**见[附录 D](#附录-d数据-schema-与-sql)的验收 SQL。

> **首次务必手工执行，不要直接挂 cron**：首轮要遍历 NFS 失败日志做 snapshot 并全量 mine，耗时以小时计。先手工跑 `jobmine_build --days 2` 确认知识库正常，再挂定时任务。

## 5.2 日常定时任务

时效上限由上游 `bsample -j` 决定：作业只有被采进 `job/<date>.db` 后 jobMine 才看得到。`-j` 采样间隔必须小于 LSF 的 `CLEAN_PERIOD`（`bjobs -d` 保留窗口，默认 3600 秒，以 `bparams -l` 为准）。

- **推荐 `bsample -j` 每天 4 次、白天加密**（08:10 / 12:10 / 16:10 / 20:10）；
- **jobMine 侧只需一种调用**：`jobmine_build --days 2`，内部自带进程锁和指纹去重；
- 只在 **08:xx 那一轮**严格排在采样之后（20:10–24:00 完成的作业属前一天，要等首轮 `-j` 收进昨天库后再重算）；其余三轮昨天库不再变化，错开与否结果一样；
- 即使与采样重叠也不会写坏数据：jobMine 以只读 + `busy_timeout=30s` 打开上游库，冲突只延后一轮；
- 同一 cluster 的 build 共用一把锁，后启动的直接跳过，cron 建议串行。

**crontab 示例**（完整上游调度见 lsfMonitor 手册）：

```cron
# jobMine：每次 bsample -j 之后启动，统一 --days 2
40 8,12,16,20 * * *  <install>/jobMine/bin/jobmine_build --days 2 >> <log> 2>&1
# 可选：低峰固定时点回收（build 到期时也会自动补，删掉也不会无限增长）
0 2 * * *            <install>/jobMine/bin/jobmine_build --cleanup >> <log> 2>&1
```

## 5.3 各构建阶段做什么

`jobmine_build` 按固定顺序执行并自带指纹去重，用户只需记住一种调用：

| 阶段 | 作用（用户视角） |
|---|---|
| **snapshot** | 抢在 `/scratch` 清理前复制失败作业日志（成功作业不抓），供根因与排障使用 |
| **mine** | 核心挖掘：作业归一化为 flow_key、分类、准入、解构 Makefile/脚本、写 L0/L1/L2/L4 |
| **episodes** | 重建"同一 cwd 内的一串作业"，学习失败后的恢复动作（仅完整日期） |
| **stats** | 按窗口重算资源分位、参数取值域、失败率、逐日趋势 |
| **rootcause** | 失败根因分类（默认 7 天窗口，只扫失败作业） |
| **tune** | 从历史学习词表（生成名/scope/wrapper 候选），产出待审报告 |
| **ai_review** | 可选，AI 逐条判定 tune 待审项，高置信 `tool_stage`/`generated_pattern` 自动写入 |
| **persona** | 刷新用户画像缓存 |
| **report** | 渲染 `report.html` |

> 内部机制（snapshot 去重策略、mine 幂等、cleanup 收敛、refresh 并行等）见[附录 B](#附录-b原理与架构)。

## 5.4 只重渲染报告

```bash
jobmine_build --report_only    # 只渲染 report.html（约 1 分钟），跳过所有构建阶段
```

报告写入失败或构建正在进行时会返回非 0，便于 cron 判错。

## 5.5 保留策略与性能

**cleanup 默认保留**：L0 日库/快照/episode 30 天、pending 7 天、case 90 天；`flow` 永久。build 收尾距上次成功清理超过 20 小时会自动补一次，通常无需单独调度 `--cleanup`。

**性能基线**（示例集群 30 天、1,480 万作业）：

| 阶段 | 量级 |
|---|---|
| `mine` | 约 15 分钟/天（每日主要开销） |
| `tune` | 30 天全量约 17 分钟，峰值内存 135MB |
| `rootcause` | 默认 7 天窗口，满窗约 3.5 分钟 |
| `refresh`（整体） | `--days 2` 并行墙钟约 40 分钟（`stats+persona` / `rootcause` / `tune+ai_review` 三链并行）；串行约 3.5 小时 |
| `report` | 小集群 1–2 分钟；满窗大库约 18 分钟 |

- 慢的主要来源是 NFS 延迟和超大表全扫描；所有常用查询都有索引；
- refresh 占满窗口后首次会明显变慢，这是数据规模而非代码回归；
- 不要把 `jobmine_build` 与其它多进程重任务（`train`、GUI 批量操作）放同一账号同时跑，否则 `fork()` 可能因线程数上限失败并中止（数据不损坏，错峰重跑即可恢复）。

---

# 六、命令行

三个入口，日常只需前两个：**`jobmine_build`**（写库，管理员/定时用）、**`jobmine_view`**（只读查询，人/Agent 用）、`jobmine_mcp`（可选，MCP Server，见 7.7）。

## 6.1 jobmine_build

| 参数 | 作用 |
|---|---|
| `--days N` | 构建最近 N 个自然日（回看窗口上限），默认 1。`mine` 只挖已收尾日期（今天次日出结果） |
| `--timeout N` | 超时 kill 的分钟数，必须 `>= 1`。不指定则按 `--days` 阶梯预算（1 天 3 小时，30 天 24 小时）；`--days 30` 扫不完时可指定更大的值。无「永不 kill」取值：deadline 与停滞告警/停滞 kill 共用同一开关，关掉 deadline 会一并关掉停滞保护。只影响 deadline，不影响停滞告警的阈值 |
| `--force` | 立即挖今天（默认 1 天时等价于只挖今天）；也绕过日期指纹重算窗口内全部日期 |
| `-c` / `--cleanup` | 按保留策略清理过期数据并回收空间 |
| `-s` / `--status` | 只打印当前构建进度（阶段、已处理作业数、耗时），不启动构建 |
| `-r` / `--report_only` | 只渲染 report.html，跳过所有构建阶段 |
| `--db-root` | 数据根（调试用，正常用 `config.py` / `JOBMINE_DB_ROOT`）。`--force` 与 `--db-root` 为调试项，不出现在 `--help` 中，按本表直接使用即可 |

```bash
jobmine_build                  # 回看 1 天：只做 snapshot/cleanup，不 mine
jobmine_build --days 2         # 日常推荐
jobmine_build --days 30        # 回补历史（首次构建更慢）
jobmine_build --days 30 --timeout 2880   # 回补历史超出 24 小时预算时延长 deadline
jobmine_build --force          # 立即挖今天
jobmine_build --cleanup        # 立即清理
jobmine_build --report_only    # 只重渲报告
jobmine_build --status         # 另开终端看进度
```

**退出码**：`0` 成功；`1` 失败或被跳过（如清理撞上运行中的 build、`-r` 写入失败），便于 cron 判错。

## 6.2 jobmine_view

```bash
jobmine_view <子命令> [参数] [--json]
```

| 子命令 | 作用 |
|---|---|
| `list [关键词]` | 列出/搜索 flow（默认最多 50 条）。`--no-dispatch` 只看真实负载，`--include-pending` 含观察区 |
| `show <flow> [section]` | 查看单个 flow，默认 `overview` |
| `diagnose <job或flow>` | 数字当作业、其它当 flow；查根因/参数，或 flow 的失败热点与恢复建议 |
| `user [用户名] [--episodes]` | 用户画像，默认本人；`--episodes` 附带工作会话 |
| `wrappers [--limit]` | 分发壳候选（确认后写入 `dispatch_wrapper_names`） |

`show` 的 section：`overview`（默认）/ `template`（可执行入口）/ `resource`（p50/p95 资源建议）/ `history`（结构演进）/ `steps`（步骤链）/ `params`（参数取值域）/ `trend`（逐日 jobs/users/fails）/ `recovery`（失败后的实际改动明细）。

```bash
# 找 → 看 → 查
jobmine_view list ncrun_l
jobmine_view show "make ncrun_l @ tb_chn"
jobmine_view show "make ncrun_l @ tb_chn" resource
jobmine_view diagnose 31440176
jobmine_view user liyanqing.1987 --episodes
jobmine_view --json list ncrun_l          # 机器可读
```

要点：

- 搜索同时覆盖 **精确 / 前缀 / 子串** 三种匹配并合并返回（精确命中排名更靠前），不做拼写容错；`diagnose <flow>` 需完整 flow_key 或带 scope 后缀的前缀；
- `list` 文本输出逐字段 `key=value`，`flow_key` 固定第一位；带 `dispatch=Y` 表示分发壳、`pending=Y` 表示观察区；
- `diagnose <job>` 会带数据缺件标记：`exit_code_unavailable`（LSF 对 DONE 作业不报 exit code）、`no_log`（失败作业没抓到日志）——都表示**数据源限制**，不是成功或零值；
- 构建期间仍可查询，`stderr` 会提示"派生统计可能来自上一次完成的构建"。

**退出码**：`0` 成功；`user` 文本模式且画像未生成时 `1`（`--json` 模式及 `user --episodes` 除外，二者始终 `0`）。`show`/`diagnose` 找不到目标通常打印提示并返回 `0`，请据输出内容判断，而非退出码。

## 6.3 report.html 阅读

`report.html` 是管理员视角静态报告，`jobmine_build` 收尾时覆盖写；也可 `jobmine_build -r` 单独刷新（约 1 分钟）。纯前端，无服务端：

- **列排序**：点表头切换升/降序；数字列按数值、日期列按文本序即时间序；
- **查看全部 / 收起**：行数超首屏的表，工具条在上方给「查看全部（还有 N 行）」开关，收起时自动滚回表顶；
- **超大表防护**：超过内嵌上限的表只嵌前若干行并提示「完整数据请查库」；
- **列筛选**：部分表首列带下拉筛选框。

值得注意的区块：**流程指纹索引**（全部活跃项，可排序/筛选，看单个用 `jobmine_view show`）、**流程指纹知识卡片**（只渲染前 30 个，卡片即 ICMate 读取的内容）、**AI 审计结果**（tune 待审项逐条判定；仅「采纳且置信度≥0.9」自动写入，其余供人工核对）。

## 6.4 环境变量

| 变量 | 作用 |
|---|---|
| `JOBMINE_DB_ROOT` | 覆盖数据根（默认 `config.py` 的 `<db_path>/lsf`） |
| `JOBMINE_PROFILE` | 调试用临时 profile |
| `MEM_PREDICTION_INSTALL_PATH` | 内存预测组件路径；未设时依次尝试 `$LSFMONITOR_INSTALL_PATH/memPrediction` 与 `../memPrediction`。路径存在但缺已发布模型时，`show resource` 的 `mem_prediction_gb` 仍为空 |
| `MEMPREDICTION_PYTHON` | 运行内存预测的解释器，默认当前解释器 |

---

# 七、应用场景

## 7.1 这个 block 的回归怎么跑？

```bash
jobmine_view list 回归脚本 --stage dv       # 找同类 flow
jobmine_view show <flow>                     # 入口/环境/参数/资源
jobmine_view show <flow> template            # 可直接执行的入口模板
jobmine_view show <flow> resource            # 申请多少内存
```

## 7.2 作业失败了

```bash
jobmine_view diagnose <job>      # 单作业事实 + 生效参数 + 根因 + 日志路径
jobmine_view diagnose <flow>     # 同类失败热点 + 恢复建议
```

根因带置信度：`high`（日志/明确信号）、`medium`（exit code/资源）、`low`（启发式）。`wrapper_exit` 表示分发壳失败，真正原因在内层作业。

## 7.3 资源申请多少？

```bash
jobmine_view show <flow> resource     # queue + mem p95 + runtime p95 + rusage 建议
```

## 7.4 最近改了什么？

```bash
jobmine_view show <flow> history      # 结构版本演进
jobmine_view show <flow> recovery     # 失败后别人把哪个参数改成了什么
```

## 7.5 新人 / 新项目上手

先用 `jobmine_view list <关键词>` 找同类 flow → `show` 看入口/参数/资源 → `show steps` 理解内部步骤 → 用 `report.html` 浏览全集群分布。

## 7.6 管理员看集群

`report.html` 的数据健康提示、失败趋势、根因分布、队列健康、风险项能直接指向资源策略、脚本缺陷和用户行为问题。

## 7.7 AI 与接口

- **CLI/JSON**：所有 `jobmine_view` 查询加 `--json` 输出机器可读结果，供 Agent 解析；
- **jobmine_usage skill**：ICMate/Agent 的正式读接口（`skills/jobmine_usage/`，`SKILL.md` + `reference.md`），教 Agent 用法、CLI 提供数据；
- **MCP Server**（可选）：`bin/jobmine_mcp.py`，供需要 `.mcp.json` 直连的场景（需 `mcp` Python 包），17 个工具与 CLI 同源（都走 `engine/jobmine_core.py`），其中 `export_cards`、`health` 为 MCP 独有、CLI 无对应命令；
- **persona**：`jobmine_view user` 读取画像缓存，可注入 Agent 上下文。

## 7.8 权限与边界

- **当前团队决定：知识库全量可读**，不做权限过滤；CLI、skill、MCP 返回相同数据；
- `user` 默认看自己，也可指定任意用户；
- 不执行用户脚本、不修改上游库、不遍历 home；不保存 bjobs 原文；
- `stage`（流程类型）不进 flow_key；语义分类默认不自动生效，仅高置信 `tool_stage`/`generated_pattern` 经 AI 审核自动写入 auto 层；
- 需要按项目/用户隔离时，设计上可在读接口层加身份校验，当前未实现。

---

# 八、常见问题

| 现象 | 排查 |
|---|---|
| flow 的 jobs 是 0 | scope 规则变更后的旧 key；跑一次 `jobmine_build` 刷新，或查 `flow_day` |
| stage 是 unknown | 工具不在 `stage_tools`，补词表后重建；或解构不可达 |
| show 里入口为空 | 该 cwd 下入口文件不可读或跨区不可达，看 `resolution_status` |
| 日志覆盖率很低/为 0 | snapshot 没跑，或运行账号读不到 `/scratch`、用户 cwd；覆盖率可在 `report.html` 和 `diagnose` 查看 |
| 根因 unknown 很多 | 没有日志时只能靠 exit code/资源判断；先让 snapshot 跑起来；`wrapper_exit` 需查内层作业 |
| 报告某板块空 | 跑一次完整 `jobmine_build` 刷新统计/根因/报告 |
| 查询返回空 | 是否已 `jobmine_build`；`--db-root` 下是否有 `<cluster>/jobmine/flow.db` |

---

# 附录 A 名词与概念

## A.1 完整概念表

| 概念 | 一句话 | 关键点 |
|---|---|---|
| 作业 job | LSF 上的一条提交记录 | 所有知识的原子事实；L0 一行 |
| flow / flow_key | 一类可复用任务的身份 | `flow_key = skeleton + scope` |
| skeleton | 去掉包装/选项/参数后的入口 | `make ncrun_l`、`cmd:hspice` |
| scope | cwd 中区分测试平台的目录家族 | 自动学习，可人工覆盖 |
| profile | 站点适配层 | 全局默认 + 自动学习 + 人工覆盖三层合并 |
| stage | 流程类型注解 | `dv/syn/sta/pd/pv/fv/dft/lint/analog/memory/emu/fpga/power`，不进 flow_key |
| revision | flow 内部结构的版本 | 步骤/变量/配置/方法学变化即新版本 |
| entry | 某 cwd 下真正该执行的入口 | type/path/target/interpreter |
| outcome | 比 exit code 更可用的结果分类 | success/tool_error/infra_kill/infra_signal/infra_oom/incomplete |
| episode | 同一用户+项目+cwd+日期的一串作业 | 看"失败后下一步做了什么" |
| persona | 用户画像缓存 | 角色/项目/流程/队列 |
| proposal | tune 给出的语义建议 | 需 AI 审核或人工规则才进 auto 层 |

## A.2 flow_key 怎么来

```
cwd .../tb_chn/sim  +  make -f Makefile.x -j32 ncrun_l
        │                        │
     scope=tb_chn          skeleton=make ncrun_l
        └────────────┬───────────┘
                     ▼
        flow_key = make ncrun_l @ tb_chn
```

参数不同、目录不同仍是同一 flow；参数值进参数域，目录进 scope。

## A.3 stage 与 outcome 的边界

- `stage` 是**单标签注解**，只用于分类展示，不参与 flow 身份；
- 多阶段 flow 的完整信息看 `flow_stage`（多标签）和 `flow_step.tool`；
- `cwd` 证据只在 stage 未知时兜底，不翻转已有结论；
- `emu` 与 `dv` 默认分开统计，需要合并时配 `stage_aliases`。

## A.4 知识分层（L0–L4）

```
L0 事实层     每条作业一行：命令、cwd、资源、结果（唯一事实源，按日一库）
  ├── L1 目录层   有哪些 flow：入口、参数域、资源画像、用户、失败率
  ├── L2 解构层   每个 flow 内部怎么运作：步骤、变量、配置、版本
  ├── L3 轨迹层   L0 按天切片（同一张 job 表）
  └── L4 案例层   失败类型聚合：哪些 case 失败、典型错误是什么
        ├── 执行上下文   entry / env / tool version / 资源 p50-p95 / outcome
        └── 学习图       revision change / stage 多标签 / step edge / episode / template
```

关键性质：**L1–L4 都能从 L0 重算**，profile 改错或解析器升级都不会丢历史知识。

## A.5 从作业到知识：三个动作

1. **归一化**：去掉包装/选项/参数，只留入口（`make -f X -j32 ncrun_l` → `make ncrun_l`）；
2. **分组**：用 cwd 工作区区分测试平台（`.../tb_chn/sim` → `@ tb_chn`）；
3. **解构**：对代表作业静态读取 Makefile/脚本，提取步骤链、变量覆盖链、配置引用、工具版本、环境变量。

---

# 附录 B 原理与架构

## B.1 主要部件

| 部件 | 作用 |
|---|---|
| `bin/jobmine_build.py` | 写入口：入库、刷新、清理 |
| `bin/jobmine_view.py` | 读入口：list/show/diagnose/user/wrappers |
| `bin/jobmine_mcp.py` | 可选 MCP Server（stdio 只读） |
| `engine/` | 实现：归一化、解构、聚合、统计、根因、画像、存储 |
| `config/profile*.json` | 内置词表 / 站点覆盖 / 自动学习层 |
| `install.py` | 生成 wrapper、config、parsers，链接 tests |

## B.2 构建流水线内部机制

- **snapshot**：first-write-wins（首次成功抓取永不覆盖，保证证据可信）；日期级跳过（上游库 mtime:size 未变则整日跳过）；同源 cwd 只探测一次；报错日志分块嗅探、首个报错层即停，只保存报错行±上下文并按内容寻址去重；`skipped` 仅计数不落台账。
- **mine**：幂等（`INSERT OR REPLACE`，不删除上游已消失的旧 job）；新日期自动与既有数据合并累积；准入判定用全历史累计，展示统计由 stats 按窗口重建。
- **stats**：只读 L0 不解构，重算参数域、p50/p95、用户/失败率/项目分布、`flow_day`、窗口值 `flow.jobs/users/fail_rate` 与全历史 `cum_*`。
- **tune**：生成名/job 分隔符自动生效；scope 候选经影子评估自动生效（见 B.4）；工具→stage / wrapper / 配置后缀只提案，高置信 `tool_stage` 可由 AI 审核写入。
- **refresh 并行**：`stats+persona`、`rootcause`、`tune+ai_review` 三链并行，写不同文件互不阻塞；CPU < 3 或 `JOBMINE_REFRESH_SERIAL=1` 退化为串行。
- **cleanup**：按日期过期 + 三类收敛（episode 过期、sequence 边清理、job_param 常量收敛）；`auto_vacuum=INCREMENTAL` 分批回收空间；距上次成功清理超 20 小时才执行。

## B.3 设计原则

- **分层**：事实（L0）与解释（L1/L2/L4）分离，任何一层都能从 L0 重算；
- **可追溯**：每个 flow/revision/失败案例都带出处，解析不出显式标记；
- **本地唯一**：只查当前集群，不做跨集群合并；
- **语义谨慎**：工具→stage 默认只提案，统计规律（scope、生成名）可自动学习；
- **不存原文**：L0 只存消费字段，不复制 `job_info`（省约 74% 空间）；
- **stage 不进 flow 身份**：同一 flow 在不同阶段复用提交方法，按 stage 拆 key 只会切碎任务。

## B.4 scope 规则自动进化（影子评估）

- 每次 mine 学到的候选写入 `profile_auto.json` 的 `scope_shadow` / `scope_evidence`，**不立即生效**；
- 在最近有数据的日期上回放评估（稳定性、覆盖作业/用户数），连续 `scope_shadow_days`（默认 3）次通过才 promote；
- 只影响新日期，历史不重挖；长期未出现（`scope_retire_days`，默认 30 天）自动退役；
- 规则状态与指标在 `flow.db.scope_rule`，可 SQL 审计；`auto_scope=false` 可完全禁用。

## B.5 去重与存储精简

| 类型 | 去重 | 依据 |
|---|---|---|
| 方法学/配置内容 | ✅ | 内容哈希（sha256），按 `(hash, path)` 留多版本 |
| flow 结构版本 | ✅ | `structure_hash`（步骤+变量+配置/方法学哈希） |
| 统计/失败聚合 | ❌ | 保留当前视图，stats/rootcause 覆盖写 |
| 快照 | ✅（部分） | 日志 snippet 内容寻址；session 按源路径共享 |

## B.6 普适性边界

jobMine 的普适性上限 = lsfMonitor 采样库的边界：

| 维度 | jobMine 的处理 |
|---|---|
| 调度器 | 适用 **LSF 兼容族**（采样器支持范畴）；不支持 SGE/Slurm；只消费采样库，不提交/管理作业 |
| 账号系统 / 远程桌面 | 不触及（user 为不透明字符串；无 GUI） |
| 默认 shell | 同时覆盖 bash/ksh（export）与 csh/tcsh（setenv） |
| 存储 | 方法学文件受控解析符号链接（≤4 跳、环检测），日志拒链；慢存储下 cwd 探测约 18 秒/6.5 万作业 |
| flow 管理器约定 | `job_name_separator`（默认 `___`）已 profile 化；无约定时退化为 flow 级失败聚合 |
| locale | bjobs 时间戳按英文格式解析，解析不出优雅降级 |

---

# 附录 C 配置全参（profile 键表）

profile 合并顺序见 4.2。以下按键类别列主要键（完整默认值见 `config/profile.json`）：

| 类别 | 代表键 | 作用 |
|---|---|---|
| 命令分类 | `noise_commands` / `stage_tools` / `wrapper_prefixes` | 噪声、工具→stage、分发壳识别 |
| 命令归一化 | `make_commands` / `shell_commands` / `head_normalizers` / `junk_head_patterns` / `unwrap_utilities` | skeleton 提取规则 |
| job 命名 | `job_name_separator`（`___`）/ `flow_scope_pattern(s)` / `generated_head_patterns` | 分发壳作业名切分与 scope 识别 |
| 路径与 scope | `project_roots` / `scratch_roots` / `auto_scope` / `scope_*` | 项目识别、方法学可见范围、自动 scope 阈值 |
| flow 准入 | `archive_min_jobs` / `archive_min_users` / `archive_min_days` / `archive_min_day_jobs` | 进入 L1 的门槛（累计证据） |
| 解构 | `config_extensions` / `script_extensions` / `max_include_depth` / `max_file_bytes` | Makefile/脚本解析边界 |
| snapshot | `snapshot_log_names` / `snapshot_skip_paths` / `snapshot_retry_days` / `snapshot_scan_*` / `snapshot_cwd_timeout` | 日志采集范围、重试、嗅探预算 |
| 根因 | `tool_error_patterns` / `term_categories` / `exit_categories` / `rootcause_window_days` | 失败分类（只被 rootcause 消费，改动需 `--force` 或等下次 refresh） |
| 分发壳 | `dispatch_wrapper_names` / `wrapper_flow_patterns` / `wrapper_log_*` | 识别 vManager 等分发壳 |
| 工具文档 | `tool_docs` / `tool_log_files` / `tool_error_patterns` / `tool_stage_notes` | 厂商工具日志与说明抽取 |
| tune | `tune_thresholds` / `tune_ignore` / `scope_learn_sample_limit` | 自动学习阈值与忽略项 |

> `tool_error_patterns` / `term_categories` / `exit_categories` 等只被 rootcause 消费的键**不在挖掘/刷新指纹内**，改动后需 `--force` 或等下一次 refresh 才生效。

---

# 附录 D 数据 schema 与 SQL

## D.1 数据目录总览

所有落盘在 `<db_path>/lsf/<cluster>/jobmine/` 下：

| 路径 | 内容 | 保留 |
|---|---|---|
| `job/<YYYYMMDD>.db`（上一层） | 上游采样库（lsfMonitor 写） | 30 天滚动 |
| `trace.db` | 全局小表：host_role + 构建指纹 meta | 永久 |
| `trace/<date>.db` | **L0 事实库**（按日一库）：job / job_param / snapshot / snapshot_find / origin_stat | L0 30 天（整文件删） |
| `flow.db` | **L1/L2 主库**：flow 目录、参数域、资源分位、解构、执行上下文、学习图、queue_stat | 永久（明细受 revision 裁剪） |
| `case.db` | **L4 案例库**：失败案例聚合与根因分类 | 90 天 |
| `snapshot/<date>/` | 失败作业日志 snippet（去重） | 30 天 |
| `report.html` | 管理员静态报告 | 覆盖写 |
| `profile_auto.json` / `tune_report.json` / `persona/` | 自动词表 / 待审报告 / 画像缓存 | — |

## D.2 关键表

**trace/<date>.db · job（L0，每条作业一行）**

| 列 | 含义 |
|---|---|
| `job` / `user` / `project` / `queue` | 作业 ID / 谁 / 项目 / 队列 |
| `command` / `cwd` | 提交命令与工作目录 |
| `submitted_time` / `started_time` / `finished_time` | 时间线 |
| `exit_code` / `term_signal` / `status` | 结果 |
| `rusage_mem` / `max_mem` / `avg_mem` | 申请 / 实际峰值 / 平均内存（MB） |
| `cpu_seconds` / `pending_seconds` | CPU / 排队时间 |
| `flow_key` / `flow_revision` / `structure_hash` | 归属 flow 与结构版本 |
| `stage` / `outcome` / `submit_origin` | 快速标注 / 结果 / 来源（login/compute） |

**flow.db 主要表**：

- **L1 目录**：`flow`、`flow_param`、`flow_resource`、`flow_resource_stat`、`flow_user`、`flow_project`、`flow_exit`、`flow_outcome`、`flow_stats`、`flow_pending`、`flow_day`、`flow_day_user`、`runtime_bucket`、`scope_rule`；
- **L2 解构**：`flow_revision`、`flow_revision_change`、`flow_step`、`flow_variable`、`flow_config_ref`、`config_file`、`flow_methodology`、`methodology_file`、`flow_layout`；
- **执行上下文**：`flow_entry`、`flow_env`、`flow_tool_version`；
- **学习图**：`flow_stage`、`flow_step_edge`、`flow_template`、`episode`/`episode_job`/`episode_edge`、`failure_recovery`、`flow_session`；
- **集群健康**：`queue_stat`。

> **两个 scope 别混用**：`flow.scope` 是方法学资产可见范围（`company`/`project`/`personal`）；flow_key 里的 `@<cwd scope>` 是 cwd 工作区家族（如 `tb_chn`）。

**case.db**：`failure_case`、`root_cause`。

当前 `SCHEMA_VERSION = '8'`。

## D.3 验收 SQL

```sql
-- flow.db
select count(*) from flow;                  -- 应 > 0
select count(*) from flow_entry;            -- 应 > 0
select count(*) from flow_resource_stat;    -- stats 后应 > 0
select count(*) from queue_stat;            -- stats 后 > 0

-- case.db
select category, sum(jobs) from root_cause group by 1 order by 2 desc;  -- rootcause 后

-- trace/<date>.db（逐日执行或先 ATTACH）
select count(*) from job where flow_key='';  -- 应为 0 或极少
select outcome, count(*) from job group by outcome;
select count(*) from snapshot where status='ok';  -- snapshot 后 > 0
```

---

# 附录 E 版本历史

| 版本 | 主要变更 |
|---|---|
| **V1.0** | **2026-12-01**：每日 LSF 作业历史 → 流程指纹知识库（提交方法、参数域、资源分位、失败根因与恢复）；`jobmine_build` / `jobmine_view` 双入口 CLI；`jobmine_usage` skill 面向 AI 只读消费；report.html 支持列排序、按需展开、超大表防护、列筛选，新增流程指纹索引与 AI 审计结果表；`jobmine_build -r` 单独重渲报告。本次手册重构：正文聚焦用户操作，机制细节/profile 键表/数据 schema 下沉到附录 |
| V1.1 | 2026-12-02：移除 release-qor（发布目录 QoR 索引）功能——它与 jobMine 的作业知识主线无关且高度依赖特定发布目录约定，不适合通用工具。连带移除 `jobmine_view qor` 子命令、MCP `get_release_qor` 工具、report.html 的 Release/QoR 板块、build 的 release-qor 阶段，以及 `release_*` / `qor_*` profile 键和 `release.db`。升级后旧 `release.db` 可安全删除。 |
