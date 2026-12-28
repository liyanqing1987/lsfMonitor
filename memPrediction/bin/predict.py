# -*- coding: utf-8 -*-
################################
# File Name   : training_model.py
# Author      : zhangjingwen.silvia
# Created On  : 2023-11-03 10:32:51
# Description :
################################
import os
import re
import sys
import argparse
import logging
import pickle
import yaml
import numpy as np
import pandas as pd

sys.path.append(str(os.environ['MEM_PREDICTION_INSTALL_PATH']))

from config import config
from common import common, common_model, common_lsf

logger = common.get_logger(name='root', level=logging.DEBUG)

# LSF_UNIT_FOR_LIMITS 在一个集群里是固定的，进程内只检测一次即可
# (检测会 fork badmin / 读 lsf.conf，不必每个请求都做)。
_lsf_unit_cache = None


def get_lsf_unit():
    """返回集群 LSF_UNIT_FOR_LIMITS(KB/MB/GB/TB)，进程内缓存；检测不到调度环境时保底 MB。"""
    global _lsf_unit_cache

    if _lsf_unit_cache is None:
        try:
            (tool, _tool_version, _cluster, _master) = common_lsf.get_lsid_info()

            # 只有 lsid 确认了调度环境才信单位检测，否则预测机保底 MB
            if tool:
                _lsf_unit_cache = common_lsf.get_lsf_unit_for_limits()
            else:
                _lsf_unit_cache = 'MB'
        except Exception as error:
            logger.error("Could not get LSF_UNIT_FOR_LIMITS, fallback to MB: %s" % str(error))
            _lsf_unit_cache = 'MB'

    return _lsf_unit_cache


def read_args():
    """
    Read in arguments.
    """
    parser = argparse.ArgumentParser()

    # Predict args group
    predict_model_group = parser.add_argument_group('predict job memory')

    predict_model_group.add_argument('--job_yaml',
                                     default=os.path.join(os.getcwd(), 'job.yaml'),
                                     help='job information in order to predict job max memory(gb)')
    predict_model_group.add_argument('-c', '--config',
                                     default=os.path.join(os.path.join(config.model_db_path, 'latest'), 'config/config'),
                                     help='predict model config')
    predict_model_group.add_argument('--job_name', help='job name')
    predict_model_group.add_argument('--cwd', help='job exec path')
    predict_model_group.add_argument('--command', help='job command')
    predict_model_group.add_argument('--project', help='job project')
    predict_model_group.add_argument('--queue', help='job queue')
    predict_model_group.add_argument('--started_time', help='job begin time')
    predict_model_group.add_argument('--rusage_mem', default=0, help='job reserve memory')
    predict_model_group.add_argument('--user', default=0, help='job submission user')
    predict_model_group.add_argument(
        '--extra', action='store_true', default=False,
        help='use extra factors configured in extra_encode_column_list; '
             'also reads job info from --job_yaml instead of the command line')
    predict_model_group.add_argument('-d', '--debug', default=False, action='store_true', help='debug mode')

    args = parser.parse_args()

    return args


class PredictModel:
    def __init__(self, config_dic):
        self.config_dic = config_dic
        self.column_ori_list = ['started_time', 'job_name', 'user', 'status', 'project', 'queue', 'cwd', 'command', 'rusage_mem', 'max_mem']
        self.encode_ori_list = ['user', 'project', 'queue']
        self.factor_ori_list = ['user', 'project', 'queue', 'rusage_mem']
        self.result_ori_list = ['max_mem']

        # Extra Config
        self.extra_encode_column_list = self.config_dic.get('extra_encode_column_list', [])
        self.column_ori_list += self.extra_encode_column_list
        self.encode_ori_list += self.extra_encode_column_list
        self.factor_ori_list += self.extra_encode_column_list

        if 'model' in self.config_dic and 'model_file' in self.config_dic['model']:
            self.model = self.read_binary_file(self.config_dic['model']['model_file'])
        else:
            logger.error("Could not find model file in model config, please check!")

        if 'cat_file' in self.config_dic:
            self.enc_cats = self.read_binary_file(self.config_dic['cat_file'])
        else:
            logger.error("Could not find enc_cats file in model config, please check!")

        if 'user_df_dic' in self.config_dic:
            self.user_df_dic = self.read_binary_file(self.config_dic['user_df_dic'])
        else:
            logger.error("Could not find user max memory dict in model config, please check!")

    def warmup(self):
        """
        预加载 base_model 的 embedding(word2vec/glove) 模型到进程级缓存。

        常驻预测服务(predict_web)启动时在每个 worker 内调用一次，模型加载与
        LSF 单位检测都在启动时完成，避免首个请求承担几十 MB 模型从磁盘加载的
        耗时(在线 esub 的 curl 超时仅数秒)。CLI 一次性预测无需调用。
        """
        # 预热 LSF 单位检测(内部会 badmin/读 lsf.conf)，结果进程级缓存。
        get_lsf_unit()

        base_model_cfg = self.config_dic.get('base_model')

        if not base_model_cfg:
            return

        for column, model_dic in base_model_cfg.items():
            text_column = r'%s_text' % column

            for model_name, model_cfg in model_dic.items():
                model_path = model_cfg.get('model_path')
                emb_size = model_cfg.get('emb_size', 0)

                if model_name == 'word2vec':
                    common_model.Word2VecModel(text_column, emb_size, model_path)._load_model()
                elif model_name == 'glove':
                    common_model.GloVeModel(text_column, emb_size, model_cfg.get('corpus_path'), model_path)._load_model()

    @staticmethod
    def _to_scalar_int(value):
        # model 预测结果是 numpy ndarray(如 array([2.514]) )，GB/TB 分支单位换算
        # 原样透传，会变成 "[2.514]" 这种带方括号的字符串，esub 端
        # grep '^[[:digit:]]*$' 校验无法识别。统一规整为 python 原生 int 标量。
        if hasattr(value, 'tolist'):
            value = value.tolist()

        if isinstance(value, list):
            value = value[0] if value else 0

        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            return 1

    # 预测封顶(宁小勿大)：提交时预测过大(如 TB 级)会让作业带巨额 rusage 排队、
    # 无主机可调度而永远 PEND；运行时 bmod 下调救不了根本跑不起来的作业。
    # 按用户历史均值封顶，压住模型对异常文本组合(job_name='default' 等)的荒谬外推。
    PREDICT_CAP_FACTOR = 4.0
    PREDICT_CAP_FLOOR_GB = 32.0

    def _clamp_predict_memory(self, predict_memory, user):
        try:
            predict_memory = float(predict_memory)
        except (TypeError, ValueError):
            return predict_memory

        # predict_web 把请求 form 转成单行 DataFrame 传入，.get('user') 取到的是 Series；
        # 规整为标量再查用户画像，避免对 Series 求 bool 抛 ambiguous 异常。
        if hasattr(user, 'tolist'):
            user = user.tolist()

        if isinstance(user, (list, tuple)):
            user = user[0] if user else None

        if user is not None:
            user = str(user)

        user_df = getattr(self, 'user_df_dic', {}) or {}
        user_info = user_df.get(user) if user else None
        mean_gb = float(user_info.get('user_max_mem_mean', 0.0) or 0.0) if user_info else 0.0

        cap_gb = max(mean_gb * self.PREDICT_CAP_FACTOR, self.PREDICT_CAP_FLOOR_GB)

        if predict_memory > cap_gb:
            logger.warning("predict max memory %.2f GB capped to %.2f GB (user=%s)"
                           % (predict_memory, cap_gb, user))
            return cap_gb

        return predict_memory

    @common.timer
    def predict(self, debug, job_info_dic):
        lsf_unit_for_limits = get_lsf_unit()
        logger.info("predict max memory ... unit: %s" % str(lsf_unit_for_limits))

        if debug:
            logger.debug("Debug mode, tool maybe crash.")
            predict_memory = self.get_predict_memory(job_info_dic)
        else:
            try:
                predict_memory = self.get_predict_memory(job_info_dic)
            except Exception as error:
                logger.error("Could not predict memory for this job, please check!")
                logger.error("Error: %s" % str(error))
                predict_memory = 1

        predict_memory = self._clamp_predict_memory(predict_memory, job_info_dic.get('user'))

        result_prediction = common.memory_unit_from_gb_other(predict_memory, unit=lsf_unit_for_limits)
        result_prediction = self._to_scalar_int(result_prediction)

        logger.info("predict max memory is %s %s" % (str(result_prediction), lsf_unit_for_limits))

        return result_prediction

    def get_predict_memory(self, job_info_dic):
        job_df = pd.DataFrame(job_info_dic, index=[0, ])
        job_df = self.data_preprocess(job_df)
        job_df = self.generate_feature(job_df)
        job_struct_data = self.encode(job_df)
        predict_memory = self.model_prediction(job_struct_data)

        return predict_memory

    def data_preprocess(self, job_df):
        for column in self.column_ori_list:
            if column in job_df.columns:
                dt = job_df[column].dtypes

                if str(dt).startswith(('int', 'float')):
                    job_df[column] = job_df[column].fillna(0)
                elif dt == 'object':
                    job_df[column] = job_df[column].fillna("None")

        job_df['rusage_mem'] = 0.0

        return job_df

    def read_binary_file(self, binary_file_path):
        if not os.path.exists(binary_file_path):
            logger.info("model path: %s is not exists, please check!" % binary_file_path)

        return pickle.load(open(binary_file_path, "rb"))

    def generate_feature(self, job_df):
        # generate time feature
        job_df = self.generate_time_feature(job_df)

        # generate user history max memory feature
        job_df = self.gen_user_max_mem_feature(job_df)

        # generate base model feature
        job_df = self.generate_base_model_feature(job_df)

        return job_df

    def generate_time_feature(self, job_df):
        logger.info("Extract time feature ...")

        try:
            job_df["day_of_weekday"] = pd.to_datetime(job_df["started_time"], format="%a %b %d %H:%M:%S", errors='coerce').dt.day_name()
            job_df["hour_of_day"] = pd.to_datetime(job_df["started_time"], format="%a %b %d %H:%M:%S", errors='coerce').dt.hour
            job_df["month"] = pd.to_datetime(job_df["started_time"], format="%a %b %d %H:%M:%S", errors='coerce').dt.month
        except Exception as error:
            logger.error("Could not convert to time feature!")
            logger.error("Error: %s" % str(error))

            job_df["day_of_weekday"] = 'None'
            job_df["hour_of_day"] = 0
            job_df["month"] = 0

        job_df["day_of_weekday"] = job_df["day_of_weekday"].fillna('None')
        job_df["hour_of_day"] = job_df["hour_of_day"].fillna(0)
        job_df["month"] = job_df["month"].fillna(0)

        return job_df

    def gen_user_max_mem_feature(self, job_df):
        logger.info('Generate user history max memory feature ...')

        user_max_mem_mean_dic = {key: value['user_max_mem_mean'] for key, value in self.user_df_dic.items()}
        user_max_mem_median_dic = {key: value['user_max_mem_median'] for key, value in self.user_df_dic.items()}

        job_df['user_max_mem_mean'] = job_df['user'].map(user_max_mem_mean_dic)
        job_df['user_max_mem_median'] = job_df['user'].map(user_max_mem_median_dic)

        logger.debug("mean: %s, median: %s" % (str(job_df['user_max_mem_mean']), str(job_df['user_max_mem_median'])))

        return job_df

    def generate_base_model_feature(self, job_df):
        logger.info("Extract base model feature in column cwd, command and job_name")

        if 'base_model' not in self.config_dic:
            return job_df

        for column in self.config_dic['base_model'].keys():
            logger.info("Process column: %s ..." % column)
            column_values = job_df[column].values
            pattern = re.compile(r"[^a-z|^A-Z]")
            column_sentences = [re.sub(pattern, " ", str(column_values)).split(), ]
            text_column = r'%s_text' % column
            df = pd.DataFrame()
            df[text_column] = np.array(column_sentences, dtype=object).tolist()
            model_list = list(self.config_dic['base_model'][column].keys())

            for model in model_list:
                if model == 'word2vec':
                    model_path = self.config_dic['base_model'][column][model]['model_path']
                    model_size = self.config_dic['base_model'][column][model]['emb_size']
                    word2vec_model = common_model.Word2VecModel(text_column, model_size, model_path)
                    emb_df = word2vec_model.generate_word2vec_feature(df)
                    job_df = pd.concat([job_df, emb_df], axis=1)

                    if 'cluster_model_path' in self.config_dic['base_model'][column][model].keys():
                        label_df = word2vec_model.gen_cluster_label(emb_df, self.config_dic['base_model'][column][model]['cluster_model_path'])
                        job_df = pd.concat([job_df, label_df], axis=1)

                if model == 'glove':
                    model_path = self.config_dic['base_model'][column][model]['model_path']
                    corpus_path = self.config_dic['base_model'][column][model]['corpus_path']
                    model_size = self.config_dic['base_model'][column][model]['emb_size']
                    glove_model = common_model.GloVeModel(text_column, model_size, corpus_path, model_path)
                    emb_df = glove_model.generate_glove_feature(df)
                    job_df = pd.concat([job_df, emb_df], axis=1)

                    if 'cluster_model_path' in self.config_dic['base_model'][column][model].keys():
                        label_df = glove_model.gen_cluster_label(emb_df, self.config_dic['base_model'][column][model]['cluster_model_path'])
                        job_df = pd.concat([job_df, label_df], axis=1)

        logger.info("job_df: %s" % str(job_df))

        return job_df

    def encode(self, job_struct_data):
        encode_list = self.config_dic['encode_list']

        for column in encode_list:
            job_struct_data[column] = job_struct_data[column].fillna(column)
            job_struct_data[column] = job_struct_data[column].astype('string')
            job_struct_data[column] = job_struct_data[column].astype('category')

        for column in encode_list:
            # 训练未见过的类别值使用确定性兜底(该类首个训练类别)，替代 np.random.choice：
            # 同一作业多次提交的预测结果不再随机漂移，避免 user='None' 这类缺失值
            # 偶发命中高内存用户导致 TB 级荒谬值(抽卡根因)。
            fallback_class = self.enc_cats[column].classes_[0]
            job_struct_data[column] = job_struct_data[column].map(lambda s, _c=column, _fb=fallback_class: _fb if s not in self.enc_cats[_c].classes_ else s)
            job_struct_data[column] = self.enc_cats[column].transform(list(job_struct_data[column].values))
            job_struct_data[column] = job_struct_data[column].astype('category')
            job_struct_data[column] = job_struct_data[column].astype('int')

        return job_struct_data

    def model_prediction(self, job_info_data):
        factor_list = self.config_dic['factor_list']
        job_info_list = []

        for factor in factor_list:
            if factor in job_info_data.columns:
                job_info_list.append(job_info_data[factor])

        job_info = pd.concat(job_info_list, axis=1)

        logger.debug("column: %s" % str(job_info.columns))

        if hasattr(self.model, 'best_iteration'):
            predict_memory = self.model.predict(job_info, iteration_range=(0, self.model.best_iteration + 1))
        else:
            predict_memory = self.model.predict(job_info)

        return predict_memory


def get_job_predict_memory(args):
    job_dic = {}

    if not args.extra and (args.user and args.job_name and args.queue and args.project and args.cwd and args.command and args.started_time):
        logger.debug("Try to get information from args")
        job_dic['job_name'] = args.job_name
        job_dic['cwd'] = args.cwd
        job_dic['command'] = args.command
        job_dic['project'] = args.project
        job_dic['started_time'] = args.started_time
        job_dic['rusage_mem'] = args.rusage_mem
        job_dic['queue'] = args.queue
        job_dic['user'] = args.user

    elif args.job_yaml:
        logger.debug("Try to get information from job.yaml")

        if not os.path.exists(args.job_yaml):
            logger.error("Could not find job.yaml: %s, please check!" % args.job_yaml)

        with open(args.job_yaml, 'r') as jf:
            job_dic = yaml.load(jf, Loader=yaml.FullLoader)
    else:
        logger.error("Could not find any valid job information, please check!")
        return 1

    if not os.path.exists(args.config):
        logger.error("Could not find config: %s, please check!" % args.config)
        return 1

    with open(args.config, 'r') as cf:
        config_dic = yaml.load(cf, Loader=yaml.FullLoader)

    predict_model = PredictModel(config_dic)
    predict_memory = predict_model.predict(args.debug, job_dic)

    return predict_memory


################
# Main Process
################
def main():
    try:
        args = read_args()
        predict = get_job_predict_memory(args)
    except Exception as error:
        logger.error("Could not predict memory for this job, please check!")
        logger.error("Error: %s" % str(error))
        predict_memory = 1
        lsf_unit_for_limits = get_lsf_unit()
        predict = common.memory_unit_from_gb_other(predict_memory, unit=lsf_unit_for_limits)

    print("%s" % str(predict))


if __name__ == '__main__':
    main()
