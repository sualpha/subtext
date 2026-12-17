<div align="center">
  <img src="public/app-icon.png" alt="" width="56" height="56" />
  <h1>Subtext</h1>
  <p><strong>边读边问，点一下 AI 引用就回到原文。</strong><br />
    开源本地阅读器 · 离线搜索 · 10 种导图 · 手机续读</p>
  <p>
    <a href="https://github.com/sualpha/subtext/releases"><strong>下载 macOS / Windows 版</strong></a> ·
    <a href="docs/GETTING_STARTED.md">首次使用</a> ·
    <a href="docs/IOS_COMPANION_PAIRING.md">连接手机</a>
  </p>
</div>

![Subtext 24 秒演示，点击 AI 引用回到原文，划线标记，生成对照导图，再用手机接着读。](docs/assets/subtext-demo.webp)

<div align="center">
  <a href="docs/assets/subtext-demo.mp4?raw=true">下载 24 秒有声版（1080p MP4）</a><br />
  <sub>鲁迅<a href="https://zh.wikisource.org/zh-hans/孔乙己">《孔乙己》</a> · 问答、导图和同步进度均为示例</sub>
</div>

## 读长篇、做笔记、追连载

| 你想做什么 | 在 Subtext 里怎么做 |
| --- | --- |
| 只想聊刚读完的那一章 | 在有目录的书里选「限章」，指定要查的章节。人物太多时，画一张家谱或关系网，点开节点看出处。 |
| 只记得情节，忘了原话 | 用本机语义检索找相近段落，再切到精确搜索核对用词。阅读、查词、划线和批注都能离线用。 |
| 对照几本书里的同一个问题 | 打开「多书」，最多选 12 本一起问。需要查历史人物、典故或原型时，再打开「史实」。 |
| 带走读书笔记 | 导图可导出 PNG、SVG 或 Markdown。换电脑时，用 ZIP 备份迁移书库、进度、批注、对话和导图。 |
| 追连载，保留旧笔记 | 导入兼容的 Legado 书源。新章节只在末尾追加、旧正文逐字不变时，进度、书签、批注和研究记录会接着用。 |
| 在手机上接着读 | 在电脑打开「个人伴读网关」，用手机浏览器配对。电脑运行 Subtext 时可同步进度、批注和使用电脑上的 AI。iPhone 可把 HTTPS 页面添加到主屏幕。 |

## 开始使用

从 [GitHub Releases 下载安装包](https://github.com/sualpha/subtext/releases)。Apple 芯片的 Mac 打开 `.dmg`，将 Subtext 拖入「应用程序」。Windows x64 运行 `*-setup.exe`。安装包自带运行环境。

1. 点左上角「导入文档」，打开无 DRM 的 EPUB、UTF-8 TXT 或 Markdown。双击顶栏或正文两侧留白可收起两侧栏，专心阅读。
2. 想用 AI 时，打开左下角「AI 引擎」。可接入本机 Ollama、LM Studio，使用已登录的 Codex CLI、WorkBuddy CLI，或配置 OpenAI 兼容接口。
3. 打开右侧「对话」，试着问 **“这个人物第一次和最后一次出场有什么不同？请分别引用原文。”** 想换种读法，按 `⌘ / Ctrl + K` 跳章节、换书或改主题。

**书库和笔记保存在这台电脑上。** 基础阅读无需配置 AI。使用远程模型时，问题和相关原文片段会发给所选服务，费用取决于服务商。希望原文留在本机，可使用本机模型和本机索引，关闭外部考据。

[阅读排版与快捷键](docs/GETTING_STARTED.md) · [手机配对](docs/IOS_COMPANION_PAIRING.md) · [局域网、云端伴读与自定义域名](docs/IOS_COMPANION.md)

<details>
<summary><strong>开发者指南与源码运行</strong></summary>

Subtext 使用 Tauri 2、Vue 3、Rust 和 Python 标准库。请先安装 Node.js 22.12+、Rust 工具链和 Python 3.10+，并准备 Tauri 桌面开发环境。

```sh
npm ci
npm run prepare:lexicon
npm run prepare:model
npm run prepare:fonts
npm run desktop:dev
```

构建和测试

```sh
npm run build
npm run test:workspace
npm run test:backend
cargo check --locked --manifest-path src-tauri/Cargo.toml
cargo test --locked --manifest-path src-tauri/Cargo.toml
```

[贡献指南](CONTRIBUTING.md) · [后端说明](backend/README.md) · [产品需求](docs/Subtext_PRD_v1.0.md) · [架构规范](docs/Subtext_ARCH_v2.0.md) · [评测方案](docs/Subtext_EVAL_PLAN_v1.0.md)

</details>

## 版权与许可

请仅导入或订阅有权使用的内容。Subtext 不附带受版权保护的书籍或第三方盗版书源。

本项目以 [Apache License 2.0](LICENSE) 开源。第三方资源遵循各自的许可，包括 [chinese-xinhua](https://github.com/pwxcoo/chinese-xinhua)（MIT）、[bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5)（MIT）、[霞鹜文楷 GB 屏幕阅读版](https://github.com/lxgw/LxgwWenkaiGB)（SIL OFL 1.1）和 [Python](https://www.python.org/)（PSF-2.0）。
