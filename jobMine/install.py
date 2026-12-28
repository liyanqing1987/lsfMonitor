# -*- coding: utf-8 -*-
################################
# File Name   : install.py
# Author      : liyanqing.1987
# Created On  : 2026-10-17
# Description : Standalone installer for the jobMine subsystem: generates the
#               shell wrapper and config/config.py inside an lsfMonitor tree
################################

import os
import json
import shutil
import sys
import argparse
import datetime
import importlib.util

CWD = os.getcwd()
PYTHON_PATH = os.path.dirname(os.path.abspath(sys.executable))
os.environ['PYTHONUNBUFFERED'] = '1'


def load_engine_defaults():
    """Load engine/defaults.py by path.

    It is dependency-free on purpose: the installer renders the config
    template from the same constants the engine uses, and must not drag in
    common/sqlite3 just to read a few ints.
    """

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'engine', 'defaults.py')
    spec = importlib.util.spec_from_file_location('jobmine_engine_defaults', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def format_dict_literal(data_dict, prefix='', width=88):
    """Render a dict[str, int] as a wrapped Python literal for the template.

    `prefix` is the text preceding the literal on its first line (`NAME = `);
    continuation lines align under it, matching the surrounding style.
    """

    items_list = [f'{key!r}: {value}' for key, value in data_dict.items()]
    one_line = '{' + ', '.join(items_list) + '}'

    if len(prefix) + len(one_line) <= width:
        return one_line

    pad = ' ' * (len(prefix) + 1)
    lines_list, current = [], ''

    for item in items_list:
        candidate = f'{current}, {item}' if current else item

        if current and len(pad) + len(candidate) + 1 > width:
            lines_list.append(current)
            current = item
        else:
            current = candidate

    lines_list.append(current)

    return '{\n' + ',\n'.join(pad + line for line in lines_list) + '}'


def read_args():
    """
    Read in arguments.
    """
    parser = argparse.ArgumentParser()

    parser.add_argument('-c', '--clean',
                        action='store_true',
                        default=False,
                        help='Cleanup old installation.')
    parser.add_argument('-f', '--force',
                        action='store_true',
                        default=False,
                        help='Install by force.')

    args = parser.parse_args()

    return args.clean, args.force


class Installation:
    def __init__(self, clean_mode, force_mode):
        # Anchor on the script location, not the caller's cwd: running
        # "python .../jobMine/install.py -c" from elsewhere must not delete
        # same-named files in an unrelated directory.
        self.prefix = os.path.dirname(os.path.abspath(__file__))
        self.clean_mode = clean_mode
        self.force_mode = force_mode
        self.tool_list = ['bin/jobmine_build', 'bin/jobmine_view', 'bin/jobmine_mcp']

        # jobMine always lives inside an lsfMonitor tree; its entry scripts
        # import lsfMonitor "common" for db_path resolution.
        self.lsfmonitor_install_path = os.path.dirname(self.prefix)
        self.config_file = os.path.join(self.prefix, 'config', 'config.py')
        self.site_profile_file = os.path.join(self.prefix, 'config', 'profile.site.json')

    def check_python_version(self):
        """
        python3.12.12 or newer version is required.
        """
        print('\n>>> Check python version.')
        current_python = sys.version_info[:3]
        required_python = (3, 12, 12)

        if current_python < required_python:
            print(f'    *Warning*: Unsuggested Python version, jobMine requires python{required_python[0]}.{required_python[1]}.{required_python[2]} or newer version, but you\'re trying to install it with python{current_python[0]}.{current_python[1]}.{current_python[2]}.')

            if not self.force_mode:
                sys.exit(1)
        else:
            print(f'    Required python version : {required_python[0]}.{required_python[1]}.{required_python[2]}')
            print(f'    Current  python version : {current_python[0]}.{current_python[1]}.{current_python[2]}')

    def gen_shell_tools(self):
        """
        Generate shell wrappers <jobMine>/bin/jobmine_build and jobmine_view.
        """
        print('\n>>> Generate shell tools')

        for tool_name in self.tool_list:
            tool = os.path.join(self.prefix, str(tool_name))
            os.makedirs(os.path.dirname(tool), exist_ok=True)

            print(f'    Generate script "{tool}".')

            try:
                with open(tool, 'w') as SP:
                    SP.write(f"""#!/bin/bash

# Set python3 path.
export PATH={PYTHON_PATH}:$PATH

# Set install paths (jobMine and its parent lsfMonitor tree).
export JOBMINE_INSTALL_PATH={self.prefix}
export LSFMONITOR_INSTALL_PATH={self.lsfmonitor_install_path}
export MEM_PREDICTION_INSTALL_PATH={self.lsfmonitor_install_path}/memPrediction

# Execute {tool_name}.py.
python3 $JOBMINE_INSTALL_PATH/{tool_name}.py "$@"
""")

                os.chmod(tool, 0o755)
            except Exception as error:
                print(f'    *Error*: Failed on generating script "{tool}": {error}')
                sys.exit(1)

    def gen_config_file(self):
        """
        Generate config file <jobMine>/config/config.py.
        """
        print(f'\n>>> Generate config file "{self.config_file}".')

        if os.path.exists(self.config_file) and (not self.force_mode):
            print(f'    *Warning*: config file "{self.config_file}" already exists, will not update it.')
            return

        try:
            os.makedirs(os.path.dirname(self.config_file), exist_ok=True)

            defaults = load_engine_defaults()

            with open(self.config_file, 'w') as CF:
                CF.write(f'''# jobMine data root; empty = reuse lsfMonitor's db_path.
db_path = ""

# Retention in days, 0 = keep forever.
cleanup_expire_days = {format_dict_literal(defaults.CLEANUP_EXPIRE_DAYS, prefix='cleanup_expire_days = ')}

# Allow sending command samples to the AI configured in lsfMonitor's config_ai.py.
ai_review = {defaults.AI_REVIEW}
''')

            os.chmod(self.config_file, 0o755)
        except Exception as error:
            print(f'    *Error*: Failed on opening config file "{self.config_file}" for write: {error}')
            sys.exit(1)

    def gen_site_profile_file(self):
        """Generate an optional, site-specific profile template when absent."""

        print(f'\n>>> Generate site profile file "{self.site_profile_file}".')

        if os.path.exists(self.site_profile_file):
            print(f'    *Warning*: file "{self.site_profile_file}" already exists, will not update it.')
            return

        content = {
            '_help': {
                'project_roots': '项目目录所在的根路径；代码会在每个根路径的下一级识别项目。示例: ["/ic/proj"]',
                'scratch_roots': 'scratch 根路径列表，用于识别瞬时存储风险和 scratch 下的项目文件。示例: ["/scratch"]',
            },
            'project_roots': [],
            'scratch_roots': [],
        }

        try:
            os.makedirs(os.path.dirname(self.site_profile_file), exist_ok=True)

            with open(self.site_profile_file, 'w', encoding='utf-8') as handle:
                json.dump(content, handle, ensure_ascii=False, indent=2)
                handle.write('\n')

            os.chmod(self.site_profile_file, 0o755)
        except Exception as error:
            print(f'    *Error*: Failed on writing "{self.site_profile_file}": {error}')
            sys.exit(1)

    def ensure_parser_dir(self):
        """
        Ensure <jobMine>/config/parsers exists for configuration parser plugins.
        """
        parser_dir = os.path.join(self.prefix, 'config', 'parsers')

        try:
            os.makedirs(parser_dir, exist_ok=True)
        except Exception as warning:
            print(f'    *Warning*: Failed on creating "{parser_dir}": {warning}')

    def install_tests_dir(self):
        """
        Link the source tests/ directory into the install tree as a whole
        (single dir symlink, test scripts always track the source).
        """
        print('\n>>> Install tests directory')

        target = os.path.join(self.prefix, 'tests')
        source = os.path.dirname(os.path.realpath(__file__)) + '/tests'

        # A dangling symlink is not os.path.exists() but still blocks symlink().
        if os.path.exists(target) or os.path.islink(target):
            print(f'    *Warning*: "{target}" already exists, will not update it.')
            return

        if os.path.realpath(source) == os.path.realpath(target):
            print('    *Warning*: Source tree installation, tests directory already in place, skipped.')
            return

        try:
            os.symlink(source, target)
            print(f'    Link "{target}" -> "{source}".')
        except Exception as error:
            print(f'    *Error*: Failed on linking tests directory: {error}')
            sys.exit(1)

    def cleanup(self):
        """
        Cleanup shell tools and configuration file.
        """
        print('\n>>> Cleanup')
        remove_list = self.tool_list + [self.config_file, 'bin/jobmine', 'bin/snapshot']
        exit_code = 0

        tests_link = os.path.join(self.prefix, 'tests')

        if os.path.islink(tests_link):
            remove_list.append('tests')

        for remove_file in remove_list:
            remove_file = os.path.join(self.prefix, remove_file)

            try:
                if os.path.exists(remove_file) or os.path.islink(remove_file):
                    if os.path.abspath(remove_file) == os.path.abspath(self.config_file) \
                            and os.path.isfile(remove_file) and not os.path.islink(remove_file):
                        backup_path = (remove_file + '.bak.'
                                       + datetime.datetime.now().strftime('%Y%m%d%H%M%S'))
                        shutil.copy2(remove_file, backup_path)
                        print(f'    Backup "{remove_file}" -> "{backup_path}"')

                    print(f'    Remove "{remove_file}"')

                    if os.path.isfile(remove_file) or os.path.islink(remove_file):
                        os.remove(remove_file)
                    else:
                        shutil.rmtree(remove_file)
            except Exception as warning:
                exit_code += 1
                print(f'    *Warning*: Failed on removing "{remove_file}": {warning}')

        return exit_code

    def run(self):
        self.check_python_version()

        if self.clean_mode:
            self.cleanup()

        self.gen_shell_tools()
        self.gen_config_file()
        self.gen_site_profile_file()
        self.ensure_parser_dir()
        self.install_tests_dir()

        print('\nDone, Please enjoy it.')


################
# Main Process #
################
def main():
    (clean_mode, force_mode) = read_args()
    my_installation = Installation(clean_mode, force_mode)
    my_installation.run()


if __name__ == '__main__':
    main()
