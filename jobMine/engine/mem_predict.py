# -*- coding: utf-8 -*-
################################
# File Name   : mem_predict.py
# Author      : liyanqing.1987
# Created On  : 2026-10-29
# Description : Best-effort bridge to the sibling memPrediction predictor.
################################

import os
import subprocess
import sys

# predict.py needs all seven to build the feature row; otherwise it falls back
# to a missing job.yaml and prints the 1 GB error sentinel.
PREDICT_FIELDS = ('job_name', 'cwd', 'command', 'project', 'queue', 'user', 'started_time')
_LSF_UNIT = ''


def lsf_unit():
    """Return LSF_UNIT_FOR_LIMITS once per process (predict.py prints in it)."""
    global _LSF_UNIT

    if not _LSF_UNIT:
        try:
            from common import common_lsf
            (tool, _version, _cluster, _master) = common_lsf.get_lsid_info()

            # predict.py trusts the unit only when lsid confirms a scheduler
            _LSF_UNIT = (common_lsf.get_lsf_unit_for_limits() or 'MB') if tool else 'MB'
        except Exception:
            _LSF_UNIT = 'MB'

    return _LSF_UNIT


def install_root():
    """Return the memPrediction install root, if it exists."""

    candidates_list = [
        os.environ.get('MEM_PREDICTION_INSTALL_PATH', ''),
        os.environ.get('MEMPREDICTION_INSTALL_PATH', ''),
        # Normal install layout: <LSFMONITOR_INSTALL_PATH>/memPrediction
        os.path.join(os.environ.get('LSFMONITOR_INSTALL_PATH', ''), 'memPrediction'),
        # Legacy layout: memPrediction as a sibling of the lsfMonitor tree
        os.path.join(os.path.dirname(os.environ.get('LSFMONITOR_INSTALL_PATH', '')), 'memPrediction'),
    ]

    for candidate in candidates_list:
        # Require an absolute path: an empty LSFMONITOR_INSTALL_PATH would
        # otherwise yield the relative "memPrediction" and run whatever
        # script happens to sit there in the caller's working directory.
        if candidate and os.path.isabs(candidate) \
                and os.path.isfile(os.path.join(candidate, 'bin', 'predict.py')):
            return candidate

    return ''


def unavailable_reason():
    """Explain why predict() cannot run on this install; '' when it can.

    An empty prediction column is otherwise indistinguishable from "the model
    says nothing", so the caller can print the actual cause.
    """

    root = install_root()

    if not root:
        return 'memPrediction 未安装或路径未配置（MEM_PREDICTION_INSTALL_PATH）'

    model_config = os.path.join(root, 'db', 'model_db', 'latest', 'config', 'config')

    if not os.path.isfile(model_config):
        return f'未找到已发布模型配置 {model_config}'

    return ''


def predict(job_dict, timeout=30):
    """Return predicted memory in GB, or None when the predictor is unavailable."""

    root = install_root()

    if not root:
        return None

    if any(not job_dict.get(field) for field in PREDICT_FIELDS):
        return None

    script = os.path.join(root, 'bin', 'predict.py')
    # The published model config, not the training config (PredictModel needs
    # user_df_dic/enc_cats, which training.config.yaml does not carry)
    model_config = os.path.join(root, 'db', 'model_db', 'latest', 'config', 'config')

    if not os.path.isfile(model_config):
        return None

    python = os.environ.get('MEMPREDICTION_PYTHON') or sys.executable
    command = [python, script, '-c', model_config,
               '--job_name', str(job_dict.get('job_name') or ''),
               '--cwd', str(job_dict.get('cwd') or ''),
               '--command', str(job_dict.get('command') or ''),
               '--project', str(job_dict.get('project') or ''),
               '--queue', str(job_dict.get('queue') or ''),
               '--user', str(job_dict.get('user') or ''),
               '--started_time', str(job_dict.get('started_time') or ''),
               '--rusage_mem', str(job_dict.get('rusage_mem') or 0)]

    try:
        completed = subprocess.run(command, cwd=root, capture_output=True, text=True,
                                   encoding='utf-8', errors='replace', timeout=timeout,
                                   env=dict(os.environ, MEM_PREDICTION_INSTALL_PATH=root))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None

    if completed.returncode != 0:
        return None

    # predict.py logs these and then prints the 1 GB sentinel as if it were
    # a prediction; other internal failures print a traceback
    stderr_text = completed.stderr or ''

    if ('Could not find' in stderr_text or 'Could not predict' in stderr_text
            or 'Traceback (most recent call last)' in stderr_text):
        return None

    for line in reversed((completed.stdout or '').strip().splitlines()):
        try:
            value = float(line.strip())
        except ValueError:
            continue

        if value <= 0:
            return None

        from common import common

        return round(common.memory_unit_to_gb(value, unit=lsf_unit()), 3)

    return None
