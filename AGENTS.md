# Subtext 开发代理指南

本文件适用于整个项目。Subtext 是面向名著、长篇小说和思想传记的本地优先 AI 文学精读与研究桌面应用，采用 Tauri 2 + Vue 3 + Rust + Python（纯标准库），面向 macOS 和 Windows，界面使用简体中文。产品交付以「能回到指定版本原文的文学理解」为核心。

## 开工前阅读

`docs/` 保留核心设计与验收基线以及新用户上手指南：

| 文档 | 查阅时机 |
| --- | --- |
| [产品需求 PRD](docs/Subtext_PRD_v1.0.md) | 修改用户行为、界面、功能范围或发布条件时，查阅对应 `FR-01`–`FR-17`、`U01`–`U28` 及 §9 产品决策。 |
| [冻结架构 ARCH](docs/Subtext_ARCH_v1.0.md) | 改动引擎、数据、研究流程或本地部署前，阅读 §5–§9，重点核对 §8 的 `INV-01`–`INV-18`。 |
| [技术评测 EVAL PLAN](docs/Subtext_EVAL_PLAN_v1.0.md) | 制定验证方案时，选取对应的 `T01`–`T24`，查阅指标口径和桌面平台要求。 |
| [首次使用指南](docs/GETTING_STARTED.md) | 调整用户界面、快捷键、引导流程或核心交互时同步保持文档一致。 |

触及冻结架构时，先提供实际证据、影响分析和最小修正方案，经确认后再改动。

## 产品范围与交互约束

- **工作区布局**：保持左栏本地书库、中间单书主画布（「概览」「原文精读」「我的研究」）与右侧随行侧栏（「AI 研究（研究对话｜主题导图）」「原文搜索」）。引用跳转须定位到对应文本快照，保留当前会话，并可返回先前的阅读或探索位置。
- **离线韧性**：阅读、词法检索、本地混合语义检索、离线中文词典、批注、书签、备份与已有研究在断网或无模型时全部保持可用。
- **面向人的主题导图（专图专画）**：旧「全书人物关系图谱」已彻底退役；主题导图统一由 Research Harness（`render_topic_map`）驱动，AI 遇歧义先 `ask_user` 反问确认，从 10 种形态中择一专图专画，经工具硬自检与独立 AI 复核双闸门后自动沉淀至 `topic_maps` 表，不在前端提供生硬跨形态硬切壳。
- **诚实表达边界**：清晰区分原文事实（`explicit_fact`）、人物言说（`attribution`）、文本推断（`inference`）与文学解读（`interpretation`）；分别表达缺章、暂未找到充分依据、原文歧义和经核查未明确交代，绝不把「未搜到」说成「原文不存在」。

## 架构与实现约束

四大领域（Corpus、Narrative、Epistemic、Research）、五大引擎（Corpus、Knowledge、Retrieval & Compute、Evidence、Research）与 `INV-01`–`INV-18` 不变量均已冻结。后端引擎位于纯 Python 3.10+ 标准库模块化单体（`backend/`），生产时由 `src-tauri/src/*.rs` 通过 `include_str!` 按需拼接并在隔离 UTF-8 子进程中运行。

- **原文与坐标（INV-01 / INV-02）**：文本修订创建新快照。`EvidenceAnchor` 由 `document_id`、`start_offset`、`end_offset`、`quote_hash` 定位，偏移按从零开始的 Unicode 码点计算（左闭右开）。目录、插图锚点、文内注码与语义切片均属派生数据，重建不得改变不可变原文快照。
- **证据与复核（INV-06 / INV-10 / INV-11 / INV-18）**：研究结论与主题导图均通过 `pin_evidence` 实时校验原文逐字匹配并去重同源证据；正式交付须经过独立 Evidence Engine 复核守门，取消、超时或校验失败时只交付通过校验的部分并标明缺口。
- **本地数据与凭据边界**：无账号、无云同步、无远程后台。本机加速 HTTP 服务（如 `LocalEmbedBroker`）仅监听 loopback、使用每会话随机凭据并校验 `Origin`。API Key 仅存系统凭据存储（macOS Keychain / Windows Credential Manager），绝不写入 SQLite、日志、导出或备份。书源追更遇 401/403、登录墙或验证码须明确报错并保留已下载章节，绝不绕过限制。
- **备份与追更**：工作区备份采用带格式版本与 SHA-256 校验清单的一致性 `.zip` 快照并排除系统凭据；追更追加新章且严格保留旧正文前缀时，`carry_forward_append_only_snapshot` 在单事务内无损迁移阅读进度、书签、批注、研究会话、知识账本与主题导图。

## 当前已交付核心能力总览

- **桌面工程与离线资源管线**：Tauri 2 + Vue 3 + Rust + 隔离 Python 运行时预检（`SUBTEXT_PYTHON` → 内置便携 Python → 系统 Python）、便携发行打包配置（`tauri.release.conf.json`）及自动化测试与双平台发版 CI 工作流（`.github/workflows/ci.yml`、`build-windows.yml`、`build-macos.yml`）。
- **文档导入、书封插图与书源追更**：UTF-8 TXT / Markdown / 无 DRM EPUB 导入、自动目录与自定义正则重建、EPUB 原书封面与插图提取、四体裁出版级兜底书封、Legado 3.0 书源解析/修复、自适应并发限速追更与无损继承。
- **沉浸式精读与伴读生态**：三层正文字体（系统预设 / 内置霞鹜文楷 / Rust SFNT 本机字库）、宣纸/素白/墨韵主题、四色学术语义高亮与行内批注气泡、离线中文词典（`chinese-xinhua` + 个人扩展词表）、文内注释/章回互引预览、恒高单行体裁自适应微导览、`Cmd/Ctrl + K` 全局命令面板与首次使用 8 步界面聚光灯引导（`OnboardingGuide.vue`）。
- **本地混合语义检索**：Rust `ort` 静态内嵌 `bge-small-zh-v1.5` INT8 ONNX + SQLite `FTS5` BM25F 双路 RRF 混合检索，支持可选外部向量端点与逐批构建取消。
- **多范式 Research Harness、LLM-Wiki 与史实考据**：受控只读文学研究算子、体裁与篇幅自适应策略路由（短篇直读 / 混合长窗 RAG / LLM-Wiki 复利页 / Safe-RLM 并发扫章）、上下文裁剪与压缩、可选三通道史实/原型考据（`W1..` 快照锁证）、单书多会话与最多 12 部作品联合提问、片段/划选解读与收藏导出。
- **十形态专图专画 AI 主题导图**：融入右侧「AI 研究」侧栏（`研究对话｜主题导图`），支持 10 种人类易懂形态零重叠画布、WKWebView 彩色箭头与坐标同步、主动反问澄清、双闸门质量自检（硬规则 + 独立 AI 复核员自动重绘）、点击节点直跳原文与 Markdown/Mermaid 导出。
- **多模型接入与工作区安全备份**：OpenAI 兼容端点、本机 Ollama / LM Studio、Codex CLI、WorkBuddy Lite ACP、按任务角色分工（含「伴读极速通道」）、按作品快照统计 Token 用量，以及带 SHA-256 校验的一致性 `.zip` 备份与原子回滚恢复。

## 开发命令与交付检查

```sh
npm ci
npm run prepare:lexicon && npm run prepare:model && npm run prepare:fonts
npm run desktop:dev
npm run build
npm run test:backend
cargo check --locked --manifest-path src-tauri/Cargo.toml
cargo test --locked --manifest-path src-tauri/Cargo.toml
```

- 改动 `backend/` 后必须通过 `test_bundle_hygiene.py`（检查 Rust `include_str!` 路径有效且拼接无顶层符号冲突）与全量后端单测。
- 改动 `src/` 后必须通过 `npm run build`（`vue-tsc --noEmit && vite build`）。
- 改动 `src-tauri/` 后必须通过 `cargo check --locked` 与 `cargo test --locked`。
- 交付前核对改动范围、相关文档和实际运行的验证命令，诚实报告任何未执行项或失败项。
