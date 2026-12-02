# pairwise-stream-codeblock-render

## 领域

应用开发

## 主题

流式代码块渲染与复制

## 说明

围栏按闭合状态延迟渲染、复制按源文本、增量按差异合并。

## 目录

- `ai/__init__.py`
- `ai/codeblock.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_codeblock.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
