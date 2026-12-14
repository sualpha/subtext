# Subtext 开发代理指南

本文件适用于整个仓库。Subtext 使用 Tauri 2、Vue 3、Rust 和 Python 3.10+ 标准库，为 macOS 和 Windows 提供简体中文的本地文学精读与研究工作区。

## 开工前阅读

| 文档 | 查阅时机 |
| --- | --- |
| [架构规范](docs/Subtext_ARCH_v2.0.md) | 改动 Python 运行、原文坐标、检索、渐进地图、研究、数据或本地部署。 |
| [产品需求](docs/Subtext_PRD_v1.0.md) | 修改行为、界面、功能范围或发布条件。 |
| [技术评测](docs/Subtext_EVAL_PLAN_v1.0.md) | 按受影响的用户旅程、文本类型和平台选择验证。 |
| [首次使用指南](docs/GETTING_STARTED.md) | 修改界面、快捷键、引导和核心交互时同步说明。 |

## 实现约束

- **CORE-01 原文主权。** 正文修订创建新快照。引文在授权范围内逐字匹配，以原文快照 ID、从零开始的 Unicode 码点左闭右开区间及 SHA-256 定位。目录、L0 地图、索引、速写卡、书封和插图均可重建。
- **CORE-02 本地优先。** 业务数据本机 SQLite，API Key 进入 macOS Keychain 或 Windows Credential Manager。离线阅读、检索、词典、批注、书签和备份可用。本机嵌入服务仅绑定 loopback，使用会话凭据并校验 Origin。模型与外部来源操作以本轮授权为界。
- **CORE-03 语境及覆盖诚实。** 用户可辨认叙述、角色话语和作者附注。覆盖统计区分本地扫描、检索预览、精读和结论核验。依据不足时披露未读范围与疑点。作答时分别表达原文事实、人物言说、文本推断与文学解读。
- 保持左栏书库、中间单书「概览」「原文精读」「我的研究」与右侧「AI 研究」「原文搜索」。证据回跳定位原文快照，并保留会话及返回位置。
- 单书与多书研究走同一套六原语。保留真实歧义追问、十形态专图专画及导图双闸门。导图由 Research Harness 生成并沉淀到 `topic_maps`。
- Python 统一入口为 `backend/cli.py`，Rust 以隔离 UTF-8 子进程调用固定引擎键。开发态读取源码，发行态载入应用内 backend 资源。修改 IPC 时同时覆盖任务中心和直连路径。
- 保留历史数据和旧版备份兼容。原文前缀严格相同的追加追更在原有事务中继承阅读进度、批注、书签和研究资产。书源遇 401、403、登录墙或验证码时按现有失败流程处理并保留已下载章节。

## 交付检查

```sh
npm ci
npm run prepare:lexicon && npm run prepare:model && npm run prepare:fonts
npm run desktop:dev
npm run build
npm run test:workspace
npm run test:backend
cargo check --locked --manifest-path src-tauri/Cargo.toml
cargo test --locked --manifest-path src-tauri/Cargo.toml
```

- 改动 `backend/` 后运行全部后端用例，包含隔离 CLI 和原文坐标回归。
- 改动 `src/` 后运行 `npm run build`，涉及工作区任务时运行 `npm run test:workspace`。
- 改动 Rust 后运行锁定版本的检查和单测。发行验收由 `npm run desktop:build` 同步后端资源。
- 真书诊断使用 `scripts/evaluate-research.py`。脚本从只读数据库建立临时副本。送往模型的评测需要显式授权。
- 交付时说明实际运行的平台、验证命令和未完成项。
