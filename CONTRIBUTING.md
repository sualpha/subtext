# Contributing to Subtext

感谢你对 Subtext 的兴趣！本文说明仓库结构、核心工程约束与提交流程，帮助你快速上手参与开发。

## 开发环境准备

- **Node.js** 22.12+
- **Rust** stable 工具链与目标平台的 Tauri 2 构建依赖
- **Python** 3.10+

```sh
npm ci
npm run prepare:lexicon
npm run prepare:model
npm run prepare:fonts
npm run desktop:dev
```

## 代码分层与协作方式

| 层级 | 目录 | 说明 |
| --- | --- | --- |
| 前端界面 | `src/` | Vue 3 + TypeScript + Vite，严格使用 `styles.css` 语义变量兼容宣纸/素白/墨韵三套主题 |
| 桌面壳与加速 | `src-tauri/src/` | Tauri 2 IPC、`rusqlite` 只读快路径、离线词典、SFNT 本机字库扫描与 `ort` 本地向量服务 |
| 本地研究引擎 | `backend/` | **纯 Python 3.10+ 标准库**（禁止引入第三方运行时依赖），通过 [统一入口](backend/cli.py) 在隔离子进程运行，发行版携带 Python 模块 |

### 修改工作区任务和桌面命令

- Vue 的 `App.vue` 负责组装工作区。`src/composables/` 中的 `useBookSync` 和 `useWikiCompile` 分别维护追更和预编译状态，复用 `useJobPolling`。任务结束时清空任务编号即可停止轮询。工作区退出会丢弃迟到的状态响应。
- Rust 的 `main.rs` 注册命令和应用状态。书库命令在 `library.rs`，数据库路径和封面、插图共用的只读连接在 `storage.rs`，Markdown 保存对话框在 `exports.rs`。
- `python.rs` 负责解释器选择和隔离进程，`python/protocol.rs` 处理通用响应与进度。后台任务由 `task_bridge.rs` 选择路由或直连，`task_bridge/worker.rs` 管理请求写入和进程回收。单书研究的追问、轨迹与证据交付仍由专用处理逻辑负责。
- 新增桌面命令时同步检查 Python CLI 的引擎键和 Rust 调用。隔离进程回归覆盖 UTF-8、协议和任务生命周期。

## 核心架构红线（不可破坏）

改动前请阅读 [ARCH v2.0](docs/Subtext_ARCH_v2.0.md)。正文修订创建新快照，引用通过 Unicode 码点坐标与 SHA-256 校验。业务数据与系统凭据保持本地管理。研究过程披露授权范围、实际精读覆盖和语境。

## 提交 PR 前的检查清单

```sh
# 1. 前端类型检查、生产构建与工作区任务测试
npm run build
npm run test:workspace

# 2. 全量 Python 后端单元测试（含隔离 CLI、原文坐标与范围检查）
npm run test:backend

# 3. Rust 编译与单元测试
cargo check --locked --manifest-path src-tauri/Cargo.toml
cargo test --locked --manifest-path src-tauri/Cargo.toml
```

请确保上述检查全部通过，并在 PR 描述中简要说明改动范围、验证方式及是否涉及架构或数据迁移。
