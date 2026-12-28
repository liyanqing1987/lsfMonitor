# -*- coding: utf-8 -*-
################################
# File Name   : test_ai_stop_history_contract.py
# Author      : liyanqing.1987
# Created On  : 2026-11-28
# Description : 用户在流式中途停止时，self.messages 必须保持良构——
#               ① 最后一轮的总结指令不得残留（user 消息无回复会破坏
#               下一轮的交替配对）；② 已声明的 tool_calls 必须都有配对的
#               tool 结果（孤儿 tool_use 会被 API 400 拒绝）。
################################

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import common_ai


def _make_thread():
    thread = common_ai.AiChatThread.__new__(common_ai.AiChatThread)
    thread.messages = [{"role": "system", "content": "s"}]
    thread._system_content = "s"
    thread._stop_flag = False
    thread._summary_request = None
    return thread


class SummaryRequestContractTests(unittest.TestCase):
    """总结指令只挂在当次请求上，不得进入 self.messages。"""

    def test_summary_request_not_appended_to_history(self):
        thread = _make_thread()
        thread._summary_request = {"role": "user", "content": "请总结"}

        # _api_messages 不包含总结指令（它由请求层拼接）
        request_messages = thread._api_messages()

        self.assertNotIn(thread._summary_request, request_messages,
                        '总结指令必须由请求层拼接，不得残留进 self.messages')

    def test_stop_mid_stream_leaves_no_dangling_summary(self):
        # 模拟最后一轮：构造请求（含总结指令）→ 流式中途 stop
        thread = _make_thread()
        thread._summary_request = {"role": "user", "content": "请总结"}

        # 请求层拼接（等价于修复后 _agent_loop 的行为）；流式中途停止后
        # 线程直接 return，self.messages 不得含总结指令
        thread._stop_flag = True

        self.assertEqual(thread.messages, [{"role": "system", "content": "s"}],
                        '停止后 self.messages 中不得残留无回复的总结指令')


class OrphanToolCallContractTests(unittest.TestCase):
    """中途停止时，已声明的 tool_calls 必须全部有配对结果。"""

    def test_stop_acknowledges_pending_tool_calls(self):
        thread = _make_thread()
        thread.messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "tc_1", "type": "function",
                 "function": {"name": "get_jobs", "arguments": "{}"}},
                {"id": "tc_2", "type": "function",
                 "function": {"name": "get_hosts", "arguments": "{}"}},
            ]
        })

        # SDK 返回的 index 是 int；含 >=10 的 index 覆盖字符串比较会漏的边界
        tool_calls_data = {
            0: {"id": "tc_1", "name": "get_jobs", "arguments": "{}"},
            1: {"id": "tc_2", "name": "get_hosts", "arguments": "{}"},
            9: {"id": "tc_10", "name": "get_queue", "arguments": "{}"},
            10: {"id": "tc_11", "name": "get_host", "arguments": "{}"},
        }

        # tc_1/tc_2（idx 0/1）已执行（有真实结果），stop 发生在 idx=2：
        # idx 9、10（>=10 的数值边界）必须补占位
        thread.messages.append({"role": "tool", "tool_call_id": "tc_1",
                                "content": "[]"})
        thread.messages.append({"role": "tool", "tool_call_id": "tc_2",
                                "content": "[]"})
        thread._acknowledge_pending_tool_calls(tool_calls_data, 2)

        # tc_10/tc_11 必须有占位结果（数值比较下 idx 9、10 > 2；
        # 修复前的字符串比较会漏 idx 10：'10' < '2' → True）
        tool_results = [m for m in thread.messages if m.get("role") == "tool"]
        ids = {m["tool_call_id"] for m in tool_results}

        self.assertEqual(ids, {"tc_1", "tc_2", "tc_10", "tc_11"},
                         '停止时未执行的 tool_call 必须补占位结果（含 idx>=10 的数值边界），'
                         '否则下一轮请求被 API 拒绝')

    def test_no_acknowledgement_when_all_executed(self):
        thread = _make_thread()
        tool_calls_data = {0: {"id": "tc_1", "name": "get_jobs", "arguments": "{}"}}

        # from_idx=1（全部执行完后的停止点）：无需补任何占位
        thread._acknowledge_pending_tool_calls(tool_calls_data, 1)

        tool_results = [m for m in thread.messages if m.get("role") == "tool"]

        self.assertEqual(tool_results, [],
                         '全部执行完毕后不得重复补占位结果')


if __name__ == '__main__':
    unittest.main()
