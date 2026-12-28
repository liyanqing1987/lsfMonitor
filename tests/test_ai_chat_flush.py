# -*- coding: utf-8 -*-
################################
# File Name   : test_ai_chat_flush.py
# Author      : liyanqing.1987
# Created On  : 2026-11-06
# Description : AI chat: intermediate blocks (reasoning streamed between tool
#               calls) are flushed once the final answer arrives; a single-
#               block turn is untouched.
################################

import os
import sys
import tempfile
import time
import unittest

from support import make_install_tree


class AiIntermediateFlushTests(unittest.TestCase):
    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}

        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        # Hold a QApplication reference at class level — a locally created app
        # is garbage collected with the creating frame, destroying every
        # widget built by these tests
        from PyQt5.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

        # Force a fresh import under this install path (mirrors the other
        # GUI tests, which re-import panels after changing the env)
        for module_name in ('gui.ai_panel', 'gui.panel_base', 'gui.theme'):
            sys.modules.pop(module_name, None)

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def _make_stub(self):
        """A minimal stand-in exposing only the attributes/methods the
        block/flush methods touch — avoids building the full AiPanel for a
        document-level test."""
        from PyQt5.QtWidgets import QTextEdit, QWidget
        from gui.ai_panel import AiPanel

        class _StubPanel(QWidget):
            _ai_frame_end_position = AiPanel._ai_frame_end_position
            _ai_tab_animate_thinking = AiPanel._ai_tab_animate_thinking
            _ai_tab_remove_thinking = AiPanel._ai_tab_remove_thinking

            def _set_busy_state(self, busy):
                pass

        stub = _StubPanel()
        stub.ai_tab_chat_text = QTextEdit()
        stub._ai_bubble_bg = '#EEF2F7'
        stub._ai_text_color = '#333333'

        return AiPanel, stub

    def _insert_text(self, stub, text):
        cursor = stub._ai_msg_cell.lastCursorPosition()
        cursor.insertText(text)
        stub.ai_tab_chat_text.setTextCursor(cursor)

    def test_intermediate_blocks_flushed_after_final_answer(self):
        AiPanel, stub = self._make_stub()

        # First block of the turn (reasoning around tool round 1), then a
        # newer block for the final answer
        stub._ai_first_block_of_turn = True
        AiPanel._ai_tab_start_ai_block(stub)
        self._insert_text(stub, 'intermediate reasoning')

        AiPanel._ai_tab_start_ai_block(stub)
        self._insert_text(stub, 'FINAL ANSWER')

        self.assertGreater(stub._ai_last_block_start_pos, stub._ai_turn_start_pos)

        AiPanel._ai_tab_flush_intermediate_blocks(stub)

        text = stub.ai_tab_chat_text.toPlainText()
        self.assertNotIn('intermediate reasoning', text)
        self.assertIn('FINAL ANSWER', text)

    def test_single_block_turn_not_flushed(self):
        AiPanel, stub = self._make_stub()

        stub._ai_first_block_of_turn = True
        AiPanel._ai_tab_start_ai_block(stub)
        self._insert_text(stub, 'SIMPLE ANSWER')

        AiPanel._ai_tab_flush_intermediate_blocks(stub)

        self.assertIn('SIMPLE ANSWER', stub.ai_tab_chat_text.toPlainText())

    def test_error_turn_keeps_intermediate_blocks(self):
        """An error turn's streamed blocks are the troubleshooting evidence
        (which tool call ran, what the model said before failing): the flush
        must not remove them."""
        AiPanel, stub = self._make_stub()

        stub._ai_first_block_of_turn = True
        AiPanel._ai_tab_start_ai_block(stub)
        self._insert_text(stub, 'intermediate reasoning')

        AiPanel._ai_tab_start_ai_block(stub)
        self._insert_text(stub, 'working on tool call')

        stub._ai_first_token = False
        AiPanel.ai_tab_on_error(stub, 'API failed')
        AiPanel._ai_tab_flush_intermediate_blocks(stub)

        text = stub.ai_tab_chat_text.toPlainText()
        self.assertIn('intermediate reasoning', text)
        self.assertIn('API failed', text)

    def test_reset_invalidates_positions(self):
        """After clear-chat resets state, a late on_finished must not flush
        stale positions into the new document."""
        AiPanel, stub = self._make_stub()

        stub._ai_first_block_of_turn = True
        AiPanel._ai_tab_start_ai_block(stub)
        self._insert_text(stub, 'NEW CONTENT')

        AiPanel._reset_ai_streaming_state(stub)

        self.assertEqual(stub._ai_turn_start_pos, -1)
        self.assertEqual(stub._ai_last_block_start_pos, -1)

        AiPanel._ai_tab_flush_intermediate_blocks(stub)
        self.assertIn('NEW CONTENT', stub.ai_tab_chat_text.toPlainText())

    def test_late_signals_after_clear_do_not_write_chat(self):
        """Clear 之后派发的排队信号（finished/error/token/tool_result）不得
        写进已清空的会话。"""
        from PyQt5.QtWidgets import QTextEdit, QWidget
        from gui.ai_panel import AiPanel

        class _LateStub(QWidget):
            _ai_tab_flush_intermediate_blocks = AiPanel._ai_tab_flush_intermediate_blocks
            _ai_tab_remove_thinking = AiPanel._ai_tab_remove_thinking
            _ai_tab_start_ai_block = AiPanel._ai_tab_start_ai_block
            _ai_tab_animate_thinking = AiPanel._ai_tab_animate_thinking
            _reset_ai_streaming_state = AiPanel._reset_ai_streaming_state
            ai_tab_on_token = AiPanel.ai_tab_on_token
            ai_tab_on_tool_result = AiPanel.ai_tab_on_tool_result
            ai_tab_on_error = AiPanel.ai_tab_on_error
            ai_tab_on_finished = AiPanel.ai_tab_on_finished

        stub = _LateStub()
        stub.ai_tab_chat_text = QTextEdit()
        stub.ai_thread = None
        stub._ai_sources = {}
        stub._ai_send_time = time.time()
        stub._ai_msg_cell = None
        stub._ai_first_token = False
        stub._ai_turn_start_pos = -1
        stub._ai_last_block_start_pos = -1
        stub._ai_current_tool_calls = []

        AiPanel._reset_ai_streaming_state(stub)
        stub.ai_tab_chat_text.clear()

        AiPanel.ai_tab_on_finished(stub)
        AiPanel.ai_tab_on_error(stub, 'late error')
        AiPanel.ai_tab_on_token(stub, 'late token')
        AiPanel.ai_tab_on_tool_result(stub, 'tool', 'late result')

        self.assertEqual(stub.ai_tab_chat_text.toPlainText().strip(), '')

    def test_first_block_gets_wider_top_margin(self):
        """The first block of a turn must keep the wider 14px gap; later blocks
        of the same turn use 6px. The flag is cleared before the format is
        built, so reading it a second time silently collapsed both to 6."""
        AiPanel, stub = self._make_stub()

        stub._ai_first_block_of_turn = True
        AiPanel._ai_tab_start_ai_block(stub)
        AiPanel._ai_tab_start_ai_block(stub)

        frames = stub.ai_tab_chat_text.document().rootFrame().childFrames()
        margins = [frame.format().topMargin() for frame in frames]

        self.assertEqual(margins, [14, 6])

    def test_clear_chat_re_registers_avatar_resources(self):
        """Clear wipes the document resource table; the avatars must be
        registered again or every later bubble shows a broken image."""
        from PyQt5.QtGui import QTextDocument
        from PyQt5.QtCore import QUrl
        from PyQt5.QtWidgets import QTextEdit, QWidget
        from gui.ai_panel import AiPanel

        class _ClearStub(QWidget):
            _release_ai_thread = AiPanel._release_ai_thread
            _reset_ai_streaming_state = AiPanel._reset_ai_streaming_state
            ai_tab_clear_chat = AiPanel.ai_tab_clear_chat
            _create_chat_avatars = AiPanel._create_chat_avatars

            def _set_busy_state(self, busy):
                pass

            def _welcome_html(self):
                return '<p>welcome</p>'

        stub = _ClearStub()
        stub.ai_tab_chat_text = QTextEdit()
        stub.ai_configured = True
        stub.ai_thread = None
        stub._ai_pending_threads = []
        AiPanel._create_chat_avatars(stub)

        AiPanel.ai_tab_clear_chat(stub)

        document = stub.ai_tab_chat_text.document()

        for name in ('user_avatar', 'ai_avatar'):
            self.assertIsNotNone(
                document.resource(QTextDocument.ImageResource, QUrl(name)),
                f'{name} not re-registered after clear',
            )

    # ---- tool-trace toggle: per-turn state ----

    def _make_trace_stub(self):
        """Minimal stub for the trace toggle machinery: a document, the trace
        state dict and the helpers the toggle path calls."""
        from PyQt5.QtWidgets import QTextEdit, QWidget
        from gui.ai_panel import AiPanel

        class _TraceStub(QWidget):
            _ai_render_trace_toggle = AiPanel._ai_render_trace_toggle
            _insert_trace_block = AiPanel._insert_trace_block
            _remove_trace_block = AiPanel._remove_trace_block
            _shift_trace_anchors = AiPanel._shift_trace_anchors
            _build_trace_detail = AiPanel._build_trace_detail
            _ai_tool_label = AiPanel._ai_tool_label
            _ai_muted_color = AiPanel._ai_muted_color
            _chat_mouse_release_event = AiPanel._chat_mouse_release_event

        stub = _TraceStub()
        stub.dark_mode = False
        stub.ai_tab_chat_text = QTextEdit()
        stub._ai_traces = {}
        stub._ai_trace_seq = 0
        stub._TOOL_LABELS = AiPanel._TOOL_LABELS

        return AiPanel, stub

    def _start_turn(self, stub, answer_text):
        """Write a 2-cell AI block table for one turn and return its answer."""
        from PyQt5.QtGui import QTextTableFormat, QTextLength

        cursor = stub.ai_tab_chat_text.textCursor()
        cursor.movePosition(cursor.End)
        stub._ai_turn_start_pos = cursor.position()

        fmt = QTextTableFormat()
        fmt.setBorder(0)
        fmt.setColumnWidthConstraints([
            QTextLength(QTextLength.FixedLength, 36),
            QTextLength(QTextLength.PercentageLength, 100),
        ])
        table = cursor.insertTable(1, 2, fmt)
        cell = table.cellAt(0, 1).firstCursorPosition()
        cell.insertText(answer_text)
        stub.ai_tab_chat_text.setTextCursor(cursor)

    def test_trace_toggle_expands_only_its_own_turn(self):
        """Two turns both with tool calls: clicking turn 1's toggle must put
        turn 1's detail under turn 1, not under turn 2."""
        AiPanel, stub = self._make_trace_stub()

        self._start_turn(stub, 'ANSWER-ONE')
        stub._current_ai_tool_calls = [{'name': 'query_job_info', 'args': 'j1', 'result': 'r1'}]
        AiPanel._ai_render_trace_toggle(stub)
        turn_one = list(stub._ai_traces)[0]

        self._start_turn(stub, 'ANSWER-TWO')
        stub._current_ai_tool_calls = [{'name': 'query_license_info', 'args': 'f2', 'result': 'r2'}]
        AiPanel._ai_render_trace_toggle(stub)

        AiPanel._insert_trace_block(stub, turn_one)

        text = stub.ai_tab_chat_text.toPlainText()
        one_at = text.index('ANSWER-ONE')
        two_at = text.index('ANSWER-TWO')
        detail_at = text.index('j1')

        # The detail belongs to turn 1: it must sit before turn 1's answer and
        # never leak past turn 2's answer
        self.assertLess(detail_at, one_at, 'turn 1 detail not placed above its answer')
        self.assertLess(detail_at, two_at, 'turn 1 detail leaked into turn 2')
        self.assertTrue(stub._ai_traces[turn_one]['expanded'])

    def _click_toggle(self, stub, turn_id, button=None):
        """Drive the real click handler at the toggle of one turn."""
        from PyQt5.QtCore import QPoint, QPointF, Qt
        from PyQt5.QtGui import QMouseEvent

        button = Qt.LeftButton if button is None else button

        document = stub.ai_tab_chat_text.document()
        layout = document.documentLayout()
        target = f'ai-trace-toggle:{turn_id}'

        # Locate the toggle text block by its link, then take its top-left
        block = document.begin()

        while block.isValid():
            iterator = block.begin()

            while not iterator.atEnd():
                fragment = iterator.fragment()

                if fragment.charFormat().anchorHref() == target:
                    rect = layout.blockBoundingRect(block)
                    point = QPoint(int(rect.left()) + 4, int(rect.top()) + 4)
                    event = QMouseEvent(
                        QMouseEvent.MouseButtonRelease,
                        QPointF(point), button, button, Qt.NoModifier,
                    )
                    stub._chat_mouse_release_event(event)

                    return

                iterator += 1

            block = block.next()

        raise AssertionError(f'toggle {target} not found in document')

    def test_clicking_old_toggle_expands_its_own_turn(self):
        """Real click path: clicking turn 1's toggle must expand turn 1's
        detail, not the newest turn's."""
        AiPanel, stub = self._make_trace_stub()

        self._start_turn(stub, 'ANSWER-ONE')
        stub._current_ai_tool_calls = [{'name': 'query_job_info', 'args': 'j1', 'result': 'r1'}]
        AiPanel._ai_render_trace_toggle(stub)
        turn_one = list(stub._ai_traces)[0]

        self._start_turn(stub, 'ANSWER-TWO')
        stub._current_ai_tool_calls = [{'name': 'query_license_info', 'args': 'f2', 'result': 'r2'}]
        AiPanel._ai_render_trace_toggle(stub)
        turn_two = list(stub._ai_traces)[1]

        self._click_toggle(stub, turn_one)

        self.assertTrue(stub._ai_traces[turn_one]['expanded'], 'turn 1 did not expand')
        self.assertFalse(stub._ai_traces[turn_two]['expanded'], 'turn 2 expanded instead')

    def test_right_click_on_toggle_does_not_expand(self):
        """Only a left-button release toggles; a right click must be left to
        the normal context-menu path."""
        from PyQt5.QtCore import Qt
        AiPanel, stub = self._make_trace_stub()

        self._start_turn(stub, 'A')
        stub._current_ai_tool_calls = [{'name': 't', 'args': 'a', 'result': 'r'}]
        AiPanel._ai_render_trace_toggle(stub)
        turn = list(stub._ai_traces)[0]

        self._click_toggle(stub, turn, button=Qt.RightButton)

        self.assertFalse(stub._ai_traces[turn]['expanded'], 'right click wrongly expanded')

    def test_trace_toggle_href_is_unique_per_turn(self):
        """Each toggle must carry its own href so the click handler can tell
        which turn was clicked."""
        AiPanel, stub = self._make_trace_stub()

        self._start_turn(stub, 'A')
        stub._current_ai_tool_calls = [{'name': 't', 'args': 'a', 'result': ''}]
        AiPanel._ai_render_trace_toggle(stub)

        self._start_turn(stub, 'B')
        stub._current_ai_tool_calls = [{'name': 't', 'args': 'b', 'result': ''}]
        AiPanel._ai_render_trace_toggle(stub)

        html = stub.ai_tab_chat_text.toHtml()
        self.assertIn('ai-trace-toggle:1', html)
        self.assertIn('ai-trace-toggle:2', html)

    def test_trace_toggle_collapse_restores_answer_position(self):
        """Expand then collapse the same turn: the answer must end up exactly
        where it started."""
        AiPanel, stub = self._make_trace_stub()

        self._start_turn(stub, 'KEEP-ME')
        stub._current_ai_tool_calls = [{'name': 't', 'args': 'a', 'result': 'r'}]
        AiPanel._ai_render_trace_toggle(stub)
        turn = list(stub._ai_traces)[0]
        before = stub.ai_tab_chat_text.toPlainText()

        AiPanel._insert_trace_block(stub, turn)
        self.assertNotEqual(stub.ai_tab_chat_text.toPlainText(), before)

        AiPanel._remove_trace_block(stub, turn)
        self.assertEqual(stub.ai_tab_chat_text.toPlainText(), before)

    # ---- user-requested stop ----

    def test_user_abort_is_not_rendered_as_error(self):
        """Clicking Stop is a user action, not a failure: it must not paint a
        red Error block nor mark the turn as failed."""
        from PyQt5.QtWidgets import QTextEdit, QWidget
        from gui.ai_panel import AiPanel

        class _StopStub(QWidget):
            ai_tab_on_error = AiPanel.ai_tab_on_error
            _ai_tab_remove_thinking = AiPanel._ai_tab_remove_thinking
            _ai_muted_color = AiPanel._ai_muted_color

            def _set_busy_state(self, busy):
                pass

        stub = _StopStub()
        stub.dark_mode = False
        stub.ai_tab_chat_text = QTextEdit()
        stub._ai_chat_cleared = False
        stub._ai_turn_had_error = False
        stub._ai_first_token = False

        AiPanel.ai_tab_on_error(stub, '已停止生成', is_abort=True)

        text = stub.ai_tab_chat_text.toPlainText()
        self.assertIn('已停止生成', text)
        self.assertNotIn('Error:', text)
        self.assertFalse(stub._ai_turn_had_error, 'user abort must not mark the turn failed')

    def test_real_error_still_renders_as_error(self):
        """A genuine API failure keeps the red Error rendering."""
        from PyQt5.QtWidgets import QTextEdit, QWidget
        from gui.ai_panel import AiPanel

        class _ErrStub(QWidget):
            ai_tab_on_error = AiPanel.ai_tab_on_error
            _ai_tab_remove_thinking = AiPanel._ai_tab_remove_thinking
            _ai_muted_color = AiPanel._ai_muted_color

            def _set_busy_state(self, busy):
                pass

        stub = _ErrStub()
        stub.dark_mode = False
        stub.ai_tab_chat_text = QTextEdit()
        stub._ai_chat_cleared = False
        stub._ai_turn_had_error = False
        stub._ai_first_token = False

        AiPanel.ai_tab_on_error(stub, 'API failed', is_abort=False)

        self.assertIn('Error: API failed', stub.ai_tab_chat_text.toPlainText())
        self.assertTrue(stub._ai_turn_had_error)


class AiMarkdownEscapeTests(unittest.TestCase):
    """_markdown_to_html 必须把正文里的 <jobid>/<queue> 等占位符原样保留：
    直接交给 setMarkdown 会被当成 HTML 标签吞掉。"""

    ENV_KEYS = ('LSFMONITOR_INSTALL_PATH', 'QT_QPA_PLATFORM')

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        (cls.install_dir, _fake_bin, _db_dir) = make_install_tree(cls.temp_dir.name)
        cls.env_backup = {key: os.environ.get(key) for key in cls.ENV_KEYS}

        os.environ['LSFMONITOR_INSTALL_PATH'] = cls.install_dir
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'

        from PyQt5.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

        for module_name in ('gui.ai_panel', 'gui.panel_base', 'gui.theme'):
            sys.modules.pop(module_name, None)

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        cls.temp_dir.cleanup()

    def test_placeholder_angle_brackets_survive_rendering(self):
        from PyQt5.QtGui import QTextDocument
        from gui.ai_panel import AiPanel

        class _Stub:
            _code_block_bg = '#fff'
            _code_block_border = '#000'
            _code_block_text = '#111'

            _markdown_to_html = AiPanel._markdown_to_html

        rendered = _Stub()._markdown_to_html(
            'bjobs -w <jobid>\n\n格式为 <jobid> <status> 两列\n\n```\nbsub <script>\n```')
        doc = QTextDocument()
        doc.setHtml(rendered)
        plain = doc.toPlainText()

        self.assertIn('<jobid>', plain, 'LLM 回答里的 <jobid> 占位符不得被静默吞掉')
        self.assertIn('<status>', plain)
        self.assertIn('bsub <script>', plain, '围栏代码块内容同样必须保留')

    def test_markdown_image_not_rendered_as_resource(self):
        from PyQt5.QtGui import QTextDocument
        from gui.ai_panel import AiPanel

        class _Stub:
            _code_block_bg = '#fff'
            _code_block_border = '#000'
            _code_block_text = '#111'

            _markdown_to_html = AiPanel._markdown_to_html

        rendered = _Stub()._markdown_to_html('![x](file:///etc/hostname)\n\nbjobs <jobid>')
        doc = QTextDocument()
        doc.setHtml(rendered)

        images = 0
        block = doc.begin()

        while block.isValid():
            it = block.begin()

            while not it.atEnd():
                fragment = it.fragment()

                if fragment and fragment.charFormat().isImageFormat():
                    images += 1

                it += 1

            block = block.next()

        self.assertEqual(images, 0, 'Markdown 图片语法不得被渲染成图片对象（可加载本地文件）')
        self.assertIn('![x](file:///etc/hostname)', doc.toPlainText())

    def test_markdown_syntax_still_rendered(self):
        from PyQt5.QtGui import QTextDocument
        from gui.ai_panel import AiPanel

        class _Stub:
            _code_block_bg = '#fff'
            _code_block_border = '#000'
            _code_block_text = '#111'

            _markdown_to_html = AiPanel._markdown_to_html

        rendered = _Stub()._markdown_to_html('**bold** and <queue>')
        doc = QTextDocument()
        doc.setHtml(rendered)

        self.assertIn('<queue>', doc.toPlainText())
        self.assertNotIn('**', doc.toPlainText(), 'Markdown 粗体语法仍须生效')


if __name__ == '__main__':
    unittest.main()
