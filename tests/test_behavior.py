"""六个缺陷修复的行为测试（与宽松契约测试互补，校验真实领域语义）。"""

import pytest

import ai.codeblock as mod


# --- 修复 1：围栏按闭合状态延迟渲染 -----------------------------------------

class TestFenceClosed:
    def test_no_fence(self):
        state = mod.cbr_fence_closed("plain text")
        assert state.has_fence is False
        assert state.closed is False

    def test_unclosed_fence_is_not_closed(self):
        state = mod.cbr_fence_closed("```python\nprint('hi')\n")
        assert state.has_fence is True
        assert state.closed is False
        assert state.lang == "python"
        assert state.pending == "print('hi')\n"  # 尾随换行是源文本的一部分
        assert state.source == ""

    def test_closed_fence(self):
        state = mod.cbr_fence_closed("```python\nprint('hi')\n```")
        assert state.closed is True
        assert state.lang == "python"
        assert state.source == "print('hi')"

    def test_tilde_and_backtick_do_not_cross_close(self):
        state = mod.cbr_fence_closed("~~~\ncode\n```\n")
        assert state.closed is False  # 反引号不能闭合波浪线围栏
        state2 = mod.cbr_fence_closed("```\ncode\n~~~\n")
        assert state2.closed is False

    def test_reopened_unclosed_fence_wins(self):
        text = "```\na\n```\ntext\n```python\nb = 1\n"
        state = mod.cbr_fence_closed(text)
        assert state.closed is False
        assert state.lang == "python"
        assert state.pending == "b = 1\n"

    def test_pending_render_has_no_literal_fence_and_disables_copy(self):
        block = mod.build_codeblock("```python\nprint(1)\n")
        view = mod.render_codeblock(block)
        assert view.mode == "pending"
        assert "```" not in view.html
        assert view.copy_enabled is False
        assert view.state == "streaming"

    def test_closed_render_emits_codeblock_once(self):
        block = mod.build_codeblock("```python\nprint(1)\n```")
        view = mod.render_codeblock(block)
        assert view.mode == "code"
        assert view.html.count('class="cbr-line"') == 1  # 只渲染一次


# --- 修复 2：复制按源文本 -----------------------------------------------------

class TestCopySource:
    def test_copy_returns_raw_source_not_rendered_html(self):
        block = mod.build_codeblock("```python\nif a < b and c > d:\n    pass\n```")
        view = mod.render_codeblock(block)
        assert "&lt;" in view.html  # 渲染产物做了 HTML 转义
        payload = mod.cbr_copy_source(view)
        assert payload == "if a < b and c > d:\n    pass"
        assert "&lt;" not in payload  # 复制载荷是源文本，无富文本/转义

    def test_copy_accepts_dict_and_string(self):
        assert mod.cbr_copy_source({"source": "x = 1"}) == "x = 1"
        assert mod.cbr_copy_source("raw") == "raw"
        assert mod.cbr_copy_source(None) == ""


# --- 修复 3：提示按内容完整度 -------------------------------------------------

class TestHintCompleteness:
    def test_streaming_copy_disabled_with_hint(self):
        block = mod.build_codeblock("```python\nprint(1)\n")
        info = mod.cbr_hint_completeness(block)
        assert info["complete"] is False
        assert info["copy_enabled"] is False
        assert "不完整" in info["hint"]

    def test_complete_copy_enabled_no_warning(self):
        block = mod.build_codeblock("```python\nprint(1)\n```")
        info = mod.cbr_hint_completeness(block)
        assert info["complete"] is True
        assert info["copy_enabled"] is True
        assert info["hint"] == ""

    def test_empty_block_no_copy(self):
        info = mod.cbr_hint_completeness({"source": "", "closed": True})
        assert info["state"] == "empty"
        assert info["copy_enabled"] is False


# --- 修复 4：增量按差异合并 ---------------------------------------------------

class TestDeltaMerge:
    def test_plain_append(self):
        result = mod.cbr_delta_merge("abc", "def")
        assert result.text == "abcdef"
        assert result.mode == "append"

    def test_overlap_deduped(self):
        # 同一段代码在两个增量里重复投递，重叠部分只保留一次
        result = mod.cbr_delta_merge("print('hello')\n", "print('hello')\nworld")
        assert result.text == "print('hello')\nworld"
        assert result.mode == "overlap"
        assert result.dropped == "print('hello')\n"

    def test_snapshot_delta_replaces_without_duplication(self):
        result = mod.cbr_delta_merge("ab", "abcdef")
        assert result.text == "abcdef"
        assert result.mode == "snapshot"
        assert result.appended == "cdef"

    def test_merge_then_lines_not_duplicated(self):
        r1 = mod.cbr_delta_merge("", "line1\nline2\n")
        r2 = mod.cbr_delta_merge(r1.text, "line2\nline3")
        assert r2.text == "line1\nline2\nline3"
        assert r2.text.count("line2") == 1


# --- 修复 5：行号按稳定键 -----------------------------------------------------

class TestLineKey:
    def test_key_independent_of_line_number(self):
        k1 = mod.cbr_line_key("b1", "same line", 0)
        k2 = mod.cbr_line_key("b1", "same line", 0)
        assert k1 == k2  # 同样内容同样位置 -> 同键，DOM 可复用

    def test_duplicate_lines_get_distinct_keys(self):
        k0 = mod.cbr_line_key("b1", "x", 0)
        k1 = mod.cbr_line_key("b1", "x", 1)
        assert k0 != k1

    def test_keys_stable_when_prepending_a_line(self):
        block_a = mod.build_codeblock("```\none\ntwo\n```", block_id="b")
        block_b = mod.build_codeblock("```\nzero\none\ntwo\n```", block_id="b")
        keys_a = dict(zip(block_a.lines, block_a.line_keys))
        keys_b = dict(zip(block_b.lines, block_b.line_keys))
        # 行号整体下移，但原有两行的键保持不变
        assert keys_a["one"] == keys_b["one"]
        assert keys_a["two"] == keys_b["two"]

    def test_validate_catches_unstable_keys(self):
        block = mod.build_codeblock("```\na\nb\n```")
        assert mod.validate_codeblock(block).ok
        tampered = mod.CodeBlock(
            block_id=block.block_id,
            lang=block.lang,
            source=block.source,
            closed=True,
            lines=list(block.lines),
            line_keys=[mod.cbr_line_key("other", line) for line in block.lines],
        )
        result = mod.validate_codeblock(tampered)
        assert result.ok is False
        assert any("稳定键" in e for e in result.errors)


# --- 修复 6：布局按溢出预留 ---------------------------------------------------

class TestOverflowReserve:
    def test_horizontal_overflow_reserves_scrollbar_space(self):
        layout = mod.cbr_overflow_reserve(
            {"width": 400, "height": 300, "longest_line": 800, "line_count": 3}
        )
        assert layout["overflow_x"] is True
        assert layout["reserved_bottom"] >= layout["scrollbar_size"]
        assert layout["button_position"] == "sticky"
        assert layout["button_in_view"] is True

    def test_no_overflow_keeps_minimal_reserve(self):
        layout = mod.cbr_overflow_reserve(
            {"width": 800, "height": 300, "longest_line": 40, "line_count": 2}
        )
        assert layout["overflow_x"] is False
        assert layout["reserved_bottom"] == layout["padding"]["bottom"]

    def test_metrics_drive_reserve(self):
        block = mod.build_codeblock("```\n" + "x" * 400 + "\n```")
        m = mod.metrics_codeblock(block, width=300, height=300)
        assert m.overflow_x is True
        assert m.reserved_bottom > 0
        assert m.button_in_view is True


# --- 流水线函数 ---------------------------------------------------------------

class TestPipeline:
    def test_render_uses_source_attribute_for_copy(self):
        block = mod.build_codeblock("```js\nconst a = 1 && 2;\n```")
        view = mod.render_codeblock(block)
        assert 'data-copy-source="const a = 1 &amp;&amp; 2;"' in view.html
        assert mod.cbr_copy_source(view) == "const a = 1 && 2;"

    def test_audit_flags_incomplete_copy_and_fence_leak(self):
        report = mod.audit_codeblock([
            {"type": "render", "text": "```python\nprint(1)\n"},
            {"type": "copy", "text": "```python\nprint(1)\n"},
        ])
        kinds = {issue["type"] for issue in report.issues}
        assert "fence_leak" in kinds
        assert "copy_incomplete" in kinds
        assert report.ok is False

    def test_audit_clean_stream(self):
        report = mod.audit_codeblock([
            {"type": "delta", "text": "print(1)\n"},
            {"type": "render", "text": "```python\nprint(1)\n```"},
        ])
        assert report.ok is True

    def test_audit_flags_naive_concat_duplicate(self):
        # 两个增量带重叠：走合并器可去重，审计器能识别“直接拼接”会产生重复
        report = mod.audit_codeblock([
            {"type": "delta", "text": "line1\nline2\n"},
            {"type": "delta", "text": "line2\nline3"},
        ])
        kinds = {issue["type"] for issue in report.issues}
        assert "merge_duplicate" in kinds

    def test_fallback_is_escaped_plain_text(self):
        view = mod.fallback_codeblock("highlighter failed", "a < b")
        assert view.mode == "fallback"
        assert "a &lt; b" in view.html
        assert mod.cbr_copy_source(view) == "a < b"

    def test_determinism_across_renders(self):
        block = mod.build_codeblock("```python\nx = 1\ny = 2\n```")
        result = mod.determinism_codeblock(block, runs=5)
        assert result["ok"] is True
        assert len(result["html_signatures"]) == 1

    def test_replay_converges_without_duplicate_render(self):
        events = [
            {"type": "delta", "text": "line1\n"},
            {"type": "delta", "text": "line1\nline2\n"},  # 重叠投递
            {"type": "snapshot", "text": "line1\nline2\nline3"},
        ]
        result = mod.replay_codeblock(events)
        assert result.converged is True
        assert result.final.source == "line1\nline2\nline3"
        assert result.duplicate_renders == 0
        # 重叠投递被去重，没有产生重复行
        assert result.final.source.count("line1") == 1

    def test_replay_string_event(self):
        result = mod.replay_codeblock(["abc", "def"])
        assert result.final.source == "abcdef"

    def test_validate_warns_on_unclosed(self):
        block = mod.build_codeblock("```\nstill going\n")
        result = mod.validate_codeblock(block)
        assert result.ok is True
        assert any("未闭合" in w for w in result.warnings)


# --- 契约鲁棒性：非字符串输入不崩溃 -------------------------------------------

@pytest.mark.parametrize("fn_name", [
    "cbr_fence_closed", "cbr_copy_source", "cbr_hint_completeness",
    "cbr_delta_merge", "cbr_line_key", "cbr_overflow_reserve",
    "load_codeblock", "build_codeblock", "render_codeblock",
    "validate_codeblock", "metrics_codeblock", "audit_codeblock",
    "fallback_codeblock", "determinism_codeblock", "replay_codeblock",
])
def test_all_functions_tolerate_integer_input(fn_name):
    fn = getattr(mod, fn_name)
    assert fn(1) is not None
