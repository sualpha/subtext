# Subtext

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-macOS_%7C_Windows-4c566a.svg)](#下载与安装)
[![Stack](https://img.shields.io/badge/Stack-Tauri_2_%7C_Vue_3_%7C_Rust_%7C_Python-8b5a2b.svg)](#技术栈与目录结构)

面向名著、长篇小说与思想传记的**本地优先 AI 文学精读与研究桌面应用**（macOS / Windows）。

Subtext 的核心原则是**每一条文学理解都能回到指定底本的精确原文**——所有书籍、批注、词典、语义索引与研究资产默认保存在本机，AI 在受控沙箱（Research Harness）中自主翻书、逐字锚定原文 Unicode 码点坐标与 SHA-256 哈希，并经独立证据复核后交付。

## 界面预览

![Subtext 三栏沉浸精读与随行研究工作台](docs/assets/screenshot-workspace.png)

| 原文引文精准定位与一键返回原阅读位置 | 十形态专图专画 AI 主题导图全屏画布 |
| :---: | :---: |
| ![原文引文回跳与多维追问](docs/assets/screenshot-research.png) | ![十形态 AI 主题导图画布](docs/assets/screenshot-topic-map.png) |

## 核心特性

### 1. 本地书架、多格式不可变快照与单书概览
- **多格式导入与不可变底本快照**：支持导入 `UTF-8 TXT`、`Markdown` 与无 DRM `EPUB`；修订文本自动生成新快照，从根源保证历史引文与批注坐标永不漂移。
- **全部书架与三层书封体系**：提供网格 / 列表双视图书架，支持置顶常用书、按文学体裁筛选与多维检索排序；自动提取 EPUB 原书封面，支持自定义替换/还原封面，并为无封面文档生成四大体裁（叙事小说 / 思想社科 / 传记纪实 / 诗歌散文）出版级兜底书封。
- **单书「概览」与无损目录重建**：自动生成书目画像与体裁归类（可手动调整），支持用**自定义正则表达式重建章节目录**而不改变原文码点；直观展示混合语义索引状态、LLM-Wiki 编译进度以及**按作品快照独立统计的 AI Token 用量账本**。

### 2. 沉浸式精读与零打扰伴读生态
- **出版级排版与三层字体**：提供宣纸 / 素白 / 墨韵三套主题，支持系统预设字体栈、内置开源「霞鹜文楷 GB 屏幕阅读版」以及纯 Rust `SFNT` 本机字库扫描；支持版心宽度、字号与行距自由调节。
- **四色学术语义批注、书签与阅读位置栈**：划选正文一键标注「伏笔线索 / 核心论点 / 意象修辞 / 存疑待考」，点击高亮就地换色或编辑笔记；实时记忆阅读进度，支持书签管理，任意目录、注码、引文或导图跨章跳转后均可在页首一键「**返回原阅读位置**」。
- **EPUB 原书图录灯箱与文内注码寻址**：自动提取全书插图生成「图录」总览并支持无级缩放灯箱查看；自动解析文内注释角标与章回互引，单击先在气泡内预览注文，按需再跳往目标位置。
- **毫秒级离线中文词典与防剧透划词伴读**：内置 MIT 许可中文词库（14,809 汉字 / 30,895 成语 / 264,346 词语，支持繁简映射、上下文自动扩词与**导入个人 TSV/JSON 扩展词表**）；划词半透明气泡独立分设「**词典｜百科｜AI 语境**」三路能力，支持本机跨书佳句匹配跳转与结合当前阅读进度的防剧透人物/设定速查。
- **恒高单行微导览与全局命令面板**：页首提供 `CLS = 0`（流式输出绝不顶推正文）的体裁自适应启发微导览，翻页时后台静默预热紧邻下一页（变更外部模型端点时自动暂停待确认）；随时按 `⌘/Ctrl + K` 唤出命令面板跳章节（`#`）、切书（`@`）或执行排版与研究指令，初次启动自带 **8 步界面聚光灯新手引导**。

### 3. 完全离线的双路混合检索
- **精确词法检索**：支持中文一至二字短词精确检索与命中定位高亮。
- **本机混合语义检索**：Rust `ort` 静态内嵌 `bge-small-zh-v1.5` INT8 ONNX 模型 + SQLite `FTS5` BM25F 双路 RRF 融合，默认完全离线运行，亦可在设置中切换外部 OpenAI 兼容向量端点；断网或未配置任何大模型时，阅读、检索、词典、批注、书签与已有研究 **100% 可用**。

### 4. 受控自主研究引擎（Research Harness）与三通道人文考据
- **随行「AI 研究」侧栏与范围控制**：支持「**快速 / 深度**」双研究档位切换、限定**单章或全书**研究范围、单书多轮多会话管理（支持导出会话 Markdown）以及**最多 12 部作品联合对比提问**。
- **自适应多范式路由与诚实认识论边界**：按篇幅与体裁自动调度短篇直读、混合长窗 RAG、LLM-Wiki 复利知识与受控 Safe-RLM 并发逐章精读；遇问题歧义先 `ask_user` 反问澄清，每条核心论据经 `pin_evidence` 逐字坐标与哈希锁定并交独立 Evidence Engine 复核守门；严格区分**原著事实、人物言说、文本推断与主题解读**，绝不将“未检索到”伪装成“原文不存在”，并在每轮回答后生成跟进追问建议。
- **三通道「史实/原型」人文考据联邦检索**：点亮「史实/原型」即可在研究时联动核查历史背景、典故出处与现实人物原型，所有外部材料均以 `W1..` 抓取快照哈希锁证并按权威度分层，绝不混充原著正文坐标：
  - **免 Key 文史与百科专库**：CBDB 哈佛·北大历代人物传记资料库、中文维基百科、中文维基文库、百度百科；
  - **免 Key 开放学术图谱**：OpenAlex 人文学术论文检索（自动还原论文摘要）；
  - **可选增强检索接入**：支持配置博查 Bocha、Tavily、Exa 或自建 SearXNG 实例。

### 5. 面向人的十形态 AI 主题导图（专图专画）
- **10 种人类易懂形态专图专画**：在研究栏点亮「画导图」即可边读边画，支持**树状思维导图、辐射发散、垂直层级世系、线状时间轴、因果流程、鱼骨根因、环状闭环、金字塔递进、面状板块矩阵、网状关联** 10 种形态，由 AI 针对问题择一专门构图。
- **双闸门质量自检**：同时经过**工具实时硬规则自检**与**独立 AI 复核员自检自动重绘**（拦截模糊代词、缺关系词、孤立空节点与无依据节点），每个节点均标注认识论类型与引文数量徽标。
- **交互式画布与多格式导出**：支持对话内嵌预览、一键固定至「导图」页签、针对现有导图继续对话「调整/重画」、子树折叠/展开、滚轮平移与无级缩放、全屏大图浏览、点击节点看解析并直跳原文，支持一键导出**高清 PNG 图片、矢量 SVG 以及含 Mermaid 的 Markdown**。

### 6. 「我的研究」复利知识沉淀与片段精读
- **复利型 LLM-Wiki 笔记本**：支持在后台按章节**断点增量预编译**全书知识页（随时暂停/续编，已编章节自动跳过不重复消耗 Token），支持按页面类型检索筛选，并可一键导出整书 Markdown 复利笔记或专题卡片。
- **选段精读、收藏重验与脱敏反馈**：划选任意正文段落可发起独立片段精读并收藏沉淀，后续更换模型后支持一键重新复核（Recheck）与单篇 Markdown 导出；内置研究质量反馈导出默认剥离私有正文与密钥。
- **全书批注/书签汇总与离线知识包校验**：在「我的研究」集中检索、跳转与导出全书四色批注及书签；内置离线精选知识包校验工具，严格核验原文快照、锚点、断言版本与溯源闭包。

### 7. 五角色模型分工、书源自动修复追更与本地安全边界
- **无账号、无云同步、凭据强隔离**：全部业务数据保存在本机 SQLite 书库；支持接入 OpenAI 兼容接口、本机 Ollama / LM Studio、Codex CLI 与 WorkBuddy CLI；API Key 仅存入系统凭据库（macOS Keychain / Windows Credential Manager），绝不落入数据库、日志、导出或备份。
- **五类任务角色精细化分工**：可为 **① 伴读极速通道（导览/划词语境） ② 文学研究与主题导图 ③ 结构化抽取 ④ 独立证据复核 ⑤ RLM 扫章与 Wiki 预编译子智能体** 分别指定最合适的模型与推理强度（Effort），兼顾秒级响应与深度推理。
- **常驻任务中心与断点安全恢复**：左下角「任务中心」统一管理多书并行的研究、跨书对比、导图、Wiki 编译、语义索引与书源同步任务，支持后台运行、暂停取消及应用重启后的快照校验恢复。
- **通用书源本地/AI 修复与无损追更**：支持用户自行导入 Legado 3.0 格式书源 JSON 或订阅链接，内置本机格式修复与可选 AI 选择器转换（**导入与修复全程不探测目标站点**）；下载支持自适应并发限速，遇 401/403、登录墙或验证码诚实报错并保留已下章节；连载追更若严格保留旧正文前缀，单事务无损继承阅读进度、书签、批注、研究会话、知识账本与主题导图。
- **一致性工作区备份与跨机迁移**：导出带格式版本与 SHA-256 校验清单的 `.zip` 快照（自动排除系统凭据），恢复前执行完整性与引用闭包校验，冲突或异常原子回滚，支持 macOS ↔ Windows 双向无损迁移。

## 下载与安装

前往 [GitHub Releases](https://github.com/sualpha/subtext/releases) 下载对应平台的安装包：

- **Windows（x64）**：下载 `Subtext_*_x64-setup.exe` 双击安装即可（已内置便携 Python、离线词典、本地向量模型与阅读字体）。
- **macOS（Apple Silicon / Intel）**：下载 `.dmg` 拖入 `Applications`。若首次打开提示“无法验证开发者”或“已损坏”，可在终端执行以下命令放行未公证的社区构建包：
  ```sh
  xattr -cr /Applications/Subtext.app
  ```

## 文档导航

- **新用户上手**：[首次使用指南（Getting Started）](docs/GETTING_STARTED.md)
- **参与开发与架构规范**：[贡献指南（CONTRIBUTING）](CONTRIBUTING.md) · [后端模块说明](backend/README.md) · [开发代理与维护指南](AGENTS.md)
- **设计与验收基线**：
  - [产品需求 PRD](docs/Subtext_PRD_v1.0.md)
  - [架构设计与不变量 ARCH](docs/Subtext_ARCH_v1.0.md)
  - [技术评测方案 EVAL PLAN](docs/Subtext_EVAL_PLAN_v1.0.md)

## 技术栈与目录结构

```text
Subtext/
├── src/                  # Vue 3 + TypeScript + Vite 前端界面、书架/精读工作台与十形态导图画布
├── src-tauri/            # Tauri 2 + Rust 桌面壳、本机词典/SFNT 字库/ONNX 向量服务与 IPC
├── backend/              # 纯 Python 3.10+ 标准库模块化单体研究引擎（生产时由 Rust 内嵌）
│   ├── core/             # 进程引导、常驻任务路由、模型凭据、WorkBuddy 代理、备份与导出
│   ├── library/          # 不可变原文快照、书目画像、封面/插图、注码寻址、书源修复与混合语义索引
│   ├── knowledge/        # 认识论存储与提交闸门、DISCERN 防剧透投影、LLM-Wiki 与离线精选包校验
│   ├── research/         # Research Harness、混合长窗 RAG、RLM、主题导图、三通道史实考据与伴读工具
│   └── tests/            # 全量单元测试与不变量验收套件（T01–T24）
├── scripts/              # 便携 Python、BGE 向量模型、中文词典、霞鹜文楷字体准备与跨平台测试脚本
└── docs/                 # 首次使用指南、真实界面预览图与 PRD / ARCH / EVAL 基线文档
```

## 本地开发与构建

### 环境要求

- Node.js 22.12+
- Rust 工具链（`cargo` / `rustc`）及目标平台 Tauri 2 构建依赖
- Python 3.10+

### 快速启动

```sh
# 1. 安装前端依赖
npm ci

# 2. 准备离线内置资源（首次运行一次即可）
npm run prepare:lexicon
npm run prepare:model
npm run prepare:fonts

# 3. 启动本地桌面开发窗口
npm run desktop:dev
```

> 调试时可通过 `SUBTEXT_DATA_DIR` 指定隔离书库目录，通过 `SUBTEXT_PYTHON` 指定 Python 解释器路径。

### 测试与检查

```sh
# 前端类型检查与生产构建
npm run build

# Python 后端全量单测（macOS / Linux / Windows 通用）
npm run test:backend

# Rust 编译与单元测试
cargo check --locked --manifest-path src-tauri/Cargo.toml
cargo test --locked --manifest-path src-tauri/Cargo.toml
```

### 独立发行打包

将目标平台与架构的便携 Python 3.10+ 放入 `src-tauri/resources/python/` 后执行：

```sh
npm run check:runtime
npm run desktop:build
```

## 合规说明与免责声明

Subtext 是一款本地优先的文学阅读与研究工具，**不提供、不内置、也不托管任何受版权保护的书籍内容或第三方盗版书源站点**。请仅导入或订阅你拥有合法访问权限及版权许可的公版文献与个人藏书，切勿将本工具用于绕过网站访问控制或侵犯著作权的行为。

## 开源许可与第三方致谢

本项目源代码基于 [Apache License 2.0](LICENSE) 开源。独立发行包在构建阶段按需打包以下遵循各自开源许可的优秀第三方资源，谨致谢忱：

- [pwxcoo/chinese-xinhua](https://github.com/pwxcoo/chinese-xinhua)（中文汉字、词语与成语词库）— **MIT License**
- [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) / [Xenova/bge-small-zh-v1.5](https://huggingface.co/Xenova/bge-small-zh-v1.5)（本地中文语义向量模型）— **MIT License**
- [LXGW WenKai GB Screen / 霞鹜文楷 GB 屏幕阅读版](https://github.com/lxgw/LxgwWenkaiGB) — **SIL Open Font License 1.1**
- [Python](https://www.python.org/)（发行安装包内嵌标准库运行时）— **PSF License Version 2**
