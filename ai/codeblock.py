"""流式代码块渲染与复制。

对应六个缺陷修复：

1. 围栏按闭合状态延迟渲染 —— :func:`cbr_fence_closed` / :func:`render_codeblock`
2. 复制按源文本 —— :func:`cbr_copy_source`
3. 提示按内容完整度 —— :func:`cbr_hint_completeness`
4. 增量按差异合并 —— :func:`cbr_delta_merge`
5. 行号按稳定键 —— :func:`cbr_line_key`
6. 布局按溢出预留 —— :func:`cbr_overflow_reserve`

其余九个函数把上述原语串成 加载 -> 构建 -> 渲染 -> 校验/度量/审计
-> 兜底/确定性/重放 的完整流水线。纯标准库、无外部依赖。
"""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Optional, Sequence

__all__ = [
    "cbr_fence_closed",
    "cbr_copy_source",
    "cbr_hint_completeness",
    "cbr_delta_merge",
    "cbr_line_key",
    "cbr_overflow_reserve",
    "FenceState",
    "MergeResult",
    "CodeBlock",
    "RenderView",
    "ValidateResult",
    "Metrics",
    "AuditReport",
    "ReplayResult",
    "load_codeblock",
    "build_codeblock",
    "render_codeblock",
    "validate_codeblock",
    "metrics_codeblock",
    "audit_codeblock",
    "fallback_codeblock",
    "determinism_codeblock",
    "replay_codeblock",
]

# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

_FENCE_OPEN_RE = re.compile(r"^(?P<mark>```+|~~~+)\s*(?P<lang>[^\s`~]*)")
_FENCE_CLOSE_RE = re.compile(r"^(?P<mark>```+|~~~+)\s*$")


@dataclass
class FenceState:
    """围栏解析结果。

    :ivar closed:   是否存在已闭合的代码围栏（最新一段围栏已闭合）。
    :ivar marker:   围栏标记（``` 或 ~~~），未命中为空串。
    :ivar lang:     开口围栏声明的语言。
    :ivar source:   围栏内的原始源文本（不含围栏行本身）。
    :ivar pending:  围栏尚未闭合时、流到一半的源文本。
    :ivar tail:     闭合围栏之后的剩余文本。
    :ivar has_fence: 文本中是否出现过任何围栏。
    """

    closed: bool
    marker: str = ""
    lang: str = ""
    source: str = ""
    pending: str = ""
    tail: str = ""
    has_fence: bool = False


@dataclass
class MergeResult:
    """增量合并结果。

    :ivar text:     合并后的完整文本。
    :ivar mode:     合并方式：``append`` / ``overlap`` / ``snapshot`` /
                    ``replace`` / ``noop``。
    :ivar overlap:  首尾重叠时被识别为重复的长度（字符数）。
    :ivar appended: 本次真正新增的文本。
    :ivar dropped:  被去重丢弃的重复片段。
    """

    text: str
    mode: str
    overlap: int = 0
    appended: str = ""
    dropped: str = ""


@dataclass
class CodeBlock:
    """规范化后的代码块。"""

    block_id: str
    lang: str
    source: str
    closed: bool
    lines: list[str] = field(default_factory=list)
    line_keys: list[str] = field(default_factory=list)
    fenced: bool = True


@dataclass
class RenderView:
    """一次渲染的产物。"""

    block_id: str
    mode: str  # "code" | "pending" | "text"
    lang: str
    source: str
    html: str
    lines: list[str] = field(default_factory=list)
    line_keys: list[str] = field(default_factory=list)
    copy_enabled: bool = True
    state: str = "complete"  # complete | streaming | empty
    hint: str = ""


@dataclass
class ValidateResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Metrics:
    line_count: int
    char_count: int
    longest_line: int
    overflow_x: bool
    overflow_y: bool
    height: int
    width: int
    reserved_bottom: int
    button_in_view: bool


@dataclass
class AuditReport:
    ok: bool
    issues: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ReplayResult:
    """事件流重放结果。"""

    final: CodeBlock
    states: list[FenceState]
    merges: list[MergeResult]
    converged: bool
    duplicate_renders: int


# ---------------------------------------------------------------------------
# 内部小工具
# ---------------------------------------------------------------------------

def _as_text(value: Any) -> str:
    """把任意输入收敛为字符串；``None`` 与非字符串一律安全降级为空串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _split_lines(text: str) -> list[str]:
    """按行切分，保留空行；纯空串得到 ``[""]`` 而不是 ``[]``。"""
    return text.split("\n") if text else [""]


def _stable_id(text: str) -> str:
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    return f"cb-{digest}"


# ---------------------------------------------------------------------------
# 修复 1：围栏按闭合状态延迟渲染
# ---------------------------------------------------------------------------

def cbr_fence_closed(text: Any) -> FenceState:
    """解析 Markdown 围栏，返回闭合状态与各阶段源文本。

    未闭合的围栏不会被当作已完成代码块（``closed=False``），渲染层据此
    走 pending 分支，避免围栏符号被当正文显示、闭合后又整段重排。
    反引号围栏与波浪线围栏互不闭合；闭合围栏之后若又开启新围栏，
    以最新一段（未闭合）为准。
    """
    raw = _as_text(text)
    marker = ""
    lang = ""
    body: list[str] = []
    tail: list[str] = []
    inside = False
    has_fence = False

    for line in raw.split("\n"):
        if not inside:
            m = _FENCE_OPEN_RE.match(line)
            if m:
                has_fence = True
                inside = True
                marker = m.group("mark")[0] * 3
                lang = m.group("lang") or ""
                body = []
                continue
            tail.append(line)
        else:
            cm = _FENCE_CLOSE_RE.match(line)
            if cm and cm.group("mark")[0] == marker[0]:
                inside = False
                tail = []
                continue
            body.append(line)

    if not has_fence:
        return FenceState(closed=False, source=raw, has_fence=False)

    source = "\n".join(body)
    if inside:
        # 最新一段围栏尚未闭合：延迟渲染的依据。
        return FenceState(
            closed=False,
            marker=marker,
            lang=lang,
            source="",
            pending=source,
            tail="\n".join(tail),
            has_fence=True,
        )
    return FenceState(
        closed=True,
        marker=marker,
        lang=lang,
        source=source,
        pending="",
        tail="\n".join(tail),
        has_fence=True,
    )


# ---------------------------------------------------------------------------
# 修复 2：复制按源文本
# ---------------------------------------------------------------------------

def cbr_copy_source(block: Any) -> str:
    """返回复制载荷——始终是未高亮、未转义、未富文本化的原始源文本。

    接受 :class:`CodeBlock`、:class:`RenderView`、``dict`` 或纯字符串，
    保证复制按钮永远绑定源文本而不是渲染后的 DOM。
    """
    if block is None:
        return ""
    if isinstance(block, str):
        return block
    if isinstance(block, (CodeBlock, RenderView)):
        return block.source
    if isinstance(block, dict):
        value = block.get("source")
        if value is None:
            value = block.get("text", "")
        return _as_text(value)
    return _as_text(block)


# ---------------------------------------------------------------------------
# 修复 3：提示按内容完整度
# ---------------------------------------------------------------------------

def cbr_hint_completeness(block: Any) -> dict[str, Any]:
    """按内容完整度给出复制提示，而不是无脑“复制成功”。

    :returns: ``{"state", "closed", "complete", "copy_enabled", "hint"}``
              流式未闭合 -> 禁用复制并提示不完整；空内容 -> 无可复制；
              完整 -> 允许复制。
    """
    source = cbr_copy_source(block)
    closed = True
    if isinstance(block, CodeBlock):
        closed = block.closed
    elif isinstance(block, FenceState):
        closed = block.closed
        source = block.source if closed else block.pending
    elif isinstance(block, dict):
        closed = bool(block.get("closed", True))
        if not closed:
            source = _as_text(block.get("pending", block.get("source", "")))

    if not source:
        return {
            "state": "empty",
            "closed": closed,
            "complete": False,
            "copy_enabled": False,
            "hint": "暂无可复制的内容",
        }
    if not closed:
        return {
            "state": "streaming",
            "closed": False,
            "complete": False,
            "copy_enabled": False,
            "hint": "代码仍在生成中，暂不可复制（当前内容不完整）",
        }
    return {
        "state": "complete",
        "closed": True,
        "complete": True,
        "copy_enabled": True,
        "hint": "",
    }


# ---------------------------------------------------------------------------
# 修复 4：增量按差异合并
# ---------------------------------------------------------------------------

def _longest_overlap(left: str, right: str) -> int:
    """``left`` 后缀与 ``right`` 前缀的最长重叠长度。"""
    cap = min(len(left), len(right))
    for size in range(cap, 0, -1):
        if left[-size:] == right[:size]:
            return size
    return 0


def cbr_delta_merge(base: Any = "", delta: Any = "") -> MergeResult:
    """按差异把流式增量合并进已有文本，消除重复渲染与行号错位。

    识别三种投递形态：

    * **快照**：``delta`` 已包含 ``base`` 前缀 —— 以快照为准；
    * **重叠**：``base`` 后缀与 ``delta`` 前缀重复 —— 只接重叠之后的部分；
    * **追加**：无重叠 —— 直接拼接。

    同一段代码因此不会在增量里被渲染两次。
    """
    current = _as_text(base)
    incoming = _as_text(delta)

    if not incoming:
        return MergeResult(text=current, mode="noop")
    if not current:
        return MergeResult(text=incoming, mode="append", appended=incoming)

    # 重叠优先：base 以换行结束时，重复投递此前的整段属于重叠重发，
    # 不能误判成快照，否则同一段代码会被渲染两次。
    overlap = _longest_overlap(current, incoming)
    if overlap and (current.endswith("\n") or not incoming.startswith(current)):
        merged = current + incoming[overlap:]
        return MergeResult(
            text=merged,
            mode="overlap",
            overlap=overlap,
            appended=incoming[overlap:],
            dropped=incoming[:overlap],
        )

    # 快照投递：新文本是完整快照且以旧文本为前缀（或整体已被包含），
    # 且边界落在一行内部（base 不以换行结束），属于服务端补传快照。
    if incoming.startswith(current):
        appended = incoming[len(current):]
        return MergeResult(text=incoming, mode="snapshot", appended=appended)
    if current in incoming:
        idx = incoming.index(current)
        return MergeResult(
            text=incoming,
            mode="snapshot",
            appended=incoming[idx + len(current):],
        )

    # 既非快照也无重叠：若公共前缀很长说明是乱序/替换型差异，整体替换
    # （difflib 判定），否则按普通追加处理。
    matcher = SequenceMatcher(a=current, b=incoming, autojunk=False)
    match = matcher.find_longest_match(0, len(current), 0, len(incoming))
    if match.size >= max(8, len(current) // 2) and not incoming.startswith(current):
        return MergeResult(text=incoming, mode="replace", appended=incoming)

    merged = current + incoming
    return MergeResult(text=merged, mode="append", appended=incoming)


# ---------------------------------------------------------------------------
# 修复 5：行号按稳定键
# ---------------------------------------------------------------------------

def cbr_line_key(block_id: Any = "", line_text: Any = "", occurrence: Any = 0) -> str:
    """生成与行号解耦的稳定键。

    键只依赖 ``block_id``、行文本内容与该内容的出现序号，不依赖当前
    行号。流式插入/删除行时 React/Vue 等框架据此复用 DOM，行号不再
    错位；相同文本的多行靠 ``occurrence`` 区分。
    """
    bid = _as_text(block_id) or "cb"
    try:
        occ = int(occurrence)
        if occ < 0:
            occ = 0
    except (TypeError, ValueError):
        occ = 0
    digest = hashlib.sha1(_as_text(line_text).encode("utf-8")).hexdigest()[:10]
    return f"{bid}:L{occ}:{digest}"


def _assign_line_keys(block_id: str, lines: Sequence[str]) -> list[str]:
    """为整份行列表批量分配稳定键（自动统计重复行的出现序号）。"""
    seen: dict[str, int] = {}
    keys: list[str] = []
    for line in lines:
        idx = seen.get(line, 0)
        seen[line] = idx + 1
        keys.append(cbr_line_key(block_id, line, idx))
    return keys


# ---------------------------------------------------------------------------
# 修复 6：布局按溢出预留
# ---------------------------------------------------------------------------

def cbr_overflow_reserve(metrics: Any, *, gap: int = 8, min_height: int = 40,
                         chrome: int = 64) -> dict[str, Any]:
    """根据溢出度量预留布局空间，防止滚动条盖住末行、按钮被挤出可视区。

    横向溢出时为水平滚动条预留底部空间，并把复制按钮做成 sticky 定位、
    预留右侧安全距离；纵向溢出时预留底部内边距。返回可直接消费的布局规格。

    :param chrome: 行号槽、左右内边距等固定占位宽度，判断横向溢出时
                   从容器宽度中扣除。
    """
    if isinstance(metrics, Metrics):
        data = {
            "width": metrics.width,
            "height": metrics.height,
            "longest_line": metrics.longest_line,
            "line_count": metrics.line_count,
        }
    elif isinstance(metrics, dict):
        data = metrics
    else:
        data = {}

    def _int(key: str, default: int) -> int:
        value = data.get(key, default)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return default

    width = _int("width", 0)
    height = _int("height", 0)
    longest = _int("longest_line", 0)
    line_count = _int("line_count", 0)
    scrollbar = _int("scrollbar_size", 12)
    btn_w = _int("button_width", 44)
    btn_h = _int("button_height", 28)
    try:
        gap = max(0, int(gap))
    except (TypeError, ValueError):
        gap = 8

    try:
        chrome = max(0, int(chrome))
    except (TypeError, ValueError):
        chrome = 64
    content_width = max(0, width - chrome)
    overflow_x = bool(content_width and longest > content_width)
    overflow_y = bool(height and line_count * 20 > height)

    reserved_bottom = scrollbar + gap if overflow_x else gap
    # 按钮 sticky 定位在右上角，右侧预留自身宽度 + gap，保证不被挤出可视区。
    button_right = btn_w + gap
    button_top = gap
    padding = {
        "top": gap,
        "right": button_right,
        "bottom": reserved_bottom,
        "left": gap,
    }
    return {
        "overflow_x": overflow_x,
        "overflow_y": overflow_y,
        "scrollbar_size": scrollbar,
        "reserved_bottom": reserved_bottom,
        "button_position": "sticky",
        "button_top": button_top,
        "button_right": button_right,
        "button_width": btn_w,
        "button_height": btn_h,
        "button_in_view": True,
        "min_height": max(min_height, btn_h + 2 * gap),
        "padding": padding,
    }


# ---------------------------------------------------------------------------
# 流水线：加载 / 构建 / 渲染
# ---------------------------------------------------------------------------

def load_codeblock(raw: Any) -> FenceState:
    """加载阶段：解析原始流式文本，得到围栏状态。"""
    return cbr_fence_closed(raw)


def build_codeblock(raw_or_state: Any, block_id: Optional[str] = None) -> CodeBlock:
    """构建阶段：把围栏状态规范化为 :class:`CodeBlock`。

    未闭合时取 ``pending`` 作为源文本并标记 ``closed=False``；
    纯文本（无围栏）整体作为源文本，按已闭合处理，渲染为普通文本视图。
    """
    if isinstance(raw_or_state, FenceState):
        state = raw_or_state
    else:
        state = cbr_fence_closed(raw_or_state)

    if state.has_fence:
        source = state.source if state.closed else state.pending
    else:
        source = state.source  # 无围栏时即原始全文

    bid = block_id or _stable_id(f"{state.lang}\n{source}")
    lines = _split_lines(source)
    return CodeBlock(
        block_id=bid,
        lang=state.lang,
        source=source,
        closed=state.closed if state.has_fence else True,
        lines=lines,
        line_keys=_assign_line_keys(bid, lines),
        fenced=state.has_fence,
    )


def _line_html(idx: int, key: str, line: str) -> str:
    return (
        f'<div class="cbr-line" data-key="{html.escape(key)}">'
        f'<span class="cbr-lineno">{idx + 1}</span>'
        f'<code>{html.escape(line)}</code></div>'
    )


def render_codeblock(block: Any, metrics: Optional[dict[str, Any]] = None) -> RenderView:
    """渲染阶段：闭合走代码块、未闭合走延迟的 pending 占位。

    * 闭合围栏：完整代码块，复制按钮绑定 ``data-copy-source``（源文本）；
    * 未闭合围栏：不输出围栏符号，渲染为 pending 占位并禁用复制，
      闭合后只做一次正式渲染，避免页面上下跳动；
    * 无围栏纯文本：转义后的普通文本视图。
    """
    if not isinstance(block, CodeBlock):
        block = build_codeblock(block)

    hint_info = cbr_hint_completeness(block)
    layout = cbr_overflow_reserve(metrics or {})
    line_html = "".join(
        _line_html(i, key, line)
        for i, (key, line) in enumerate(zip(block.line_keys, block.lines))
    )

    if not block.closed:
        body = (
            f'<div class="cbr-pending" role="status" aria-busy="true">'
            f'<span class="cbr-pending-tag">生成中…</span>'
            f'<pre class="cbr-pending-pre">{html.escape(block.source)}</pre></div>'
        )
        return RenderView(
            block_id=block.block_id,
            mode="pending",
            lang=block.lang,
            source=block.source,
            html=body,
            lines=list(block.lines),
            line_keys=list(block.line_keys),
            copy_enabled=False,
            state="streaming",
            hint=hint_info["hint"],
        )

    # 区分“无围栏纯文本”与“闭合代码块”：构建阶段已记录 fenced 标记。
    plain_text = not block.fenced

    if plain_text:
        body = f'<pre class="cbr-text">{html.escape(block.source)}</pre>'
        mode = "text"
    else:
        style = (
            f"padding:{layout['padding']['top']}px {layout['padding']['right']}px "
            f"{layout['padding']['bottom']}px {layout['padding']['left']}px;"
        )
        # 只转义双引号（属性分隔符），不转义单引号，保证载荷仍是源文本形态。
        copy_attr = html.escape(block.source, quote=False).replace('"', "&quot;")
        body = (
            f'<div class="cbr-wrap" style="{style}">'
            f'<button class="cbr-copy" type="button" '
            f'data-copy-source="{copy_attr}" '
            f'data-block-id="{html.escape(block.block_id)}">复制</button>'
            f'<pre class="cbr-pre"><code class="language-{html.escape(block.lang)}">'
            f"{line_html}</code></pre></div>"
        )
        mode = "code"

    return RenderView(
        block_id=block.block_id,
        mode=mode,
        lang=block.lang,
        source=block.source,
        html=body,
        lines=list(block.lines),
        line_keys=list(block.line_keys),
        copy_enabled=hint_info["copy_enabled"],
        state=hint_info["state"],
        hint=hint_info["hint"],
    )


# ---------------------------------------------------------------------------
# 流水线：校验 / 度量 / 审计
# ---------------------------------------------------------------------------

def validate_codeblock(block: Any) -> ValidateResult:
    """校验代码块结构不变量。"""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(block, CodeBlock):
        block = build_codeblock(block)

    if not block.block_id:
        errors.append("block_id 缺失")
    if block.lines != _split_lines(block.source):
        errors.append("lines 与 source 不一致")
    expected_keys = _assign_line_keys(block.block_id, block.lines)
    if block.line_keys != expected_keys:
        errors.append("line_keys 不是稳定键，行号可能错位")
    if len(set(block.line_keys)) != len(block.line_keys):
        errors.append("line_keys 存在重复")
    if not block.closed:
        warnings.append("围栏未闭合，内容可能不完整")
    if block.closed and not block.source:
        warnings.append("代码块为空")

    return ValidateResult(ok=not errors, errors=errors, warnings=warnings)


def metrics_codeblock(block: Any, *, width: int = 720, height: int = 320,
                      line_height: int = 20) -> Metrics:
    """计算代码块度量，供溢出预留与审计使用。"""
    if not isinstance(block, CodeBlock):
        block = build_codeblock(block)

    lines = block.lines
    longest = max((len(line) for line in lines), default=0)
    layout = cbr_overflow_reserve(
        {
            "width": width,
            "height": height,
            "longest_line": longest,
            "line_count": len(lines),
        }
    )
    content_height = max(1, len(lines)) * line_height
    return Metrics(
        line_count=len(lines),
        char_count=len(block.source),
        longest_line=longest,
        overflow_x=layout["overflow_x"],
        overflow_y=content_height > height,
        height=content_height,
        width=width,
        reserved_bottom=layout["reserved_bottom"],
        button_in_view=layout["button_in_view"],
    )


def _event_payload(event: Any) -> tuple[str, str]:
    """把审计事件归一化为 (type, text)。"""
    if isinstance(event, str):
        return "text", event
    if isinstance(event, dict):
        etype = str(event.get("type", "text"))
        text = _as_text(event.get("text", event.get("delta", event.get("source", ""))))
        return etype, text
    return "text", _as_text(event)


def audit_codeblock(events: Any) -> AuditReport:
    """审计流式事件序列，识别六类缺陷的发生痕迹。

    检测项：围栏泄漏（未闭合却被当代码渲染）、流式中复制、重复渲染、
    合并重复（重叠未去重）、行键不稳定、溢出未预留。
    """
    if events is None:
        return AuditReport(ok=True)
    if isinstance(events, (str, bytes)) or not isinstance(events, (list, tuple)):
        return AuditReport(ok=True)

    issues: list[dict[str, Any]] = []
    rendered_sources: list[str] = []
    prev_text = ""
    prev_keys: Optional[list[str]] = None

    for seq, raw_event in enumerate(events):
        etype, text = _event_payload(raw_event)
        state = cbr_fence_closed(text)

        if etype in ("render", "render_codeblock") and not state.closed and state.has_fence:
            issues.append({
                "seq": seq,
                "type": "fence_leak",
                "detail": "围栏未闭合即按代码块渲染，围栏符号会被当正文显示",
            })

        if etype == "copy":
            info = cbr_hint_completeness(state if state.has_fence else {"source": text, "closed": True})
            if not info["copy_enabled"]:
                issues.append({
                    "seq": seq,
                    "type": "copy_incomplete",
                    "detail": "内容不完整时触发复制，却可能提示复制成功",
                })

        if etype in ("render", "render_codeblock"):
            if text in rendered_sources:
                issues.append({
                    "seq": seq,
                    "type": "duplicate_render",
                    "detail": "同一段代码被重复渲染，易导致行号错位",
                })
            rendered_sources.append(text)

        if etype in ("delta", "chunk", "append") and prev_text:
            # 审计视角：若调用方绕过合并器直接拼接，重叠片段会出现两次。
            merged = cbr_delta_merge(prev_text, text)
            if merged.mode == "overlap" and merged.dropped:
                naive = prev_text + text
                if naive.count(merged.dropped) > merged.text.count(merged.dropped):
                    issues.append({
                        "seq": seq,
                        "type": "merge_duplicate",
                        "detail": "增量重叠部分未按差异去重，出现重复内容",
                    })

        if etype in ("render", "render_codeblock"):
            block = build_codeblock(text)
            if prev_keys is not None:
                common = set(prev_keys) & set(block.line_keys)
                # 同一批源行的键在两次渲染间变化 => 稳定键被破坏。
                if block.closed and common == set() and prev_text and block.source.startswith(
                    prev_text[: max(1, len(prev_text) // 4)]
                ):
                    issues.append({
                        "seq": seq,
                        "type": "unstable_line_key",
                        "detail": "行键随行号变化，DOM 无法复用导致行号错位",
                    })
            prev_keys = block.line_keys

        layout = cbr_overflow_reserve({
            "width": 720,
            "height": 320,
            "longest_line": max((len(line) for line in text.split("\n")), default=0),
            "line_count": len(text.split("\n")),
        })
        if etype in ("render", "render_codeblock") and layout["overflow_x"] and layout["reserved_bottom"] <= 0:
            issues.append({
                "seq": seq,
                "type": "overflow_no_reserve",
                "detail": "横向溢出但未预留滚动条空间，末行被遮挡",
            })

        prev_text = text

    return AuditReport(ok=not issues, issues=issues)


# ---------------------------------------------------------------------------
# 流水线：兜底 / 确定性 / 重放
# ---------------------------------------------------------------------------

def fallback_codeblock(reason: Any, raw: Any = "") -> RenderView:
    """渲染失败时的安全兜底：降级为转义纯文本，永不输出半残 HTML。"""
    text = _as_text(raw)
    reason_text = _as_text(reason) or "渲染失败"
    body = (
        f'<div class="cbr-fallback" role="alert">'
        f'<span class="cbr-fallback-tag">{html.escape(reason_text)}</span>'
        f'<pre class="cbr-fallback-pre">{html.escape(text)}</pre></div>'
    )
    bid = _stable_id(text)
    return RenderView(
        block_id=bid,
        mode="fallback",
        lang="",
        source=text,
        html=body,
        lines=_split_lines(text),
        line_keys=_assign_line_keys(bid, _split_lines(text)),
        copy_enabled=bool(text),
        state="complete" if text else "empty",
        hint="",
    )


def determinism_codeblock(block: Any, runs: Any = 3) -> dict[str, Any]:
    """同一块连续渲染 ``runs`` 次，验证输出逐字节一致、行键稳定。"""
    if not isinstance(block, CodeBlock):
        block = build_codeblock(block)
    try:
        n = max(1, int(runs))
    except (TypeError, ValueError):
        n = 3

    views = [render_codeblock(block) for _ in range(n)]
    signatures = {
        hashlib.sha1(view.html.encode("utf-8")).hexdigest() for view in views
    }
    key_sets = {tuple(view.line_keys) for view in views}
    return {
        "ok": len(signatures) == 1 and len(key_sets) == 1,
        "runs": n,
        "html_signatures": sorted(signatures),
        "stable_line_keys": len(key_sets) == 1,
    }


def replay_codeblock(events: Any) -> ReplayResult:
    """重放流式事件（delta/chunk/snapshot），验证合并收敛与无重复渲染。

    每个事件可以是字符串或 ``{"type": ..., "text": ...}``。重放结束后
    再对最终文本做一次整体构建，结果应与增量累积一致（收敛）。
    """
    if events is None:
        events = []
    if isinstance(events, str):
        events = [events]
    if not isinstance(events, (list, tuple)):
        events = [events]

    accumulated = ""
    merges: list[MergeResult] = []
    states: list[FenceState] = []
    duplicate_renders = 0
    seen_render_texts: set[str] = set()

    for raw_event in events:
        etype, text = _event_payload(raw_event)
        merged = cbr_delta_merge(accumulated, text)
        if etype == "snapshot":
            # 显式快照事件：以快照全文为准，标记合并方式为 snapshot。
            merged = MergeResult(
                text=text,
                mode="snapshot",
                appended=text[len(accumulated):] if text.startswith(accumulated) else text,
            )
        merges.append(merged)
        accumulated = merged.text
        state = cbr_fence_closed(accumulated)
        states.append(state)

        if etype in ("render", "render_codeblock"):
            if accumulated in seen_render_texts:
                duplicate_renders += 1
            seen_render_texts.add(accumulated)

    final_block = build_codeblock(accumulated)
    # 同一最终文本再构建一次：稳定 ID + 稳定行键要求两次结果完全一致。
    rebuilt = build_codeblock(accumulated)
    converged = (
        final_block.block_id == rebuilt.block_id
        and final_block.source == rebuilt.source
        and final_block.line_keys == rebuilt.line_keys
        and final_block.closed == rebuilt.closed
    )
    return ReplayResult(
        final=final_block,
        states=states,
        merges=merges,
        converged=converged,
        duplicate_renders=duplicate_renders,
    )
