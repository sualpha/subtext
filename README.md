<div align="center">
  <img src="public/app-icon.png" alt="Subtext Logo" width="84" height="84" />

  <h1>Subtext</h1>

  <p><strong>数据全在本地 · 免费 AI 精准析书 · 浏览器 / iOS 一个链接远程伴读 · Legado 追更 & 10 种导图助读</strong></p>

  <p>
    把你的电脑变成<strong>零月租的私人书库与 AI 伴读主机</strong>（支持 macOS 与 Windows）：<br />
    书籍与笔记 100% 存在本机，直接用本地免费 AI 翻遍全书精准分析（每句话都能点回原书核对）；<br />
    支持 <strong>Legado 书源</strong>追更连载、<strong>10 种思维导图</strong>消化复杂内容，任意浏览器或 iOS 打开链接即可远程共享进度与免费 AI。
  </p>

  <p>
    <a href="https://github.com/sualpha/subtext/releases"><img src="https://img.shields.io/badge/下载安装包-macOS_%7C_Windows-2e6f5e?style=flat-square" alt="Download" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-4c566a?style=flat-square" alt="License" /></a>
    <img src="https://img.shields.io/badge/Data-100%25_Local_SQLite-5e81ac?style=flat-square" alt="100% Local" />
  </p>

  <p>
    <a href="#四大核心亮点">四大核心亮点</a> ·
    <a href="#怎么安装与开始使用">下载与 3 分钟上手</a> ·
    <a href="docs/IOS_COMPANION.md">手机远程伴读配置</a> ·
    <a href="docs/GETTING_STARTED.md">详细图文指南</a>
  </p>
</div>

![Subtext 本地书库与 AI 伴读主界面](docs/assets/screenshot-workspace.png)

---

## 四大核心亮点

### 1. 资料 100% 存本地，用免费 AI 也能精准读透整本书
- **书库与隐私完全归你**：所有电子书、阅读进度、批注与聊天记录全部存在你自己的电脑里（本地 SQLite + 本机离线向量索引），断网也能流畅看书、查词典、按意思模糊搜全书段落。
- **零 Token 成本直接用**：支持直接接入本机免费运行的 **Ollama / LM Studio**，也能一键复用电脑上已登录的 **WorkBuddy CLI / Codex CLI**（同时兼容任意 OpenAI 接口），不用额外花钱买高价 API。
- **翻全书考据，绝不瞎编原句**：AI 会自己查目录、跨章精读（最高支持 80 万字并发扫章），清楚区分「书中明写的事实」与「推断解读」；每条结论都带逐字核验的角标，**点一下直跳书中原句高亮，看完一键返回原阅读位置**。

### 2. 电脑当私人主机，任意浏览器与 iOS 打开链接就能共享免费 AI 与进度
- **三种零门槛跨屏连接**：开启桌面端（macOS / Windows）内置的「个人伴读网关」，支持 **局域网直连**（同 Wi-Fi 扫码秒连）、**云端一键伴读**（免注册免买域名，自动按需下载官方 `cloudflared` 领取专属固定 HTTPS 链接）以及 **自定义域名**（配合你自己的 Cloudflare Tunnel / Tailscale / Caddy / frp），私人藏书始终留在你自己的电脑里。
- **随时随地白嫖家里电脑的 AI**：在任意电脑、平板浏览器或 iOS Safari 打开你的专属链接（iOS 可添加到主屏幕像原生 App 一样启动），扫码或输入 6 位配对码后，就能**直接读电脑书库里的书、双向同步阅读进度与批注，还能远程调用家里电脑的免费 AI 提问和看导图**；断网时仍可继续阅读已缓存章节。
- **为触屏精调的手机精读体验**：轻点屏幕同步呼出/收起顶部阅读工具栏与底部「书库 · 精读 · AI 研究」三栏导航，支持左右滑动切段并自动记忆上次阅读位置，长按正文可呼出专属划词高亮与离线查词/批注/复制操作条。

<div align="center">
  <img src="docs/assets/screenshot-mobile-companion.jpg" alt="Subtext 手机端远程伴读界面" width="300" />
  <br />
  <sub>手机端远程伴读界面：轻点显隐上下工具栏、离线缓存续读、随时切换书库与 AI 研究</sub>
</div>

### 3. 兼容 Legado（阅读 3.0）书源，追更连载不丢任何记录
- **导源、搜书、后台下载一气呵成**：粘贴 Legado 书源订阅链接或 JSON 即可导入（遇到格式瑕疵或规则不兼容还能自动修复），在软件内直接搜书并后台限速断点续传。
- **无损追更黑科技**：在追更列表中随时拉取连载新章节；更新入库后，你之前的**阅读进度、书签、划线与批注、AI 对话记录和思维导图全部 100% 自动保留**。

### 4. 10 种专图思维导图，帮你真正消化一本书
- **按内容挑最合适的图来画**：点亮「画导图」，遇到多义问题 AI 会先反问确认方向，再从 **树状导图、层级家谱图、人物关系网、时间轴、因果流程图、鱼骨原因图、辐射发散图、循环闭环图、金字塔层次图、板块矩阵图** 这 **10 种图形**中选出最合适的一种自动绘制，把盘根错节的人物与逻辑梳理得明明白白。
- **能点回原文，也能随口改图**：点击图上任意节点即可查看详解并直跳书中原句；觉得哪里不够细，用大白话吩咐 AI「调整/重画」即可，支持导出高清 `PNG`、`SVG` 或 `Markdown`。

| 点击引用直跳书中原句高亮，读完一键返回原位置 | 10 种思维导图帮你消化全书，点击节点直达原文 |
| :---: | :---: |
| ![原文定位与返回原阅读位置](docs/assets/screenshot-research.png) | ![思维导图全屏画布](docs/assets/screenshot-topic-map.png) |

---

## 为什么不直接把书扔给网页版 AI？

| 常见痛点 | 把书传给通用网页 AI | 用 Subtext 本地伴读 |
| :--- | :--- | :--- |
| **隐私与费用** | 私人藏书全传云端，长文本还要开会员充额度 | **资料全在本机**，直接白嫖本地免费 AI，手机也能远程共享 |
| **几十万字长篇** | 上下文容易截断，后半本书细节经常被漏掉 | **自主翻目录 + 最高 80 万字并发扫章**，全书线索前后印证 |
| **引文靠不靠谱** | 经常张冠李戴、自己编造“书中原话” | **逐字坐标核验**，点角标 `E1` 直跳正文原句，没写绝不硬编 |
| **追更与消化** | 连载更新要重新上传，输出一长串文字看不进去 | **Legado 追更无损保留笔记** + **10 种思维导图**直观拆解全书 |

---

## 更多顺手细节

除了上面四件事，日常看书该有的顺手体验也都配齐了：

- **常见格式直读 & 原书插图**：直接导入 `EPUB`（无加密）、`TXT`、`Markdown`，自动识别目录与封面，EPUB 注释角标弹窗即看、正文原书插图支持点击无级缩放浏览。
- **护眼排版 & 双击专注**：内置开源「霞鹜文楷」与宣纸、素白、羊皮、竹青、夜青、墨韵 6 套主题，支持滚动 / 单页 / 双页书本模式；双击留白一键收起两侧边栏沉浸阅读。
- **划词即查 & 五色划线批注**：选中字词秒查**离线新华词典/成语**、**免 Key 百科**、**防剧透人物设定**或 **AI 语境潜台词**；支持**高亮 / 直线 / 波浪线**三种样式与五色一键标注及批注。
- **多书联读 & 史实考据**：支持同时勾选最多 12 本书横向对比，或开启「史实」联动 CBDB 历代人物库、维基与开放论文对照真实历史背景。
- **一键打包搬家**：可将所有书籍、进度、批注、对话和导图一键导出为 `.zip` 备份包，macOS 与 Windows 换机直接无损恢复。

---

## 怎么安装与开始使用

### 第一步：下载安装
前往 **[GitHub Releases](https://github.com/sualpha/subtext/releases)** 下载对应系统的独立安装包（内置所需运行环境，无需自己装 Python）：

- **Windows**：下载 `Subtext_*_x64-setup.exe`，双击安装即可打开。
- **macOS**：下载 `.dmg` 安装包，将 `Subtext` 拖入「应用程序（Applications）」。
  > 若 macOS 首次打开提示“无法验证开发者”或“已损坏”，打开「终端」运行下面一行命令即可正常启动：
  > ```sh
  > xattr -cr /Applications/Subtext.app
  > ```

### 第二步：3 分钟跑通全流程
首次启动会自动弹出 **8 步高亮指引**（随时可点左下角 `?` 重新查看）：

1. **导书或配书源追更**：点左上角「**导入文档**」导入本地 `EPUB / TXT / Markdown`，或点旁边指南针图标导入 **Legado 书源**搜书追更。
2. **接入免费 AI（可选）**：点左下角齿轮（「AI 引擎」），直接选用电脑上的 **WorkBuddy CLI / Codex CLI**、填入本机 **Ollama / LM Studio** 地址，或配置任意 OpenAI 兼容 API（支持给快查与深读分配不同快慢模型）。
3. **提问与画 10 种导图**：在右侧提问，或点亮下方「**画导图**」让 AI 帮你梳理人物家谱、时间轴与因果脉络。
4. **配置手机远程伴读（可选）**：点书库左下角手机图标开启「个人伴读网关」，可直接选「**局域网直连**」同 Wi-Fi 扫码秒连，或选「**云端一键伴读**」免注册一键获取固定 HTTPS 链接，也支持在「**自定义域名**」中接入自有域名反代。详见 [连接与云端配置](docs/IOS_COMPANION.md) 与 [配对说明](docs/IOS_COMPANION_PAIRING.md)。

> 完整图文教程请见：[首次使用指南](docs/GETTING_STARTED.md)

### 常用快捷键

| 快捷键 | 作用 |
| --- | --- |
| `⌘ / Ctrl + K` | 打开全局命令面板（输入 `#` 跳章节、`@` 换书、`>` 快速改主题与排版） |
| `⌘ / Ctrl + D` | 选中正文后，直接查离线中文词典 |
| `⌘ / Ctrl + Shift + D` | 选中正文后，查防剧透人物设定与百科 |
| `←` / `→` | 上一页 / 下一页翻页 |
| 双击顶栏或正文两侧留白 | 一键收起 / 展开左右侧栏（沉浸专注模式） |
| `Esc` | 关闭当前弹窗、气泡或退出导图全屏 |

---

<details>
<summary><strong>开发者：从源码运行与技术架构</strong></summary>

Subtext 基于 `Tauri 2 + Vue 3 + Rust (ort 本地 ONNX 向量 / rusqlite 快路径 / axum 伴读网关) + Python 3.10+（零第三方依赖纯标准库 Research Harness）` 构建。欢迎查阅 [贡献指南（CONTRIBUTING.md）](CONTRIBUTING.md)。

```sh
# 1. 安装前端依赖（需 Node.js 22.12+、Rust 工具链、Python 3.10+）
npm ci

# 2. 首次准备离线词典、本地向量模型与阅读字体
npm run prepare:lexicon
npm run prepare:model
npm run prepare:fonts

# 3. 启动本地桌面开发窗口
npm run desktop:dev
```

运行构建与测试：

```sh
npm run build
npm run test:workspace
npm run test:backend
cargo check --locked --manifest-path src-tauri/Cargo.toml
cargo test --locked --manifest-path src-tauri/Cargo.toml
```

工程文档：[后端说明](backend/README.md) · [产品需求 PRD](docs/Subtext_PRD_v1.0.md) · [架构规范 ARCH](docs/Subtext_ARCH_v2.0.md) · [评测方案 EVAL](docs/Subtext_EVAL_PLAN_v1.0.md)

</details>

---

## 免责声明与开源许可

- **免责声明**：Subtext 是一款本地阅读与辅助分析工具，**不提供、不内置、也不托管任何受版权保护的书籍内容或第三方盗版书源**。请仅导入或订阅你拥有合法访问权限的公版文献与个人藏书。
- **开源许可**：本项目基于 [Apache License 2.0](LICENSE) 协议开源。内置第三方开源资源遵循各自许可：[chinese-xinhua](https://github.com/pwxcoo/chinese-xinhua)（MIT）、[bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5)（MIT）、[霞鹜文楷 GB 屏幕阅读版](https://github.com/lxgw/LxgwWenkaiGB)（SIL OFL 1.1）、[Python](https://www.python.org/)（PSF-2.0）。
