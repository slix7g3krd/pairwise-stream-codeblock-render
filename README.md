# pairwise-stream-codeblock-render

## 领域

应用开发

## 主题

流式代码块渲染与复制

## 说明

围栏按闭合状态延迟渲染、复制按源文本、增量按差异合并。

## 目录

- `ai/__init__.py`
- `ai/codeblock.py`：六个修复原语 + 九个流水线函数，含数据模型（`FenceState`/`MergeResult`/`CodeBlock`/`RenderView` 等）
- `tests/test_codeblock.py`：15 个参数化契约用例
- `tests/test_behavior.py`：覆盖六个缺陷场景的行为用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

## 六个修复与函数对应

| 缺陷 | 修复手段 | 入口函数 |
| --- | --- | --- |
| 未闭合围栏被当正文渲染、闭合后整段重排 | 围栏按闭合状态延迟渲染，未闭合走 pending 占位（不输出围栏符号、禁用复制） | `cbr_fence_closed` / `render_codeblock` |
| 复制按钮复制渲染后富文本 | 复制载荷始终绑定未转义源文本 | `cbr_copy_source` |
| 流式中点复制拿到半截代码却提示成功 | 按内容完整度返回 state/hint，未闭合与空内容禁用复制 | `cbr_hint_completeness` |
| 同一段代码在增量里重复渲染 | 差异合并识别 append/overlap/snapshot，重叠部分去重 | `cbr_delta_merge` |
| 行号随行变化错位 | 行键只依赖 block_id + 行内容 + 重复序号，与行号解耦 | `cbr_line_key` |
| 滚动条盖住末行、按钮被挤出可视区 | 按溢出度量预留底部空间，按钮 sticky 并预留右侧安全距离 | `cbr_overflow_reserve` |

初始状态：15 个用例全部失败。完成状态：全部用例通过。
