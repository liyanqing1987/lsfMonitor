# memPrediction 用户文档

| 项目 | 信息 |
|------|------|
| **Product Name** | memPrediction |
| **Product Version** | V1.1 |
| **Release Date** | 2025.03 |
| **Contact** | @李艳青 (liyanqing1987@163.com)、@张静文 |

---

## 目录

- [一、简介](#一简介)
- [二、环境依赖](#二环境依赖)
  - [2.1 操作系统依赖](#21-操作系统依赖)
  - [2.2 Python 版本依赖](#22-python-版本依赖)
  - [2.3 集群管理工具](#23-集群管理工具)
  - [2.4 硬件要求](#24-硬件要求)
- [三、工具安装与部署](#三工具安装与部署)
  - [3.1 工具安装](#31-工具安装)
  - [3.2 工具配置](#32-工具配置)
  - [3.3 快速上手指南](#33-快速上手指南)
    - [3.3.1 定时采样部署 (required)](#331-定时采样部署-required)
    - [3.3.2 定时分析部署 (optional)](#332-定时分析部署-optional)
    - [3.3.3 定时训练部署 (required)](#333-定时训练部署-required)
    - [3.3.4 在 LSF 中使用内存预测服务](#334-在-lsf-中使用内存预测服务)
      - [3.3.4.1 部署模型预测 web 服务 (required)](#3341-部署模型预测-web-服务-required)
      - [3.3.4.2 在 LSF 中启用模型预测服务 (required)](#3342-在-lsf-中启用模型预测服务-required)
    - [3.3.5 Web 应用部署 (optional)](#335-web-应用部署-optional)
      - [3.3.5.1 部署 Elastic Search 数据库](#3351-部署-elastic-search-数据库)
      - [3.3.5.2 部署 Web 后端服务](#3352-部署-web-后端服务)
      - [3.3.5.3 部署 Web 前端服务](#3353-部署-web-前端服务)
      - [3.3.5.4 数据库导入](#3354-数据库导入)
  - [3.4 工具效果演示](#34-工具效果演示)
- [四、工具介绍](#四工具介绍)
  - [4.1 sample: 数据采集工具](#41-sample-数据采集工具)
    - [4.1.1 帮助信息](#411-帮助信息)
    - [4.1.2 采样范例](#412-采样范例)
    - [4.1.3 定时采样](#413-定时采样)
    - [4.1.4 采样数据库](#414-采样数据库)
  - [4.2 report: 数据分析工具](#42-report-数据分析工具)
    - [4.2.1 帮助信息](#421-帮助信息)
    - [4.2.2 memory 分析](#422-memory-分析)
      - [4.2.2.1 memory 分析报告](#4221-memory-分析报告)
      - [4.2.2.2 memory 分析图表](#4222-memory-分析图表)
    - [4.2.3 cpu 分析](#423-cpu-分析)
  - [4.3 train: 模型训练工具](#43-train-模型训练工具)
    - [4.3.1 帮助信息](#431-帮助信息)
    - [4.3.2 模型训练](#432-模型训练)
      - [4.3.2.1 默认参数](#4321-默认参数)
      - [4.3.2.2 指定时间段](#4322-指定时间段)
      - [4.3.2.3 指定数据路径](#4323-指定数据路径)
      - [4.3.2.4 指定模型训练 config](#4324-指定模型训练-config)
    - [4.3.3 模型训练结果](#433-模型训练结果)
      - [4.3.3.1 cat_encs](#4331-cat_encs)
      - [4.3.3.2 config](#4332-config)
      - [4.3.3.3 model](#4333-model)
      - [4.3.3.4 rpt](#4334-rpt)
    - [4.3.4 调整模型训练参数](#434-调整模型训练参数)
    - [4.3.5 预测模型配置](#435-预测模型配置)
      - [4.3.5.1 config 配置](#4351-config-配置)
      - [4.3.5.2 predict 命令行配置](#4352-predict-命令行配置)
  - [4.4 predict: 内存预测工具](#44-predict-内存预测工具)
    - [4.4.1 帮助信息](#441-帮助信息)
    - [4.4.2 预测 memory](#442-预测-memory)
      - [4.4.2.1 使用 job_yaml](#4421-使用-job_yaml)
      - [4.4.2.2 使用命令行](#4422-使用命令行)
      - [4.4.2.3 指定预测模型](#4423-指定预测模型)
    - [4.4.3 预测结果](#443-预测结果)
      - [4.4.3.1 获取预测结果](#4431-获取预测结果)
  - [4.5 内存预测服务](#45-内存预测服务)
    - [4.5.1 web 服务搭建](#451-web-服务搭建)
  - [4.6 memory 分析 Web 应用](#46-memory-分析-web-应用)
    - [4.6.1 用户内存使用](#461-用户内存使用)
    - [4.6.2 任务内存分布](#462-任务内存分布)
    - [4.6.3 Web 后端 API 与索引模板](#463-web-后端-api-与索引模板)
    - [4.6.4 独立数据工具](#464-独立数据工具)
- [附录](#附录)
  - [附1. 变更历史](#附1-变更历史)

---

## 一、简介

LSF 是 IBM 旗下的一款分布式集群管理系统软件，负责计算资源的管理和批处理作业的调度。它具有良好的可伸缩性和高可用性，支持几乎所有的主流操作系统，通常是高性能计算环境中重要的基础软件。

LSF 使用过程中一个常见的痛点是，用户不清楚每个任务的具体资源需求，尤其是 memory 资源需求（过量使用容易造成操作系统 OOM），不设/多设/少设资源预留量，都会造成服务器之间的负载不均衡，进而影响计算任务的运行效率。

**memPrediction** 就是用来解决这一问题的工具，它基于机器学习的方法对用户提交的 job 的 max memory 进行预测，通过 LSF esub 的方式自动对未设置 memory reservation 的 job 增加 resource rusage 的设置，从而达到 LSF 资源（memory）自动预设的目的。

memPrediction 的主要功能如下：

- **数据采集 (sample)**：采集 LSF 中的 job 信息，用于数据分析和模型训练。
- **数据分析 (report)**：对 job 的 memory/cpu 预留情况进行分析，并提供分析报告。
- **模型训练 (train)**：使用采集到的 job 信息，使用机器学习的方法，训练用于 job max memory 预测的模型。
- **memory 预测 (predict)**：使用训练好的模型，在 job 提交时候对其 max memory 进行预测，可以使用调用脚本/API 的方式获取结果。
- **web 数据展示**：提供 web 应用，可以查看 LSF 中 JOB 总体的 memory 预留情况，以及单个用户的 JOB 信息和 JOB Memory 信息。

```
                   +----------+
                   |  report  |  (资源使用分析)
                   +----------+
                        ^
                        |
+----------+      +----------+      +----------+
|  sample  | ---> |  train   | ---> |predict_web|  (内存预测服务)
+----------+      +----------+      +----------+
(数据采集)        (模型训练)          (模型文件)
```

---

## 二、环境依赖

### 2.1 操作系统依赖

memPrediction 的开发和测试操作系统为 **CentOS Linux release 7.9.2009 (Core)**，这也是 IC 设计常用的操作系统版本之一。

centos7/centos8/rocky8/redhat7/redhat8 理论上都可以运行，主要的潜在风险在于系统库版本差异可能会影响部分组件的正常运行。

### 2.2 Python 版本依赖

memPrediction 基于 Python 开发，其开发和测试的 Python 版本为 **Python 3.12.12**。

不同版本的 Python 可能会有 Python 库版本问题，按照系统要求安装对应版本的 Python 库即可解决。

### 2.3 集群管理工具

memPrediction 依赖集群管理系统，代码通过 `lsid` 自动识别 **LSF**、**volclava**、**openlava** 三类调度系统，并据此获取集群名、master 和 `LSF_UNIT_FOR_LIMITS` 内存单位。其它调度系统的命令格式未做适配。

### 2.4 硬件要求

该工具进行模型训练时，对机器的内存有一定要求。根据最大训练数据量的不同（最大训练数据量可以在安装配置时候修改，默认为 10,000,000 条），内存的要求也不同，**务必不要使用虚拟机进行训练**。以下是根据以往训练经验的推荐值：

| 训练数据量 | 推荐训练机器内存 | 最低内存 |
|-----------|-----------------|---------|
| 10,000,000 条（默认值） | 2 TB | 至少 1.5 TB |
| 5,000,000 条 | 1.5 TB | 至少 1 TB |
| 2,000,000 条 | 1 TB | 至少 768 GB |

模型部署对机器也有一定要求，主要是 CPU 方面的要求，**推荐核数 n >= 4**，否则同时预测的 job 过多的话，可能导致机器负载过重，无法在规定时间内返回预测结果。

---

## 三、工具安装与部署

### 3.1 工具安装

工具安装之前，首先参照第二章"环境依赖"满足 memPrediction 的环境依赖关系。

安装包下的文件和目录如下：

```bash
[root@ic-admin2 memPrediction]# ls -p
bin/  common/  config/  db/  docs/  install.py  lib/  tools/  web_app/
```

确认 Python 版本正确（Python 3.12.12；低于该版本时 `install.py` 不带 `-f` 会直接退出，带 `-f` 仅告警并继续）：

```bash
[root@ic-admin2 memPrediction]# python3 --version
Python 3.12.12
```

`install.py` 的帮助信息如下：

```bash
[root@ic-admin2 memPrediction]# python3 install.py -h
usage: install.py [-h] [-c] [-f]

options:
  -h, --help   show this help message and exit
  -c, --clean  Cleanup old installation.
  -f, --force  Install by force.
```

参数说明：

- **安装路径**：固定为执行命令时的当前目录（CWD）；如需安装到其他位置，请先 `cd` 到目标目录。
- **clean (-c)**：清理安装时生成的脚本和配置文件（`bin/sample`、`bin/report`、`bin/train`、`bin/predict`、`tools/update`、`web_app/setup`、`web_app/backend/dataCollector`、`tools/.env`、`tools/predict_web.service`、`tools/stopservice.sh`、`tools/predict_gconf.py`、`tools/esub.mem_predict`、`tools/train.sh`、`tools/web_startup.sh`、`config/config.py`）以及 `db/model_db/latest`。**不会删除** `db/job_db`、`db/report_db`、`db/model_db` 等数据目录及其中已采集的数据和已训练的模型。clean 后仍会继续执行安装流程。
- **force (-f)**：在同一个路径下重复进行安装时，可以指定 `-f` 参数，将重新生成 config.py 等配置文件。默认为 False。

在安装目录下，使用命令 `python3 install.py` 安装 memPrediction（公共软件安装一般需要使用 root 账号，当然仅本人使用私人账号安装亦可）：

```bash
[root@ic-admin2 memPrediction]# python3 install.py

>>> Check python version.
    Required python version : 3.12.12
    Current  python version : 3.12.12

>>> Generate config file "<MEM_PREDICTION_INSTALL_PATH>/tools/predict_gconf.py".

>>> Generate config file "<MEM_PREDICTION_INSTALL_PATH>/tools/esub.mem_predict".

>>> Generate shell tools
    Generate script "<MEM_PREDICTION_INSTALL_PATH>/bin/sample".
    Generate script "<MEM_PREDICTION_INSTALL_PATH>/bin/report".
    Generate script "<MEM_PREDICTION_INSTALL_PATH>/bin/train".
    Generate script "<MEM_PREDICTION_INSTALL_PATH>/bin/predict".
    Generate script "<MEM_PREDICTION_INSTALL_PATH>/tools/update".
    Generate script "<MEM_PREDICTION_INSTALL_PATH>/web_app/setup".
    Generate script "<MEM_PREDICTION_INSTALL_PATH>/web_app/backend/dataCollector".

>>> Generate script "<MEM_PREDICTION_INSTALL_PATH>/tools/.env".

>>> Generate config file "<MEM_PREDICTION_INSTALL_PATH>/config/config.py".

>>> Generate script "<MEM_PREDICTION_INSTALL_PATH>/tools/predict_web.service".

>>> Generate script "<MEM_PREDICTION_INSTALL_PATH>/tools/stopservice.sh".

>>> Generate script "<MEM_PREDICTION_INSTALL_PATH>/tools/train.sh".

>>> Generate script "<MEM_PREDICTION_INSTALL_PATH>/tools/web_startup.sh".

Done, Please enjoy it.
```

安装副作用：

- 首次安装会创建 `db/job_db`、`db/report_db`、`db/model_db`，并将 `config/config.py` 及这三个 db 目录权限设置为 777，便于其他采样用户写入。**正常情况下无需再手工 chmod**；如果采样用户仍报写入错误，再检查这几个目录的权限。
- 使用 `-f/--force` 时会重新生成 `tools/predict_gconf.py`、`tools/esub.mem_predict`、`config/config.py` 等文件。注意：**只有 `config/config.py` 和布尔占位符替换会检查 `-f`**；`bin/sample`、`bin/report`、`bin/train`、`bin/predict`、`tools/update`、`web_app/setup`、`web_app/backend/dataCollector`、`tools/.env`、`tools/predict_web.service`、`tools/stopservice.sh`、`tools/train.sh`、`tools/web_startup.sh` 等生成物**每次执行 `python3 install.py` 都会被无条件覆盖**。若曾手工修改这些文件，重装前请先备份。重新生成会更换随机端口，已部署的 esub 需要同步更新。

> **注意**：如果安装目录本身不可写，或安装后有人手工改过 `config/config.py` / db 目录权限，才需要按实际情况修复权限，例如 `chmod 777 db -R`。

### 3.2 工具配置

安装目录下主要的配置文件为 `config/config.py`，用于配置工具的一些基本设置。安装时所有键都会写入默认值（包括 `predict_model`，默认指向 `db/model_db/latest`），可以根据需要进行修改。

```python
# job infomation database save directory, format: csv/sqlite.
db_path = "<MEM_PREDICTION_INSTALL_PATH>/db/job_db"

# Specify job database format
job_format = 'csv'

# job rusage analysis report template
report_template = "<MEM_PREDICTION_INSTALL_PATH>/config/rusage_report_template.md"

# job rusage analysis report db path
report_path = "<MEM_PREDICTION_INSTALL_PATH>/db/report_db"

# training job memory model config yaml file
training_config_yaml = "<MEM_PREDICTION_INSTALL_PATH>/config/training.config.yaml"

# train and save model this directory
model_db_path = "<MEM_PREDICTION_INSTALL_PATH>/db/model_db"

# prediction model config yaml
predict_model = "<MEM_PREDICTION_INSTALL_PATH>/db/model_db/latest"

# model training max lines, default 10,000,000. if set to '0' or '', means infinity.
max_training_lines = 10000000
```

配置项说明：

- **db_path**：数据库路径，用于存放收集到的 LSF job 的信息，也是进行 job 数据分析和 memory 模型训练的默认数据库路径。如果不使用 memPrediction 的采样工具，而是使用 lsfMonitor 的采样工具采集到的信息，这里需要修改为 lsfMonitor 采集 job 信息后存放 job 信息的路径。
- **job_format**：采集到的 job 信息的格式，可选 `'csv'`、`'json'`、`'sqlite'`，默认为 `'csv'`。使用 memPrediction 自带的 `sample -c` 采集时保持 `'csv'` 即可；使用 lsfMonitor 采集的数据时，**当前 lsfMonitor 只输出 sqlite，必须设置为 `'sqlite'`**（`'json'` 分支仅为旧数据格式保留）。
- **report_template**：数据分析报告模板（markdown 格式），可以使用该模板生成一份默认的数据分析报告，也可以使用提供的变量生成自己想要的数据分析报告。
- **report_path**：存放数据分析报告的路径。
- **training_config_yaml**：训练模型的配置文件，已经内置了一份默认的模型训练配置信息，也可以自行进行微调。
- **model_db_path**：存放训练好的模型文件的路径。
- **predict_model**：**仅供常驻预测 Web 服务 `tools/predict_web.py` 使用**，指向用于 memory 预测的模型目录（其下需有 `config/config`）。安装时默认写为 `model_db_path/latest`；首次执行 `tools/update` 发布成功后，会被改写为具体模型目录（如 `db/model_db/2024_06_14_11_13`），不再是 `latest`。
  - 注意：命令行 `bin/predict -c` 不指定时**不读取** `predict_model`，而是固定使用 `model_db_path/latest/config/config`。两者语义不同，修改 `predict_model` 不会影响命令行预测的默认模型。
- **max_training_lines**：训练的最大数据量（条数），可以修改，推荐至少在 2,000,000 条以上，默认为 10000000。请保证训练机器的 memory 充足，保证训练过程可以完成，具体可参考第二章 2.4 硬件要求。如果这里不填或者置为 0 的话，默认为训练全部数据，**为了防止训练过程中 OOM 的情况，强烈建议不要置为 0**。

### 3.3 快速上手指南

工具安装完成后，可以参考以下步骤进行快速部署使用。如果需要了解工具的使用细节和优化方法，可以在第四章节中查看。以下内容中，标注了 **required** 的是安装部署该预测必须的项，**optional** 是可选项。

如下图所示，必须执行的步骤有三步，数据采集和模型训练需要部署为定时任务，推荐在定时任务开启一个月后，就可以进行预测服务的部署了。

```
         crontab (定时任务)
              |
   +----------+----------+
   |                     |
   v                     v
+--------+          +----------+        +-------------+
| sample | -------> | train.sh | -----> |web_startup.sh|
+--------+          +----------+        +-------------+
(数据采集)         (模型训练与更新)      (预测服务部署)
```

#### 3.3.1 定时采样部署 (required)

该工具的训练数据依赖于定时采集的 job 信息，可以通过 crontab 的方式配置定时采集任务，收集 job 数据，进行训练和分析。sample 工具更详细的用法请参考第四章第一小节 sample：数据采集工具，这里仅记录快速上手配置方法。

crontab 中默认是没有任何环境的，所以需要在 crontab 中设置好 PATH 等变量，否则 sample 中引用的 bjobs 等工具无法生效。crontab 需要配置的内容如下：

- **SHELL**：通过 `echo $SHELL` 获得，一般为 `SHELL=/bin/bash`
- **PATH**：通过 `echo $PATH` 获得，需要保证环境变量中已经有 lsf（例如，如果需要 module load lsf 才能使用 bsub，需要先 module load lsf）。
- **LSF_***：通过 `env | grep LSF` 获得，如果不设置会导致 crontab 中 LSF 相关的命令无法执行。
- **定时任务**：`59 22,23 * * * ${INSTALL_PATH}/bin/sample -c`，需要将其中的 `${INSTALL_PATH}` 更改为安装路径，定时任务实际上在每天 23:59 执行一次即可，为防止意外我们多采样一次。

以下是一个 crontab 的范例：

```bash
[root@ic-admin2 memPrediction]# crontab -l
SHELL=/bin/bash
PATH=/ic/software/tools/python3/3.12.12/bin:/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/etc:/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin:/bin:/sbin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin
LSF_SERVERDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/etc
LSF_LIBDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/lib
LSF_BINDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin
LSF_ENVDIR=/ic/software/tools/lsf/conf

# For memPrediction, sample job info.
59 22,23 * * * /ic/software/tools/memPrediction/bin/sample -c
```

> **注**：memPrediction 兼容 lsfMonitor 中的 bsample 工具进行的 LSF job 信息采样。lsfMonitor 当前只写 sqlite（不再写 JSON），因此如果已经使用了 lsfMonitor/bsample 进行 job 信息采样，只需在 `config.py` 中修改如下两个值，即可直接使用 lsfMonitor 采样的信息，无需再使用 memPrediction 自带的采样工具：
>
> - **db_path**：修改为 lsfMonitor 采样输出的 job 数据目录（其中是按天的 `<YYYYMMDD>.db` 文件）
> - **job_format**：修改为 `'sqlite'`
>
> ```python
> # job infomation database save directory, format: csv/sqlite.
> db_path = "<lsfMonitor 数据根目录>/db/lsf/<CLUSTER>/job"
>
> # Specify job database format
> job_format = 'sqlite'
> ```
>
> 其中 `<lsfMonitor 数据根目录>` 是该 lsfMonitor 实例的安装/数据路径，`<CLUSTER>` 是集群名（如 `IC_CLUSTER`），可用 `ls` 确认该目录下确实是形如 `20261117.db` 的日库文件。**不要照抄历史示例路径 `/ic/software/cad_data/it/lsfMonitor/db/IC_CLUSTER/job`**：该目录下现存的文件（如 `20250302`）是 v1.0.1 版本的 **JSON** 产物，既没有 `.db` 后缀也不是 sqlite，配 `job_format = 'sqlite'` 会读不到任何数据。
>
> `config.job_format` 代码层面仍支持 `'csv'` / `'json'` / `'sqlite'`（`'json'` 仅为旧格式保留），但 lsfMonitor 对接请统一使用 `'sqlite'`。
>
> **若计划部署 memory 分析 Web 应用**（见 3.3.5），数据源必须是 lsfMonitor 的 sqlite 日库（`config.job_format = 'sqlite'`）；`sample -c` 产出的 CSV **不能**被 `setup --collect` / `dataCollector` 归档。此时请跳过 3.3.1 的 `sample -c`，改用 `bsample -j` 采样。report/train 读取 sqlite 时会取文件中的 `job` 表，lsfMonitor 的日库文件名必须为 `<YYYYMMDD>.db`。
>
> **注意 `sample -c` 的落点**：`sample` 总是写 `config.db_path`，按上述方式对接 lsfMonitor 后，该目录就是 lsfMonitor 的日库目录。此时若再执行 `sample -c`，CSV 会与 `<YYYYMMDD>.db` 日库混放在同一目录（report/train 会按文件名静默跳过它，不会出错，但该目录也不再只含日库）。因此对接 lsfMonitor 后不要再执行 `sample -c` / `sample -d`；确需保留 CSV/按月库时，请临时把 `db_path` 改到独立目录再采样。

#### 3.3.2 定时分析部署 (optional)

采集到的 job 信息，可以用于 job 的 memory/cpu 资源使用方面的分析。memory 分析会生成一份 markdown 报告，两种分析都会生成若干分析图表。这一步对于模型预测来说，不是必须的，而仅仅提供资源使用率方面的参考。

如果需要定时进行 memory 和 cpu 方面的分析报告，可以将 report 也配置为定时任务，以便生成定期的 job 资源使用分析报告。report 工具更详细的用法请参考第四章第二小节 report：数据分析工具，其中提供了报告模板配置方法和模板的基本样式，这里仅记录快速上手配置方法。

report 本身不依赖 LSF 命令即可运行，因此 crontab 只需配置定时任务，需要将其中的 `${INSTALL_PATH}` 更改为安装路径。**`-m` 与 `-c` 互斥，一次调用只做一种分析**：`report.py` 中 `main()` 是 `if args.memory: ... elif args.cpu: ...`，同时给出 `-m -c` 时**只执行 memory 分析，cpu 分析被静默忽略**。需要两类产物时必须分两行调度（见下方范例）。但若要得到完整的“预测量对比”产物，crontab 仍需能识别 LSF/volclava/openlava 环境（见下方注意）。

> **注意**：report 虽不依赖 LSF 命令即可运行，但它会尝试通过 `badmin showconf mbd all` / `lsf.conf` / `lsid` 探测 `LSF_UNIT_FOR_LIMITS`。在完全没有调度环境的机器上，单位会回退为 **MB**（`common_lsf.py`；仅识别为 openlava 时才是 KB），此时 `job_description` 中的 `memPrediction(...MB/GB...)` 可能匹配不到，导致 `pre_mem` 全为 0，report 中与“预测量对比”相关的图表/表格可能为空。若需要完整的预测对比产物，请在能识别 LSF/volclava/openlava 的环境或设置好对应 LSF 环境变量的 crontab 中执行。

以下是一个 crontab 的范例，每周一进行一次分析：

```bash
# For memPrediction, generate report for memory and cpu analysis.
0 0 * * 1 /ic/software/tools/memPrediction/bin/report -m
0 0 * * 1 /ic/software/tools/memPrediction/bin/report -c
```

#### 3.3.3 定时训练部署 (required)

要使用模型的预测功能，前提是必须要先训练好一个模型。而模型训练的前提是，数据库路径必须有采集到的数据：也就是开始定时训练之前，请确保定时采集任务已经开始。

工具提供**模型训练脚本 train.sh**，在安装路径的 tools 目录下可以找到，可以通过直接执行该脚本的方式，进行模型训练和模型更新。模型训练也可以使用 crontab，定期使用采集到的数据进行训练，**推荐的定时任务频率是间隔 1 周以上**。

train 工具更详细的用法请参考第四章第三小节 train：模型训练工具，其中提供了模型调优的方法和思路，这里仅记录快速上手配置方法。

该定时任务的 crontab 不需要额外配置环境变量，仅配置定时任务即可：`0 0 1 * * ${INSTALL_PATH}/tools/train.sh`，需要将其中的 `${INSTALL_PATH}` 更改为安装路径。

以下是一个 crontab 的范例，每个月 1 号进行一次训练：

```bash
# For memPrediction, training.
0 0 1 * * /ic/software/tools/memPrediction/tools/train.sh
```

#### 3.3.4 在 LSF 中使用内存预测服务

memPrediction 可在 LSF 作业提交阶段通过 esub 自动调用预测服务。当 Job 未指定 memory 预留时，esub 会请求模型预测推荐值，并将该值写入 Job 的 `rusage[mem]` 作为内存预留值。

该功能由两部分组成：

1. **内存预测服务**：提供模型预测 HTTP 服务，服务需要在一台 LSF 集群可以访问到的机器上启动。
2. **esub 内存预测脚本**：在提交时调用内存服务并修改 Job 的 memory 预留参数。

```
      没有预留 Memory
Job ---------------> 请求 memory 预测服务 ----> 访问内存预测服务 ip:port
 |                                                                      |
 |                     esub (内存预测脚本)                               |
 |                     添加了预测值作为 Memory 预留值                       |
 +-------------------> 提交到 LSF 集群 <------------------- 内存预测服务
```

> **注意**：memPrediction 的安装和服务部署需要在同一台可以被 LSF 集群访问的机器上进行。在使用 memPrediction 的模型预测服务期间，该机器可以重启，但是不可以销毁机器或更改机器 ip，否则将会造成模型预测服务失效。
>
> 如果需要修改 memPrediction 内存预测服务所在的机器和端口，可以参考 4.5 内存预测服务 修改相关配置信息并重启服务生效。**如果当前有一个以上网络互相隔离的环境，需要在每个环境中的重新安装部署 memPrediction 服务和配置 esub 内存预测脚本。**

##### 3.3.4.1 部署模型预测 web 服务 (required)

由于模型的精准度和训练数据的分布和量是息息相关的。因此，**建议在数据采集一个月以上之后，再部署 memory 预测的 web 服务**。

工具提供模型预测 web 服务部署脚本 **web_startup.sh**，可以在安装路径下的 tools 中找到。可以使用该脚本在安装工具的机器上，自动部署一个名为 `predict_web` 的模型预测 web 服务。

> 该脚本需要使用 systemctl 命令，请确保执行该脚本的账号具有 root 权限。

```bash
[root@ic-admin2 memPrediction]# tools/web_startup.sh
Start predict web service ...
systemctl enable predict_web
Created symlink from /etc/systemd/system/multi-user.target.wants/predict_web.service to /usr/lib/systemd/system/predict_web.service.
systemctl start predict_web
check predict web status...
● predict_web.service - LSF memory prediction web service
     Loaded: loaded (/usr/lib/systemd/system/predict_web.service; enabled; vendor preset: disabled)
     Active: active (running) since Fri 2024-06-14 11:43:44 CST; 120ms ago
     Main PID: 9445 (gunicorn)
      Tasks: 1
      Memory: 3.5M
      CGroup: /system.slice/predict_web.service
              └─9445 /ic/software/tools/python3/3.12.12/bin/python3 /ic/software/tools/python3/3.12.12/bin/gunicorn -c predict_gconf.py predict_web:app

Jun 14 11:43:44 ic-admin2 systemd[1]: Started LSF memory prediction web service.
```

部署成功后，可以通过以下命令查看当前服务的状态：

```bash
[root@ic-admin2 memPrediction]# systemctl status predict_web.service
● predict_web.service - LSF memory prediction web service
     Loaded: loaded (/usr/lib/systemd/system/predict_web.service; enabled; vendor preset: disabled)
     Active: active (running) since Fri 2024-06-14 11:43:44 CST; 54s ago
...
```

##### 3.3.4.2 在 LSF 中启用模型预测服务 (required)

可以使用 esub 的方式，在 LSF 中使用该内存预测服务。

首先，将 memPrediction 安装目录下的 `tools/esub.mem_predict` 文件拷贝到 LSF 安装目录下的 `10.1/linux3.10-glibc2.17-x86_64/etc` 下面（同 esub.default 目录，不同版本的目录名会有一些区别）：

```bash
[root@openlava-master etc]# cp /ic/software/tools/memPrediction/tools/esub.mem_predict .
```

然后采用 `bsub -a mem_predict` 的方式验证一下内存预测功能是否生效：

```bash
[root@openlava-master etc]# bsub -a mem_predict -q test ls
memPrediction: The recommended rusage memory value is: 296673MB.
Job <35746> is submitted to queue <test>.
```

如果生效，可以正式启用 esub.mem_predict 为默认的 esub 设置，在 LSF 安装目录下的 `conf/lsf.conf` 配置文件中增加如下行：

```bash
LSB_ESUB_METHOD="mem_predict"
```

最后，通过如下指令让配置生效（root 或者 LSF 管理员账号操作）：

```bash
lsadmin reconfig
```

> 该 `esub.mem_predict` 文件主要实现的是当预留内存为 0 的时候，帮助用户使用模型预测的 memory 值进行内存预留的功能。

#### 3.3.5 Web 应用部署 (optional)

memPrediction 提供 Web 应用的部署工具 **setup**，可以在 memPrediction 安装路径下的 `web_app` 文件夹下找到这个工具。该工具不需要额外配置即可在命令行端快速启动 Web 应用。

##### 3.3.5.1 部署 Elastic Search 数据库

memPrediction 的 Web 应用使用的数据库是 **Elastic Search** 数据库，因此在启动 Web 应用之前，需要先启动 Elastic Search 数据库。

memPrediction 可以通过 `setup --db` 方式启动 Elastic Search 数据库。该方式会从 `https://artifacts.elastic.co/downloads/elasticsearch/elasticsearch-8.17.0-linux-x86_64.tar.gz` 下载 ES **8.17.0** 安装包，**下载并解压到 `<MEM_PREDICTION_INSTALL_PATH>/web_app` 目录**（即 `web_app_path`，解压后目录为 `web_app/elasticsearch-8.17.0/`），因此**当前机器可以访问互联网，是直接启动 Elastic Search 数据库的前提**。端口从 9200 起自动寻找空闲端口。

```bash
[zhangjingwen.silvia@n232-066:memPrediction]$ cd web_app/
[zhangjingwen.silvia@n232-066:web_app]$ bash setup --db
...
[2025-03-27 20:29:35] *Info*: Elasticsearch has started successfully.
[2025-03-27 20:29:35] *Info*: Reset Password for Elastic Search
[2025-03-27 20:29:42] *Info*: Reset Password
[2025-03-27 20:29:42] *Info*: Rewrite configuration.
[2025-03-27 20:29:42] *Info*: Rewrite configuration done.
```

如果当前机器不能访问互联网，那么需要先在联网机器中，下载 Elastic Search 的 **8.17.0** 安装包：

```bash
curl -L -O https://artifacts.elastic.co/downloads/elasticsearch/elasticsearch-8.17.0-linux-x86_64.tar.gz
```

安装包下载完毕后，需要将安装包 `elasticsearch-8.17.0-linux-x86_64.tar.gz` 传到离线机器的 `<MEM_PREDICTION_INSTALL_PATH>/web_app` 下（或任意路径，但文件名必须严格为 `elasticsearch-8.17.0-linux-x86_64.tar.gz`，否则 `setup` 会报 Unsupported Elastic Search），执行以下命令：

```bash
[zhangjingwen.silvia@n232-066:web_app]$ bash setup --db --es elasticsearch-8.17.0-linux-x86_64.tar.gz
...
[2025-03-27 20:29:35] *Info*: Elasticsearch has started successfully.
[2025-03-27 20:29:35] *Info*: Reset Password for Elastic Search
[2025-03-27 20:29:42] *Info*: Reset Password
[2025-03-27 20:29:42] *Info*: Rewrite configuration.
[2025-03-27 20:29:42] *Info*: Rewrite configuration done.
```

##### 3.3.5.2 部署 Web 后端服务

memPrediction 可以使用部署工具 setup，执行 `setup --backend`，直接启动 Web 后端应用。

```bash
[zhangjingwen.silvia@n232-066:web_app]$ bash setup --backend
[2025-03-27 20:32:16] *Info*: Starting the backend Flask server ...
[2025-03-27 20:32:16] *Info*: Starting the backend Flask server done.
[2025-03-27 20:32:16] *Info*: Rewrite configuration
[2025-03-27 20:32:16] *Info*: Rewrite configuration.
[2025-03-27 20:32:16] *Info*: Rewrite configuration done.
 * Serving Flask app 'web_app.backend.memory_web'
 * Debug mode: off
WARNING: This is a development server. Do not use it in a production deployment. Use a production WSGI server instead.
 * Running on all addresses (0.0.0.0)
 * Running on http://0.0.0.0:12345
 * Running on http://10.232.134.66:12345
```

##### 3.3.5.3 部署 Web 前端服务

memPrediction 可以使用部署工具 setup，执行 `setup --frontend`，启动最终可以进行信息检索和查看的 Web 前端应用。在终端最终打印出的 Network 网址，例如下面例子中的 `http://10.232.134.66:3000/`，可以直接通过浏览器进行访问。

需要注意的是，**当前机器上有 node 环境，且可以访问互联网，是直接启动前端服务的前提**。此外，frontend 文件夹下的所有文件不能是链接文件，否则会导致构建失败。

```bash
[zhangjingwen.silvia@n232-066:web_app]$ bash setup --frontend
[2025-03-27 20:35:06] *Info*: Starting the frontend Flask server ...
> mem_web@1.0.0 build
> rsbuild build
...
> mem_web@1.0.0 preview
> rsbuild preview

Rsbuild v0.6.15

  > Local:   http://localhost:3000/
  > Network: http://10.232.134.66:3000/
```

如果当前机器没有 node 环境，需要先安装 node 环境。

如果当前机器不能联网，那么需要先在联网机器上，使用和离线机器**相同版本的 node**，进入 memPrediction 的 `web_app/frontend` 目录，执行以下命令生成依赖：

```bash
npm install --legacy-peer-deps
```

执行结束后，`web_app/frontend` 下会多一个 `node_modules` 目录。将这个 `node_modules` 目录复制到离线机器的任意路径（例如 `/path/to/node_modules`），然后执行：

```bash
[zhangjingwen.silvia@n232-066:web_app]$ bash setup --frontend --node /path/to/node_modules
[2025-03-27 20:35:06] *Info*: Starting the frontend Flask server ...
> mem_web@1.0.0 build
> rsbuild build
...
> mem_web@1.0.0 preview
> rsbuild preview

Rsbuild v0.6.15

  > Local:   http://localhost:3000/
  > Network: http://10.232.134.66:3000/
```

> **正确用法说明**：`--node` 传入的是**目录**（应指向 `node_modules`），`setup` 会把它整体复制到 `web_app/<basename>`，即通常复制为 `<MEM_PREDICTION_INSTALL_PATH>/web_app/node_modules`；随后 npm 在 `web_app/frontend` 下构建，Node 会向上级目录查找到 `web_app/node_modules`。因此：
>
> - 传入路径的 basename 必须是 `node_modules`，否则复制后的目录名不对，构建仍会找不到依赖；
> - 直接执行 `bash setup --frontend --node node_modules`（在 `web_app` 下）实际指向 `web_app/node_modules`，这是可用的；若已把依赖放在 `web_app/frontend/node_modules`，则应传 `--node frontend/node_modules`（最终仍复制到 `web_app/node_modules`）。

##### 3.3.5.4 数据库导入

经过以上步骤，现在 Web 页面已经全部导入了，但是因为数据库中还没有数据，所以还不能看到信息。

memPrediction 的 Web 应用自带一个数据归档工具，只需要将数据归档工具部署为一个定时任务，就可以把 `config.db_path` 下的 job 数据自动归档到 Elastic Search 中。

> **重要**：`setup --collect` 目前只支持 lsfMonitor 的 **sqlite** 数据（按天 `<YYYYMMDD>.db`，且含 `job_info`/`requested_resources` 列的 `job` 表），并要求 `config.job_format = 'sqlite'`。memPrediction 自带的 CSV 产物以及 JSON 数据**不能**直接作为 `web_app/backend/dataCollector --job` 的输入（`dataCollector.py` 会按 lsfMonitor 的列名删除字段，对 CSV/JSON 会失败）。如需归档 memPrediction 自身 CSV 数据，需先转换为 lsfMonitor sqlite 格式。

该定时任务的 crontab 不需要额外配置环境变量，仅配置定时任务即可：`59 22,23 * * * ${INSTALL_PATH}/web_app/setup --collect`，需要将其中的 `${INSTALL_PATH}` 更改为安装路径。

以下是一个 crontab 的范例：

```bash
# For memPrediction web data Collect
59 22,23 * * * /ic/software/tools/memPrediction/web_app/setup --collect
```

### 3.4 工具效果演示

在添加了该内存预测服务的 LSF 系统中提交 job 时，如果用户没有设置内存，会自动帮助用户进行内存预测，并提示用户该 job 的内存预留量：

```bash
[root@openlava-master etc]# bsub -q test ls
memPrediction: The recommended rusage memory value is: 120768MB.
Job <35747> is submitted to queue <test>.
```

可以看到，memPrediction 的内存预测服务为该 job 预测的 max memory 为 **120768MB**（约 118GB），并会为该 job 自动预留内存。预测值的精度取决于模型质量和训练数据（演示时模型尚未充分训练，对 `ls` 这类小命令的预测值会明显偏大，模型评估方法见 4.3.3），可以使用 `bjobs -UF <jobid>` 查看是否确实为该 job 预留了内存：

```bash
[root@openlava-master etc]# bjobs -UF 35747

Job <35747>, User <root>, Project <default>, Service Class <mysla>, Status <PEND>, Queue <test>, Command <ls>, Job
Description <ALLOC_MEMORY_USER=memPrediction(reset=120768MB)>,
Esub <mem_predict>
Fri Jun 14 13:48:43: Submitted from host <openlava-master>, CWD
</ic/software/tools/lsf_test/10.1/linux3.10-glibc2.17-x86_64/etc>,
Requested Resources < rusage[mem=120768]>;
  PENDING REASONS:
  Job requirements for reserving resource (mem) not satisfied: 2 hosts;

  SCHEDULING PARAMETERS:
            r15s   r1m   r15m   ut      pg    io   ls    it   tmp
  swp    mem
  loadSched  -     -     -     -       -     -    -     -    -
  -       -
  loadStop   -     -     -     -       -     -    -     -    -
  -       -

  RESOURCE REQUIREMENT DETAILS:
  Combined: select[type == local] order[r15s:pg]
  rusage[mem=120768.00]
  Effective: -
```

可以看到，在查询结果中，虽然用户没有为这个 job 预留内存，但是在提交上去的 job 中，该 job 的内存预留值为 **120768MB**（约 118GB）。

---

## 四、工具介绍

memPrediction 包含四个不同的工具，如下：

- **数据采集工具 sample**：用于采集 LSF job 的信息，数据将按天分割保存，用于数据的分析和训练。
- **数据分析工具 report**：分析 LSF job 的信息，包括 LSF 总体的内存预留情况（提交 job 时的 `-R "rusage[mem=$MEM]"`），cpu 预留情况（提交 job 时的 `-n $SLOTS`）。
- **模型训练工具 train**：通过机器学习的方法，用 LSF job 的数据训练一个 memory 模型，用于预测一个 job 的 max memory。
- **内存预测工具 predict**：使用训练好的 memory 模型，对新提交的 job 进行 max memory 的预测。

### 4.1 sample: 数据采集工具

memPrediction 提供采样工具 **sample**，sample 工具可以将 LSF 的 job 信息按天采集为一个 csv 文件。sample 位于 memPrediction 安装目录下的 `bin/sample`，安装后可以直接引用。如果使用环境中配置了 modules，则可以通过 `module load` 的方式引用 sample。

> **注**：memPrediction 兼容 lsfMonitor 中的 bsample 工具进行的 LSF job 信息采样。lsfMonitor 当前只写 sqlite（不再写 JSON），如果已经使用了 `bsample -j` / lsfMonitor 进行 job 信息采样，只需在配置文件 `config.py` 中修改如下两个值，即可直接使用 lsfMonitor 采样的信息，无需使用 memPrediction 自带的采样工具：
>
> - **db_path**：修改为 lsfMonitor 采样输出的 job 数据目录（按天的 `<YYYYMMDD>.db` 文件）
> - **job_format**：修改为 `'sqlite'`
>
> ```python
> # job infomation database save directory, format: csv/sqlite.
> db_path = "<lsfMonitor 数据根目录>/db/lsf/<CLUSTER>/job"
> # Specify job database format
> job_format = 'sqlite'
> ```
>
> 与 3.3.1 同理：`<CLUSTER>` 为该集群名（如 `IC_CLUSTER`），目录下应只有形如 `20261117.db` 的 sqlite 日库。**不要照抄历史示例路径 `/ic/software/cad_data/it/lsfMonitor/db/IC_CLUSTER/job`**，那里现存的是 v1.0.1 版本的 JSON 产物，配 `job_format = 'sqlite'` 读不到数据。
>
> `job_format` 代码层面支持 `'csv'` / `'json'` / `'sqlite'`（`'json'` 仅为旧数据格式保留），但 lsfMonitor 只输出 sqlite，请统一使用 `'sqlite'`。

#### 4.1.1 帮助信息

sample 的帮助信息如下：

```bash
[root@ic-admin2 memPrediction]# bin/sample -h
usage: sample.py [-h] [-c] [-d]

options:
  -h, --help   show this help message and exit
  -c, --csv    Sample done job info and save as csv file
  -d, --db     Sample done job info and save as sqlite
```

参数说明：

- **csv (-c)**：以 csv 格式保存收集到的 LSF 信息（`job_info_<YYYYMMDD>.csv`），**推荐用这种方法去收集**。
- **db (-d)**：以 sqlite 格式保存收集到的 LSF 信息。文件名为 `<YYYY_MM>.db`（按月一个库，例如 `2024_06.db`），每天的数据写入以日期命名的表（表名 `<YYYYMMDD>`，例如 `20240614`）。**注意：当前 report/train/Web dataCollector 只消费 lsfMonitor 的 `<YYYYMMDD>.db` + `job` 表，不读取 `sample -d` 的产物，因此 `-d` 的输出仅作留存/自行查询用**；要参与分析与训练，请使用 `sample -c` 或 lsfMonitor 的 sqlite 数据。特别地，`job_format='sqlite'` 时 `bin/train` 会把数据目录中的**每个文件名**按 `%Y%m%d` 解析：不符合该命名或不是合法 sqlite 的文件（如 `2024_06.db`、`.gitignore`）会被**逐条静默跳过**（`merge_data()` 内的 `except Exception: pass`），不会中止训练，但这些文件里的数据不会被读入；`bin/report` 则先用 `name.isdigit() and len(name) == 8` 预过滤，行为一致。因此把 `sample -d` 的产物与 lsfMonitor 日库放在同一目录**不会报错，但也不会被使用**——为避免误以为数据已参与分析，建议分开存放。
- **不指定 `-c` 或 `-d`**：进程会直接静默退出（无任何输出/动作）。

#### 4.1.2 采样范例

下面给到一个 sample 的采样范例，这次采样数据将以 csv 格式保存（请注意，LSF 默认是不允许 root 账号使用的，需要配置才能放开权限）：

```bash
[root@ic-admin2 memPrediction]# ./bin/sample -c
[2024-06-14 10:06:58] *Info*: >>> Sampling job info ...
[2024-06-14 10:09:13] *Info*:     Done ( 82917 jobs).
sampling_csv cost time: 135.64 s
```

采集到的数据会按天保存到 db_path 下：

```bash
[root@ic-admin2 memPrediction]# ls db/job_db/
job_info_20240614.csv
```

#### 4.1.3 定时采样

我们推荐用 crontab 来定时采样（Jenkins 类似），定时任务实际上在每天 23:59 采样一次即可（抓取当天 finished jobs），为防止意外我们在 22:59 多采样一次。

下面是一个示例：

```bash
[root@ic-admin2 memPrediction]# crontab -l
SHELL=/bin/bash
PATH=/ic/software/tools/python3/3.12.12/bin:/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/etc:/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin:/bin:/sbin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin
LSF_SERVERDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/etc
LSF_LIBDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/lib
LSF_BINDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin
LSF_ENVDIR=/ic/software/tools/lsf/conf

# For memPrediction, sample job info.
59 22,23 * * * /ic/software/tools/memPrediction/bin/sample -c
```

请注意，crontab 中默认是没有任何环境的，所以需要在 crontab 中设置好 PATH 等变量，否则 sample 中引用的 bjobs 等工具无法生效。这些变量可以通过如下方式获取：

```bash
[root@ic-admin2 memPrediction]# echo $SHELL
/bin/bash
[root@ic-admin2 memPrediction]# echo $PATH
/ic/software/tools/python3/3.12.12/bin:/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/etc:/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin:/bin:/sbin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin
[root@ic-admin2 memPrediction]# env | grep LSF
LSF_SERVERDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/etc
LSF_LIBDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/lib
LSF_BINDIR=/ic/software/tools/lsf/10.1/linux3.10-glibc2.17-x86_64/bin
LSF_ENVDIR=/ic/software/tools/lsf/conf
```

#### 4.1.4 采样数据库

在 config/config.py 配置的 `db_path` 下面，可以找到该次采样得到的数据，该路径默认在安装路径下的 `db/job_db` 文件夹下。

`sample -c` 得到的数据保存为 `job_info_<YYYYMMDD>.csv` 文件，例如今天是 2024 年 6 月 14 日，采集到的数据将保存在 `job_info_20240614.csv` 中。如果是今天的首次采样，将创建新文件；如果文件已存在，新采样的数据在去重后追加到该文件中。

`sample -d` 得到的数据按月写入 `<YYYY_MM>.db`（例如 `2024_06.db`），每天的数据写入以日期命名的表 `<YYYYMMDD>`（例如 `20240614`）。该产物当前不被 report/train/Web 读取，仅作留存。

采样采集的是今天到采样时间点为止最终状态为 **"DONE"、"EXIT"** 的 job。采集字段（即 `sample.py` 中的 `head_list` 顺序，共 18 项）如下：

| Sampling item | Description |
|---|---|
| **job_id** | LSF job 的 job id，用于检查是否收集到了相同的 job |
| **started_time** | LSF job 开始的时间 |
| **job_name** | job 在提交的时候通过 `-J` 指定的 job name |
| **user** | job 的 user |
| **status** | job 在结束时候的状态，采集的 job 中为"DONE"或者"EXIT" |
| **project** | job 在提交时候指定的 `-P`，为该 job 指定的项目 |
| **queue** | job 提交到的队列（`-q`） |
| **cwd** | job 在提交时候的路径，例如在家目录下提交，目录为 ~ 的路径 |
| **command** | job 具体的 command，例如 `sleep 10`，`innovus -stylus` 等 |
| **rusage_mem** | 在提交 job 的时候指定 `-R "[rusage=$rusage_mem]"` 的值，为用户为该 job 预留的 memory |
| **max_mem** | job 在运行过程中使用的最大内存，代码统一换算为 **MB**，也是模型预测的目标值 |
| **avg_mem** | job 在运行过程中使用的平均内存，统一为 **MB** |
| **finished_time** | job 结束的时间，因为只采集 DONE、EXIT 的 job，一定会存在一个正常完成或者异常退出的时间 |
| **job_description** | job 在提交时候指定的 `-Jd`，也就是对该 job 的描述 |
| **interactive_mode** | job 在提交时是否使用了 interactive 模式，如果使用了 interactive 模式的话为 True，如果不是的话为 False |
| **cpu_time** | job 一共使用了多少 cpu time，单位为 s |
| **span_hosts** | job 在提交时候 `-R` 指定的 `"[span_hosts=$span_hosts]"` 数量 |
| **processors_requested** | job 在提交时候指定的 `-n`，为用户给 job 指定的 slots 数量，如果不指定的话，这里是 1 |

### 4.2 report: 数据分析工具

report 位于 memPrediction 安装目录下的 `bin/report`，安装后可以直接引用。如果使用环境中配置了 modules，则可以通过 `module load` 的方式引用 report。

数据分析支持对 **memory 预留情况**和 **cpu 预留情况**的分析。

> **注意**：数据分析的前提是，在想要分析的时间段中，已经采用数据采样的工具进行了数据采集。在采集到的数据基础上，才可以进行进一步的数据分析。

#### 4.2.1 帮助信息

```bash
[root@ic-admin2 memPrediction]# bin/report -h
usage: report.py [-h] [-st START_DATE] [-et END_DATE] [-db DB] [-m] [-c]
                 [-min_rt MIN_RUNTIME]

options:
  -h, --help            show this help message and exit

rusage rpt csv:
  -st START_DATE, --start_date START_DATE
                        analysis rpt from start date, format: YYYY-mm-dd, default 30days ago
  -et END_DATE, --end_date END_DATE
                        analysis rpt to end date, format: YYYY-mm-dd, default today
  -db DB                directory path including all job data
  -m, --memory          memory analysis
  -c, --cpu             cpu analysis
  -min_rt MIN_RUNTIME, --min_runtime MIN_RUNTIME
                        only include jobs with runtime greater than this value (minutes), default 0
```

数据分析来自于数据库中采集的 job 信息。可以选定想要分析的时间段，将最早的一天定义为 start date，将最晚的一天定义为 end date，可以在命令行按照如下方式指定：

- **start_time (-st)**：数据的开始日期，不指定的话默认为即时起的三十天之前，需要用 `YYYY-mm-dd` 的方式去指定。
- **end_date (-et)**：分析数据的结束日期，不指定的话默认为当天，需要用 `YYYY-mm-dd` 的方式去指定结束日期。
- **db**：存放采集到的 job 信息的路径，如果不定义的话，默认为在 config 中定义的 db_path。
- **memory (-m)**：对该时间段内的 job memory 预留情况进行分析。
- **cpu (-c)**：对该时间段内的 job cpu 预留情况进行分析。**`-m` 与 `-c` 互斥**：同时给出时只执行 memory 分析（代码为 `if args.memory: ... elif args.cpu: ...`），cpu 分析被静默跳过；两者都不给时只打印 "Please specific analysis cpu or memory!"，不产出任何文件。
- **min_runtime (-min_rt)**：只统计运行时长大于该值（单位：**分钟**）的 job，默认为 0（不过滤）。**仅对 `-m` 内存分析生效，`-c` CPU 分析不使用该值**。内存分析按 job 的 `finished_time - started_time` 过滤；跨年的负数时长会按 +365 天修正。

> **数据过滤口径**：report 读入数据时会统一只保留 `status == DONE` 的 job（EXIT 的内存峰值可能不完整）；cpu 分析还会额外剔除 `processors_requested == 1`（单核）以及运行时长为 0 的 job。
>
> **预测量对比的口径**：`error.table` 与"预测对比"系列图表的 `human` 分组是 `pre_mem == 0` 的 job（即未经过 esub 预测、按人工预留评估）。当统计区间内**所有** job 都带预测值（`pre_mem != 0`，例如 esub 已设为集群默认），或 `-min_rt` 过滤后没有剩余数据时，这两组样本为空，此时对应指标按 **0** 计入 `error.table`（不会中断报告生成），`predict_memory.table` 的 human 列会留空。这是正常降级，不是数据错误。

#### 4.2.2 memory 分析

在不指定时间和数据库参数的情况下，通过 `-m` 参数可以获取最近 30 天的 memory 分析报告。

```bash
[root@ic-admin2 memPrediction]# bin/report -m
...
[2024-06-14 11:07:36] *Info*: Report Path: rusage_mem_analysis_from_2024-05-15_to_2024-06-14.md
```

生成的数据如下：

```bash
[root@ic-admin2 memPrediction]# ls db/report_db/
pictures_memory  rusage_mem_analysis_from_2024-05-15_to_2024-06-14.md  tables_memory
```

##### 4.2.2.1 memory 分析报告

报告默认生成在 `db/report_db` 下面，格式为 markdown，包含 overall histogram、overall scatter、rusage difference sum、rusage difference in value、rusage difference in rate、non rusage memory analysis、tolerance pie chart 等分析图表。

该报告使用工具默认的 memory 分析报告模板，分析报告模板可以在 config 中的 `report_template` 指定。

模板中可以直接引用下列变量（生成报告时会被替换为对应的图片/表格路径或日期）：

| 类别 | 变量 |
|---|---|
| 日期 | `$START_DATE`、`$END_DATE` |
| 图片 | `$OVERALL_HISTOGRAM`、`$OVERALL_SCATTER`、`$DIFFERENCE_SUM_HISTOGRAM`、`$DIFFERENCE_VALUE_HISTOGRAM`、`$DIFFERENCE_RATE_HISTOGRAM`、`$NON_RUSAGE_MEMORY_HISTOGRAM`、`$MEM_EFFICIENT_INVERSE`、`$TOLERANCE_RUSAGE_USER_PIE`、`$MEM_RUNTIME_PIE`、`$MEM_RUNTIME_UNDER_PIE`、`$UNDER_RUASGE_HISTOGRAM` |
| 图片（预测对比，需存在 `pre_mem` 数据） | `$ML_PRE_SCATTER`、`$PRE_DIFFERENCE_SUM_HISTOGRAM`、`$PRE_DIFFERENCE_VALUE_HISTOGRAM`、`$PRE_DIFFERENCE_RATE_HISTOGRAM` |
| 表格 | `$TOTAL_OVER_RUSAGE_MEMORY_TABLE`、`$TOTAL_UNDER_RUSAGE_MEMORY_TABLE`、`$TOLERANCE_PIE_CHART_TABLE`、`$MEM_RUNTIME_TABLE`、`$MEM_RUNTIME_UNDER_TABLE`、`$UNDER_RUSAGE_TABLE`、`$ERROR_TABLE` |

> 注意：`$RUASGE_USER_MIX`、`$RUASGE_USER_TABLE`、`$RUSAGE_USER_PIE`、`$ABSOLUTELY_PIE_CHART_TABLE` 在代码中有赋值方法，但默认 `analysis()` 流程未调用，模板引用后不会被替换，请勿使用。
>
> 另：预测对比（predict）的表格/图表在代码中注册的键名是 `PREDICT_MEMORY_TABLE` / `PREDICT_MEMORY_CHART`（**没有 `$` 前缀**），默认模板未使用，自定义模板如需引用需按该字面量书写。

##### 4.2.2.2 memory 分析图表

- **overall histogram**：整体 job 的 memory 预留情况条形图，展示了在各个区间内 job 真实的 max memory 分布情况和用户预留的 rusage memory 分布情况。

- **overall scatter**：整体 job 的 memory 预留情况散点图，展示了在各个 job 真实的 max memory 分布情况和用户预留的 rusage memory 总体分布情况。

- **rusage difference sum**：job 的 max memory 和对应的用户预留的 rusage memory 差值在各个区间的和。也就是每个区间内的 job 预留多了的 memory 的总和。

- **rusage difference in value**：各个区间内 job 的（用户预留 rusage memory - job 真实 max memory）的平均值，反映每个区间预留的平均误差。

- **rusage difference in rate**：各个区间内 job 的（用户预留 rusage memory - job 真实 max memory）/ job 真实 max memory * 100% 的平均值，反映每个区间预留的平均误差率。

- **non rusage memory analysis**：在各个区间内，job 没有预留 memory 的数量。

- **tolerance pie chart**：首先定义每个 job 的“多预留”与容许范围。
  - **多预留量**：`over_diff_mem = max(0, rusage_mem - max_mem)`（`report.py` 列名即 `over_diff_mem`，即多预留部分；欠预留记为 0）。
  - **判定条件**：当 `over_diff_mem > (1 + tolerance) × max_mem` 时，才认为该 job 超出容忍范围，并计入**完整的 `over_diff_mem`**（不是只计超出容忍线的那部分）；否则计 0。
  - **容忍倍数按 job 真实 max_mem 的 2 的幂分档**（`tolerance_list = [4, 3, 2, 1, 1, 0.5, 0.5, 0.3, 0.3, 0.3, 0.3]`，实际容许倍数为 `1 + tolerance`）。分档判定是**左右都闭合**的区间 `2^n <= max_mem <= 2^(n+1)`，因此恰好等于 2 的幂的 max_mem 归入较低（较宽松）那一档，例如 2GB 走第一档 ×5 而非第二档 ×4：
    - max_mem 在 **[1, 2]GB**：容许 ≤ max_mem × 5
    - **[2, 4]GB**（2GB 已被上一档接管，实际生效为 (2, 4]）：容许 ≤ max_mem × 4
    - [4, 8]GB：容许 ≤ max_mem × 3
    - [8, 16]GB：容许 ≤ max_mem × 2
    - [16, 32]GB：容许 ≤ max_mem × 2
    - [32, 64]GB：容许 ≤ max_mem × 1.5
    - [64, 128]GB：容许 ≤ max_mem × 1.5
    - [128, 256]GB：容许 ≤ max_mem × 1.3
    - [256, 512]GB：容许 ≤ max_mem × 1.3
    - [512, 1024]GB：容许 ≤ max_mem × 1.3
    - [1024, 2048]GB：容许 ≤ max_mem × 1.3
    - **max_mem < 1GB 或 > 2048GB：不做判定（计 0）**
  - 选择容忍范围外多预留情况最多的 **10** 位用户绘制饼图（其余归入 others），对应表格则列出前 **30** 位用户。

#### 4.2.3 cpu 分析

在不指定时间和数据库参数的情况下，通过 `-c` 参数可以获取最近 30 天的 cpu 分析报告。

```bash
[root@ic-admin2 memPrediction]# bin/report -c
...
[2024-06-14 11:09:59] *Info*: Data process done.
```

单独执行 `report -c` 只生成 cpu 产物；memory 产物（`pictures_memory`、`tables_memory` 及 markdown 报告）来自 `report -m`，不会由 `-c` 产生。生成的数据如下：

```bash
[root@ic-admin2 memPrediction]# ls db/report_db/
pictures_cpu  tables_cpu
```

**cpu 分析无法提供典型的分析项内容，因此不会生成报告，但是会生成一些统计图表备查**，会生成在 db/report_db 下的 `pictures_cpu` 和 `tables_cpu` 目录中。

##### 4.2.3.1 cpu 分析图表

- **over processors requested user pie**：先解释 cpu 预留的计算方法：
  - **requested processors**：预留的 cpu，用户在提交 job 的时候 `-n` 指定的参数。
  - **used processors**：实际使用的 cpu，用户 job 正常结束后，`cpu time / run time = used processors`。
  - **cpu utilization**：cpu 利用率，`used processors / requested processors = cpu utilization`。
  - **多预留的 cpu**：`0.7 × requested processors − used processors`，小于 0 时按 0 计（即认为保留 30% 的余量后仍多预留的部分才计为浪费）。
  - **统计范围**：cpu 分析会剔除 `processors_requested == 1` 的单核 job（以及运行时长为 0 的 job），因此单核 job 不参与上述统计。

  选择多预留情况最多的十位用户，展示多预留 cpu 数量的占比。

### 4.3 train: 模型训练工具

train 位于 memPrediction 安装目录下的 `bin/train`，安装后可以直接引用。如果使用环境中配置了 modules，则可以通过 `module load` 的方式引用 train。

#### 4.3.1 帮助信息

```bash
[root@ic-admin2 memPrediction]# bin/train -h
usage: train.py [-h] [-st START_DATE] [-et END_DATE] [-db DATA_PATH] [--training_cfg TRAINING_CFG]

options:
  -h, --help            show this help message and exit

training model:
  -st START_DATE, --start_date START_DATE
                        analysis rpt from start date, format: YYYY-mm-dd, default 60 days ago
  -et END_DATE, --end_date END_DATE
                        analysis rpt to end date, format: YYYY-mm-dd, default today
  -db DATA_PATH, --data_path DATA_PATH
                        directory path including all training data
  --training_cfg TRAINING_CFG
                        config for training model parameter, format: yaml
```

训练数据来自于数据库中采集的 job 信息。注意：训练只使用最终状态为 **DONE** 的作业，状态为 **EXIT** 的作业（异常退出，内存峰值不完整）会被自动过滤，因此训练样本量可能小于同期的采样总量。由于采集数据是按天分割的，所以需要指定取数据库中的哪天到哪天的数据作训练数据。将最早的一天定义为 start date，将最晚的一天定义为 end date，可以在命令行按照如下方式指定：

- **start_time (-st)**：数据的开始日期，不指定的话默认为即时起的六十天之前，需要用 `YYYY-mm-dd` 的方式去指定。
- **end_date (-et)**：训练数据的结束日期，不指定的话默认为当天，需要用 `YYYY-mm-dd` 的方式去指定结束日期。
- **db**：存放采集到的 job 信息的路径，如果不定义的话，默认为在 config 中定义的 db_path。
- **--training_cfg**：模型训练的 config 文件路径，如果不指定的话默认使用工具自带的 config 进行训练。

#### 4.3.2 模型训练

模型训练支持使用指定数据集，指定数据集的指定时间段进行训练，并且可以通过更改模型训练的 config 来调整模型训练的参数。

##### 4.3.2.1 默认参数

使用 config 定义的 db_path 中，从 60 天前到现在的数据进行训练。

```bash
[root@ic-admin2 memPrediction]# bin/train
...
```

##### 4.3.2.2 指定时间段

使用 config 中定义的 db_path，选择 2024 年 4 月 1 日到 2024 年 4 月 30 日的数据进行训练。

```bash
[root@ic-admin2 memPrediction]# bin/train -st 2024-04-01 -et 2024-04-30
```

##### 4.3.2.3 指定数据路径

使用自定义路径 `$DB_PATH` 中的数据进行训练。

```bash
[root@ic-admin2 memPrediction]# bin/train -db $DB_PATH
```

##### 4.3.2.4 指定模型训练 config

使用自定义的模型 config 文件 `$CONFIG_PATH` 进行训练。

```bash
[root@ic-admin2 memPrediction]# bin/train --training_cfg $CONFIG_PATH
```

#### 4.3.3 模型训练结果

模型训练结束后会打印该模型训练用时，以及评估指标 RMSE（日志中标签写作 `Training mse is ...`，实际值为均方根误差）等。训练日志默认写到 `/tmp/memPrediction.<user>.train.log`（可用环境变量 `MEM_PREDICTION_TRAIN_LOG` 覆盖），同时会创建 `/tmp/memPrediction` 临时目录；日志权限会被置为 600。

```bash
[2024-06-14 11:16:54] *Info*: Training mse is 2.692679581837349 ...
[2024-06-14 11:16:54] *Info*: max mem interval value counts is
  max_mem_interval
(-inf, 1.0]      570
(1.0, 2.0]       152
(2.0, 4.0]        26
(4.0, 8.0]        14
(8.0, 16.0]       12
(16.0, 32.0]       4
(32.0, 64.0]       3
(64.0, 128.0]      2
(128.0, 256.0]     0
(256.0, 512.0]     0
(512.0, inf]       0
Name: count, dtype: int64
main cost time: 188.43 s
```

模型的训练结果会存放在 config 中定义的 `model_db_path` 中，文件夹名称为模型训练的开始时间点。例如从 2024 年 6 月 14 日 11 点 13 分开始训练，就会在 model_db_path 下生成一个 `2024_06_14_11_13` 的文件夹，里面存放了模型训练的结果。

```bash
[root@ic-admin2 memPrediction]# ls db/model_db/2024_06_14_11_13/
cat_encs  config  model  rpt
```

模型文件中包含四个部分，分别为 **cat_encs、config、model、rpt**。这些文件都是模型训练完成后自动生成的。

##### 4.3.3.1 cat_encs

cat_encs 文件夹下面存放了模型在训练之前，将数据进行编码的编码文件。

在预测中要使用同样的编码映射表进行编码，因此在这个文件夹下存放了原始映射表的二进制文件，在使用这个模型进行预测的时候，会将这个文件 load 到脚本中。

```bash
[root@ic-admin2 memPrediction]# ls db/model_db/2024_06_14_11_13/cat_encs/
cat_encs.file
```

##### 4.3.3.2 config

config 文件夹下存放了 config 文件，定义了该模型的相关参数，包括这个模型训练使用的参数，模型训练集的因子，模型和子模型文件的路径，模型训练集的规模等。在 memory 的预测中，config 定义了预测的基本行为和调用模型时候模型的文件路径。

```bash
[root@ic-admin2 memPrediction]# ls db/model_db/2024_06_14_11_13/config/
config
```

##### 4.3.3.3 model

model 文件夹中存放了 memory 预测模型（xgboost/pickle，二进制）、词向量子模型和用户字典。在使用这个模型进行预测的时候，会将这些模型文件 load 到脚本中。

```bash
[root@ic-admin2 memPrediction]# ls db/model_db/2024_06_14_11_13/model/
command_glove.model.txt   command_word2vec.model  cwd_glove.model.txt
job_name_glove.model.txt  job_name_word2vec.model  xgb_reg.model
cwd_word2vec.model        user_df.dic
```

> GloVe 以 word2vec **文本格式**保存，文件名是 `<列名>_glove.model.txt`（代码中 `model_path` 再加 `.txt`）；代码会构造 `<列名>_glove.corpus` 路径，但从不会真正写出该文件。

##### 4.3.3.4 rpt

rpt 文件夹中，存放了一个关于模型的 rpt 文件。

```bash
[root@ic-admin2 memPrediction]# ls db/model_db/2024_06_14_11_13/rpt/
rpt
```

该文件中存放了模型评估的结果，主要包括：

- **RMSE**（均方根误差，Root Mean Square Error；**不是**均方误差，MSE 才是均方误差）
- **memory 分段的平均误差和平均误差率**

一个 rpt 的示例如下，一般会使用该文件作为模型评价的标准，选择结果较好的模型用于预测：

```
The RMSE is 2.692679581837349
+---------------+---------------+---------------+---------------------+
|max_mem_interval|  max_mem_num  |pre_mem_diff   | pre_mem_diff_rate   |
+---------------+---------------+---------------+---------------------+
|(-inf, 1.0]    |           570 |      0.489297 |                 nan |
|(1.0, 2.0]     |           152 |     -0.214242 |               -13.8 |
|(2.0, 4.0]     |            26 |     -1.19787  |              -40.8868|
|(4.0, 8.0]     |            14 |      1.34473  |                9.86984|
|(8.0, 16.0]    |            12 |     -5.92496  |              -52.8352|
|(16.0, 32.0]   |             4 |    -13.4383   |                   ...|
|(32.0, 64.0]   |             3 |    -20.7077   |                   ...|
|(64.0, 128.0]  |             2 |    -15.6559   |                   ...|
|(128.0, 256.0] |             0 |           nan |                   ...|
|(256.0, 512.0] |             0 |           nan |                   ...|
|(512.0, inf]   |             0 |           nan |                   ...|
+---------------+---------------+---------------+---------------------+
```

在这个结果中，**RMSE 是均方根误差（Root Mean Square Error），这个值越小，代表模型越好**；代码内部先计算 MSE（均方误差 mean squared error），再对其开平方得到 RMSE。

下面的表格中，第一列代表的是 job max memory 的区间；第二列代表测试集有多少数据落在这个区间；第三列代表平均误差，也就是该区间的 job max memory 的（模型预测值 - 真实值）的平均值；第四列指的是平均误差率，也就是该区间的（预测值 - 真实值）/ 真实值 * 100% 的平均数。

**平均误差和平均误差率绝对值越小，模型越好。**

模型的选择需要综合以上三个数据进行考虑。

#### 4.3.4 调整模型训练参数

memPrediction 中，config 下存放了一个默认的 `training.config.yaml`，用于定义模型训练的参数。其中使用的参数已经经过 fine-tuning，在大多数情况下能够得到较好结果。**默认配置不做向量聚类**（所有 `cluster` 行均被注释掉），需要聚类效果时应手工取消对应注释。

但是如果有需要的话，也可以修改其中的一些参数，从而得到更符合当前情况的结果。

`training.config.yaml` 主要定义了如下参数：

**报告参数**

```yaml
# 这里定义了模型生成的报告（rpt）中，对 job 的 memory 预测情况进行评估
# 时候的 memory（GB）划分区间，可以通过增加或者删除的方式自由定义你想看
# 到的报告 memory 区间样式。
# 这里代表会分别统计 (-inf, 1], (1, 2], (2, 4], ..., (256, 512], (512, +inf)
# memory 区间内的 job 预测情况，生成报告
report:
    bins:
        - -.inf
        - 1
        - 2
        - 4
        - 8
        - 16
        - 32
        - 64
        - 128
        - 256
        - 512
        - .inf
```

修改范例：

```yaml
# 这里代表会分别统计 (-inf, 16], (16, 32], (32, 64], (64, 100], (100, 200], (200, +inf)
# memory 区间内的 job 预测情况，生成报告
report:
    bins:
        - -.inf
        - 16
        - 32
        - 64
        - 100
        - 200
        - .inf
```

**交叉验证参数**

```yaml
# 这里定义了训练集和测试集的比例，test_size 是测试集所占的比例，
# train_size 是训练集所占的比例
# 这里代表了使用 99% 的数据作为训练集，1% 的数据作为测试集，数据不太
# 充足的时候推荐这个设置
cross_validation:
    test_size: 0.01
    train_size: 0.99
```

修改范例：

```yaml
# 这里代表了使用 90% 的数据作为训练集，10% 的数据作为测试集，数据充足
# 的时候推荐这个设置
cross_validation:
    test_size: 0.1
    train_size: 0.9
```

**子模型参数**

```yaml
# 定义了子模型的参数，此处支持 NLP 模型
# 默认对 job 的 cwd/command/job_name 信息都应用 Word2Vector 模型和
# GloVe 模型进行向量化处理；聚类默认关闭（cluster 行均被注释）
base_model:
    cwd:  # 模型处理的变量：job 信息中的 cwd
        word2vec:  # 使用的模型，支持 word2vec 和 glove，可以分开使用，也可以一起使用
            emb_size: 128  # word2vec 生成的向量维数，向量维数越多，生成越慢
#           cluster: 32   # 注释状态：默认不聚类；取消注释后设置聚类中心数量
        glove:
            emb_size: 128
#           cluster: 32
    command:  # 模型处理的变量：job 信息中的 command
        word2vec:
            emb_size: 128
#           cluster: 32
        glove:
            emb_size: 128
#           cluster: 32
    job_name:  # 模型处理的变量：job 信息中的 job_name
        word2vec:
            emb_size: 128
#           cluster: 32
        glove:
            emb_size: 128
#           cluster: 32
```

修改范例（**需手工取消注释启用聚类**；默认配置不聚类）：

```yaml
# 对向量进行聚类处理，并将聚类中心设置为 4
# 不对 job 的 job_name 信息做处理
base_model:
    cwd:
        word2vec:
            emb_size: 128
            cluster: 4
        glove:
            emb_size: 128
            cluster: 4
    command:
        word2vec:
            emb_size: 128
            cluster: 4
        glove:
            emb_size: 128
            cluster: 4
```

**额外编码字段参数**

默认模型对 `user`、`project`、`queue`、`day_of_weekday` 做类别编码，并使用 `cwd`/`command`/`job_name` 的文本特征。如果数据里有其他类别型字段需要参与训练，可以在 `training.config.yaml` 顶层增加：

```yaml
# 需要额外做 LabelEncoder 编码并作为模型因子的列名，默认不存在（不启用）
extra_encode_column_list:
    - interactive_mode
```

`bin/train` 与 `bin/predict` 都会读取该配置：训练时把列加入编码列表和因子列表。**预测时输入数据必须提供同名列**：缺失会在 `encode()` 中抛 `KeyError`，整次预测被捕获后降级为 1GB 对应单位的兜底值（而不是跳过该因子）。未配置时等价于空列表，不影响现有模型。

**采样策略参数**

```yaml
# 定义采样策略参数
# 这部分定义了对训练模型的训练集进行的采样处理，可以使得训练数据在各个
# 区间分布更均衡，有利于提高大内存 job 的预测精度
# 默认关闭
# Sampling:
#    max_mem:  # 以 max memory 作为采样的基准
#        status: True
#        bins:  # 将 max memory 划分到不同的区间，对区间进行采样
#            - -.inf
#            - 16
#            - 32
#            - 64
#            - 128
#            - .inf
#        over_sample:  # 采用过采样方法
#            status: True
#            method: SMOTE  # 使用 SMOTE 过采样方法进行采样
#            sampling_strategy: auto  # SMOTE 的采样策略
```

修改范例（取消掉注释则生效）：

```yaml
Sampling:
    max_mem:
        status: True
        bins:
            - -.inf
            - 16
            - 64
            - 128
            - .inf
        over_sample:
            status: True
            method: SMOTE
            sampling_strategy: auto
```

**模型训练参数**

```yaml
# xgboost 的模型参数，可以按需进行调节和增减
model:
    model_name: xgboost
    fitting_parameter:
        eval_metric: rmse
    training_parameter:
        max_depth: 15
        min_child_weight: 6
        n_estimators: 100
        objective: reg:tweedie
        seed: 64
        tweedie_variance_power: 1.2
```

> **注意 `fitting_parameter` 的三种情形**（`train.py` 的 `training_mem_model()`）：
>
> | `model` 段写法 | 实际行为 |
> |---|---|
> | 有 `fitting_parameter`，但**不含** `early_stopping_rounds`（即默认配置，只写 `eval_metric`） | 调用 `self.model.fit(X_train, y_train)`，`fitting_parameter` 整个丢弃不生效。默认配置走这条路径，训练正常 |
> | 有 `fitting_parameter` 且**含** `early_stopping_rounds` | 把**整个** `fitting_parameter` 字典（含 `eval_metric`、`early_stopping_rounds`）作为 `fit()` 的关键字参数传入 |
> | **完全删除** `fitting_parameter` | `fit()` **根本不会被调用**，脚本仍会 `pickle.dump` 一个未训练的模型，随后在评估阶段抛 `NotFittedError` 并以退出码 1 结束（`tools/update` 的完整性门禁会跳过这些残缺目录，不会发布） |
>
> **已知限制**：本版本配套的 xgboost 3.0.5 中 `XGBRegressor.fit()` 已不再接受 `eval_metric` / `early_stopping_rounds` 关键字，第二种写法会直接报 `TypeError: XGBModel.fit() got an unexpected keyword argument 'eval_metric'` 并退出。因此**当前不要在 `fitting_parameter` 中配置 `early_stopping_rounds`**，保持默认配置（仅 `eval_metric`）即可正常训练。

修改范例：

```yaml
model:
    model_name: xgboost
    fitting_parameter:
        eval_metric: rmse
    training_parameter:
        max_depth: 15
        min_child_weight: 6
        n_estimators: 128
        objective: reg:tweedie
        seed: 64
        tweedie_variance_power: 1.3
```

#### 4.3.5 预测模型配置

一个模型训练好了以后，要将其用于 memory 的预测，有两种模型配置方法。

##### 4.3.5.1 config 配置

如果希望常驻预测 Web 服务（`tools/predict_web.py`）使用同一个模型，可以在 `config.py` 中配置该模型为 `predict_model`。安装时默认写为 `db/model_db/latest`；**首次 `tools/update` 发布成功后会被改写为具体模型目录**（例如 `db/model_db/2024_06_14_11_13`），之后不再保留 `latest` 字面量。命令行 `bin/predict -c` 不使用该配置（默认固定读 `model_db_path/latest/config/config`）。

注意：`bin/train` 只负责训练并产出模型目录，**不会自动切换 latest**。训练完成后需要执行 `tools/update`（或在 `tools/train.sh` 流程中自动执行）才会发布模型。`tools/update` 的发布规则如下：

- **完整性门禁**：只考虑目录名符合 `%Y_%m_%d_%H_%M` 的模型，且必须同时存在非空的 `rpt/rpt` 与可解析的 `config/config`；训练中断、缺少文件或 config 为空的模型不会被发布。
- **RMSE 门禁**：读取新模型 `rpt/rpt` 中的 `The RMSE is ...`，与 `config.predict_model` 当前指向模型的 RMSE 比较；新模型劣化超过 30%（`new_rmse > old_rmse × 1.3`）时拒绝发布。baseline 路径不存在视为首次发布；baseline 报告缺失或 `latest` 不是符号链接时 **fail closed**（直接报错退出，不会盲目发布）。旧 RMSE 接近 0（< 1e-6）时视为不可比，跳过该门禁。
- **绝对路径要求**：`config.predict_model` 必须是绝对的字面路径（不能是相对路径或含 `$` 变量），否则 fail closed。
- **原子发布与回滚**：通过门禁后先原子替换 `db/model_db/latest` 符号链接，再改写 `config.py` 中的 `predict_model`；如果 config 写入失败，会把 `latest` 回滚到原目标，避免“命令行读 latest、Web 读 config”两者不一致。被拒绝的模型不会生效。
- **并发控制**：通过 `db/model_db/.update.lock` 串行化，最多等待 60 秒（环境变量 `MEM_PREDICTION_UPDATE_LOCK_TIMEOUT` 可调整），超时报错退出。

```python
# prediction model config yaml
# 安装默认值（首次 tools/update 成功后会被改写为下面的具体目录）
predict_model = "/ic/software/tools/memPrediction/db/model_db/latest"

# tools/update 发布后的实际形态（示例）
# predict_model = "/ic/software/tools/memPrediction/db/model_db/2024_06_14_11_13"
```

正常情况下你都不需要修改这个设置；`tools/update` 会自动维护。也可以手工把它修改为你指定的模型目录（必须是绝对路径）。

##### 4.3.5.2 predict 命令行配置

如果只是测试模型的预测效果，可以直接在进行预测的时候，通过命令行的方法指定使用的模型。详细方法会在下文的"predict：内存预测工具"中介绍，**注意命令行中不可以直接指定模型文件夹，而是要直接指定该模型的 config 文件**，该文件为模型训练结束后自动生成的文件，存放于模型文件夹中的 config 文件夹中，也就是 `config/config` 文件。

### 4.4 predict: 内存预测工具

predict 位于 memPrediction 安装目录下的 `bin/predict`，安装后可以直接引用。如果使用环境中配置了 modules，则可以通过 `module load` 的方式引用 predict。

#### 4.4.1 帮助信息

```bash
[root@ic-admin2 memPrediction]# bin/predict -h
usage: predict.py [-h] [--job_yaml JOB_YAML] [-c CONFIG] [--job_name JOB_NAME]
                  [--cwd CWD] [--command COMMAND] [--project PROJECT]
                  [--queue QUEUE] [--started_time STARTED_TIME]
                  [--rusage_mem RUSAGE_MEM] [--user USER] [--extra] [-d]

options:
  -h, --help            show this help message and exit

predict job memory:
  --job_yaml JOB_YAML   job infomation in order to predict job max memory(gb)
  -c CONFIG, --config CONFIG
                        predict model config
  --job_name JOB_NAME   job name
  --cwd CWD             job exec path
  --command COMMAND     job command
  --project PROJECT     job project
  --queue QUEUE         job queue
  --started_time STARTED_TIME
                        job begin time
  --rusage_mem RUSAGE_MEM
                        job reserve memory
  --user USER           job submission user
  --extra               Using Other factors.
  -d, --debug           debug mode
```

参数说明：

- **config (-c)**：预测 memory 使用的模型配置文件。
  - 不指定的话，默认读取 **`model_db_path/latest/config/config`**（注意：**不是** `config.predict_model`；`config.predict_model` 只被常驻 Web 预测服务使用）。
  - 可以通过指定模型的 config 文件指定模型，例如使用 `2023_12_29_17_01` 这个模型，可以指定为 `-c 2023_12_29_17_01/config/config`。
- **job_yaml**：job 信息 yaml 路径，默认 `<当前工作目录>/job.yaml`。
- **rusage_mem**：job 预留内存，默认 `0`。
- **user**：提交用户，默认 `0`。
- **extra**：使用额外因子（`Using Other factors.`）。指定后会跳过“命令行字段齐全”的快速路径，直接读取 `--job_yaml`，并对训练时 `extra_encode_column_list` 中配置的额外字段参与预测。
- **输出单位**：预测结果默认以 `LSF_UNIT_FOR_LIMITS` 探测到的单位输出（KB/MB/GB/TB）；检测不到 LSF 环境时按 MB 处理。
- **失败降级**：各条失败路径的兜底值不同，请按实际场景理解：

  | 失败场景 | 输出值 | 说明 |
  |---|---|---|
  | 预测过程内部异常（如缺少 `extra_encode_column_list` 中的列） | 按单位换算的 **1GB**（MB 环境为 1024） | `PredictModel.predict()` 内 `except` 后取 `predict_memory = 1` 再换算 |
  | 模型 config 文件不存在 | **1**（不换算，MB 环境即 1MB） | `get_job_predict_memory()` 直接 `return 1`，**这是命令行唯一的"过小值"出口** |
  | `--job_yaml` 指向的文件不存在 | 按单位换算的 **1GB**（MB 环境为 1024） | 读取抛异常后由 `main()` 兜底换算 |
  | 其它未捕获异常 | 按单位换算的 **1GB**（MB 环境为 1024） | `main()` 的 `try/except` 兜底 |

  即：**除"模型 config 不存在"返回 1 之外，命令行其余失败路径都返回 1GB 对应单位值**。若用 `bin/predict` 替代 esub 做内存预留，务必先确认 `-c` 指定的 config 文件存在，否则会拿到 1MB。esub 走的是 HTTP 预测服务而非本命令行，其降级值由 `predict_web` 决定：常驻 Web 预测服务最外层异常时返回 **1024**（MB），esub 拿到的最小降级值即 1024MB。

预测工具提供两种读取 job 信息的方法，分别是**命令行指定**和 **yaml 文件指定**。

- **job_yaml**：常用于测试，存放了 job 的基本信息，格式为 yaml。一个 yaml 的示例如下：

```yaml
job_name: $JOB_YAML
user: $USER
project: $PROJECT
queue: $QUEUE
cwd: $CWD
command: $COMMAND
rusage_mem: $RUSAGE_MEM
started_time: $STARTED_TIME
```

参数含义如下：

| item | Description |
|---|---|
| **started_time** | LSF job 开始的时间 |
| **job_name** | job 在提交的时候通过 `-J` 指定的 job name |
| **user** | job 的 user |
| **project** | job 在提交时候指定的 `-P`，为该 job 指定的项目 |
| **queue** | job 提交到的队列（`-q`） |
| **cwd** | job 在提交时候的路径，例如在家目录下提交，目录为 ~ 的路径 |
| **command** | job 具体的 command，例如 `sleep 10`，`innovus -stylus` 等 |
| **rusage_mem** | 在提交 job 的时候指定 `-R "[rusage=$rusage_mem]"` 的值，为用户为该 job 预留的 memory |

- **命令行**：常用于在 LSF 中对 job 读取 job 信息并进行预测，包括以下参数：

| item | Description |
|---|---|
| **--started_time** | LSF job 开始的时间 |
| **--job_name** | job 在提交的时候通过 `-J` 指定的 job name |
| **--user** | job 的 user |
| **--project** | job 在提交时候指定的 `-P`，为该 job 指定的项目 |
| **--queue** | job 提交到的队列 |
| **--cwd** | job 在提交时候的路径 |
| **--command** | job 具体的 command |
| **--rusage_mem** | 用户为该 job 预留的 memory |
| **--extra** | 使用额外因子（改用 job_yaml 读取，并启用 extra 字段） |

> **注意**：命令行模式只有在 `job_name`、`user`、`queue`、`project`、`cwd`、`command`、`started_time` **全部非空**且未指定 `--extra` 时才生效；`--user` 默认值为 `0`（假值），因此命令行模式必须显式传入 `--user`，否则会自动回退为读取 `--job_yaml`。

#### 4.4.2 预测 memory

##### 4.4.2.1 使用 job_yaml

如果已经按上文所述，配置好了一个 job_yaml，可以按照以下命令对该 job 进行内存预测。

```bash
[root@ic-admin2 memPrediction]# bin/predict --job_yaml $JOB_YAML
```

##### 4.4.2.2 使用命令行

可以在命令行中传入 job 的相关信息。

```bash
[root@ic-admin2 memPrediction]# bin/predict --job_name $job_name \
    --user $user --started_time $started_time --command $command \
    --cwd $cwd --project $project --queue $queue
```

##### 4.4.2.3 指定预测模型

如果不想使用 config 中配置好的预测模型，比如在测试一个新训练好的模型的时候，可以使用 `-c` 指定想使用的模型的 config 文件。

```bash
[root@ic-admin2 memPrediction]# bin/predict -c $MODEL_CONFIG ...
```

#### 4.4.3 预测结果

作为验证，我们将已完成的 job 41602169 的信息填到 41602169.yaml，其实际最大使用 memory 为 268GB，内存预测结果如下。

```bash
[root@ic-admin2 memPrediction]# bin/predict --job_yaml 41602169.yaml
...
[2024-06-14 11:36:48] *Info*: predict max memory is 277801 MB
predict cost time: 0.83 s
277801
```

预测结果为 **277801 MB**，即 **271GB**，跟实际使用内存量（268GB）十分接近。

##### 4.4.3.1 获取预测结果

如果要使用 bash 脚本，获取预测到的 memory 的值，可以使用如下方法：

```bash
# 定义预测工具的位置
PREDICT_SCRIPT='/ic/software/tools/memPrediction/bin/predict'

# 对 job 进行预测
JOB_PREDICT_MEMORY_CONTENT=$($PREDICT_SCRIPT \
    --job_name $job_name \
    --user $user --started_time $started_time --command $command \
    --cwd $cwd --project $project --queue $queue 2>&1)

# 读取预测结果
JOB_PREDICT_MEMORY=$(echo "$JOB_PREDICT_MEMORY_CONTENT" | tail -n1)
```

这里的 `$JOB_PREDICT_MEMORY` 就是该 job 预测得到的 max memory 大小。

### 4.5 内存预测服务

如果在 LSF 中，直接使调用脚本的方式，获取 memory 预测值，速度会比较慢。此时，可以使用脚本提供的工具，使用 **gunicorn + flask** 的方式，部署 memory 预测的 web 服务，加快预测速度。

#### 4.5.1 web 服务搭建

首先，安装工具后，进入到安装路径下面的 tools 路径。

```bash
[root@ic-admin2 memPrediction]# cd tools/
[root@ic-admin2 tools]# ls -a
.  ..  .env  esub.mem_predict  esub.mem_predict.template
predict_gconf.py  predict_gconf.py.template  predict_web.py
predict_web.service  stopservice.sh  train.sh  update  update.py
web_startup.sh
```

其中 `.env` 是 systemd 服务使用的环境文件，`*.template` 是安装时用于生成 `predict_gconf.py` / `esub.mem_predict` 的模板（模板中的 `$IP`、`$PORT` 会被安装时的实际值替换）。

可以看到，tools 文件夹下包含了几个主要的文件：

- **predict_gconf.py**：定义了 web 服务的基本参数，在安装时候会随机生成一个当前机器没有被占用的端口号。如果该端口后来被占用了，或者需要部署其他服务，务必切换至其他可用的端口。**手动修改端口号后，在 esub.mem_predict 脚本中也需要修改请求端口为对应的端口号**。

```python
import gevent.monkey
gevent.monkey.patch_all()

debug = True
workers = 5
worker_class = "gevent"
bind='0.0.0.0:$PORT'  # 在这里修改端口号
```

- **predict_web.py**：使用 flask 搭建的 memory 预测 API。
- **predict_web.service**：web 服务的 service 服务文件，用于起 memory 预测的 web 服务。
- **stopservice.sh**：kill 掉该 web 服务的脚本。
- **web_startup.sh**：一键启动预测 web 服务的脚本。

需要一台 linux 机器用于起 web 服务。记住该机器的 ip 地址，调用 API 的时候需要使用该 ip。

- 将 `predict_web.service` 文件放入该系统中的 `/lib/systemd/system/` 目录下（`web_startup.sh` 实际执行的是 `cp -rf ... /lib/systemd/system/`；若使用该脚本则无需手工拷贝）
- 启动服务

```bash
systemctl start predict_web
```

- 停止服务

```bash
systemctl stop predict_web
```

部署好了 web 服务后，可以用如下方式去请求该 API，得到模型预测值。

```python
# 调用 memory 预测的 API
# 黄色部分为启动 web 服务的机器的 ip 地址
# 绿色部分为 web 服务使用的端口号
JOB_PREDICT_MEMORY_CONTENT=$(curl http://$IP:$PORT/memPrediction -s -X POST \
    --data-urlencode strated_time="$started_time" \
    --data-urlencode job_name="$job_name" \
    --data-urlencode command="$command" \
    --data-urlencode cwd="$cwd" \
    --data-urlencode user="$user" \
    --data-urlencode queue="$queue" \
    --data-urlencode project="$project")

# 判断 API 的请求是否成功
exit_code=$?

# 获取 memory 预测值
JOB_PREDICT_MEMORY=$(echo "$JOB_PREDICT_MEMORY_CONTENT" | tail -n1)
```

> **服务端失败降级**：`predict_web` 内部预测异常时返回 **1024**（通常按该环境的 LSF 内存单位理解，即 MB 环境下约 1GB），避免提交阶段拿不到值。
>
> **esub 请求超时**：`esub.mem_predict` 使用 `curl -m 3`（3 秒超时）；超时或返回非纯数字时直接跳过本次内存预留，不阻断作业提交。注意请求参数名沿用 `strated_time`（拼写如此，非 `started_time`），HTTP 服务端两种拼写都兼容。

### 4.6 memory 分析 Web 应用

如果已经部署了 memPrediction 的 Web 应用，就可以通过浏览器，使用部署好的前端界面的 URL 链接，直接访问到 memPrediction 的 Web 应用界面。如果还没有部署，需要参考第三章 3.3.5 Web 应用部署，进行部署，再使用。

Web 提供两个 memory 分析界面，一个是**用户内存使用分析界面**，一个是**任务内存分布分析界面**。

#### 4.6.1 用户内存使用

在浏览器中打开链接后，可以直接看到用户内存使用界面。

表格默认展示用户最近三个月内提交的 job 的 memory 分析信息，按照内存超用量（TB*H）进行倒序排序。可以根据需要重新设置表格上方的开始时间和结束时间，或者在用户一栏输入具体的用户名对某个用户进行搜索。

表格中的每一列都可以通过点击表格的标题栏，使表格按该列顺序进行升序或者降序排序。

表格中的数据统计方法如下：

- **内存超用量**：`Σmax(0, 预留内存 - 最大内存) * 任务时长`
- **内存不足量**：`Σmax(0, 最大内存 - 预留内存) * 任务时长`
- **平均任务时长**：`Σ任务时长 / 任务数量`
- **平均最大内存**：`Σ最大内存 / 任务数量`
- **平均预留内存**：`Σ预留内存 / 任务数量`
- **95 分位最大内存**：`elasticsearch avg(95_quantile_mem)`，即对查询区间内**有数据的天**的每日 95 分位值取平均（分母不是日历天数，缺数据的天不参与）。Web 侧（`dataCollector.py`）的日 95 分位用的是 **`quantile(0.95)`**；注意 `bin/report` 生成的 markdown 报告中同名列 `95_quantile_mem` 实际用的是 **`quantile(0.98)`**，两处口径不同，跨产物对比时不要直接相减
- **CPU 超用量**：`Σmax(0, CPU利用率 - 1)`（CPU利用率 = 实际使用核数/申请核数；该指标按 job 累计超出的比率，大于 0 表示实际用量超过申请）

饼状图与表格位于同一层级（都渲染在用户内存使用页中），默认展开，不需要点击表格的“收起”才能看到。饼图展示内存超用量最大的前五个用户，以及其他所有用户所占内存超用量总量的占比。饼图卡片右上角自身带“收起/展开”按钮，仅用于折叠饼图本身，点击“展开”即可恢复。

#### 4.6.2 任务内存分布

点击用户内存分布表格中的任意一个用户，界面将自动跳转到第二页，默认展示该用户近三个月的最近 1000 个 job 的详细信息。

开始时间和结束时间可以重新选择，也可以在用户栏输入用户名，查找对应用户的 job。任务 ID 栏填写 job id，也可以查询对应 job 的详细信息。

对于表格中展示的 job，在表格的下方有对应的柱状图，展示这些 job 使用的最大内存的在各个区间的分布。

#### 4.6.3 Web 后端 API 与索引模板

Web 后端 `web_app/backend/memory_web.py` 提供三个 Flask 接口，均为 **POST + JSON body**，返回 JSON 数组，并已开启 CORS：

| 接口 | 请求 JSON 字段 | 说明 |
|---|---|---|
| `POST /job` | `start_date`、`end_date`、`user` | 返回该用户时间段内的 job 明细（最多 1000 条，`job_*` 索引） |
| `POST /job_id` | `start_date`、`end_date`、`user`、`job_id` | 按 job id 精确查询；查询异常时回退为 `/job` 的用户查询 |
| `POST /summary` | `start_date`、`end_date` | 按用户聚合的汇总数据（`summary_*` 索引），供用户内存使用表/饼图使用 |

- 日期格式为 `YYYY-MM-DD`。
- `setup --backend` 会从 **12345** 端口开始自动寻找空闲端口，并把 `http://<本机IP>:<port>` 回写到 `web_app/frontend/src/conf.tsx` 的 `apiUrl` 中；前端构建时使用该地址。“本机 IP”由 `gethostbyname(gethostname())` 得到，可能不是集群内可达地址，部署后请确认 `conf.tsx` 中的地址能被客户端访问。
- 手动调用示例：

```bash
curl -s -X POST http://<IP>:<PORT>/summary \
  -H 'Content-Type: application/json' \
  -d '{"start_date":"2026-08-01","end_date":"2026-11-01"}'
```

Elastic Search 索引模板由 `web_app/conf/job.json`（`job_*`）和 `web_app/conf/summary.json`（`summary_*`）定义，`web_app/conf/create_es_template.sh` 负责将模板 PUT 到 ES。脚本从环境变量 `ESURL` / `ES_USER` / `ES_PASS` / `ES_CERT` 读取连接信息（不修改脚本文件本身）；`setup --db` 在重设密码后带上这些变量调用它，也可以手工导出变量后执行。注意：`create_es_template.sh` 中的 `curl` 没有加 `-f`，HTTP 4xx/5xx 不会让脚本返回非零；`setup --db` 只检查该脚本进程的退出码，因此**模板创建失败（如认证错误）也可能打印成功**。执行后请用 `curl .../_index_template/job` 确认模板确实存在。

`config/web_app.yaml` 中 ES 相关配置键如下（`{...}` 占位符会在 `setup --db` 时被替换）：

| 键 | 说明 |
|---|---|
| `ESURL` | ES 地址，如 `https://127.0.0.1:<port>` |
| `ES_USER` / `ES_PASS` | ES 用户名/密码（默认 `elastic` 及重置后的密码） |
| `ES_CERT` | CA 证书路径（`elasticsearch-8.17.0/config/certs/http_ca.crt`） |
| `ES_AUTH` | 是否启用认证。代码默认 `False`，随包 `web_app.yaml` 写的是 `True`；以实际配置文件为准 |
| `TIMEOUT` | 请求超时（秒），默认 1 |
| `MAX_RETRIES` | 请求重试次数，默认 5 |

#### 4.6.4 独立数据工具

`web_app/backend/` 下还有两个可独立运行的工具，不属于 Web 服务进程：

- **`export_user.py`**：按用户导出 job 明细为 CSV。命令行参数为 `--user`、`--start_date`、`--end_date`（均为必填），输出文件名为 `<user>_from_<start_date>_to_<end_date>.csv`，数据最多 10000 条。

  ```bash
  export MEM_PREDICTION_INSTALL_PATH=<安装路径>
  python3 web_app/backend/export_user.py --user $USER --start_date 2026-08-01 --end_date 2026-11-01
  ```

  `export_user.py` / `job_analysis.py` 在导入阶段直接读取 `MEM_PREDICTION_INSTALL_PATH`，未设置会立即报 `KeyError`；使用安装生成的 wrapper 时该变量已自动 export。

- **`job_analysis.py`**：容量/机型需求分析脚本，基于 `job_*` 索引做 FFD 装箱（500G/2T/4T 机器数量）统计。默认 `main()` **只调用 `analyze_server_needs`，因此只生成 `server_needs_8_9.csv` 和 `result.xlsx`**；`cpu_sna.csv`、`concurrent_usage.csv` 来自已注释掉的 `cpu_slots_mem_ratio`，需要时请手工取消注释。**注意 `main()` 的时间范围是硬编码的（默认 `2025-06-01` ~ `2025-07-02`），使用前需按需修改。**

- **`dataCollector.py`**：归档工具，可单独执行：

  ```bash
  web_app/backend/dataCollector -f /path/to/<YYYYMMDD>.db --job
  web_app/backend/dataCollector -f /path/to/<YYYYMMDD>.db --summary
  ```

  仅支持 lsfMonitor 的 sqlite 日库（`config.job_format = 'sqlite'`）；`setup --collect` 会遍历 `config.db_path` 并对尚未导入的日期自动调用它。`config.db_path` 下应只放形如 `<YYYYMMDD>.db` 的文件，否则 `setup --collect` 在解析文件名日期时会报错中止。注意：`setup --collect` 不检查 dataCollector 子进程的返回码，即使部分文件归档失败也会打印 `Data Collector Done`，请以 `logger.error` 输出的 stderr 内容为准。

---

## 附录

### 附1. 变更历史

| 日期 | 版本 | 变更描述 | 备注 |
|------|------|---------|------|
| 2024.06 | 1.0 | 发布第一个版本。 | |
| 2024.08 | 1.0.1 | 支持从 lsfMonitor 的 job 采样目录中获取原始数据，取代 memPrediction 的采样行为。 | |
| 2025.03 | 1.1 | 支持 lsfMonitor 新的数据采样格式：sqlite；增加用户 memory 使用分析和 job memory 使用分析 Web 应用。 | |

> 备注：小的 hotfix 不计入变更历史，缺陷修复会及时提交到 GitHub。
