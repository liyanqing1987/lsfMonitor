# lsfMonitor用户手册

| 项目 | 内容 |
|------|------|
| Product Name | lsfMonitor |
| Product Version | V3.2 |
| Release Date | 2026.12.26 |
| Contact | @李艳青（liyanqing1987@163.com） |

## 目录

- [一、简介](#一简介)
- [二、环境依赖](#二环境依赖)
  - [2.1 操作系统依赖](#21-操作系统依赖)
  - [2.2 python版本依赖](#22-python版本依赖)
  - [2.3 集群管理工具](#23-集群管理工具)
- [三、工具安装及配置](#三工具安装及配置)
  - [3.1 工具下载](#31-工具下载)
  - [3.2 工具安装](#32-工具安装)
  - [3.3 工具配置](#33-工具配置)
- [四、工具使用](#四工具使用)
  - [4.1 数据采集 bsample / license_sample](#41-数据采集-bsample--license_sample)
  - [4.2 数据展示 bmonitor](#42-数据展示-bmonitor)
  - [4.3 命令行查询 bmonitor_cli](#43-命令行查询-bmonitor_cli)
- [五、辅助工具](#五辅助工具)
  - [5.1 akill](#51-akill)
  - [5.2 patch](#52-patch)
  - [5.3 seedb](#53-seedb)
  - [5.4 作业分析（AI Analyze）](#54-作业分析ai-analyze)
  - [5.5 gen_LM_LICENSE_FILE](#55-gen_lm_license_file)
  - [5.6 process_tracer](#56-process_tracer)
  - [5.7 lmstat](#57-lmstat)
  - [5.8 message.py](#58-messagepy)
  - [5.9 license usage.db 索引](#59-license-usagedb-索引)
- [六、lsfMonitor常见问题及解决](#六lsfmonitor常见问题及解决)
- [七、技术支持](#七技术支持)
- [附录](#附录)
  - [附1. 变更历史](#附1-变更历史)
  - [附2. LSF任务exit code含义](#附2-lsf任务exit-code含义)
  - [附3. db_path 目录与权限规范](#附3-db_path-目录与权限规范)

## 一、简介

LSF是 IBM 旗下的一款分布式集群管理系统软件，负责计算资源的管理和批处理作业的调度。它具有良好的可伸缩性和高可用性，支持几乎所有的主流操作系统，是高性能计算的重要基础软件。Openlava是基于LSF早期版本开源的Lava做的二次开源项目，其支持LSF的大部分功能。Volclava则是ByteDance开源的LSF兼容调度器。

lsfMonitor是一款适用于LSF/Openlava/Volclava等调度器的数据收集、分析及展示工具，亦可用于EDA License实时信息检索，可以满足集成电路行业用户对于LSF/License的绝大部分信息需求。

lsfMonitor 的 GUI（bmonitor）采用「4 个外层 panel，每个 panel 含若干内层 tab」的两级结构。各 panel 职责独立、配置分离；启动时 4 个 panel 都会实例化，但各 panel 内层 tab 的数据按需加载（其中 LSF panel 的多数内层 tab 在首次点击时才构建并拉取数据），所以启动很快、切页时才加载数据。各 panel 与内层 tab 如下：

| Panel | Tab | 说明 |
|-------|-----|------|
| **LSF** | JOB | 查询单个作业详情，分析 PEND/SLOW/EXIT 异常原因，展示内存用量与 idle_factor 曲线 |
| | JOBS | 批量查看作业关键信息，支持按 Status/Queue/Group/Host/User 筛选 |
| | HOSTS | 主机静态与动态信息，异常状态/资源告警高亮，支持 queue/group 筛选 |
| | LOAD | 单台主机的 CPU/内存历史负载曲线 |
| | USERS | 用户维度的作业统计（通过率、内存浪费等） |
| | QUEUES | 队列 SLOTS/RUN/PEND 与物理资源 NCPUS/MEM 的实时与历史趋势 |
| | UTILIZATION | 集群 slot/cpu/mem 使用率（支持 Queue/Group 两个维度） |
| **LICENSE** | SERVER | License server 与 vendor daemon 的连通状态、版本 |
| | FEATURE | 各 feature 的 issued/in_use 数量，左击 In_Use_License 查看占用详情 |
| | EXPIRES | License 到期时间，过期/临期告警着色 |
| | USAGE | feature 占用明细：谁、在哪台主机、占用了几个 license |
| | CURVE | feature 用量趋势曲线（含 Peak，管理员可见） |
| | UTILIZATION | feature 利用率百分比统计（管理员可见） |
| **RUN** | RUN | 跨主机并发执行 shell 命令（ssh+pexpect，每主机独立超时），按 status/queue/group 筛选主机 |
| | LOG | 命令历史日志（按用户分表，含 date/user/login_user/command/log） |
| **AI** | AI | 大模型助手，支持工具调用执行 |
| | ANALYZE | 一键式体检报告（cluster / user / job / queue 四类），自包含 HTML |

> GUI 不带参数时默认打开 **LSF panel 的 JOBS 页**；`license_monitor` 命令等价于 `bmonitor --panel license`，默认聚焦 LICENSE panel，详见 4.2。

除 GUI 外，lsfMonitor 还提供以下命令行工具，面向脚本和自动化调用：

- **bsample / license_sample**：数据采样，采集 LSF 与 License 的实时/历史数据落 SQLite，见 4.1。
- **bmonitor_cli**：命令行查询，所有输出为 JSON，支持实时查询与历史采样数据查询（db 子命令组），见 4.3。

## 二、环境依赖

### 2.1 操作系统依赖

lsfMonitor的开发和测试操作系统为 CentOS Linux release 7.9.2009 (Core) 和 Rocky Linux release 8.10 (Green Obsidian)，这也是IC设计常用的操作系统版本。

GCC和OpenSSL需要满足如下版本要求，最好使用NAS安装的版本，以做到跨服务器、跨操作系统版本通用。

- GCC >= 8.5
- OpenSSL >= 1.1.1

### 2.2 python版本依赖

lsfMonitor基于python开发，其开发和测试的python版本为python3.12.12。

python安装时可以参照如下环境载入方式和编译命令。

```bash
./configure \
    --prefix=${PYTHON_ROOT}/python3.12.12  # 指定安装路径（建议自定义，避免覆盖系统Python）
    --enable-optimizations                 # 启用优化（提升Python运行速度）
    --with-ssl=${OPENSSL_ROOT}             # 强制启用SSL模块（依赖libssl-dev）

make -j8
make altinstall
```

### 2.3 集群管理工具

lsfMonitor依赖LSF/Openlava/Volclava集群管理系统，暂不支持其它集群管理系统。

LSF 9.1.3及以上的版本良好支持，volclava支持良好，Openlava几个版本间输出信息格式有一定差异，仅支持openlava 4.0。

## 三、工具安装及配置

### 3.1 工具下载

lsfMonitor的github路径位于 https://github.com/liyanqing1987/lsfMonitor

可以采用"git clone https://github.com/liyanqing1987/lsfMonitor.git"的方式拉取源代码。

```bash
git clone git@github.com:liyanqing1987/lsfMonitor.git
```

也可以在lsfMonitor的github页面上，Code -> Download ZIP的方式拉取代码包。

### 3.2 工具安装

工具安装之前，首先参照第二章"环境依赖"满足lsfMonitor的环境依赖关系。

确认python版本正确（Python 3.12.12），并基于安装包中的requirements.txt安装python依赖库。

```bash
python3 --version
pip3 install -r requirements.txt
```

在安装目录下，使用命令"python3 install.py"安装lsfMonitor。

```bash
python3 install.py
```

请注意，此处的install.py是支持多个参数的，如果是初次安装且仅使用lsfMonitor，则不需要加任何参数。

```
python3 install.py -h
usage: install.py [-h] [-c] [-f]

options:
  -h, --help   show this help message and exit
  -c, --clean  Cleanup old installation.
  -f, --force  Install by force.
```

- 安装路径固定为执行命令时的当前目录（CWD）；如需安装到其他位置，请先 `cd` 到目标目录再执行 `install.py`。
- 安装生成的 shell wrapper（`bin/bmonitor`、`bin/bsample`、`bin/license_sample`、`bin/bmonitor_cli` 等）会自动设置 `LSFMONITOR_INSTALL_PATH`。如果绕过 wrapper 直接运行 `python3 bin/*.py`，必须先自行 `export LSFMONITOR_INSTALL_PATH=<install>`，否则 `bsample`/`license_sample` 等会因取不到安装路径而失败。
- `--clean`：删除安装目录下由 install 生成的 shell wrapper 和 5 个 `config_*.py`，随后**立即重新生成默认配置并继续安装**；它**不会清理 `db/` 下的采样数据**（清数据用 `bsample -c` / `license_sample -c`）。站点自定义的 `config_*_<CLUSTER>.py`、`LM_LICENSE_FILE*` 不在删除列表中。执行前请备份个人配置。
- `--force`：覆盖已存在的配置文件（不保留旧设置），**同时跳过 Python 版本检查**（低于 3.12.12 也会继续安装），慎用。

`jobMine` 和 `memPrediction` 是可选子项目：安装时如果对应目录存在（且带 `install.py`），会自动一并安装；目录不存在则打印提示并跳过，不影响主程序安装。

安装还会向 `skills/*/SKILL.md` 尾部追加一个**本机安装信息**块（标记对包围，`install.py` 自动生成、勿手改）：记录 lsfMonitor 安装根路径、`bmonitor_cli` 绝对路径与各工具目录，供 AI 对话与外部 Agent 在 `bmonitor_cli` 不在 PATH 时定位工具。重复安装时旧块会被替换后再追加（幂等）；安装目录移动导致路径失效时，重跑 `python3 install.py` 即可。

> **注意**：`install.py` 会遍历 `skills/` 下每个含 `SKILL.md` 的子目录并追加该块，但**跳过 `SKILL.md` 本身是符号链接、或其真实路径落在安装树之外的情况**（打印 warning 后跳过，避免把本机路径写进共享源码树）。如果你用 `cplink`/软链方式部署 skills（`SKILL.md` 链接回源码仓库），该文件不会被打上本机信息块 —— 这不影响 skill 正常读取，AI 会按 SKILL.md 里的相对说明或环境变量定位工具。

### 3.3 工具配置

lsfMonitor 采用**分 panel 配置**：1 个顶层默认配置 + 4 个 panel 配置文件，各 panel 读各自的配置，互不干扰。配置位于安装目录的 `config/`，用户可在 `~/.lsfMonitor/config/` 下放同名文件覆盖（优先级更高，合并加载）。

| 配置文件 | 对应 panel | 说明 |
|----------|-----------|------|
| `config/config.py` | 顶层默认 | db_path（各 panel 的 db_path 为空时回退到这里加 `/<panel>`） / administrators |
| `config/config_lsf.py` | LSF | db_path / cleanup_expire_days |
| `config/config_license.py` | LICENSE | db_path / license_administrators / lmstat_path / lmstat_bsub_command / cleanup_expire_days |
| `config/config_run.py` | RUN | db_path / default_ssh_command / parallel_timeout / max_parallel |
| `config/config_ai.py` | AI | db_path / ai_api_base_url / ai_api_key / ai_model_name / ai_dangerous_commands |

此外 `config/lsf/` 下存放 LSF 子系统的静态数据文件（`exit_code.yaml`、`term_signal.yaml` 供 `--diagnose fail` 解读退出码与终止信号；`pend.yaml` 为 `--diagnose pend` 的证据化诊断规则，见 4.3.1），`config/license/LM_LICENSE_FILE` 存放 license server 来源（见 4.2.11）。

**集群级配置（cluster-specific，可选）**：全部 5 个配置文件都支持按集群覆盖，命名规则统一——集群版 = 原名去掉 `.py` 后加 `_<CLUSTER>`：

| 基础配置 | 集群版 |
|---|---|
| `config/config.py`（顶层默认） | `config/config_<CLUSTER>.py` |
| `config/config_lsf.py` | `config/config_lsf_<CLUSTER>.py` |
| `config/config_license.py` | `config/config_license_<CLUSTER>.py` |
| `config/config_run.py` | `config/config_run_<CLUSTER>.py` |
| `config/config_ai.py` | `config/config_ai_<CLUSTER>.py` |

`~/.lsfMonitor/config/` 下放同名文件则优先级更高（个人/集群个人覆盖）。合并优先级从低到高（以 LSF 为例，其余 panel 同构）：

```
config/config_lsf.py < config/config_lsf_<CLUSTER>.py < ~/.lsfMonitor/config/config_lsf.py < ~/.lsfMonitor/config/config_lsf_<CLUSTER>.py
```

> **兼容性说明**：旧版本中 LSF panel 曾用 `config/<CLUSTER>.py`（无 lsf_ 前缀）作为集群覆盖；新版本中该命名归还给顶层 `config.py`，LSF 请改用 `config_lsf_<CLUSTER>.py`。

集群名由 `lsid` 自动识别。LSF / LICENSE / RUN / AI 四个 panel 会按当前集群重载各自配置（`config_lsf` / `config_license` / `config_run` / `config_ai`）；`license_sample` 与 `bmonitor_cli` 会按集群重载 `config_license`（`bmonitor_cli` 的 LSF 查询同时重载 `config_lsf`）；`bsample` 只重载 `config_lsf`。因此 `config_license_<CLUSTER>.py`、`config_run_<CLUSTER>.py` 会实际生效（包括其中的 `db_path`）。站点自定义的 `config_*_<CLUSTER>.py` 只在安装树中存在，`tools/patch` 升级时不会覆盖或删除。

安装后默认配置如下，一般需要重新配置。

**配置文件权限**：install 生成的全部配置文件（`config.py`/`config_lsf.py`/`config_license.py`/`config_run.py`/`config_ai.py`）均为 `0o755`（属主可写、其他只读）。其中 `config_ai.py` 含 `ai_api_key`，视为团队共享密钥，所有用户可读以使用 AI 功能，仅属主可改，避免误改基线配置影响他人。

#### 用户个人配置（可选）

用户可在`~/.lsfMonitor/config/`目录下创建个人配置文件（如 `config_lsf.py`、`config_ai.py`），实现个性化配置而不影响安装目录的全局配置。个人配置采用**合并加载**机制：

- 始终先加载安装目录的 `config/config_<name>.py` 作为基础配置。
- 如果 `~/.lsfMonitor/config/config_<name>.py` 存在，则将其中的变量覆盖到基础配置之上。
- 用户config中未设置的变量，自动使用基础配置的默认值（不会报错）。
- 用户config中独有的变量，也可正常使用。

LSF 配置同样支持 cluster-specific 的个人配置（`~/.lsfMonitor/config/config_lsf_<CLUSTER>.py`），合并优先级从低到高为：

```
config/config_lsf.py < config/config_lsf_<CLUSTER>.py < ~/.lsfMonitor/config/config_lsf.py < ~/.lsfMonitor/config/config_lsf_<CLUSTER>.py
```

这意味着用户只需在个人config中写入需要覆盖的变量即可，例如：

```python
# ~/.lsfMonitor/config/config_ai.py
# 只覆盖需要修改的配置，其余使用全局默认值
ai_api_key = "my-personal-api-key"
```

#### 各 panel 默认配置

下面是 install.py 生成的默认配置文件原文（含注释）。安装后一般需要重新配置 AI 与 license 相关项。

`config/config.py`（顶层默认，各 panel 的 `db_path` 为空时回退到 `<db_path>/<panel>`）：

```python
# Specify the database directory.
db_path = "<install>/db"

# Specify lsfMonitor system administrators.
administrators = "root"
```

`config/config_lsf.py`：

```python
# Specify the lsf database directory.
# Empty by default — falls back to config.py's <db_path> + '/lsf'.
db_path = ""

# Data retention days for cleanup (bsample --cleanup).
cleanup_expire_days = {'job': 30, 'job_data': 30, 'user': 365, 'queue': 365, 'queue_host_mapping': 365, 'group_host_mapping': 365, 'host_dynamic': 365, 'host_load': 365, 'host_static': 365, 'utilization': 365, 'utilization_day': 365}
```

`config/config_license.py`：

```python
# Specify the license database directory.
# Empty by default — falls back to config.py's <db_path> + '/license'.
db_path = ""

# Specify administrators who can review LICENSE panel.
license_administrators = "ALL"

# Specify lmstat path, example "/eda/synopsys/scl/2021.03/linux64/bin/lmstat".
lmstat_path = "<install>/tools/lmstat"

# Specify lmstat bsub command, example "bsub -q normal -Is".
lmstat_bsub_command = "bsub -q normal -Is"

# Data retention days for cleanup (license_sample -c).
cleanup_expire_days = {'usage': 365, 'utilization': 365, 'utilization_day': 365}
```

`config/config_run.py`：

```python
# Specify the run database directory.
# Empty by default — falls back to config.py's <db_path> + '/run'.
db_path = ""

# Default ssh command.
default_ssh_command = "ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o ConnectionAttempts=2 -o GSSAPIAuthentication=no -t -q"

# Define timeout for ssh command, unit is "second".
parallel_timeout = 20

# Upper bound on parallel ssh sessions.
max_parallel = 512
```

`config/config_ai.py`：

```python
# Specify the ai database directory.
# Empty by default — falls back to config.py's <db_path> + '/ai'.
db_path = ""

# AI helpdesk settings (OpenAI-compatible API).
ai_api_base_url = ""
ai_api_key = ""
ai_model_name = ""

# Commands requiring user confirmation before AI executes (space-separated).
ai_dangerous_commands = "bkill badmin brestart bstop bresume bswitch bmod rm kill killall shutdown reboot mkfs dd eval source xargs"
```

各配置项说明：

- `db_path`：各 panel 采样数据存放路径，为空时回退到顶层 `config.py` 的 `db_path/<panel>`。
- `administrators`（顶层）：lsfMonitor 系统管理员名单，控制 Function -> Usage dashboard 菜单项是否可用（`"ALL"` 表示全员可用）；未配置时默认为 `"root"`。与 `config_license.py` 的 `license_administrators`（LICENSE 面板管理员）相互独立。
  
  > **升级提示**：`install.py` 不会改写已存在的 `config.py`。老版本安装升级后若 `config.py` 中没有 `administrators`，只有 `root` 能使用 Usage dashboard；需要给其他账号开放时，手工在该文件补一行 `administrators = "<用户名> ..."`。
- `cleanup_expire_days`：`bsample -c` / `license_sample -c` 清理旧数据的保留天数，按数据项分别配置。
- `license_administrators`（license）：仅控制 LICENSE 的 CURVE / UTILIZATION 两个子页可见性（`"ALL"` 表示全员可见），以及是否用平台 `LM_LICENSE_FILE` 覆盖环境变量；SERVER / FEATURE / EXPIRES / USAGE 对所有用户可见。该项由 `administrators` 改名而来，旧配置里的 `administrators` 仍会被读取（向后兼容），但建议改名为 `license_administrators` 以免与顶层 `config.py` 的同名项混淆。
- `lmstat_path` / `lmstat_bsub_command`（license）：lmstat 工具路径及执行方式。login server 常用 iptables 禁止直跑 EDA 工具，故需经 `bsub` 提交执行。
- **数据缓存周期（内置默认值，可覆盖）**：LICENSE 页 300 秒（`gui/license_panel.py` 的 `LICENSE_FRESH_INTERVAL`，可用 `config_license.py` 的 `fresh_interval` 覆盖，设 `0` 关闭缓存），LSF 页 30 秒（`gui/lsf_panel.py` 的 `LSF_INFO_CACHE_SECOND`）。周期内重复 Check/筛选复用上次结果，超过才重新执行 lmstat / bhosts 等命令。两者都不是定时刷新，停留在页面上不会自动更新。
- `default_ssh_command` / `parallel_timeout` / `max_parallel`（run）：RUN 页跨主机执行命令的 ssh 基命令、单主机超时、并发上限。
- `ai_api_base_url` / `ai_api_key` / `ai_model_name`（ai）：AI 对话与报告的大模型配置，支持标准 OpenAI、火山方舟、自建 OpenWebUI 等 endpoint 格式，自动识别。
- `ai_dangerous_commands`（ai）：AI 执行前需用户弹窗确认的危险命令（空格分隔）。

一个常用的 demo 配置示例（按 panel 分文件，此处以 `config_ai.py` 为例，其余 panel 同理只改各自变量）：

```python
# ~/.lsfMonitor/config/config_ai.py （只覆盖需要改的项，其余用安装目录默认值）
ai_api_base_url = "https://ark.cn-beijing.volces.com/api/v3"
ai_api_key = "f518eba2-de59-4dc0-aad2-xxxxxxxxxxxx"
ai_model_name = "ep-20260325145526-xxxxx"
```

`config.py` 顶层一般只需改 `db_path` 指向独立的数据存放路径（避免随源码版本管理）：

```python
# config/config.py
db_path = "/ic/data/CAD/it/lsfMonitor/db"
```

AI 模型相关配置支持 OpenAI 兼容接口，以下三类接入方式均已测试可用，实际效果取决于所选模型：

- 国际商用模型，如 Anthropic Claude、OpenAI GPT 系列。
- 火山方舟上的模型，如 Doubao、GLM 系列。
- 私有化部署的模型，如 Kimi 系列。

## 四、工具使用

lsfMonitor工具包括"数据采集"和"数据展示"两大部分，对应的执行脚本分别为bsample和bmonitor，均位于lsfMonitor安装路径下的bin 子目录中。

### 4.1 数据采集 bsample / license_sample

lsfMonitor 的数据采集由两个采样器承担：`bsample` 采集 LSF 集群数据（job/queue/host/load/user/utilization），`license_sample` 采集 EDA License 数据（usage/utilization）。两者均位于安装路径下的 `bin/` 子目录，采样结果落 SQLite 数据库，供 GUI 展示与 `bmonitor_cli db` 历史查询。

#### 4.1.1 bsample 帮助信息

bsample 用于采集 LSF 集群的 job/queue/host/load/user/utilization 信息。

```
bsample -h
usage: bsample.py [-h] [-c] [-j] [-m] [-q] [-qH] [-gH] [-Hd] [-Hl] [-Hs] [-u] [-U] [-UD]

options:
  -h, --help            show this help message and exit
  -c, --cleanup         清理过期数据（按 config_lsf.py 的 cleanup_expire_days 配置）
  -j, --job             采集已完成作业信息（bjobs -u all -d -UF）
  -m, --job_mem         采集运行中作业的内存和 idle_factor（bjobs -u all -r -UF）
  -q, --queue           采集队列状态（bqueues）
  -qH, --queue_host_mapping
                        采集队列-主机映射（bqueues -l）
  -gH, --group_host_mapping
                        采集 host group-主机映射（bmgroup -w -r）
  -Hd, --host_dynamic   采集主机动态状态（bhosts，落 host_dynamic.db；-H 为兼容别名）
  -Hl, --host_load      采集主机负载（lsload，落 host_load.db；-l 为兼容别名）
  -Hs, --host_static    采集主机静态规格（lshosts，落 host_static.db）
  -u, --user            采集用户作业统计（bjobs -u all -d -UF）
  -U, --utilization     采集集群利用率 slot/cpu/mem（lsload/bhosts/lshosts）
  -UD, --utilization_day
                        计算并保存日利用率统计（基于 -U 数据）
```

- `--help`: 打印帮助信息。
- `--cleanup`: 清理超出保留天数的数据库数据。保留天数通过 `config_lsf.py` 的 `cleanup_expire_days` 配置，默认 job/job_data 保留 30 天，其余保留 365 天。清理范围包括：job/、user/（删除超龄日期文件）、job_data/（删除过期行，清空文件自动删除）、queue.db / host_dynamic.db / host_load.db / utilization.db / utilization_day.db / queue_host_mapping.db / group_host_mapping.db（删除过期行）。`host_static.db` 不参与清理：它是变更点表，只记录配置变化，行数固定为几百条；按行删除会把某台长期未改配置的主机唯一的生效记录删掉。
- `--job`: 采集已完成作业详情（`bjobs -u all -d -UF`），按完成日期落 `job/<date>.db`。增量写入：已入库的作业直接跳过（重复运行幂等且只写新完成作业，上次漏采的作业照常补齐，自愈性不变）。
- `--job_mem`: 采集运行中作业的 mem 和 idle_factor（`bjobs -u all -r -UF`），落 `job_data/<range>.db`（单表 schema，检测 jobid 复用并清理陈旧数据）。
- `--queue`: 采集队列 TOTAL/NJOBS/PEND/RUN/SUSP/PRIO/STATUS/PJOBS/RSV/NCPUS/MEM（`bqueues -w` + `bhosts` + `lshosts`），落 `queue.db`（含 ALL 汇总行）。`PRIO` 用于解释队列调度顺序，`STATUS` 记录 Open/Closed 等状态变化，`PJOBS` 是排队作业数（区别于总数 `NJOBS`），`RSV` 是被预留的槽位。`NCPUS`/`MEM` 是队列成员主机的物理核数与内存总和（与 SLOTS 同口径累加，供 QUEUES 页 SLOT/MEM 子页展示真实资源量）。`MAX`/`JL/U`/`JL/P`/`JL/H` 不采集：IC1 上 50 个队列里 48 个为 `-`，属配置而非采样状态，需要时查队列配置即可。
- `--queue_host_mapping`: 采集队列-主机映射（`bqueues -l`），落 `queue_host_mapping.db`，仅成员变化时写。
- `--group_host_mapping`: 采集 host group-主机映射（`bmgroup -w -r`），落 `group_host_mapping.db`，仅成员变化时写。
- `--host_dynamic`/`-Hd`（旧写法 `-H` 仍可用）: 采集主机动态状态 STATUS/JL-U/MAX/NJOBS/RUN/SSUSP/USUSP/RSV（`bhosts`），落 `host_dynamic.db`。
- `--host_load`/`-Hl`（旧写法 `-l` 仍可用）: 采集主机负载 ut/r15s/r1m/r15m/pg/ls/it/io/tmp/swp/mem（`lsload`），落 `host_load.db`。`lsload -l` 追加的 license feature 列不采集（`license_sample` 已覆盖，且列数随启用工具增减，会让表结构不稳定）。
- `--host_static`: 采集主机静态规格 type/model/cpuf/ncpus/maxmem/maxswp/server/resources（`lshosts`），落 `host_static.db`，仅规格变化时写（变更点表）。
- `--user`: 采集用户作业统计（`bjobs -u all -d -UF`），按完成日期落 `user/<date>.db`，每用户一张表。增量写入（同 `--job` 模式）。`-j` 与 `-u` 同给时共享一次 bjobs 扫描（单进程双写，比分开跑省约一半扫描+解析成本），单独指定时各自独立执行。
- `--utilization`: 采集集群 slot/cpu/mem 利用率（`lsload`/`bhosts`/`lshosts`），落 `utilization.db`。除百分比 `slot`/`cpu`/`mem` 外，还保存推导它们的原始量 `slot_max`（总槽位）、`slot_used`（已用槽位）、`maxmem_mb`（总内存 MB）、`mem_used_mb`（已用内存 MB）——只存百分比会丢掉分母，"用了 80%" 将无法还原成 "512 GB 用了 410 GB"，且今后调整算法无法回算历史。
- `--utilization_day`: 基于当日 utilization 数据计算日均利用率，落 `utilization_day.db`。与明细库同步保存日均绝对量 `slot_max_avg`/`slot_used_avg`/`maxmem_mb`/`mem_used_mb`，日级报表因此也能看绝对值而非只有百分比。

手工采样示例，采集作业内存用量：

```bash
bin/bsample -m
[2026-11-16 14:34:51] >>> Sampling job mem/idle_factor info ...
[2026-11-16 14:34:51]     * bjobs -u all -r -UF (running jobs: memory/idle scan)
[2026-11-16 14:35:10]     Done (job_mem: 13996 jobs, bjobs 1.9s, db_write 17.4s).
```

#### 4.1.2 license_sample 帮助信息

license_sample 用于采集 EDA License 的 usage 与 utilization 信息，数据落 `<license db_path>/license_server/<server>/<vendor>/`（`config_license.db_path` 为空时回退到 `<config.db_path>/license/license_server/...`）。license server 列表按 `config/license/LM_LICENSE_FILE_<CLUSTER>` → `config/license/LM_LICENSE_FILE` → shell 环境变量 的顺序获取；`config_license_<CLUSTER>.py` 中的 `db_path`、`lmstat_path`、`lmstat_bsub_command`、`cleanup_expire_days` 也会按当前集群生效。

```
license_sample -h
usage: license_sample.py [-h] [-c] [-u] [-U]

options:
  -h, --help            show this help message and exit
  -c, --cleanup         清理过期数据（按 config_license.py 的 cleanup_expire_days 配置）
  -u, --usage           采集 feature 使用快照（lmstat -a -i）：谁在用、用了多少
  -U, --utilization     采集 feature 利用率统计（基于历史数据计算）
```

- `--help`: 打印帮助信息。
- `--cleanup`: 清理超出保留天数的数据库数据，保留天数通过 `config_license.py` 的 `cleanup_expire_days` 配置（安装配置默认 usage/utilization/utilization_day 均为 365 天；代码回退默认 usage/utilization 为 90 天、utilization_day 为 365 天）。
- `--usage`: 采集 license feature 的占用详情（`lmstat -a -i`），按 server/vendor 落 `usage.db`。lmstat 调用方式由 `config_license.py` 的 `lmstat_path` 与 `lmstat_bsub_command` 决定（login server 常禁直跑，需经 `bsub` 提交）。
- `--utilization`: 采集 license 利用率，落 `utilization.db`，并据此计算日均利用率落 `utilization_day.db`。

手工采样示例：

```bash
bin/license_sample -u
[2026-11-16 14:53:52] >>> Sampling usage info ...
[2026-11-16 14:53:52]     * lmstat -a -i (62 servers / 3846 features)
[2026-11-16 14:55:39]     Done (usage: 3846 features, 106.4s).
```

#### 4.1.3 自动采样（定时）

首先，建议LSF的CLEAN_PERIOD参数至少设置为86400（一天），默认值一般为3600（一小时），这个值过小的话容易导致部分采样中出现数据缺失。

我们推荐用crontab来自动定时采样，其它采样建议5~10分钟一次。`bsample -j`（已完成作业）每次都会扫描 CLEAN_PERIOD 窗口内的全部完成作业（增量写入：已入库的作业跳过，只写新完成的），成本随频率线性增长，因此不必均匀加密：建议白天 08:10/12:10/16:10/20:10 各一次（4 次/天），以便在 scratch 日志被清理前采到；夜间无人清理，20:10→次日 08:10 的 12h 空窗是安全的。作业量小的集群维持 2 次/天也可。用户统计用 `bsample -u`，与 `-j` 同给时共享一次扫描（推荐 `bsample -j -u` 合并排一条 cron），单独执行也支持。下面是一个示例。（crontab -e）

bsample -c / license_sample -c 则用于自动清理database中的旧数据，以防止数据库尺寸过大。

```bash
SHELL=/bin/bash
PATH=/usr/local/bin:/bin:/usr/bin:/usr/local/sbin:/usr/sbin:/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin
LSF_SERVERDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/etc
LSF_LIBDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/lib
LSF_BINDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin
LSF_ENVDIR=/ic/software/tools/lsf/conf
LSF_TOP=/ic/software/tools/lsf

# For lsfMonitor (LSF)
# 清理：放在非 5/10/30 分钟边界，避免与采样写同一个库
7 3 * * * /ic/software/cad_tools/it/lsfMonitor/bin/bsample -c
# 作业与用户合并为一次扫描
10 8,12,16,20 * * * /ic/software/cad_tools/it/lsfMonitor/bin/bsample -j -u
*/5 * * * * /ic/software/cad_tools/it/lsfMonitor/bin/bsample -m -q -Hd -Hl
*/30 * * * * /ic/software/cad_tools/it/lsfMonitor/bin/bsample -qH -gH -Hs
*/10 * * * * /ic/software/cad_tools/it/lsfMonitor/bin/bsample -U
# 日均：避开 -U 的 10 分钟边界
47 23 * * * /ic/software/cad_tools/it/lsfMonitor/bin/bsample -UD

# For lsfMonitor (License)
# 清理：放在非 30 分钟边界
17 3 * * * /ic/software/cad_tools/it/lsfMonitor/bin/license_sample -c
*/30 * * * * /ic/software/cad_tools/it/lsfMonitor/bin/license_sample -u -U
```

**定时任务禁止事项（避免采样撞车）：**

- 任何 `-c`（清理）不得与任何采样项落在同一分钟；清理会 DELETE/VACUUM 采样正在写的库。
- `-U` 与 `-UD` 不得同分钟或相邻过近；`-UD` 建议放在 `:47` 这类非 10 分钟边界。
- 同一个数据库同一时刻只允许一个写者；不要为了"补数据"把多个会写同一库的任务叠在同一分钟。
- 单次采样可能超过调度间隔时，应拉长间隔或减少采样项，而不是叠加任务。

请注意，crontab中默认是没有任何环境的，所以需要在crontab中设置好PATH及LSF_*等变量，否则bsample中引用的bjobs等工具无法生效。这些变量可以通过如下方式获取。

```bash
echo $PATH
env | grep "LSF_"
```

#### 4.1.4 数据库

lsfMonitor 的采样与运行数据统一存放在 `config.py` 的 `db_path` 下（默认 `<install>/db/`），按子系统分子目录组织。目录树如下：

```bash
ls -p db/
ai/  license/  log/  lsf/  run/
```

各子目录职责：

| 子目录 | 来源 | 说明 |
|--------|------|------|
| `lsf/` | bsample | LSF 集群采样数据，按 cluster 分子目录 |
| `license/` | license_sample | EDA License 采样数据，按 server/vendor 分子目录 |
| `log/` | bmonitor/license_monitor 启动 | GUI 启动日志（log.db）+ db 健康事件日志 |
| `run/` | RUN panel | 跨主机命令执行历史 |
| `ai/` | ANALYZE | AI 体检报告 |

##### LSF 采样数据（`db/lsf/`）

lsfMonitor 支持多 LSF/Openlava/Volclava clusters，会根据 cluster 来存放数据，所以有可能在 `db/lsf/` 下看到多个 cluster 的采样数据目录。

测试环境的 cluster 信息为"IC1_CLUSTER"。

```bash
lsid
...
My cluster name is IC1_CLUSTER
My master name is ic-lsf-main-m1
```

所以采样目录为同名目录。

```bash
ls db/lsf/
IC1_CLUSTER
```

采样目录下的数据如下。

```bash
ls -p db/lsf/IC1_CLUSTER/
group_host_mapping.db  host_dynamic.db  host_load.db  host_static.db  job/  job_data/  queue.db  queue_host_mapping.db  user/  utilization.db  utilization_day.db
```

- `host_dynamic.db`：记录主机动态状态 STATUS/JL-U/MAX/NJOBS/RUN/SSUSP/USUSP/RSV，表名 `host_<host>`，由 `bsample -Hd` 生成。
- `job/<date>.db`：记录已完成作业详情（单表 `job`，作业 id 为主键），由 `bsample -j` 按完成日期生成。
- `job_data/<min>_<max>.db`：记录运行中作业的 mem/idle_factor 时序（单表 `job_data`，主键 job_id+sample_second，按 10 万 jobid 分档 `range_size=100000`），由 `bsample -m` 生成。读取方（GUI/bmonitor_cli）按 10 万档优先、100 万档回退的双档查找兼容历史数据。
- `host_load.db`：记录主机负载 ut/r15s/r1m/r15m/pg/ls/it/io/tmp/swp/mem，表名 `load_<host>`，由 `bsample -Hl` 生成。
- `host_static.db`：记录主机静态规格，单表 `host_config`，主键 `(host, sample_second)`，由 `bsample -Hs` 生成。这是变更点表：某主机仅在其规格变化时追加一行，所以查询"某时刻生效的配置"要取 `sample_second <= T` 的最新一行。这样主机改名不改（如加内存）后，历史容量曲线仍然反映当时的真实规格。

> **升级自动迁移**：旧版本的 `host.db` / `load.db` 会在首次执行 `bsample -Hd` / `-Hl` 时被自动迁移为新库：程序把旧库复制到本地临时目录（默认 `/tmp`，可用环境变量 `LSFMONITOR_SCRATCH_DIR` 指定）内置新列顺序重建，再写回 `<cluster>/`，最后把旧库改名为 `host.db.<YYYYmmdd>` / `load.db.<YYYYmmdd>` 留存。`-Hd` 只迁移 host.db、`-Hl` 只迁移 load.db，两者互不依赖。生产级大库（数 GB、上千张分表）单个库约 1~2 分钟完成；迁移持有文件锁，大库迁移超过 cron 间隔时下一次采样会等待而非重复迁移。迁移只发生一次，之后正常采样在数秒内完成。
>
> **加列迁移（queue.db / utilization.db / utilization_day.db）**：本次扩容给这些库的每张分表**追加**新列，属于同文件加列，不改文件名，因此不是上面的"重建+改名"式迁移，而是就地 `ALTER TABLE ADD COLUMN`（SQLite 元数据操作，不重写数据，库文件尺寸基本不变）。迁移在**各自采样进程内**执行（`-q` 迁 queue.db、`-U` 迁 utilization.db、`-UD` 迁 utilization_day.db），各库并行、互不干扰。表数决定耗时：IC1 实测 queue.db（92 表）约 7 秒、utilization.db（1436 表）约 170 秒、utilization_day.db（1030 表）约 86 秒，均为一万次左右的 ALTER 累积；一次性开销，且远小于 8 小时的采样间隔。迁移完成后程序在库内写入 `PRAGMA user_version` 标记，此后每次采样只读一个版本号即跳过（IC1 实测三库合计约 0.36 秒），不再重复遍历表结构。历史行保留，新列在旧数据上为空值。
- `queue.db`：记录队列 TOTAL/NJOBS/PEND/RUN/SUSP/PRIO/STATUS/PJOBS/RSV/NCPUS/MEM，表名 `queue_<queue>`（含 `queue_ALL` 汇总行），由 `bsample -q` 生成。
- `queue_host_mapping.db`：记录队列-主机映射，表名 `queue_<queue>`，仅成员变化时写，由 `bsample -qH` 生成。
- `group_host_mapping.db`：记录 host group-主机映射，表名 `group_<group>`，仅成员变化时写，由 `bsample -gH` 生成，供 UTILIZATION 页按 Group 维度统计。
- `user/<date>.db`：记录用户作业关键信息，表名 `user_<user>`，由 `bsample -u` 按完成日期生成。
- `utilization.db`：记录主机 slot/cpu/mem 利用率，表名 `utilization_<host>`，由 `bsample -U` 生成。
- `utilization_day.db`：记录主机日均利用率，表名 `utilization_<host>`，由 `bsample -UD` 生成。

##### License 采样数据（`db/license/`）

License 数据按 license server → vendor daemon 两层目录组织，不按 cluster 分（license 是全局的）：

```bash
ls db/license/license_server/
15281@ic-lic1  1717@ic-lic3  2100@ic-lic11  ...

ls db/license/license_server/1717@ic-lic3/
mgcld  saltd  ...

ls db/license/license_server/1717@ic-lic3/mgcld/
usage.db  utilization.db  utilization_day.db
```

- `usage.db`：记录 license feature 占用详情（每个 feature 一张表），由 `license_sample -u` 生成。
- `utilization.db`：记录 feature 利用率，由 `license_sample -U` 生成。
- `utilization_day.db`：记录 feature 日均利用率，由 `license_sample -U` 生成。

##### 运行日志（`db/log/`）

- `log.db`：GUI 启动日志，按用户分表（`app_log_<user>`），由 bmonitor/license_monitor 启动时写入。
- `malformed_event.log`：db 健康事件日志（JSONL，每行一个事件），记录采样时检测到的 db 损坏/恢复/清理动作，便于事后追溯。事件类型含 `quick_check_fail`、`archive_rebuild`、`recover_ok`、`suspect_cleanup`。

##### RUN 命令历史（`db/run/`）

- `run_log.db`：跨主机命令执行历史，按用户分表，由 RUN panel 执行命令时写入，可在 RUN-LOG 子页检索。
- `<user>/`：每个用户的命令明细日志目录（`.log` 文件）。

##### AI 数据（`db/ai/`）

- `ai_report/`：AI 体检报告（HTML），按生成者隔离：`ai_report/<owner>/<kind>/`，`<owner>` 为发起分析的用户、`<kind>` ∈ `cluster/`、`user/`、`job/`、`queue/`，仅由 ANALYZE 子页生成。目录 0700、文件 0600，其他用户不可读。

### 4.2 数据展示 bmonitor

#### 4.2.1 工具载入

lsfMonitor的核心工具叫做bmonitor，是一个图形界面工具，其载入方式有多种。

- 引用bmonitor绝对路径。
- 将bmonitor的路径加入到环境变量PATH中，直接执行bmonitor即可。
- 采用modules管理和加载环境，直接执行bmonitor即可。
- 将bmonitor link到LSF的bsub脚本路径中，直接执行bmonitor即可。

推荐最后一种方式，下面是具体效果。

```bash
which bmonitor
/ic/software/tools/lsf/10.1/linux2.6-glibc2.3-x86_64/bin/bmonitor
```

其启动效果如下所示。

```
bmonitor
[2026-11-05 21:50:17] Building LSF panel ...
[2026-12-01 21:50:17] lsfMonitor Version: V3.2 (2026.12)
[2026-11-05 21:50:17]
[2026-11-05 21:50:17] Checking cluster information ...
[2026-11-05 21:50:17] LSF (10.1.0.12)
[2026-11-05 21:50:17] My cluster name is "IC1_CLUSTER"
[2026-11-05 21:50:17] My master  name is "ic-lsf-main-m1"
[2026-11-05 21:50:17]
[2026-11-05 21:50:18] lsfMonitor is ready.
[2026-11-05 21:50:18]
[2026-11-05 21:50:18] Building LICENSE panel ...
[2026-11-05 21:50:18] Check admin permission
[2026-11-05 21:50:18] Building RUN panel ...
[2026-11-05 21:50:18] Building AI panel ...
[2026-11-05 21:50:19] Loading AI skills ...
```

> 启动时 4 个 panel 依次实例化，但 LSF panel 只构建首个可见内层 tab，其余内层 tab 在首次点击时才构建并拉取数据。

启动时 4 个 panel 都会实例化；LSF/LICENSE 的内层 tab 在首次点击时才构建并拉取数据，RUN 会在启动后立即刷新主机列表，AI 会在启动时加载 skills。因此启动不是“完全不查任何数据”，但业务查询（作业/队列/主机/license）确实要等切页才发生。我们可以看到当前集群的基本信息，以及图形界面启动过程中各 panel 的构建过程。

**license_monitor 命令**：除 `bmonitor` 外，安装目录还提供 `license_monitor` 命令，它是一个薄包装，内部注入 `--panel=license` 后调用同一个 `main_window`，等价于 `bmonitor --panel license`。因此 `license_monitor` 启动的也是完整的 lsfMonitor（四个 panel 都可用），只是默认聚焦到 LICENSE panel，方便主要关心 license 的用户。它的参数与 `bmonitor` 一致（见 4.2.2），例如 `license_monitor -f calibre` 会聚焦 LICENSE-FEATURE 页并过滤指定 feature。

#### 4.2.2 帮助信息

直接执行bmonitor会启动图形界面。

执行"bmonitor -h"则可以查看bmonitor的帮助信息，bmonitor的参数主要用于初始化部分信息，不过这些参数一般也可以在bmonitor启动后设置。

```
bmonitor -h
usage: bmonitor.py [-h] [-p PANEL] [-t TAB] [-j JOBID]
                    [-u USER [USER ...]] [-H HOST [HOST ...]] [-f FEATURE [FEATURE ...]] [-d]

options:
  -h, --help            show this help message and exit
  -p PANEL, --panel PANEL
                        指定启动面板：lsf/license/run/ai。不指定时自动推断；非法值回退 lsf。
  -t TAB, --tab TAB      指定启动子页名称（如 JOB/JOBS/HOSTS/LOAD/FEATURE/USAGE 等）。不指定时自动推断。
  -j JOBID, --jobid JOBID
                        LSF 作业 ID（支持 123[5] 数组元素）。自动切到 LSF JOB 页并查询。
  -u USER [USER ...], --user USER [USER ...]
                        用户名，空格分隔可多个。自动切到 LSF JOBS 页并加载，同时填充 USERS 和 LICENSE-USAGE 页。
  -H HOST [HOST ...], --host HOST [HOST ...]
                        主机名，空格分隔可多个。HOSTS 页全部填入；LOAD 页仅取第一个（LOAD 只支持单 host，多值时打印 warning）。
  -f FEATURE [FEATURE ...], --feature FEATURE [FEATURE ...]
                        License feature 名称，空格分隔可多个。自动切到 LICENSE FEATURE 页并过滤，同时填充 EXPIRES/USAGE/CURVE 页。
  -d, --dark_mode        暗黑模式。
```

- `--help`: 打印帮助信息。
- `--panel`: 指定启动时聚焦的外层 panel（lsf/license/run/ai），不指定时根据其它参数自动推断，默认 lsf；非法值会打印 warning 并回退 lsf。
- `--tab`: 指定聚焦 panel 内的内层 tab 名称，会将 bmonitor 打开到指定 GUI 页面；不指定且无其它参数时，LSF 面板默认落在 **JOBS** 页。
- `--jobid`: 指定 jobid，自动切到 LSF JOB 页并显示该 job 信息。支持数组元素号 `123[5]`；只给基号 `123` 时 `bjobs -UF` 只返回存活元素行，JOB 页会提示可用元素。其它 panel 仍会实例化并做各自的后台加载（如 AI skills、RUN 主机列表），但不会主动查询 JOB/USERS 等业务数据；LICENSE 的筛选在首次进入 LICENSE 时应用。
- `--user`: 指定用户名（支持空格分隔多个），自动切到 LSF JOBS 页加载这些用户的所有 job，并填充 USERS 页；LICENSE-USAGE 的数据在首次进入 LICENSE 页时填充（不是启动瞬间）。
- `--host`: 指定主机名（支持空格分隔多个），HOSTS 页全部填入；LOAD 页仅取第一个（LOAD 只支持单 host，多值时终端打印 warning 提示其余被忽略）。
- `--feature`: 指定 license feature（支持空格分隔多个），自动切到 LICENSE-FEATURE 页并过滤；EXPIRES/USAGE/CURVE 在首次进入 LICENSE 页并完成加载后填充。
- `--dark_mode`: 启用暗黑主题模式。

`--panel` 和 `--tab` 未指定时会按 `-j/-u/-H/-f` 自动推断：给 `-j` 推断 lsf/JOB，给 `-u` 推断 lsf/JOBS，给 `-H` 推断 lsf/LOAD，给 `-f` 推断 license/FEATURE。在 LICENSE panel 内，`-f` 与 `-u` 同时给出时最终进入 LICENSE-FEATURE 页（`-u` 仍会填充 USAGE 页的数据）；优先级：显式 `--tab` > `-f` → FEATURE > 单个 `-u` → USAGE > 默认 FEATURE。两者也可手动指定覆盖推断，例如：

```bash
bmonitor --panel lsf --tab HOSTS
bmonitor --panel license --tab CURVE --feature calibre   # CURVE 仅管理员可见；非管理员该子页不存在，--tab 会被忽略
bmonitor -u alice bob                       # 多用户（LICENSE-USAGE 在首次进入 LICENSE 页时填充）
bmonitor -f VCS Verdi                       # 多 feature
bmonitor -H h1 h2 h3                        # HOSTS 全填入；LOAD 仅取 h1（多值时 warning）
bmonitor --panel lsf --tab HOSTS -H h1 h2 h3
license_monitor -f calibre        # 等价于 bmonitor --panel license -f calibre
```

#### 4.2.3 菜单栏

bmonitor菜单栏包含File，Setup，Function，Help四部分。

- **File**：包含Export * table功能和Exit功能。
- **Setup**：包含"Enable LSF queue detail"、"Enable LSF utilization detail"两个复选框；管理员另有"Enable License utilization detail"。
- **Function**：包含"Usage dashboard"，弹窗展示 lsfMonitor 使用情况：顶部一行 KPI 卡片（累计启动次数、用户总数、近 7 天/近 30 天活跃用户数、采样器异常数），以及三张数据表——按用户与按工具的启动分布（来自 db/log/log.db，默认按 Total 降序）和 LSF 与 License 采样器新鲜度（最后采样时间与距今小时数，超 24 小时标红，最不新鲜的排最前）。三张表均支持点击列标题排序（数字列按数值比较），再次点击切换升/降序。管理员由 config.py 的 `administrators` 指定（默认 "root"，与 config_license.py 的 `license_administrators` 相互独立）；非管理员该菜单项灰显不可点击。
- **Help**：包含"Version"和"About lsfMonitor"两个信息项。

> 原 Function 菜单项 "Analyze job with AI" 已移除，作业分析入口为 JOB 页 Analyze 按钮与 JOBS 页 Status 列。

表格通用操作（适用于所有页面的数据表格）：

- 点击任意列标题，可以按该列排序（再次点击切换升序/降序）。
- 列宽可以用鼠标拖拽调整；各列设有最小宽度下限，列标题不会被截断。
- 手动调整后的列宽在刷新或重新查询后保持不变，不会被重置。
- 右键表格任意位置，选择 "Reset column widths" 可以一键恢复默认列宽。
- 数据加载/刷新期间排序暂时关闭，加载完成后恢复，保证各列数据不会错位。

#### 4.2.4 LSF - JOB页

JOB页主要用于查看指定job的详细信息，以及job内存用量和idle_factor（cputime/runtime）的历史曲线。

在Job框输入jobid，点击Check按钮，可以查看指定job的详细信息（来源于bjobs -UF \<JOBID\>），以及job的内存用量曲线和idle_factor曲线。

![JOB tab](images/LSF_JOB.jpg)

右边栏的曲线区域可在memory和idle_factor两种视图间切换：

- memory视图，显示job生命周期内的内存用量曲线。
- idle_factor视图，显示job生命周期内的idle_factor（cputime/runtime）曲线，用于判断job是否充分利用了CPU。

说明：

- 右边栏显示job生命周期内的memory用量曲线和idle_factor曲线，如未显示，可能是没有启动周期性的采样（bsample -m），或者采样了但是job的runtime太短未采到。
- 下侧显示job的详细信息。（通过bjobs -UF \<jobid\>获取）
- 点击"Kill"按钮，在有权限的情况下会kill掉当前job。
- 点击"Analyze"按钮，会跳转到 AI 页的 ANALYZE-JOB 子页，自动填入当前 jobid 并生成深度分析报告（覆盖 PEND/SLOW/FAIL 等全部状态）。JOBS 页点击 Status 列效果相同。
- 在有job信息的情况下，在Host框中敲击回车，会跳转到LOAD页，并显示第一台server的负载变化情况。

#### 4.2.5 LSF - JOBS页

JOBS页主要用于批量查看jobs的关键信息。

说明：

- 点击任意列标题，可以排序列内容。
- 顶部提供 Status / Queue / Group 三个下拉复选框以及 Host / User 输入框，可组合使用，取交集显示。
- 如果job Rusage没有设，或者Rusage小于Mem（job的实际内存用量）的值，Mem 值文字会变红。
- 点击Job列内容，可以直接跳转到JOB页，并展示job的信息。（粗体字均可点击跳转，后同）
- 点击Host列内容，可以跳转到HOSTS页，展示指定host的信息。多机作业会传入所有执行主机。
- 点击Status列内容，跳转到 AI → ANALYZE → JOB，自动填入该 jobid 并生成深度分析报告；PEND/SLOW/FAIL 等状态会在报告中给出分级问题、根因与处理建议（原 "Check Issue Reason" 弹窗已移除）。
- User输入框支持多输入（空格分隔多个用户），每个值精确匹配优先，无精确命中时模糊匹配。多个精确用户名时按各用户分别查询后合并，速度较快；模糊关键词则会取全部作业过滤，速度较慢。
- Host输入框支持多输入（空格分隔多个主机），每个值精确匹配优先，无精确命中时模糊匹配（如输入 n249 匹配所有 n249-* 主机）。
- 如果是自己的job，点击（右键）Rusage列内容，可以调出Modify Rusage Mem功能，可以在此修正自己RUN状态job的内存预设值。新值不能超过作业所在主机的物理最大内存（Max Mem），超过会被拒绝；若新值 > 当前 rusage + 主机当前可分配内存（saMem），会弹窗提醒"超出当前空闲资源，需待主机释放内存后才能完全生效"，确认后仍可设置。多机作业按第一台执行主机计算上限。

#### 4.2.6 LSF - HOSTS页

HOSTS页主要用于查看hosts的静态和动态信息。

说明：

- 点击任意列标题，可以排序列内容。
- Queue列展示host所属的queue（一个host可属于多个queue，以空格分隔）；Group列展示host所属的host group（来自`bmgroup`配置，同样可能为多个）。二者是不同维度，一个queue可能由一个或多个host group构成，一个host group也可能跨越多个queue。
- 顶部筛选区在Queue下拉复选框之后提供了Group下拉复选框，可按host group维度筛选机器；同时选择Queue和Group时取两者交集（即只显示既属于选中queue、又属于选中group的host）。
- Host文本框支持多输入（空格分隔多个主机），每个值精确匹配优先，无精确命中时模糊匹配（子串，大小写不敏感）。注意：本页Host过滤不再支持正则表达式。
- 如果host的Status异常（unavail/unreach/closed_LIM），Status 状态文字会变红。
- Ut使用率分三档：<70% 默认色，70%~90% 标琥珀色（接近饱和），≥90% 标红（基本打满），与 R1m 的三档策略一致。
- 如果host的saMem不足MaxMem的10%，saMem 值文字会变红；aMem 采用同样的 <10% MaxMem 判据。
- 如果host的tmp可用量变为0，Tmp 值文字会变红。
- R1m是1分钟CPU运行队列长度（`lsload`），以本机核数（`lshosts ncpus`）为分母分两档：≥70%标琥珀色（接近饱和），≥90%标红（基本占满）。用核数而非MAX槽位作分母：槽位可能超过物理核数（如162槽位/90核），会让明显饱和的主机显示不足。
- Pg是换页速率（`lsload`），持续大于0即在换页（内存压力警告，标琥珀色），≥10为重度换页（标红）。
- "aMem"是系统实际可用内存（`lsload` 的 mem 列，等价于 `free -g` 的 available），反映真实剩余内存和 OOM 风险。
- "saMem"是指scheduling available memory，即调度器所判断的可用内存，是物理可用内存减去rusage_mem之后的内存值。
- "MaxSwp"是物理swap上限（`lshosts maxswp`），"Tmp"是/tmp可用量（`lsload`）。
- "MaxMem"是物理内存上限，saMem（调度可用内存）恒不超过 MaxMem。
- 左击Host列内容，可以跳转到LOAD页，展示指定host的ut/r1m/mem/pg历史曲线。
- 右击Host列内容，会弹出"Open"和"Close"两个选项（菜单对所有用户显示），分别执行 `badmin hopen` / `badmin hclose`；是否生效由 LSF 的 hopen/hclose 权限决定（通常需要 LSF 管理员权限）。
- 点击Njobs列内容，可以跳转到JOBS页，展示指定host上所有的RUN jobs。

#### 4.2.7 LSF - LOAD页

LOAD页主要用于查看host的ut、1分钟负载r1m、可用内存mem、换页速率pg负载信息。

![LOAD tab](images/LSF_LOAD.jpg)

说明：

Host文本框**只接受完整主机名**（本页不调用 bhosts，不做模糊/前缀匹配；输入部分主机名会查不到 `load_<host>` 表而显示为空），可以从 HOSTS 页面点击 hostname 跳转过来。本页 Host 输入框仅支持单个主机。

- 四张图两两并排：上排 ut（CPU 利用率）与 r1m（1 分钟运行队列长度），下排 mem（可用内存）与 pg（换页速率）。每条曲线单独一张图，避免不同量纲互相压缩。
- 初始未加载数据时，四张图各自显示带标题和坐标轴的空图（标题标注 "no host selected"），四个图位一眼可辨；Host 输入框内有操作提示。点 "Check" 或从 HOSTS 页跳转后即被真实曲线覆盖。

#### 4.2.8 LSF - USERS页

USERS页主要用于查看用户job相关的统计信息。

说明：

- 点击任意列标题，可以排序列内容。
- User输入框支持多输入（空格分隔多个用户），每个值精确匹配优先，无精确命中时模糊匹配。
- Job_Num是在指定时间段内用户所有DONE/EXIT任务的总量。
- Pass_Rate是在指定时间段内用户 DONE任务数量/Job_Num数量 的比值。
- Total_Mem_Waste是在指定时间段内 Total_Rusage_Mem - Total_Max_Mem的值，标识用户申请了但未使用而造成的内存浪费的量。

#### 4.2.9 LSF - QUEUES页

QUEUES页主要用于查看所有queue的实时和历史信息，默认统计周期为最近一月。

选中 Setup -> Enable LSF queue detail 后，页面的**默认日期范围**变为最近一周（采样粒度的曲线点更密、更细），取消勾选则回到最近一月。这个开关只改变页面默认的起止日期，**不改变采样频率，也不改变 `queue.db` 的保留期**（保留期由 `config_lsf.py` 的 `cleanup_expire_days` 控制）。

说明：

- 表格列为 QUEUE / SLOTS / NCPUS / RUN / PEND / MEM(TB)。SLOTS 是调度器的虚拟槽位数（一个 `bsub -n 32` 计 32 个槽位）；NCPUS 是该 queue 成员主机的物理核数之和（`lshosts`），MEM(TB) 是成员主机物理内存之和（TB）；RUN / PEND 是任务数。
- 如果queue中PEND的job数目不为0，数字会被标琥珀色（与 SLOT 子页的 PEND 曲线同色）。
- 点击QUEUE列内容，可以展示对应queue的详细信息和曲线。曲线区有 SLOT 与 MEM 两个子页：SLOT 页展示 SLOTS/RUN/PEND（虚拟计数）及 NCPUS 参考线，图例顺序与表格列一致（SLOTS/NCPUS/RUN/PEND）；MEM 页展示成员主机物理内存总量（TB）。
- 点击PEND列内容，可以跳转到JOBS页，展示指定queue上所有的PEND jobs。（点击RUN列数字亦然）
- 在Queue下拉菜单中选择多个queue，点击Check按钮，可以把多个queues的SLOTS/PEND/RUN信息累加展示。（对于共享队列，累加的SLOTS不具备参考意义）

#### 4.2.10 LSF - UTILIZATION页

UTILIZATION页主要用来查看slot/cpu/memory等资源的使用率统计信息，默认统计当前Cluster中的所有queues，默认统计周期为最近一月。

选中 Setup -> Enable LSF utilization detail 后，页面的**默认日期范围**变为最近一周，取消勾选则回到最近一月。与 QUEUES 页同理，该开关只改变默认起止日期，不影响采样频率与数据保留期。

说明：

- 页面提供 Queue 和 Group 两个下拉复选框，二者互斥，按以下规则决定生效维度：
  - 两者均为 "ALL"（或均未选）时，默认按 Queue 维度展示全部。
  - 选中其中一者的非 ALL 项时，另一者会被自动置回 "ALL"，按所选项的维度统计。
  - 将其中一者完全取消选择（连 ALL 也取消，即空选）时，视为把维度交给另一者：例如 Queue 空选而 Group 停在 ALL 时，自动按 Group 维度展示全部 host group，无需逐个勾选。
  - 两者都选了具体项时，后选择的那个生效，另一者自动置回 "ALL"。
- 切换 Cluster 选择时：Queue 自动切换为新选中 Cluster 的队列（联动），Group 默认保持 "ALL"（不随 Cluster 联动勾选，留给用户按需手动选择 Group 维度）。

- Group 维度的成员关系取自历史采样库 `group_host_mapping.db`（由 `bsample -gH` 生成），与 Queue 维度一样可追溯成员的历史变更；库缺失时临时回退到当前 `bmgroup` 快照。
- 点击任意列标题，可以排序列内容。
- 点击首列（Queue 或 Group）的内容，可以展示其 slot/cpu/mem 使用率的变化曲线。
- 表格与曲线使用同一组时间序列、同一口径（`sum(成员利用率)/len(成员数)`）。队列/组成员发生增减时，历史成员映射与当前成员可能不同，早期时间段与近期时间段的统计值因此可能略有差异，这是正常的。

#### 4.2.11 LICENSE panel 概述

LICENSE panel 用于查看 EDA license 的使用情况，含 SERVER / FEATURE / EXPIRES / USAGE / CURVE / UTILIZATION 六个子页，下面分节说明。

启动lsfMonitor前，需要配置 license server 来源。平台文件每行一个 `port@server`；可运行 `tools/gen_LM_LICENSE_FILE` 从 module 配置自动生成。

不同集群的 license server 可能不同，可按集群提供 `config/license/LM_LICENSE_FILE_<CLUSTER>`（集群名由 `lsid` 识别，如 `LM_LICENSE_FILE_IC1_CLUSTER`）。查找顺序为：`LM_LICENSE_FILE_<CLUSTER>` → `LM_LICENSE_FILE` → shell 环境变量；前一个文件无有效 server 行（空文件/仅注释）时自动回退到后一个。

**生效范围（有意策略）**：管理员（`config/config_license.py` 的 `license_administrators` 列表，或设为 `ALL`）关注全局 license server，LICENSE panel 会使用上述平台文件覆盖 `LM_LICENSE_FILE` 环境变量；普通用户不使用平台文件，只使用自己 shell 中的 `LM_LICENSE_FILE`，即各自关心的 license server。采样器 `license_sample` 与 CLI `bmonitor_cli license*` 属于采集/查询侧，始终按上述平台文件规则执行，不受管理员限制。

LICENSE 页没有定时自动刷新：手动 Check/筛选时若距上次拉取不足 **300 秒**则复用缓存，超过才重新调用 lmstat（默认 300 秒可用 `config_license.py` 的 `fresh_interval` 覆盖，设 `0` 每次实时拉取）。所有子页均支持点击列标题排序；其中 CURVE / UTILIZATION 两个子页仅对 `config/config_license.py` 中 `license_administrators` 列表中的用户可见（`license_administrators` 为 `"ALL"` 时所有人可见），普通用户不可见，其余 SERVER / FEATURE / EXPIRES / USAGE 四个子页对所有用户可见。

#### 4.2.12 LICENSE - SERVER页

License server 与 vendor daemon 的状态总览。展示每个 license server 的连通状态、版本及其上各 vendor daemon 的运行状态与版本。

#### 4.2.13 LICENSE - FEATURE页

各 feature 的 issued / in_use 数量。左侧 Feature Information 表格中 "In_Use_License" 列若非零，左击可跳转到 USAGE 页并自动过滤该 feature 的占用详情。支持按 server / vendor 过滤，feature 输入框支持多输入（空格分隔）并补全，精确匹配优先，无精确命中时模糊匹配。

#### 4.2.14 LICENSE - EXPIRES页

License 到期时间一览。右侧 Expires Information 表格中 "Expires" 列的内容：已过期显示为灰色字体；两周内过期显示为红色字体；未过期显示为黑色字体。

![LICENSE EXPIRES tab](images/LICENSE_EXPIRES.jpg)

#### 4.2.15 LICENSE - USAGE页

feature 占用明细：谁、在哪台主机、占用了几个 license。表头为 Server / Vendor / Feature / User / Submit_Host / Execute_Host / Num / Version / Start_Time，可按 feature / user / server / submit_host / execute_host 多维过滤，user 与 feature 输入框均支持多输入（空格分隔）并补全，精确匹配优先，无精确命中时模糊匹配。其中 Start_Time 启动时间在 3 天以前的，日期会标红。

#### 4.2.16 LICENSE - CURVE页（管理员可见）

feature 用量趋势曲线。左侧表格列出 Feature / Vendor / Total / In_Use / Peak，右侧绘制所选 feature 的历史 in_use 曲线，便于发现 license 是否长期被少数人独占或即将耗尽。feature 输入框支持多输入（空格分隔），精确匹配优先，无精确命中时模糊匹配。

![LICENSE CURVE tab](images/LICENSE_CURVE.jpg)

#### 4.2.17 LICENSE - UTILIZATION页（管理员可见）

feature 利用率百分比统计，表头为 Feature / Vendor / Ut(%)，与采样库 `usage.db` / `utilization.db` 对应，支持按 server / vendor / feature 过滤。feature 输入框支持多输入（空格分隔），精确匹配优先，无精确命中时模糊匹配。

#### 4.2.18 RUN - RUN页

在集群主机上批量执行 shell 命令：跨主机并发执行（每主机独立超时），结果按主机流式回填到表格。主机清单来自 LSF bhosts（与 LSF-HOSTS tab 同源），需已配置对该批主机的免密 ssh。

![RUN tab](images/RUN_RUN.jpg)

说明：

- 顶部按 Status/Queue/Group 多选筛选主机（与 LSF-HOSTS tab 的筛选一致），勾选要执行的主机后输入命令并点 Run。
- 选中主机后可只对勾选项执行；Output 列显示每台主机的命令输出，Result 列显示 OK/FAIL/TIMEOUT/UNREACH/NO_PEXPECT（NO_PEXPECT 表示本机未安装 pexpect，无法建立 ssh 会话）。
- 点击任意列标题，可以按列排序执行结果（如按 Result 列快速找出失败主机）。
- "Select" 表达式可按结果过滤显示（如 `'error' in output`、`result == 'FAIL'`、`startswith(host, 'n01')`），匹配行显示并勾选、不匹配行隐藏。表达式为空时显示全部行。
- ssh 基命令、单主机超时、并发上限由 `config_run.py` 的 `default_ssh_command` / `parallel_timeout` / `max_parallel` 控制。
- 每次执行的命令与结果会写入命令历史库（可在 LOG 子页检索）。

#### 4.2.19 RUN - LOG页

检索历史执行命令。左侧表格列出历史记录（Date / User / Login_User / Command / Log），右侧展示选中记录的日志明细。可按用户、日期、关键字检索，支持导出。

![RUN LOG tab](images/RUN_LOG.jpg)

#### 4.2.20 AI - AI页

AI panel 含 AI 与 ANALYZE 两个子页。

**AI 子页**——对话式助手，具备：

- 信息查询（可调用 `run_command`、`query_license_info`、`query_job_history` 等工具，其中 `run_command` 常用来调用 `bmonitor_cli` 获取集群/license 实时与历史数据）
- 状态分析（基于大模型 + 内置 skills；RUN 作业可调用 `trace_process` 查看执行主机上的实时进程树与 STAT）
- 任务执行（仅在本机执行 shell 命令；`ssh`/`scp`/`sftp` 被工具层硬拦截，跨主机操作请使用 RUN panel；危险命令弹窗确认）

![AI tab](images/AI_AI.jpg)

AI 能力主要取决于配置的大模型，但在内置 skills 加持下，相关任务一般都能较好完成。skills 位于安装目录 `skills/`（每个子目录一个技能）：系统提示词只注入各技能的 `name` + `description` 目录，模型判断问题落在某技能领域时调用 `load_skill` 工具读取正文，正文才会进入上下文（渐进式披露）。安装时其尾部会追加本机安装信息块（见 3.2）。

回答过程中的中间展示（多轮工具调用之间流式输出的思考过程）在**最终结果生成后自动清理**，聊天记录只保留最终结果；出错时保留中间过程以便排障。

#### 4.2.21 AI - ANALYZE页

一键式体检报告，无需输入问题，直接采集只读快照生成固定格式、可离线打开的 HTML 报告。**前置条件**：必须先在 `config_ai.py` 配置 `ai_api_base_url` / `ai_api_key` / `ai_model_name`，否则点击四个 Analyze 按钮只会提示 "AI is not configured"，不会生成任何报告（包括程序计算的数据段）。

报告分四类，各自一个子页：

| 报告类型 | 分析对象 | 触发方式 |
|----------|----------|----------|
| cluster | 整个集群（主机/队列/作业/负载） | 点 `Analyze Cluster Status` 按钮 |
| user | 指定用户的所有作业 | 输入用户名后点 `Analyze User Jobs` |
| job | 指定单个作业（深度诊断） | 输入 jobid 后点 `Analyze Specified Job`；也可从 LSF JOB 页 Analyze 按钮或 JOBS Status 列直接跳转并自动分析 |
| queue | 指定队列的负载与资源充裕度 | 输入队列名后点 `Analyze Queue Load` |

job / user / queue 输入框均支持多目标，多个目标用空格、逗号或换行分隔。

每类报告固定三段：

- **数据段**（程序精确计算，不依赖大模型，每次结果一致）：如集群报告的总揽（主机数/总核数/总 slots/总内存/总作业数）、利用率（slot/cpu/mem）、主机状态、队列负载、作业与用户分析。
- **问题段**（大模型分析）：按 严重/中等/轻微 分级，每个问题独立成框，含问题描述、问题分析、问题解决（注明由系统管理员还是用户处理及具体操作）。无问题则显示"未发现明显问题"。
- **分析汇总段**（大模型给出）：总体评估、当前严重问题清单、系统管理员与用户各自的 TODO。

GUI 中生成后会在 ANALYZE 页展示并尝试自动用浏览器打开，同时出现在历史报告列表中（双击可重新打开），支持浅色/暗色模式（跟随系统主题）。报告写入当前用户的私有目录 `ai_report/<owner>/<kind>/`（0700/0600），只有报告生成者本人可见；每个子页的 `清理旧报告` 按钮可按天数批量删除自己的历史报告。

![AI ANALYZE report](images/AI_ANALYZE_CLUSTER.jpg)

### 4.3 命令行查询 bmonitor_cli

`bmonitor_cli` 是面向脚本和 ICMate（AI 助手）的命令行工具，所有命令输出 **JSON**，便于程序解析。与 GUI 工具 `bmonitor` 互补：bmonitor 适合人工交互浏览，bmonitor_cli 适合自动化脚本和 AI 调用。

#### 4.3.1 实时查询

```bash
bmonitor_cli cluster-info                                 # 集群基本信息（lsid）
bmonitor_cli host-groups                                  # host group 列表
bmonitor_cli job <jobid>                                  # 单作业详情（bjobs -UF；数组作业用 123[5]，只给基号返回元素汇总 job/array/member_count/members）
bmonitor_cli job <jobid> --diagnose pend|slow|fail        # 诊断 PEND/SLOW/FAIL
bmonitor_cli job-hist <jobid>                             # 作业历史事件（bhist -l）
bmonitor_cli job-output <jobid>                           # 运行中作业 stdout（bpeek）
bmonitor_cli jobs [--user X] [--status PEND/RUN/SSUSP/USUSP/PSUSP/DONE/EXIT/UNKWN/WAIT/ZOMBI] [--queue X] [--host X] [--limit N]
bmonitor_cli hosts [--status ok/closed_Full/...] [--queue X] [--group X] [--sort-load] [--limit N]
bmonitor_cli host-detail <host>                           # 单机调度负载详情（bhosts -l）
bmonitor_cli queues                                       # 队列状态总览（bqueues -w）
bmonitor_cli queue <name>                                 # 单队列详情（bqueues -l 配置 + 成员主机）
bmonitor_cli users [--sort RUN/NJOBS/PEND]                # 用户级作业计数（busers all）
bmonitor_cli pending-reasons [--top N]                    # 集群级排队原因 Top
bmonitor_cli cluster-summary                              # 集群汇总指标（slot/cpu/mem 利用率 + 作业计数：jobs_* 为作业数，tasks_* 为 bqueues 的 task/slot 数）
bmonitor_cli license [--feature X] [--user X]             # License feature 占用（lmstat）
bmonitor_cli license-expires [--feature X]                # License 到期时间
bmonitor_cli license-usage [--feature X] [--user X]       # License 用户使用详情
```

`jobs --status` 仅接受上述合法值；传入非法值时返回 `{"error": "Invalid status ..."}`。
`job --diagnose` 与 GUI 的 ANALYZE-JOB 报告（JOB 页 Analyze 按钮 / JOBS 页 Status 列）对应：
- `pend`：返回 pending reason + 队列 slot/pend/run 数 + 请求资源，外加规则引擎判断 `findings`（按 `config/lsf/pend.yaml` 匹配的结论，含证据/置信度/建议动作；未匹配时明确返回"未匹配到已知模式"）。只有当命中的规则在 `pend.yaml` 中标注了 `counterfactual: "resources"`（资源类规则，如 `PEND_NO_SUITABLE_HOSTS`、`PEND_HOST_RESOURCE_LIMIT`）时，才额外返回 `counterfactual`（"把 slot/内存降到 X 现在能否立即开始"的逐主机试算；候选主机先按作业 `Specified Hosts` 或队列成员过滤，过滤不到时退回整集群试算并把 `result` 降级为 `maybe` 并注明可能过于乐观；请求含 `select[...]` 等试算未覆盖的约束时同样降级为 `maybe`）。命中 `PEND_NEW_JOB_WAITING` 等非资源类规则时只返回 `findings`，不含 `counterfactual`。规则文件可编辑，人（CLI）与 AI（MCP `job_diagnose`）共用同一套判断
- `slow`：返回 idle_factor + CPU/内存 + 主机负载，外加 `findings`（按 `config/lsf/slow.yaml` 匹配的结论，只用相对阈值——比率/百分比，无环境相关绝对值；未匹配时明确返回"未匹配到已知模式"）
- `fail`：返回 exit_code/term_signal 及其解读（查表 config/lsf/exit_code.yaml、term_signal.yaml），外加 `findings`（按 `config/lsf/fail.yaml` 的跨字段结论：确定性 OOM（exit 137 + 峰值达预留 90%）、系统级 OOM 疑似、超时限、用户终止等，查表译文进入证据链；查表仍是单字段解读的主机制）。未匹配到任何规则时 `findings` 为 `{"matched": false, "finding": null, "note": "未匹配到已知模式…"}`（与 pend/slow 同结构），消费方判断 `findings["matched"]` 即可；仅当 `config/lsf/fail.yaml` 缺失时该键整体不出现，此时仅 exit_code/term_signal 查表译文可用

#### 4.3.2 历史数据查询（db 子命令组）

`db` 子命令组读取 bsample / license_sample 采集的 SQLite 存量数据，用于趋势分析和历史追溯：

```bash
bmonitor_cli host-load <host> [--days N]                # 主机历史负载（顶层命令，读 host_load.db）
bmonitor_cli db clusters                                # 已采样集群及数据日期范围
bmonitor_cli db job <jobid>                             # 历史已完成作业详情（跨 job/<date>.db）
bmonitor_cli db jobs [--user X] [--status EXIT] [--queue X] [--project X] [--host X] [--exit-code N] [--date YYYYMMDD] [--days N] [--limit N]
bmonitor_cli db job-mem <jobid> [--days N]              # 运行中作业内存/idle_factor 时序
bmonitor_cli db user <user> [--date YYYYMMDD] [--days N] [--limit N]
bmonitor_cli db efficiency [--days N] [--user X] [--project X] [--queue X]
                                                          # CPU 效率与内存超配分析
                                                          # （--top N 每榜条数，默认 10；
                                                          #  --low-cpu/--low-mem 低效阈值，默认 0.5；
                                                          #  --max-jobs 单日读取上限，默认 2000000）
bmonitor_cli db wait-time [--days N] [--user X] [--project X] [--queue X] [--top N]
                                                          # 排队时长统计（started_time - submitted_time，
                                                          # 按队列分组，单个慢队列不被平均值淹没）
bmonitor_cli db commands [--days N] [--user X] [--project X] [--queue X] [--top N]
                                                          # 按启动命令聚合（--top 默认 20）
bmonitor_cli db queue <queue> [--days N]                # 队列 NJOBS/PEND/RUN 趋势
bmonitor_cli db queue-hosts <queue> [--days N]          # 队列成员主机变更历史
bmonitor_cli db group-hosts <group> [--days N]          # host group 成员变更历史
bmonitor_cli db host-jobs <host> [--days N]             # 主机作业数趋势
bmonitor_cli db host-util <host> [--days N] [--daily]   # 主机利用率趋势，--daily 取日均
bmonitor_cli db cluster-util [--queue X] [--group X] [--days N] [--daily]
                                                          # 集群/队列/组级利用率趋势（= GUI UTILIZATION
                                                          # 页口径：成员主机均值；--queue/--group 按历史
                                                          # 成员映射聚合，--daily 取日均）
bmonitor_cli db license-servers [--feature X]           # 已采样 license server/vendor/feature
bmonitor_cli db license [--feature X] [--user X]        # 最新 license 快照（issued/in_use/available
                                                          # + 占用者；读最新 utilization/usage 采样，
                                                          # ~1s，比实时 license 命令（lmstat 经 bsub，
                                                          # 15-30s）快一个数量级，数据最多陈旧一个
                                                          # license_sample 采样周期）
bmonitor_cli db license-usage [--feature X] [--user X] [--days N] [--limit N]
bmonitor_cli db license-util [--feature X] [--days N] [--daily]
```

历史命令的 DB 路径：
- LSF：`<config_lsf.db_path or config.db_path/lsf>/<cluster>/`（`config_lsf.db_path` 为空时回退到 `<config.db_path>/lsf`；cluster 由 `lsid` 自动解析），含 job/job_data/user/queue/host/load/utilization 等
- License：`<license db_path>/license_server/`（不分集群；`config_license.db_path` 为空时 `<license db_path>` = `<config.db_path>/license`）

#### 4.3.3 特性说明

- 所有命令只读，不写库；趋势类命令自动降采样至 ≤100 个采样点控制输出体积（`--envelope` 下会通过 `downsampled`/`original_points` 显式标注）
- 所有带 `--days` 的命令（含 `host-load` 与 `db` 趋势类命令），`--days 0` 表示只查今天（趋势类命令从当天 00:00 起查）
- **stdout 只输出 JSON**，`bprint` 的 warning/error 走 stderr，不会污染 JSON 解析
- 无数据/无 DB 时返回 `{"error": "..."}`，不崩溃
- **日库存在但读不了时不会静默当作"那天没有作业"**：`db jobs` / `db efficiency` / `db commands` 会额外输出 `unreadable_dates`（读失败的日期列表，升序）与 `read_failed: true`。脚本/AI 消费方必须检查该字段——`count` 只统计可读日期的行数，有 `read_failed` 时不能把 `count` 当作完整窗口的数据量。触发场景：日库文件损坏、半拷贝、NFS 读中断等
- `--days` 与 `--date` 互斥：`db jobs` / `db user` 同传两者会直接报错退出（此前是静默丢弃 `--days`、只查 `--date` 那一天）
- `db job-mem` 按 jobid 自动定位 `job_data/<head>_<tail>.db`（优先 10 万档 range_size=100000，回退 100 万档兼容历史数据）
- `db jobs` 的 `--user`/`--status`/`--queue`/`--exit-code` 筛选条件下推到 SQL WHERE（参数化）：`--limit N` 时每个日期文件先取 2N 条、合并后最终全局截断为 N 条；`--limit 0`（默认）时每个日期仍有 5000 条安全上限。从最近日期开始取，避免大集群单日数十万作业爆内存且保证最新作业优先返回；`--days 0` 表示只查今天
- **`--user` / `--status` / `--queue` / `--project` 的历史日期查询走 `user/<date>.db` 分区表**（`bsample -u` 写的按用户分表），只取匹配的 job id 再按主键回 `job/<date>.db` 取全列。实测 `db jobs --user <自己> --date <昨天>` 从 330s 降到 1.6s，7 天窗口 10s。以下情况自动回退到 `job` 库全表扫描，结果不变只是变慢：① 查询当天（`-u` 每天 4 次，当天数据滞后）；② `user/<date>.db` 不存在或 mtime 早于 `job/<date>.db`（说明该集群没配 `-u`）；③ 匹配行数超过阈值（大集合下逐个主键回查比全表扫描更慢）；④ 带 `--host` / `--exit-code`（这两个字段 `user` 分表不存）。**配额过滤时回退路径改用 `ORDER BY rowid ASC` 顺序扫描**（不再用会退化到逆序 B-tree 遍历的 `DESC`），消除了原先小选择比过滤 300s+ 的最坏情况
- 上一条依赖 `bsample -u` 与 `-j` 同时配置且 `-u` 不落后：`user` 分表的行数必须不少于 `job` 表（生产库 14 天实测恒成立）。只配 `-j` 不配 `-u` 时功能正常，只是始终走全表扫描
- `--exit-code` 的取值来自 LSF 实际打印的 `Exited with exit code N.`；`Done successfully` 的作业 `exit_code` 落库为空，因此 `--exit-code 0` 当前不会命中成功作业。筛成功作业请用 `--status DONE`
- `db job <jobid>` 按 `job` 列精确匹配：数组作业请传元素号 `123[5]`；传基号 `123` 只匹配字面上的 `job='123'` 行，不会返回 `123[1]` 等元素行
- `db efficiency` / `db wait-time` / `db commands` 三者都基于历史采样库聚合（不是实时数据），`stale` 语义按"实体历史类命令"处理：给出 `collected_at` 但 `stale` 为 `null`，避免把已完成作业的正常滞后误判为陈旧。`collected_at` 取值规则：行内带日期字段的（`db efficiency`/`db wait-time` 的行、`db user`/`db jobs` 等）取行内 `finished_time` / `finished_date` 的最大值；`db commands` 的行是跨日聚合、合并了多天数据且没有任何时间字段，退而取顶层 `date_range` 的最后一天。`date_range` 是实际数据覆盖区间而非请求窗口——窗口内没有 `job/<date>.db` 的日期会被裁掉（全无数据时为 `[]`），因此采样中断时 `collected_at` 反映的是最后一个有数据的日期。`db efficiency` 的 `cpu_efficiency = cpu_time / (processors_requested × 运行时长)`、`mem_used_ratio = max_mem / rusage_mem`，只统计字段确实被采到的作业；`db wait-time` 的排队时长由 `started_time - submitted_time` 得出，时间戳不含年份时按当前年份推断，失效样本直接丢弃
- `db efficiency` / `db wait-time` / `db commands` 的 `--max-jobs N`（默认 2000000）是单日读取的内存安全阀，调低会截取物理顺序的前 N 行，可能让统计失真，除非内存确实吃紧否则不要调
- `db license-usage` 每个 feature 默认最多返回 5000 条安全上限，`--limit N` 时为 2N 条（与 `db jobs` 对齐）
- `db license` 取每个 feature 最新一条 utilization 采样为当前快照（`issued='Uncounted'` 时 `available=null`）；占用者取 usage 表最近一次采样。两者是独立查询，若 `-u`/`-U` 不是同批采样，采样时刻可能不同步。因此占比与占用者名单用它最方便（历史趋势、谁在占），需要确证此刻的精确状态时用实时 `license` 命令
- `db license` / `db license-usage` / `db license-util` 按 vendor 目录分组、8 路并行读，应对数千 feature 的部署规模
- `db license-servers` / `db license-usage` / `db license-util` 的 feature 清单缓存在 `~/.lsfMonitor/cache/license_features_*.json`，有效期 1 小时：新增/删除 server 或 vendor 目录会立即失效，已有 vendor 新增 feature 最长 1 小时后可见（删除该缓存文件可强制刷新）
- `db clusters` 自动解析当前集群（lsid），历史集群（已停止采样）也可列出其数据日期范围

#### 4.3.4 统一输出契约（--envelope）

默认输出保持旧格式，已有脚本无需修改。加 `--envelope` 后，全部命令输出统一信封：

```json
{
  "ok": true,
  "schema_version": "1.0",
  "command": "jobs",
  "cluster": "adamd",
  "source": "bjobs -w",
  "reported_at": "2026-11-09T10:40:17+08:00",
  "collected_at": "2026-11-09T10:40:17+08:00",
  "data_age_seconds": 0,
  "stale": false,
  "data": [{"job_id": 101, "user": "alice", "status": "RUN"}],
  "fields": {"JOBID": "job_id", "USER": "user", "STAT": "status"},
  "units": {"job_id": "integer"},
  "offset": 0,
  "returned": 1,
  "total": 1,
  "truncated": false,
  "next_cursor": null
}
```

| 参数 | 作用 |
|------|------|
| `--envelope` | 启用统一信封（默认关闭，保持旧格式） |
| `--fields F1,F2` | 字段投影，只保留指定字段 |
| `--summary` | 返回聚合摘要（分类计数 + 数值 sum/avg/min/max），不返回明细行 |
| `--page-size N` | 每页返回行数，0=不分页；有剩余时返回 `next_cursor` |
| `--cursor CURSOR` | 续取下一页（使用上一次返回的 `next_cursor`） |
| `--compact` | 输出单行紧凑 JSON |
| `--budget-bytes N` | 输出字节预算，超出时自动降级为摘要/分页并标注 |

> 除 `--compact` 外，`--fields` / `--summary` / `--page-size` / `--cursor` / `--budget-bytes` **只在同时使用 `--envelope` 时生效**；不加 `--envelope` 时这些参数会被忽略，输出仍是旧格式。

契约约定：

- `data` 为归一化载荷：字段名统一小写 snake_case（`JOBID`→`job_id`、`STAT`→`status`、`QUEUE_NAME`→`queue`）；内存统一为 MB 数值；百分比为数值；时间为 ISO-8601；`-`/`N/A` 等缺失值为 `null`
- `fields` 只记录发生改名的字段映射；`units` 记录字段单位（MB/percent/iso8601/integer/number）
- **不静默截断**：分页有剩余给 `next_cursor`；命令自身有上限时给 `source_truncated: true` 和 `hint`，同时 `total_exact: false` 表示 `total` 只是本次取到的行数、真实总数未知；趋势降采样给 `downsampled`、`original_points`、`downsample_max_points`
- **超预算单行**（`--budget-bytes` 装不下一行时）：先压缩该行再返回，给 `row_compacted: true` 和被压缩的字段名 `compacted_fields`，被压缩的列表字段把原始长度与被截标志写在 `<字段名>_total` / `<字段名>_truncated`；实在压不进预算时该行被跳过，给 `data_omitted: true` 和 `skipped_rows: 1`（跳过行数），游标照常前进。**`next_cursor` 非空就必须继续取，即使同时出现 `data_omitted: true`**——否则会漏掉被跳过的行
- `stale`/`collected_at`/`data_age_seconds` 表示数据新鲜度：实时命令为当前时间；当前状态/趋势类采样命令取载荷中最新的 `sample_second`/`sample_time`，超过 1 小时标 `stale: true`；静态清单（如 `db clusters`）为 `null`；实体历史类命令（`db job`/`db jobs`/`db user`/`db job-mem`/`db efficiency`/`db wait-time`/`db commands`）以及变更点类命令（`db queue-hosts`/`db group-hosts`）仍给出 `collected_at`，但 `stale` 为 `null`，因为已结束作业的采样停止、映射长期不变都是正常现象。历史类命令的 `collected_at` 取载荷里最新一行的时间：优先 `finished_time`（精确到秒），其次 `finished_date`（日期粒度，最差有 24 小时误差，因 `stale` 不参与阈值比较故不影响判定），最后才退到 `submitted_time`；跨日聚合、行内无任何时间字段的命令（`db commands`）取顶层 `date_range` 的最后一天。日汇总（`--daily`）使用 36 小时阈值，避免当天日均尚未生成时被误判为陈旧
- 退出码：成功 0；`ok: false` 或顶层 `error` 时 1；argparse 参数错误时 2；**缺少子命令（包括 `db` 缺少二级子命令）打印帮助后返回 1**

`--limit` 与 `--page-size` 的区别：`--limit` 是命令自身的取数上限（下推到 SQL / 结果集），`--page-size` 是契约层的分页大小。二者可同时使用。

#### 4.3.5 MCP server（bmonitor_mcp）

`bmonitor_mcp` 是 stdio 方式的 MCP（Model Context Protocol）server，把全部 36 个只读查询暴露为 MCP 工具，供 ICMate 等支持 MCP 的 AI 客户端直接调用。它不引入额外 Python 依赖，每个工具都是 `bmonitor_cli --envelope --compact` 的薄封装，因此 CLI 与 MCP 的输出契约完全一致。

安装后 wrapper 位于 `<INSTALL_PATH>/bin/bmonitor_mcp`。在 ICMate 的 `.mcp.json` 中增加：

```json
{
  "mcpServers": {
    "bmonitor": {
      "command": "<INSTALL_PATH>/bin/bmonitor_mcp",
      "args": []
    }
  }
}
```

工具清单可用 MCP 的 `tools/list` 查询，覆盖集群、作业、主机、队列、用户、License、历史采样与趋势查询；写操作（bkill/bmod/badmin 等）不在 MCP 中暴露，MCP 始终只读。

## 五、辅助工具

lsfMonitor自带一些组件和独立工具，位于 tools 目录下，以扩展lsfMonitor实现更多功能。

| 工具 | 类型 | 描述 | 文档 |
|------|------|------|------|
| akill | 独立工具 | bkill的增强型工具，根据多维度便捷地kill jobs | 见 5.1 |
| patch | 独立工具 | 用于更新工具安装包 | 见 5.2 |
| seedb | 独立工具 | 查看sqlite3数据库内容 | 见 5.3 |
| gen_LM_LICENSE_FILE | 独立工具 | 解析 module 配置生成 LM_LICENSE_FILE | 见 5.5 |
| process_tracer | 组件 & 独立工具 | 追踪指定process或jobid的进程树 | 见 5.6 |
| lmstat | 独立工具（二进制） | FlexNet 自带，用于检索 EDA license 信息，license_sample/license 子命令均调用它 | 见 5.7 |
| message.py | 独立工具 | 非阻塞卡片式加载/结果提示弹窗（5 秒自动关闭），GUI 加载数据时由 ShowMessage 子进程调用 | 见 5.8 |

此外，5.4 作业分析与 5.9 license usage.db 索引描述的是内置能力（不是 tools 目录下的独立命令），分别见对应小节。

### 5.1 akill

akill是bkill的增强型工具，位于安装目录下的tools/akill，可以根据jobid/job_name/command/submit_time/execute_host/queue/user等维度来便捷地kill jobs。

```
tools/akill -h
usage: akill.py [-h] [-j JOBID [JOBID ...]] [-J JOB_NAME [JOB_NAME ...]]
                [-c COMMAND [COMMAND ...]] [-s SUBMIT_TIME [SUBMIT_TIME ...]]
                [-m EXECUTE_HOST [EXECUTE_HOST ...]]
                [-q QUEUE [QUEUE ...]] [-u USER [USER ...]]

akill — LSF 作业批量删除工具

按 jobid/job_name/command/submit_time/execute_host/queue/user 等条件批量删除 LSF 作业，
支持模糊匹配和 jobid 范围（如 "10200-10450"）。

options:
  -h, --help            show this help message and exit
  -j JOBID [JOBID ...], --jobid JOBID [JOBID ...]
                        按 jobid 删除作业，支持模糊匹配，也支持 jobid 范围如 "10200-10450"
  -J JOB_NAME [JOB_NAME ...], --job_name JOB_NAME [JOB_NAME ...]
                        按 job_name 删除作业，支持 * 通配；不含 * 时精确匹配
  -c COMMAND [COMMAND ...], --command COMMAND [COMMAND ...]
                        按 command 删除作业，支持 * 通配；不含 * 时精确匹配
  -s SUBMIT_TIME [SUBMIT_TIME ...], --submit_time SUBMIT_TIME [SUBMIT_TIME ...]
                        按 submit_time 删除作业，支持模糊匹配
  -m EXECUTE_HOST [EXECUTE_HOST ...], --execute_host EXECUTE_HOST [EXECUTE_HOST ...]
                        按执行主机删除作业
  -q QUEUE [QUEUE ...], --queue QUEUE [QUEUE ...]
                        按队列删除作业
  -u USER [USER ...], --user USER [USER ...]
                        按用户删除作业
```

- job_name / command 匹配：`*` 是唯一通配符，不含 `*` 时按完整名称精确匹配（例如 `-J test` 不会误杀 `test2`；需要前缀匹配时写 `-J "test*"`）。submit_time 仍按子串包含匹配；存在 `-j`/`-J`/`-c`/`-s` 任一条时，均基于 `bjobs -r -p -UF` 返回的作业集合筛选。
- **所有条件统一走交集路径**：单条件与多条件同语义——`-q normal` 只删除**当前用户**在该队列的作业；要删除其他用户的作业必须显式 `-u <user>`。任何条件组合都不会使用 `bkill <条件> 0` 形式的"全部匹配"占位符，因此绝不会波及其他用户的作业。
- 多维度组合取**交集**：同时给出多个维度（如 `-u alice -m cmp01`）时，只删除同时满足全部条件的作业。
- `-j 0` 按普通 jobid 处理：LSF 作业号从 1 开始，因此 `0` 不会匹配任何作业。

### 5.2 patch

patch是帮助lsfMonitor打补丁的工具，其帮助信息如下。

```
tools/patch -h
usage: patch.py [-h] [-p PATCH_PATH] [-d] [--no-backup]

options:
  -h, --help            show this help message and exit
  -p PATCH_PATH, --patch_path PATCH_PATH
                        Specify patch path (new install package path).
  -d, --dry_run         Preview changes without applying.
  --no-backup           Skip backup creation before patching.
```

- `--patch_path`：**必选**，指定补丁包（也就是新的安装包）路径；不指定时打印 `Must specify patch path with "-p".` 并返回 1。
  补丁包目录名与安装目录名不一致时，工具会打印 Warning 并交互询问 `Do you want to continue? (y|n)`；回答 `n`/`no` 直接退出（返回 0），其它输入继续。该确认需要可交互的终端：在 crontab、CI 等无 tty 环境下运行会因读不到输入抛 `EOFError`，因此自动化场景请保证两个目录名一致，避免进入交互分支。
- `--dry_run`：在打补丁之前预览一下变化。
- `--no-backup`：在打补丁之前跳过备份环节。

patch脚本主要用于小版本更新的补丁操作，针对较大的变更，推荐重新安装以确保全量更新，拷贝 `config/` 下的配置文件及早期数据库文件即可实现无缝升级。

patch对以下文件有专门保护，升级时不会覆盖或删除：

- **install 生成物**（发版包中不存在，只存在于各站点安装树）：shell wrapper（`bin/bmonitor`、`bin/bsample`、`tools/akill`、`jobMine/bin/jobmine_build`、`jobMine/bin/jobmine_view`、`jobMine/bin/jobmine_mcp` 等，另含**旧版本遗留**的 `bin/jobmine`、`bin/snapshot` —— 这两个 wrapper 当前版本已不再生成，但保护清单仍保留，以免从老版本升级时误删）、`config/license/LM_LICENSE_FILE` 及其集群变体 `config/license/LM_LICENSE_FILE_<CLUSTER>`、`memPrediction` 的 wrapper/`.env`/`predict_web.service` 等全部生成文件；以及 `memPrediction` 的 `setup --db/--backend` 会写入真实站点值的 `config/web_app.yaml`、`web_app/frontend/src/conf.tsx`；
- **用户配置**（`config/config*.py`）：已存在的配置**原样保留、永不改写**（升级不会动你改过的任何值）；只有安装树中**缺失**的配置才从补丁包模板复制一份。新版本新增的配置键靠代码内 `getattr` 默认值生效，无需手工合入；如需使用某个新键，对照新模板手工补上即可；站点自定义的 `config/config_*_<CLUSTER>.py` 视为站点数据，不参与同步与删除；
- 变更与删除的文件在打补丁前自动备份到 `<install>/.patch_backup/<时间戳>/`，可整体回退（已存在的配置不会被改动，因此不参与备份）；
- 补丁包内没有的普通文件会被删除（发版瘦身），目录空了会一并移除。

> 注意：`skills/*/SKILL.md` 不在保护清单内，patch 升级会用发版包版本覆盖安装树中的文件；覆盖后 patch 会自动重建 `install.py` 追加的“本机安装信息”块，无需手工重跑 `install.py`（仅当 install.py 缺失或升级中断时才需重跑）。

### 5.3 seedb

seedb是查看sqlite3文本数据库内容的工具，其帮助信息如下：

```
tools/seedb -h
usage: seedb.py [-h] -d DATABASE [-t TABLES [TABLES ...]]
                [-k KEYS [KEYS ...]] [-n NUMBER]

options:
  -h, --help            show this help message and exit
  -d DATABASE, --database DATABASE
                        Required argument, specify the database file.
  -t TABLES [TABLES ...], --tables TABLES [TABLES ...]
                        Specify the tables you want to review, make sure the tables exist.
  -k KEYS [KEYS ...], --keys KEYS [KEYS ...]
                        Specify the table keys you want to review, make sure the table keys exist.
  -n NUMBER, --number NUMBER
                        How many lines you want to see.
```

示例一，查看host_load.db数据库中的表。

```bash
tools/seedb -d db/lsf/IC1_CLUSTER/host_load.db
DB_FILE : db/lsf/IC1_CLUSTER/host_load.db
TABLES  :
========
load_ic-hpc-mon02
load_ic-lsfmaster1
load_ic-lsfmaster2
...
========
```

示例二，查看host_load.db数据库中指定的表（load_n212-206-211）的内容。

```bash
tools/seedb -d db/lsf/IC1_CLUSTER/host_load.db -t load_n212-206-211
DB_FILE : db/lsf/IC1_CLUSTER/host_load.db
TABLE   : load_n212-206-211
========
sample_second  sample_time      ut   r15s  r1m   r15m  pg   ls  it   io   tmp     swp      mem
----           ----             ---- ----  ----  ----  ---  --  ---  ---  ----    ----     ----
1683984602     20230513_213002  0%   0.0   0.0   0.0   0.0  0   1234 0    1671G   252.8G   773G
1683984902     20230513_213502  0%   0.0   0.0   0.0   0.0  0   1250 0    1671G   252.8G   809G
...
========
```

示例三，查看host_load.db数据库中指定的表（load_n212-206-211）的指定列（mem）的内容。

```bash
tools/seedb -d db/lsf/IC1_CLUSTER/host_load.db -t load_n212-206-211 -k mem
DB_FILE : db/lsf/IC1_CLUSTER/host_load.db
TABLE   : load_n212-206-211
========
mem
----
773G
809G
845G
886G
903G
...
======
```

示例四，查看host_load.db数据库中指定的表（load_n212-206-211）的指定列（mem）的内容，只看前三行。

```bash
tools/seedb -d db/lsf/IC1_CLUSTER/host_load.db -t load_n212-206-211 -k mem -n 3
DB_FILE : db/lsf/IC1_CLUSTER/host_load.db
TABLE   : load_n212-206-211
========
mem
----
773G
809G
845G
======
```

### 5.4 作业分析（AI Analyze）

本版本移除了旧的 `check_issue_reason` 独立诊断窗口，作业诊断统一由 AI 页的 ANALYZE-JOB 报告承担。两个入口都会**跳转到 AI → ANALYZE → JOB、预填 jobid 并自动开始分析**：

- JOB 页 "Analyze" 按钮（原 "Trace"）；
- JOBS 列表点击 Status 列。

生成的报告对 PEND/SLOW/FAIL 等全部状态给出分级问题、根因与处理建议；RUN 作业还会调用 `trace_process`（见 5.6）获取执行主机上的实时进程树，用 STAT 区分"在计算（R）"与"在等待 I/O/锁/license（S）"。

> **升级提示**：`tools/check_issue_reason` 与 `tools/rag_builder` 的 wrapper 会在下一次 `install.py`/`tools/patch` 时自动删除。脚本或无图形环境下的诊断请使用 `bmonitor_cli job <jobid> --diagnose pend|slow|fail`。

### 5.5 gen_LM_LICENSE_FILE

gen_LM_LICENSE_FILE 用于解析 module 配置文件目录，提取其中的 license server 信息，生成 `LM_LICENSE_FILE` 文件，供 LICENSE panel 使用。生成的文件默认输出到**当前工作目录**下的 `LM_LICENSE_FILE`，通常再手工拷贝到 `config/license/LM_LICENSE_FILE`。

```
tools/gen_LM_LICENSE_FILE -h
usage: gen_LM_LICENSE_FILE.py [-h] -m MODULE_FILES_DIRS [MODULE_FILES_DIRS ...]
                              [-f LM_LICENSE_FILE_FILE]

options:
  -h, --help            show this help message and exit
  -m MODULE_FILES_DIRS [MODULE_FILES_DIRS ...], --module_files_dirs MODULE_FILES_DIRS [MODULE_FILES_DIRS ...]
                        必选参数，指定存放 module 配置文件的目录
  -f LM_LICENSE_FILE_FILE, --LM_LICENSE_FILE_file LM_LICENSE_FILE_FILE
                        输出文件，默认为 "<当前工作目录>/LM_LICENSE_FILE"
```

- `--module_files_dirs`: 必选，指定存放 module 配置文件的目录（支持多个，空格分隔）。工具会递归扫描其中的 module 文件，提取 license server 行；目录内的二进制文件或不可读文件会跳过并打印 Warning，不影响其余文件的解析。
- `--LM_LICENSE_FILE_file`: 指定输出文件路径，默认为当前工作目录下的 `LM_LICENSE_FILE`。
- 退出码：若解析到的 license server 全部不可达（或 module 目录中没有 `LM_LICENSE_FILE` 配置），工具会打印 Error 并以非零码退出，且不生成输出文件。

示例：

```bash
tools/gen_LM_LICENSE_FILE -m /ic/software/tools/modulefiles/eda
tools/gen_LM_LICENSE_FILE -m /path/to/modulefiles -f config/license/LM_LICENSE_FILE
# 为特定集群生成独立的 server 列表
tools/gen_LM_LICENSE_FILE -m /path/to/modulefiles -f config/license/LM_LICENSE_FILE_<CLUSTER>
```

### 5.6 process_tracer

process_tracer 用于通过 LSF job 或本地 pid 获取进程树，并实时追踪进程状态（CPU/内存/STAT 等）。既是独立工具，也被 AI 的 `trace_process` 工具调用：ANALYZE-JOB 报告在 RUN 作业疑似卡住时会以 `--json` 模式获取一次进程快照（见 `common/common_ai.py` 的 `execute_process_trace`）。

```
tools/process_tracer -h
usage: process_tracer.py [-h] [-j JOB] [-p PID] [--json | --text]

options:
  -h, --help         show this help message and exit
  -j JOB, --job JOB  指定要追踪的 LSF job ID（在远端执行主机上查看进程）
  -p PID, --pid PID  指定要追踪的本地 pid（在本地查看进程树）
  --json             不启动 GUI，输出一次进程快照 JSON 后退出（供 AI/脚本调用）
  --text             不启动 GUI，输出一次进程快照文本后退出（供 AI/脚本调用）
```

- `--job`: 指定 LSF job ID，工具会定位该 job 在远端执行主机上的进程并展示进程树；job 必须处于 RUN 状态。工具通过 `bsub -Is -q <queue> -m <执行主机>` 登录执行主机，**仅当该主机 `bhosts` 状态为 `ok` 时才发起**；主机为 `closed`（满载）等非 `ok` 状态时直接报 `Cannot build bsub command to reach the execution host` 并返回 1（保守策略，即使该主机实际可交互登录）。
- `--pid`: 指定本地 pid，展示该 pid 的进程树。`-j` 与 `-p` 至少给一个即可（两者都不给会报错退出）；**两者同时给出时按 `-j` 处理**——`resolve_pid_list(job, pid)` 第一步就是 `if job:` 分支，非空 `job` 直接返回该作业的 PID 列表，不会走到 `pid` 分支；但 `--json` 输出中的 `pid` 字段仍会原样回显 `-p` 的传入值，勿据此误判。
- `--json` / `--text`: 一次性输出模式（二选一），不开窗口。JSON 结构为 `{"ok": bool, "job": ..., "pid": ..., "processes": [{user,pid,cpu,mem,stat,started,command}], "error": ...}`；成功退出码 0，失败（job 不存在 / 非 RUN / 无 pid / 执行主机不可达 / 执行主机 ps 失败 / 多主机作业该主机无对应进程）输出 `ok:false` 并返回 1。已采到进程但 ps 同时报错（如部分 PID 已退出）时仍算成功（`ok:true`），已采进程照常输出，错误以 Warning 显示。

示例：

```bash
tools/process_tracer -j 12345
tools/process_tracer -p 8888
tools/process_tracer -j 12345 --json
tools/process_tracer -p 8888 --text
```

### 5.7 lmstat

lmstat 是 FlexNet License Manager 自带的二进制工具（位于 `tools/lmstat`，非 Python 脚本），用于检索 EDA license 信息。license_sample（`-u`）、bmonitor/license（FEATURE/USAGE 子页）以及 bmonitor_cli 的 license 子命令均调用它。其调用方式由 `config_license.py` 的 `lmstat_path` 与 `lmstat_bsub_command` 决定：login server 常用 iptables 禁止直跑 EDA 工具，故需经 `bsub` 提交执行。注意：`bmonitor_cli` 在该变量为空时仍默认以 `bsub -q normal -Is` 提交，空值不等于本地直跑；GUI 与 `license_sample` 才会直跑。

lmstat 一般不直接手工调用，常用命令如下（如允许直跑）：

```bash
tools/lmstat -a -i -c 1717@ic-lic3     # 查看 license server 的 feature 占用详情
tools/lmstat -c 1717@ic-lic3 -i        # 仅列出 feature 列表
```

其中 `-c port@server` 指定 license server，`-a` 输出全部信息，`-i` 输出 feature 信息。日常使用建议通过 GUI 或 bmonitor_cli 间接调用，无需记忆 lmstat 参数。

### 5.8 message.py

message.py 是统一的加载提示弹窗工具，显示非阻塞的**卡片式**提示窗口（浅灰底上浮起白色圆角卡 + 大图标 + 主文字 + 蓝色不定长进度条），5 秒后自动关闭，也可由调用方手动关闭。GUI 在加载数据（bhosts/bjobs/queues、license 等）时由 ShowMessage 以子进程方式启动它，使主窗口在数据加载期间保持响应。

> **样式**：loading 形态显示沙漏图标 + 放大的主文字（`-m` 内容）+ 不定长进度条；result 形态（`--kind result`）显示 ✓/✕/ℹ 图标 + 主文字，无进度条，用于"操作成功/失败"这类结果提示。`-t` 标题若为占位值（`Info` 或空）则只在窗口标题栏显示、不在卡片正文重复；只有传了真实标题（如主机名）时正文才把它作为主行、`-m` 转为次级说明。进程内的 License 首屏遮罩与 Usage Dashboard 加载浮层使用同一套卡片外观（`gui/loading_card.py`），配色与主界面一致。

> **注意**：`message.py` **没有生成 shell wrapper**（`tools/` 下的 wrapper 只有 akill / patch / seedb / gen_LM_LICENSE_FILE / process_tracer），必须用解释器调用，即 `python3 tools/message.py ...`。直接以 `./tools/message.py` 执行在本环境下会被 shell 拦截。

```
python3 tools/message.py -h
usage: message.py [-h] [-t TITLE [TITLE ...]] -m MESSAGE [MESSAGE ...]
                  [--kind {loading,result}] [--icon {,ok,fail,info}]
                  [--no-autoclose]

options:
  -h, --help            show this help message and exit
  -t TITLE [TITLE ...], --title TITLE [TITLE ...]
                        指定消息标题，默认为 "Info"
  -m MESSAGE [MESSAGE ...], --message MESSAGE [MESSAGE ...]
                        必选参数，指定消息内容（文本）
  --kind {loading,result}
                        提示类型：loading（默认）/ result
  --icon {,ok,fail,info}
                        result 图标：ok / fail / info（loading 忽略）
  --no-autoclose        不自动关闭（5 秒后），保持显示直到调用方关闭
```

- `--title`: 指定窗口标题，默认 "Info"，多个词空格分隔。
- `--message`: 必选，指定提示内容，多个词空格分隔。
- `--kind`: `loading`（默认，spinner + 进度条）或 `result`（图标 + 文字，无进度条）。
- `--icon`: result 形态的图标，`ok`（绿 ✓）/ `fail`（红 ✕）/ `info`（蓝 ℹ）；loading 形态忽略。
- `--no-autoclose`: 不自动关闭，保持显示直到调用方关闭，用于耗时操作。

示例：

```bash
python3 tools/message.py -m "Loading LSF host information ..."
python3 tools/message.py --kind result --icon ok -m "hopen n019-123-001 successfully!"
python3 tools/message.py -t Warning -m "License server unreachable" --no-autoclose
```

> 注：本工具仅用于进度/加载提示。需要用户确认的警告/错误请使用 QMessageBox（弹窗阻塞直到用户点击）。

### 5.9 license usage.db 索引

`usage.db` 的每张 feature 表以 `id` 为自增主键，`sample_second`（采样时刻）和 `start_time`（checkout 开始时间）是普通列。没有索引时两类高频查询会全表扫描：

- `sample_second`：历史区间查询（`bmonitor_cli db license-usage`、GUI 曲线）。生产库副本（4,395 feature、1 天窗口）实测由 93 秒降到约 13 秒（约 7 倍），收益主要来自大表，小表基本持平。
- `start_time`：`license_sample -u` 逐 checkout 查重。原查重条件是 9 列等值匹配，没有索引时每个 checkout 都要扫一遍；生产上 18,201 个 checkout 使单次采样耗时约 7 分钟。

**这两个索引完全自动维护，无需人工干预**：

- 新建 feature 表时，`license_sample -u` 在建表的同时建好两个索引。
- 已有表缺索引时，`license_sample -u` 每轮会自动补齐（见下）。

> `utilization.db` 不在此列：它的 feature 表以 `sample_second` 本身为主键（rowid 别名），区间查询天然走表 B-tree，无需也不应建二级索引。

#### 存量库自动补索引

`license_sample -u` 每次采样都会检查已有 feature 表的索引，缺什么补什么：

- 每张表独立提交，建完一个索引立刻落盘，不把几百个 `CREATE INDEX` 攒在一个大事务里。这样并发读取不会被长时间阻塞；一次提交几百个索引时，读方可能拿到 `database schema has changed` 并在 GUI/CLI 侧表现为空结果。
- 每轮最多补 50 张表（代码内固定限制，不提供配置项）。首次遇到老库时索引会分多轮补齐，期间采样和查询功能正常，只是逐步变快。
- 索引已在的表直接跳过，重复运行没有副作用；中途被中断（进程被杀、NFS 抖动）不会损坏数据库，下一轮继续补。
- 实测参考：32 张表、307,920 行的库一次性补齐耗时约 3.4 秒；并发读 320 次全部成功。
- 两个索引约占 `usage.db` 体积的 27%，这部分开销在旧版本启用索引后即存在，非本机制新增。

索引名由表名哈希生成（`idx_license_sample_second_<hash>` / `idx_license_time_start_time_<hash>`），表名含 `-`、`.` 等字符也不受影响。

> 历史说明：早期版本曾提供 `tools/license_index` 作为一次性批量迁移工具，现已移除——上面的自动机制覆盖了全部场景；若需一次性催熟大库，重复运行几轮 `license_sample -u` 即可（每轮补 50 张表）。

## 六、lsfMonitor常见问题及解决

### 6.1 图形显示问题

**问题描述：**

安装后bmonitor不显示图形界面，或者图形界面显示不全、显示效果异常。

**问题原因：**

- 使用的python版本并非3.12.12或者兼容版本。
- python库安装不全。

**解决方案：**

使用推荐的python3.12.12，按照3.2章节的方法安装requirements.txt的python依赖库。

### 6.2 JOBS页信息缺失

**问题描述：**

JOBS页部分信息缺失。

**问题原因：**

- 使用的非兼容版本的openlava。
- 使用的版本过老的LSF（比如9.1.2或者更老的版本）。

**解决方案：**

使用推荐版本的LSF/volclava/openlava。

### 6.3 LICENSE页信息缺失

**问题描述：**

LICENSE页不显示有效的license信息。

**问题原因：**

- 当前用户不在config/config_license.py的license_administrators名单中（名单也未设为ALL）。lsfMonitor的策略是：只有管理员使用平台文件config/license/LM_LICENSE_FILE（集群版LM_LICENSE_FILE_\<CLUSTER\>优先）覆盖环境变量；普通用户不使用平台文件，只使用自己shell中的LM_LICENSE_FILE（见4.2.11）。若shell中也未配置，LICENSE页无任何数据。（常见）
- bmonitor启动的terminal没有配置环境变量LM_LICENSE_FILE（普通用户场景；管理员会使用平台文件，不依赖该环境变量）。
- config/config_license.py中lmstat_bsub_command变量配置错误。（常见）

**解决方案：**

- 用`whoami`对照config/config_license.py的license_administrators名单确认身份：非管理员需在启动terminal中执行`export LM_LICENSE_FILE=port@server[:port@server2...]`（多server用冒号分隔）；或请管理员将自己加入license_administrators名单（设为ALL则全员使用平台文件）后重新启动bmonitor。
- 确认bmonitor启动的terminal中已经配置好正确有效的环境变量LM_LICENSE_FILE。
- 如果当前机器允许执行EDA工具（可运行lmstat），那么将config/config_license.py中lmstat_bsub_command变量配置为空，否则设置合适的bsub命令。

### 6.4 HOSTS页和LOAD页中的mem值为什么不一致

**问题描述：**

对同一台server，就当前时刻而言，在HOSTS页上看到的Mem值和在LOAD页中看到的"available mem"值不一致，HOSTS中看到的值往往偏小。

**问题原因：**

HOSTS页中的Mem值跟LOAD页中的mem值信息来源不一样，作用也不一样。

- **HOSTS 页的 aMem** 与 **LOAD 页的 mem** 同源，都来自 `lsload -l`（等价于 `free -g` 的可用内存），不考虑 rusage；用途是判断机器真实的剩余内存和 OOM 风险。
- **HOSTS 页的 saMem** 来源于 `bhosts -l`，是调度器视角下还能被 reserve 的 mem（已扣掉已用和已预留），通常比 aMem 小；用途是判断机器还能否接受 job。"HOSTS mem 偏小"只对 saMem 成立。

## 七、技术支持

本工具为开源工具，由开源社区维护，可以提供如下类型的技术支持：

- 部署和使用技术指导。
- 接收bug反馈并修复。
- 接收功能修改建议。（需审核和排期）

获取技术支持的方式包括：

- 通过Contact邮箱联系开发者。
- 添加作者微信 "liyanqing_1987"，注明"真实姓名/公司/lsfMonitor"，由作者拉入技术支持群。

## 附录

### 附1. 变更历史

备注：小的hotfix不计入变更历史，bugfix会实时checkin到github上。

| 版本 | 日期 | 变更描述 | 备注 |
|------|------|----------|------|
| V1.0 | 2017 | 发布第一个版本openlavaMonitor | |
| V1.1 | 2020 | 更名lsfMonitor，增加LSF支持 | |
| V1.2 | 2022 | 增加LICENSE信息采集和展示 | |
| V1.3 | 2023.05 | 增加UTILIZATION页，增加patch工具，优化数据库格式 | 数据库格式不兼容，需重新安装 |
| V1.3.1 | 2023.06 | 优化utilization采样方式；多进程并行license采样 | |
| V1.3.2 | 2023.06 | HOSTS页/LICENSE页增加过滤功能 | |
| V1.3.3 | 2023.09 | LICENSE页feature-job关联；增加akill工具 | |
| V1.4 | 2023.11 | 单选改复选框；QUEUES/UTILIZATION细粒度曲线 | queue.db格式不兼容，需删除旧db |
| V1.4.1 | 2023.12 | 增加Logo和菜单图标；表格导出；曲线显示优化 | |
| V1.4.2 | 2024.03 | 支持多LSF/openlava cluster | |
| V1.5 | 2024.06 | UI自适应尺寸；kill job功能；右键菜单；memPrediction工具 | |
| V1.5.1 | 2024.08 | DONE/EXIT job采样；memPrediction json数据源 | job目录切换为job_mem目录 |
| V1.6 | 2024.09 | USERS页；暗黑模式；volclava支持 | |
| V1.7 | 2025.03 | 加快采样速度；aMem/saMem拆分；excluded_license_servers | |
| V1.8 | 2025.10 | 模糊匹配；Queue汇聚；license_administrators | |
| V2.0 | 2026.01 | Python 3.12.12；日志记录；代码优化 | 建议重新安装 |
| V2.1 | 2026.03 | queue-host映射采样；动态utilization计算；懒加载；Modify Rusage Mem | |
| V2.2 | 2026.05 | AI页面，支持信息查询/状态分析/任务执行 | 新增skills，建议重新安装 |
| V2.3 | 2026.06 | bsample -m增加IDLE_FACTOR采样；bmonitor JOB页增加IDLE_FACTOR曲线展示；AI ANALYZE 分析报告（cluster/user/job/queue四类一键体检报告，GUI ANALYZE tab；命令行入口 `bsample -A` 已在后续版本移除，请改用 GUI ANALYZE 子页） | job_data目录取代job_mem目录 |
| V2.4 | 2026.08 | host group支持：bsample -gH采样host group映射(落group_host_mapping.db)；HOSTS页增加GROUP列及Group下拉复选框(与Queue取交集筛选)；UTILIZATION页增加Group下拉复选框(与Queue互斥),支持按Queue/Group两个维度统计utilization；Queue/Group一方空选时自动切换到另一方维度(便于按Group维度展示全部) | 需在crontab中补充`bsample -gH`调度 |
| V3.0 | 2026.09 | 新增 `bmonitor_cli` 命令行工具（实时查询 + `db` 历史查询，JSON 输出，面向脚本/AI），并统一输出契约（`--envelope`/`--fields`/`--summary`/分页/stale/截断标注）；新增 `lsfmonitor_mcp` MCP server（33 个只读工具）；GUI 列宽管理重构、RUN 页表头排序；CLI 不再隐式依赖 PyQt5/numpy；若干查询与解析缺陷修复 | 无 |
| V3.1 | 2026.11 | jobMine 子系统（作业历史 → flow 知识库）；MCP server 更名 `bmonitor_mcp` | 需单独配置 crontab |
| V3.2 | 2026.12 | 主机库拆分（`host_dynamic`/`host_load`/`host_static`）；GUI 加 r1m/Pg、队列 NCPUS/MEM 与 SLOT/MEM 双子页、LOAD 四图 | 首次采样自动迁移，旧库改名 `<name>.<日期>` 备份 |

### 附2. LSF任务exit code含义

作业退出码是进程自己 exit() 返回的 0~255 无符号值，**LSF 不定义其余含义**：除下列有
shell/信号约定的条目外，退出码均为应用自定义，请结合作业输出（stdout/stderr）与
TERM_* 终止原因判断（`bjobs -UF` 可同时看到两者）。本附录与
`config/lsf/exit_code.yaml` 内容一致（`bmonitor_cli job --diagnose fail` 使用）。

> 注意：LSF 对正常结束（`Done successfully`）的作业不打印退出码，`bjobs -UF` 与采样库中的 `exit_code` 为空。表中 `0` 仅用于解释“进程确实返回 0”的场景，不能作为筛选成功作业的条件；筛成功作业请用 `status=DONE`（`bmonitor_cli db jobs --status DONE`）。

| Exit Code | 含义 |
|-----------|------|
| 0 | 成功完成，正常退出 |
| 1 | 通用错误（应用自定义，最常见失败码），需查作业输出定位 |
| 2 | 命令用法错误，或 Makefile 编译步骤（recipe）失败 |
| 126 | 命令不可执行（无执行权限，或不是可执行格式） |
| 127 | 命令未找到（未加载对应 module，或 PATH 未配置） |
| 128 | 作业进程直接退出了 128，无信号含义 |
| 129 | 终端会话断开导致中断（SIGHUP），交互式作业常见 |
| 130 | 用户 Ctrl-C 手动中断（SIGINT） |
| 131 | 程序异常退出并产生 core dump（SIGQUIT） |
| 132 | CPU 不支持程序指令（SIGILL），常见于编译目标与机器架构不匹配 |
| 133 | 调试断点/陷阱信号（SIGTRAP），正常作业罕见 |
| 134 | 程序断言失败或主动 abort（SIGABRT），常伴随 core dump |
| 135 | 总线错误（SIGBUS）：常见于读取损坏文件，或 mmap 的文件被截断（存储/磁盘问题） |
| 136 | 程序算术运算异常，如除零、浮点溢出（SIGFPE） |
| 137 | 内存不足被强制杀死（SIGKILL）：常见为内存申请超限被 LSF 终止、实际用量触达物理内存被系统 OOM killer 杀死，或 bkill -9 强杀；是谁杀的看 TERM_*：TERM_OWNER=用户自己强杀、TERM_ADMIN=管理员强杀、TERM_MEMLIMIT=内存超限被 LSF 杀、TERM_RUNLIMIT=超时被杀 |
| 138 | 被用户信号 1 终止（SIGUSR1），部分 EDA 工具用其做内部通信或优雅退出 |
| 139 | 段错误（SIGSEGV）：非法内存访问，程序 bug 或库版本不匹配 |
| 140 | 被用户信号 2 终止（SIGUSR2） |
| 141 | 管道破裂（SIGPIPE）：读取方已退出，程序仍在写管道/stdout |
| 142 | 程序内部定时器超时（SIGALRM） |
| 143 | 被请求终止（SIGTERM，bkill 默认方式）：是用户还是管理员杀的看 TERM_*：TERM_OWNER=用户自己 bkill 了该作业、TERM_ADMIN=集群管理员 bkill 了该作业、TERM_EXTERNAL_SIGNAL=外部程序杀掉；作业若因超时/超资源被 LSF 杀，TERM_* 会是 TERM_RUNLIMIT/TERM_MEMLIMIT 等，而不是 bkill |
| 144~151 | 罕见信号终止（SIGSTKFLT/SIGCHLD/SIGCONT/SIGSTOP/SIGTSTP/SIGTTIN/SIGTTOU/SIGURG），分别对应信号 16~23 |
| 152 | 超过 CPU 时间限制被杀（SIGXCPU）：作业 CPU 用量超出 CPULIMIT 或 ulimit -t |
| 153 | 超过文件大小限制被杀（SIGXFSZ）：输出文件（fsdb/wave/日志等）超出文件大小限制 |
| 154~158 | 罕见信号终止（SIGVTALRM/SIGPROF/SIGWINCH/SIGIO/SIGPWR），分别对应信号 26~30 |
| 159 | 非法系统调用被杀（SIGSYS），常见于容器/安全策略限制 |
| 255 | 脚本/包装层失败：LSF 常见于执行节点不可达、可执行文件缺失、环境初始化失败（用 bhist 与节点状态进一步定位） |

**谁终止了作业（term_signal）**：信号不携带发送者身份，同一个 143/137 无法区分是用户
还是管理员 bkill——请看 `bjobs -UF` 的 TERM_* 字段：`TERM_OWNER` / `TERM_FORCE_OWNER`
= 用户自己 bkill；`TERM_ADMIN` / `TERM_FORCE_ADMIN` = 集群管理员 bkill；
`TERM_RUNLIMIT` / `TERM_MEMLIMIT` / `TERM_CPULIMIT` 等 = 作业超限被 LSF 终止。完整
TERM_* 清单见 `config/lsf/term_signal.yaml`。

### 附3. db_path 目录与权限规范

db_path（默认 `<install>/db/`，可在 `config/config.py` 自定义）下的目录/文件结构与权限定义如下，作为权限复核的 golden 标准。

#### 目录

| 路径 | 权限 | 说明 |
|---|---|---|
| `db_path/` | `1777` | 共享根，各子系统可建子目录（sticky 防互删） |
| `db_path/lsf/` | `755` | 采样账号独写、GUI 只读 |
| `db_path/lsf/<cluster>/` | `755` | 同上 |
| `db_path/lsf/<cluster>/job/` | `755` | 同上 |
| `db_path/lsf/<cluster>/job_data/` | `755` | 同上 |
| `db_path/lsf/<cluster>/user/` | `755` | 同上 |
| `db_path/license/` | `755` | 采样账号独写、GUI 只读 |
| `db_path/license/license_server/` | `755` | 同上 |
| `db_path/license/license_server/<server>/` | `755` | 同上 |
| `db_path/license/license_server/<server>/<vendor>/` | `755` | 同上 |
| `db_path/ai/` | `1777` | 多用户共享写（报告） |
| `db_path/ai/ai_report/` | `1777` | 共享父级，各用户在其下建自己的 `<owner>/` |
| `db_path/ai/ai_report/<owner>/` | `700` | 用户私有报告根，仅 owner 可读写 |
| `db_path/ai/ai_report/<owner>/<kind>/` | `700` | `<kind>` ∈ cluster/job/queue/user |
| `db_path/log/` | `1777` | 多用户启动日志共享写 |
| `db_path/run/` | `1777` | 多用户命令历史共享写 |
| `db_path/run/<user>/` | `700` | 用户私有命令明细日志 |

#### 文件

| 路径 | 权限 | 说明 |
|---|---|---|
| `db_path/lsf/<cluster>/queue.db` | `644` | 采样 owner 写、其他人只读 |
| `db_path/lsf/<cluster>/queue_host_mapping.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/group_host_mapping.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/host_dynamic.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/host_load.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/host_static.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/utilization.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/utilization_day.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/job/<YYYYMMDD>.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/job_data/<min>_<max>.db` | `644` | 同上 |
| `db_path/lsf/<cluster>/user/<YYYYMMDD>.db` | `644` | 同上 |
| `db_path/license/license_server/<server>/<vendor>/usage.db` | `644` | 同上 |
| `db_path/license/license_server/<server>/<vendor>/utilization.db` | `644` | 同上 |
| `db_path/license/license_server/<server>/<vendor>/utilization_day.db` | `644` | 同上 |
| `db_path/ai/ai_report/<owner>/<kind>/*.html` | `600` | 报告仅 owner 可读 |
| `db_path/log/log.db` | `666` | 多用户共写共享日志库 |
| `db_path/run/run_log.db` | `666` | 多用户共写命令历史库 |
| `db_path/run/<user>/*.log` | `600` | 用户私有明细日志 |

> `<owner>` 为报告生成者的登录名；`<kind>` ∈ {cluster, job, queue, user}；`<min>_<max>` 为 job ID 范围分块：当前按 10 万档命名（如 `0_99999`），读取时兼容历史 100 万档（如 `0_999999`）。
>
> 权限分级原则：采样数据（lsf/license）由专用采样账号 owner 写、其他人只读 → 755/644；多用户共享写（log/run）→ 1777 目录 + 666 共享 db / 644 各自文件；用户私有（AI 报告 `<owner>/`、run/<user> 明细日志）→ 700/600。AI 报告内含他人作业名与命令行（`bjobs -u all`），故必须按生成者私有隔离，`ai_report/` 共享父级仅用于让各用户创建自己的 `<owner>/`。
>
> `common.create_dir` 会 chmod 传入的那个目录（可自愈该目录的 umask/`cp -r` 漂移），但**不会逐级修正父目录**；`license_sample` 也只对叶子 vendor 目录 chmod，`license/`、`license_server/`、`<server>/` 仍随 umask。`log.db`/`run_log.db` 的 666 只在文件首次创建时设置，已存在的文件不会自动改权限。`install.py` 的 `ensure_db_root` 只把 `db/`、`db/{ai,log,run}` 和 `db/ai/ai_report/` 修正为 1777，**不会**下探到 `<owner>/`（否则会放宽其 700）。`resolve_report_dir` 创建 `<owner>/<kind>` 前会校验该目录是真实目录且属主为当前用户，防止他人预先在 1777 的 `ai_report/` 下抢注同名软链或目录。因此本附录是“应达到的 golden 标准”，非 owner 账号在 umask 077 或 `cp -r` 后的安装树上仍可能遇到中间目录不可写，需要用 owner 账号逐级 `chmod`。
