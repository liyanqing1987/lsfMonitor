# jobmine_usage 参考资料

> 本文件是 `jobmine_usage` 技能的附属参考资料，不随技能注入上下文；AI 在需要时按需读取（路径：lsfMonitor 安装根目录下 `skills/jobmine_usage/reference.md`，根路径见 SKILL.md 尾部「本机安装信息」生成块）。

## 各子命令输出关键字段

### `list`（搜索/列出 flow）

JSON：数组，每项含 `cluster, flow_key, stage, scope, jobs, users, fail_rate, resolution_status, is_dispatch, score, entries[], resources[]`，同名 `@scope` 变体折叠后额外带 `variants[]`（每项含 scope/flow_key/jobs/users/fail_rate）；`score` 是关键词匹配得分，`is_dispatch` 标记分发壳。人读输出为 `flow_key=... stage=... job_num=... entry_type=... entry_path=...` 的 key=value 行（分发壳带 `dispatch=Y`，观察区带 `pending=Y`，有变体带 `variants=N`）。

### `show <flow> [section]`

| section | 内容 | 关键字段 |
|---|---|---|
| `overview`（默认） | flow 完整画像 | 入口命令、参数取值域、资源画像、实际资源分位、步骤链、环境变量、方法学资产、stage、结果分布、已知失败模式、本版本变更、谁在跑 |
| `template` | 入口模板（cwd/Makefile/脚本/target） | entry_type, entry_path, entry_target, interpreter |
| `resource` | 资源建议 | 每 queue 的 samples/mem p50/p95、runtime p50/p95、cpu p95（JSON 可能含 `mem_prediction_gb`）；`-R "rusage[mem=...]"` 建议只在人读文本中输出，JSON 不带 `rusage_suggestion_mb` |
| `history` | 结构版本演进 | revision, structure_hash, first_seen, last_seen, changed_steps, changed_vars, changed_configs, is_current |
| `steps` | 步骤链解构 | step 名与顺序 |
| `params` | 参数域 | param, value, count（按出现次数排序） |

### `diagnose <job_id | flow>`

- 数字目标 → 单作业：L0 事实（queue/command/exit_code/term_signal/资源）、生效参数、根因、snapshot 产物路径；仅纯数字 target 按作业处理，带 `[1]` 等数组后缀的 ID 会被当作 flow 关键字；
- flow 关键字 → 失败热点：`failures[]`（flow_key/group_name/case_name/signature/jobs/fails/fail_rate/outcome/log_excerpt/artifact_path/sample_jobs）与 `recovery[]`（failure_signature/action_type/action_detail/attempts/successes/confidence/sample_jobs），均为带字段名的对象。

### `user [用户名] [--episodes]`

角色/项目/流程/队列/工作区画像缓存；`--episodes` 附带 episode 列表（episode_id, cwd, date, start/end_time, jobs）。

### `wrappers`

疑似分发壳命令候选（来自最近一次 tune 报告）：command/jobs/users/payload_tools/configured。

## 知识库数据模型与新鲜度

| 库 | 内容 | 说明 |
|---|---|---|
| `trace/<date>.db` | L0 作业事实（job/job_param/snapshot，按日一库） | 按 `jobmine_build` 挖掘的日期增量入库；过期整文件删除；`trace.db` 只留 host_role + meta |
| `flow.db` | flow 知识、episode、failure_recovery、flow_session/flow_session_job | flow 全历史；episode 保留 30 天；session 表记录分发壳的 session 摘要与子作业定义（工具/参数/log_hint/outcome） |
| `case.db` | failure_case（失败案例聚合）+ root_cause | 窗口重建 |

- 统计窗口固定 30 天（代码内常量 `STATS_WINDOW_DAYS`），随 `jobmine_build` 刷新；`flow.jobs/users/fail_rate` 是窗口值，`cum_*` 是全历史累计；
- 根因 `confidence`：high = 日志/明确 term signal，medium = exit code/资源，low = 启发式（make_recipe_failed、wrapper_exit 等）；
- `wrapper_exit` 表示 vManager 分发壳的退出，真正原因在被分发的内层作业里；
- 知识库只读当前集群；跨集群查询不支持。
- 构建进度：`jobmine_build --status` 打印当前阶段、集群/日期、已处理作业数与最后心跳，不启动构建。
- 只重渲染报告：`jobmine_build -r`（`--report_only`）跳过 snapshot/mine/refresh 只写 report.html，约 1 分钟；若 report.html 属主是构建账号会以清晰错误退出 1。
- report.html 的「AI 审计结果」表：tune 待审项的 AI 判定 + 置信度 + 理由；仅「采纳且 ≥0.9」自动写入 profile，其余供人工核对。
- 失败证据优先强错误码，跳过工具启动时的命令行回显；`diagnose` 的 `exit_code_unavailable` / `no_log` 表示数据源缺件，不是零值。
- 空库/过期库（`list`/`show` 返回空或数据明显陈旧）：手工运行一次 `jobmine_build --days 30` 回补历史（日常调度仍用 `--days 2`）。
- `--limit` 默认值：`list` 50、`wrappers` 20；`stale` 字段只在 `--json` 输出中出现，文本模式仅有 stderr 提示。

## 典型调用链

**1）"这个 block 的回归怎么跑？"**

```
jobmine_view list "ncrun_l" --project demo
  → jobmine_view show "make ncrun_l @ tb_chn"            # 入口/参数/步骤
  → jobmine_view show "make ncrun_l @ tb_chn" resource   # 资源建议
  → 组装 bsub 命令并解释依据
```

**2）"这条作业为什么失败？"**

```
jobmine_view diagnose 31440176        # 单作业：L0 + 根因 + 日志片段
  或 jobmine_view diagnose "make ncrun_l @ tb_chn"   # flow 级失败模式
  → 根因类别与证据（license/oom/walltime/...）、首错行、恢复动作及成功率
```

**3）"我昨天都跑了什么？"**

```
jobmine_view user <当前用户> --episodes
  → episode_id / cwd / 作业数 / 起止时间
```

## 工具知识（来自厂商文档）

用于解释 jobMine 的 stage / 方法学文件 / 日志发现口径：

| 工具 | 阶段 | 启动或配置载体（厂商文档） |
|---|---|---|
| innovus / genus / tempus / voltus | pd / syn / sta | Cadence 统一启动顺序：当前目录 `./<tool>_startup.tcl`、`./.cadence/<tool>/<tool>.tcl`；安装目录 `etc/<tool>/<tool>.tcl`（Tempus/Voltus 用 `etc/ssv`，文件名仍为 `tempus.tcl`/`voltus.tcl`） |
| xrun（Xcelium） | dv | 所有工具输出写入调用目录的 `xrun.log`（`-l` 可改名）；`xrun.history` 记录调用历史；`-input <tcl>` 指定 Tcl 输入 |
| dc_shell | syn | `.synopsys_dc.setup`（installation / home / project 三处，按序读取，内容为 Tcl） |
| vcs | dv | `synopsys_sim.setup`（定义 `WORK`/`DEFAULT` 工作库映射） |
| pt_shell（PrimeTime） | sta | 启动时自动执行 `.synopsys_pt.setup`（`-no_init` 禁止）；`-file <script>` 启动即执行脚本；`-output_log_file <file>` 同时写会话日志到文件 |
| calibre（Calibre Interactive） | pv | runset 为 `*<variable>: <value>` 文本；DRC 默认 runset 名为 `.cgidrcdb.def`；批处理用 `calibre -gui -batch`（`-runset_options_display` 可把 runset 选项打印到 transcript）；RealTime 生成 `<design>_RealTime_transcript.log` 与包装规则文件 `RealTime_batch_<user>_cfg*.svrf` |
| Innovus | pd | 错误消息以 `CODE-NUMBER` 编号（如 `CHKCTS-10`），可在安装目录 `doc/innovuserrmsg/`（Innovus Error Message Reference）按编号查询原因与修复建议 |

回答"这个作业为什么失败"时，若作业没有声明 output/error，优先到 cwd 找工具默认日志（jobMine 的 snapshot 默认抓 `*.log`，已包含 `xrun.log`）。`profile.json` 的 `tool_error_patterns`（当前含 Xcelium 的 `xmvlog: *E,`/`xmsim: *E,`，来自真实采样日志观测）会被 rootcause 用于优先挑选日志证据。
