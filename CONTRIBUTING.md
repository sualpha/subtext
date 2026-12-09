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
| 本地研究引擎 | `backend/` | **纯 Python 3.10+ 标准库**（禁止引入第三方运行时依赖），生产时由 `src-tauri/src/*.rs` 通过 `include_str!` 按需拼接执行 |

> 注意：`src-tauri/src/*.rs` 通过 `concat!(include_str!(...))` 拼接多个 Python 模块运行，修改 `backend/` 后务必运行 `backend/tests/test_bundle_hygiene.py` 确保无顶层符号冲突、且每个 `include_str!` 路径真实存在。

## 核心架构红线（不可破坏）

改动前请先阅读 [docs/Subtext_ARCH_v1.0.md](docs/Subtext_ARCH_v1.0.md) 中的 `INV-01`–`INV-18`，重点遵守：

1. **原文不可变与精确坐标（INV-01 / INV-02）**：不得原地修改已导入原文快照；一切引文锚点严格使用从 0 开始的 Unicode 码点偏移 `[start_offset, end_offset)` 与 `quote_hash` 校验。
2. **证据可溯源与独立复核（INV-06 / INV-10 / INV-18）**：AI 生成的研究结论与主题导图引文必须回落到可校验的原文锚点，禁止编造坐标或跳过复核闸门。
3. **本地优先与凭据隔离**：不引入账号体系、云同步或静默数据上传；API Key 只能写入系统凭据存储，严禁落入 SQLite、日志、导出或备份文件。
4. **访问控制边界**：书源/外部抓取遇登录墙、HTTP 401/403 或验证码时必须诚实报错并保留已下内容，不得绕过访问限制。

## 提交 PR 前的检查清单

```sh
# 1. 前端类型检查与生产构建
npm run build

# 2. 全量 Python 后端单元测试（含拼接卫生与架构不变量检查）
npm run test:backend

# 3. Rust 编译与单元测试
cargo check --locked --manifest-path src-tauri/Cargo.toml
cargo test --locked --manifest-path src-tauri/Cargo.toml
```

请确保上述检查全部通过，并在 PR 描述中简要说明改动范围、验证方式及是否涉及架构或数据迁移。
