# Subtext 后端

后端采用 Python 3.10+ 标准库。体系与数据边界见 [ARCH v2.0](../docs/Subtext_ARCH_v2.0.md)。

| 位置 | 职责 |
| --- | --- |
| `cli.py` | 注册桌面引擎键，加载相应模块并维持 UTF-8 stdio 协议。 |
| `core/` | 系统凭据、模型、任务调度、WorkBuddy、备份和导出。 |
| `library/` | 导入、原文、目录、L0 全书地图（v3 专名与对话清洗）、阅读状态、书源、本地混合索引。 |
| `research/` | 单书及多书六原语研究、80 万字独立子代理扫章预算、双循环超窗自救压缩、L1 知识库、覆盖和逐字核验、十形态导图、考据、伴读与收藏。 |
| `tests/` | 隔离 CLI、授权和坐标、模型契约、旧库兼容及离线回归。 |

## 启动与验证

```sh
python3 -I -X utf8 backend/cli.py corpus /path/to/library.sqlite3 <<'JSON'
{"command":"list"}
JSON
npm run test:backend
npm run test:backend -- backend.tests.test_engine_ipc backend.tests.test_research_agenda
```

Rust 调试版直接从工作区读取 Python 模块。发行构建及 Windows 发行单测前均通过 `scripts/prepare-backend.mjs` 将运行时模块复制到 `src-tauri/resources/backend/`，随后由 Tauri 打包至应用的资源目录。资源同步排除测试与缓存。

## 真书评测

```sh
python3 scripts/evaluate-research.py 琥珀之剑 \
  --term 苏菲 --term 布兰多 --chapter 超我 --chapter 布兰多的路 --chapter 一切故事的末尾

python3 scripts/evaluate-research.py 琥珀之剑 '布兰多的关键选择和底线如何变化？' \
  --term 布兰多 --strategy auto --strategy hybrid_rag --allow-model
```

指定 `--db` 可使用其他书库。评测先打开只读数据库，再为每组建立临时副本。默认只运行本地地图、检索和覆盖检查。启用模型后会向所选模型发送授权样本。要在本机比较，可同时提供 `--local-url` 和 `--local-model`。报告包含查证工具、实际精读分位、锚点、耗时和模型上报用量，适合与人工标注证据对照。
