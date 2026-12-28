import re
import os
import stat
import sys
import time
import fcntl
import datetime

import yaml

sys.path.append(str(os.environ['MEM_PREDICTION_INSTALL_PATH']))
from common import common

logger = common.get_logger()


def main():
    config_path = os.path.join(str(os.environ['MEM_PREDICTION_INSTALL_PATH']), 'config/config.py')
    model_db_dir = os.path.join(str(os.environ['MEM_PREDICTION_INSTALL_PATH']), 'db/model_db/')

    if not os.path.exists(config_path):
        logger.error('Could not find %s, please check!' % str(config_path))
        sys.exit(1)

    if not os.path.exists(model_db_dir):
        logger.error('Could not find %s, please check!' % str(model_db_dir))
        sys.exit(1)

    if not os.listdir(model_db_dir):
        logger.error('Could not find any valid model in %s, please check!' % str(model_db_dir))
        sys.exit(1)

    # Serialize concurrent train.sh / tools/update runs: the gate baseline,
    # latest switch and config rewrite must be one critical section.
    lock_path = os.path.join(model_db_dir, '.update.lock')

    try:
        # O_NOFOLLOW: model_db is 0777, so any site user could pre-plant
        # .update.lock as a symlink to a root-owned file; a following open()
        # plus chmod would then hand that file to every account.
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o666)
        lock_handle = os.fdopen(lock_fd, 'r+')

        # Shared model_db is 0777 (see install.py); the lock file must be
        # group/other writable too, otherwise another account silently runs
        # unlocked after its open() fails. fchmod applies to the fd we already
        # opened, so it can never be redirected to a symlink target.
        try:
            os.fchmod(lock_fd, 0o666)
        except OSError:
            pass

        # A blocking flock hangs forever with no sign of life when the holder
        # is stuck; retry non-blocking instead and give up after a bounded
        # wait so overlapping train.sh runs cannot wedge the crontab.
        lock_timeout_env = os.environ.get('MEM_PREDICTION_UPDATE_LOCK_TIMEOUT', '')

        # isdigit() alone accepts Unicode digits (e.g. superscripts) that
        # int() then rejects; require plain ASCII digits.
        lock_timeout = int(lock_timeout_env) if lock_timeout_env.isascii() \
            and lock_timeout_env.isdigit() else 60
        waited_second = 0

        while True:
            try:
                fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if waited_second >= lock_timeout:
                    raise

                if waited_second % 30 == 0:
                    logger.warning('Waiting for update lock %s ... (%d/%d s)'
                                   % (str(lock_path), waited_second, lock_timeout))

                time.sleep(2)
                waited_second += 2
    except OSError as error:
        logger.error('Could not lock %s: %s (remove a stale lock file if no update is running)'
                     % (lock_path, str(error)))
        sys.exit(1)

    def is_complete_model(model_name):
        """A model is publishable only when rpt and a non-empty valid config exist."""
        rpt_file_path = os.path.join(model_db_dir, model_name, 'rpt/rpt')
        model_config_path = os.path.join(model_db_dir, model_name, 'config/config')

        if not os.path.exists(rpt_file_path) or not os.path.exists(model_config_path):
            return False

        try:
            if os.path.getsize(model_config_path) <= 0:
                return False

            with open(model_config_path, 'r') as handle:
                config_dict = yaml.safe_load(handle)
        except (OSError, yaml.YAMLError):
            return False

        return isinstance(config_dict, dict) and bool(config_dict)

    latest_model_utc = datetime.datetime.strptime('1900_01_01_00_00', '%Y_%m_%d_%H_%M')
    latest_model = None

    for file in os.listdir(model_db_dir):
        try:
            file_utc = datetime.datetime.strptime(file, '%Y_%m_%d_%H_%M')
        except Exception:
            continue

        if file_utc > latest_model_utc:
            # Publish only complete models: a training run interrupted between
            # writing rpt/ and config/ must not become the live model.
            if not is_complete_model(file):
                continue

            latest_model_utc = file_utc
            latest_model = file

    if latest_model:
        latest_model_path = os.path.join(model_db_dir, latest_model)
    else:
        logger.error("Could not find latest model, please check!")
        sys.exit(1)

    rmse_pattern = re.compile(
        r'\s*The\s*RMSE\s*is\s*([-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?)\s*$')

    def read_rmse(rpt_path):
        if not os.path.exists(rpt_path):
            return None

        try:
            with open(rpt_path, 'r') as RF:
                for line in RF:
                    matched = rmse_pattern.match(line)

                    if matched:
                        return float(matched.group(1))
        except OSError as error:
            logger.warning('Could not read RMSE from %s: %s' % (rpt_path, str(error)))
            return None

        return None

    def read_configured_model():
        """Return config.predict_model with quotes and a trailing comment stripped."""
        with open(config_path, 'r') as CF:
            for line in CF:
                # Quoted values are matched first so a '#' inside the path is
                # not mistaken for a trailing comment
                if matched := re.match(
                        r"^\s*predict_model\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^#]*?))\s*(?:#.*)?$",
                        line):
                    return next(group for group in matched.groups()
                                if group is not None).strip()

        return None

    new_rmse = read_rmse(os.path.join(latest_model_path, 'rpt/rpt'))

    if new_rmse is None:
        logger.error('Could not read RMSE from %s/rpt/rpt, please check!' % str(latest_model_path))
        sys.exit(1)

    try:
        configured_model_dir = read_configured_model()
    except OSError as error:
        logger.error('Could not open config file %s due to %s' % (str(config_path), str(error)))
        sys.exit(1)

    if configured_model_dir is None:
        logger.error('Could not find predict_model in %s, please check!' % str(config_path))
        sys.exit(1)

    configured_model_dir = os.path.expanduser(configured_model_dir)

    # A relative / env-expanded / expression value cannot be compared reliably
    # (realpath would resolve against this process's CWD); fail closed instead
    # of silently skipping the gate.
    if not os.path.isabs(configured_model_dir) or '$' in configured_model_dir:
        logger.error('predict_model must be an absolute literal path: %s'
                     % configured_model_dir)
        sys.exit(1)

    # The gate must compare against the model predict_web actually loads
    # (config.predict_model), not blindly against latest.
    link_path = os.path.join(model_db_dir, 'latest')
    old_model_dir = os.path.realpath(configured_model_dir)

    if os.path.exists(link_path) and not os.path.islink(link_path):
        logger.error('latest path is not a link: %s' % str(link_path))
        sys.exit(1)

    old_rmse = None

    if old_model_dir and old_model_dir != os.path.realpath(latest_model_path):
        if not os.path.isdir(old_model_dir):
            # First publication: config points at a model that does not exist yet
            old_rmse = None
        else:
            old_rmse = read_rmse(os.path.join(old_model_dir, 'rpt/rpt'))

            # The live model dir exists but its report is gone: that is a broken
            # baseline, not a first publication -> fail closed rather than
            # silently publishing whatever the new model is.
            if old_rmse is None:
                logger.error('Could not read baseline RMSE from %s, please check!'
                             % os.path.join(old_model_dir, 'rpt/rpt'))
                sys.exit(1)

            # A zero/near-zero RMSE (tiny test set, perfect fit) would freeze the
            # model forever; treat it as not comparable.
            if old_rmse < 1e-6:
                old_rmse = None

    # Reject only when the new model is significantly (30%+) worse.
    if old_rmse is not None and new_rmse > old_rmse * 1.3:
        logger.error("New model is not good, not udpate.")
        sys.exit(1)

    # Publish only after the gate passes. Switch latest atomically, then persist
    # config; roll the link back if the config write fails so the two consumers
    # (predict reads latest, predict_web reads config) never diverge.
    previous_target = os.readlink(link_path) if os.path.islink(link_path) else ''
    temp_link = '%s.tmp.%d' % (link_path, os.getpid())

    try:
        if os.path.lexists(temp_link):
            os.unlink(temp_link)

        os.symlink(latest_model_path, temp_link)
        os.replace(temp_link, link_path)
    except OSError as error:
        logger.error('Could not update latest link %s due to %s' % (str(link_path), str(error)))

        try:
            if os.path.lexists(temp_link):
                os.unlink(temp_link)
        except OSError:
            pass

        sys.exit(1)

    temp_config = ''

    try:
        with open(config_path, 'r') as CF:
            line_list = []
            replaced = False

            for line in CF:
                if re.match(r'^\s*predict_model\s*=\s*(.*)$', line):
                    line = 'predict_model = "%s"\n' % str(latest_model_path)
                    replaced = True

                line_list.append(line)

        if not replaced:
            raise OSError('predict_model line disappeared from %s' % str(config_path))

        temp_config = '%s.tmp.%d' % (config_path, os.getpid())

        with open(temp_config, 'w') as CF:
            CF.writelines(line_list)

        os.chmod(temp_config, stat.S_IMODE(os.stat(config_path).st_mode))
        os.replace(temp_config, config_path)
    except Exception as error:
        logger.error('Could not update config file %s due to %s' % (str(config_path), str(error)))

        try:
            if temp_config and os.path.exists(temp_config):
                os.unlink(temp_config)
        except OSError:
            pass

        try:
            if previous_target:
                os.unlink(link_path)
                os.symlink(previous_target, link_path)
            else:
                os.unlink(link_path)
        except OSError as rollback_error:
            logger.error('Could not roll back latest link: %s' % str(rollback_error))

        sys.exit(1)

    logger.critical('Predict model is update.\n New Model: %s' % str(latest_model_path))


if __name__ == '__main__':
    main()
