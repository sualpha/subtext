# Subtext 架构规范 · Architecture v1.0

冻结架构基线｜由原 PRD v1.0 的架构章节独立整理；保留原章节编号，未改变已冻结契约。

关联：[PRD v1.0](Subtext_PRD_v1.0.md) · [评测方案 v1.0](Subtext_EVAL_PLAN_v1.0.md)。本文负责架构及技术边界，产品功能范围由 PRD 定义。

## 5. 冻结架构 v1.0

### 5.1 总体结构

```text
Application  ←  ResearchDeliverable（断言引导生成 + 输出校验）
                         ↑
Research Engine ── 调用 ── Evidence Engine
  │  Scope / Snapshot       │  独立 Assessment
  │  Agenda / Lenses        │
  ├── 查询 ── Retrieval & Compute Engine
  │               │  ToolObservation / ComputationRecord
  └── RevisionProposal ──► Knowledge Engine（唯一知识提交权）
                          │  断言 / 身份 / 投影 / 依赖修订
Corpus Engine ────────────┴─ 原文快照与可重建文本索引
```

五大引擎为 Python 模块化单体中的逻辑职责，不等于五个独立服务。基础设施提供持久化、模型网关、任务状态、版本、日志、缓存、评测；不拥有文学真值决定权。引擎之间通过受控接口和类型化契约通信。

### 5.2 四大领域及五大引擎
| 领域 | 核心模型 | 职责 |
|---|---|---|
| Corpus | Work、Edition、SourceDocument、TextRange、EvidenceAnchor | 文本与版本、唯一坐标 |
| Narrative | NarrativeContext、Entity、Mention、Event、Relationship、Utterance、IdentityRevision | 小说世界及身份演变 |
| Epistemic | Proposition、Attribution、Assertion、EvidenceLink、Assessment、Provenance、Alignment、ComputationRecord | 知识表达、验证与来源 |
| Research | Scope、Snapshot、Agenda、State、Protocol、Lens、Operator、Policy、Deliverable | 研究方法、控制与交付 |

| 引擎 | 核心职责及写入权 |
|---|---|
| Corpus | 唯一原始正文快照、导入、章节/段落/切片等索引；不得覆盖旧快照。 |
| Knowledge | 候选提取、身份消歧、断言提交、修订与依赖失效、知识投影；唯一正式领域知识写入权。 |
| Retrieval & Compute | 词法、语义、结构检索、确定性文本计算；产生观测和计算记录，不修改正式知识。 |
| Evidence | 原文定位、完整性、支持、反证、接地、同源与覆盖评估、输出校验；产生正式不可变评估记录。 |
| Research | 维护动态研究状态、提出候选及修订提案、生成交付；不得伪造评估或直接修改正式知识。 |

### 5.3 三层知识空间
L1 Source Knowledge：不可变原著、译本、评点、论文、史料及其来源。L2 Narrative Knowledge：人物身份、事件、关系、话语、叙述状态等结构化知识。L3 Research Knowledge：心理、主题、修辞、社会历史、文学比较等分析知识。层次表示抽象程度，不是固定权威排名。L2/L3 共用断言、评估和溯源契约；图谱、百科、Wiki 是投影而非新事实源。

## 6. 核心领域数据契约

以下为逻辑契约，不要求一对象一表或一对象一服务；任何简化实现须满足相同语义。

| 契约 | 核心字段/规则 |
|---|---|
| SourceDocument | document_id、kind、版本/来源引用、规范化不可变正文、全文哈希、规范化版本、授权元数据；外部资料可多作品关联。 |
| EvidenceAnchor | document_id、start_offset、end_offset、quote_hash；0 起始 Unicode 码点、左闭右开。原文通过坐标读取；不得持久依赖 passage_id/scene_id/chunk_id。 |
| CitationCandidate | document_id、quote_hint、临时检索引用；允许歧义。AnchorResolver 确定性定位，失败则保留候选或经验证的大范围锚点。 |
| NarrativeContext | 版本/文本快照及叙事语境；不同版本、梦境/假设等按需要区分。 |
| DomainObject / Mention | 稳定身份、类型、上下文、生命周期；提及绑定原文锚点，身份归属是可验证断言。 |
| IdentityRevision | 合并/拆分/退役、旧新 ID、归属重分配、依据、依赖失效；拆分不自动转发全部旧知识。 |
| Proposition / Attribution | 命题内容及其归属（谁说、相信、质疑等）；支持嵌套。默认扁平，None 仅表示未显式归属。 |
| Assertion | assertion_id、revision、scope、类型化命题、归属、生命周期、溯源引用；验证状态来自正式 Assessment 投影，不另存独立真值。 |
| EvidenceLink | 断言修订版本、证据引用、支持/反驳/限定/语境、支持评估与溯源；证明力属于关系。 |
| Provenance | 输入快照、生成活动、算法/模型/Prompt 版本、实际依赖；生成依赖无环，论证关系可互驳。 |
| Alignment | 多源对应断言及证据；同一版本内身份与跨版本对应分离。 |
| ComputationRecord | 输入快照、算子/词典版本、参数、样本与排除项、结果哈希、明细可查引用；计算可复现不等于输入正确。 |
| ToolObservation | 类型化结果（原文/叙事/计算/研究）、来源及生产者；非自动认可的证据。 |
| ResearchScope / Snapshot | Scope 规定允许范围与来源策略；Snapshot 固定本次实际读取的文档及知识修订版本。 |
| AssessmentSnapshot | 固定候选断言、证据、输入快照、评估方法/策略版本、评估结论；不可篡改。 |
| RevisionProposal | 候选知识、目标修订、评估引用、相关依赖版本；提交时进行事务性有效性检查。 |
| ResearchDeliverable | 研究/评估快照、正文块、断言及证据绑定、实质性缺口、争议点、终止原因、输出评估引用。 |

### 6.1 状态与使用权限
Assertion 三轴正交：Type（structural / explicit_fact / inference / interpretation / external_opinion / comparative 等）；Verification（unverified / supported / partially_supported / contested / rejected）；Lifecycle（candidate / active / stale / superseded）。语义类型不能代替验证结果，状态由评估及提交机制维护。

| 状态 | 检索导航 | 结论使用/展示 |
|---|---|---|
| 未验证候选 | 探索模式可用 | 不得作为已确认依据；候选明确标识 |
| 已支持且有效 | 可用 | 按类型、范围及限定条件使用 |
| 部分支持/有争议 | 可用 | 仅以相应不确定性或争议形式使用 |
| 待复核/已替代 | 历史或待复核导航 | 不作为当前已确认依据；可查历史 |
| 已驳回 | 正常检索默认排除 | 仅审计或错误分析 |

ResearchPolicy 采用少量预设：exploratory 允许未验证线索参与导航；rigorous 更严格限制结论依据。两者均不将猜测提升为事实；严谨模式也允许证据充分且明确标注的文学解释。

### 6.2 关键领域约束
- 同一人物称呼在不同段落可能指不同实体；Mention 归属、别名、话语参与者均保留原文和修订记录。合并后检查语义依赖，拆分后逐项重新归属，未知保持未知。
- 言说 P、相信 P、故事中 P 成立是不同命题；不可靠叙述、反讽、转述、梦境不能自动升级成事实。
- 事件、关系、话语使用类型化领域对象及投影；正式可验证属性关联统一 Assertion，避免两份独立真值。
- 正式证据依赖原文坐标而非派生 ID；索引重建不影响引用。文本修订创建新文档，旧证据不自动迁移。

## 7. 研究与知识运行机制

### 7.1 两条合法构建流
离线：Corpus 导入 → Knowledge 提取候选 → Evidence.batch_assess → Knowledge.commit。允许未验证候选入库供导航，不得冒充正式事实；不伪造 ResearchSession。

在线：Research 建立 Scope/Snapshot/Agenda → Retrieval & Compute 返回观测 → Research 提出候选断言 → Evidence.assess 返回评估快照 → 根据缺口补检、反证或修订议程 → 锁定可用断言 → 生成并校验交付 → Application 展示。可选知识回流独立于交付完成状态：RevisionProposal → Knowledge.commit；提交时检查相关依赖的版本是否仍有效，必要时重新评估。

### 7.2 Research Engine 控制面
- Intent 定义用户目标；Protocol 是可复用议程模板，不是排他路由；Agenda 可动态添加、修改、关闭待验证子问题；Lens 定义关注点、检索扩展和反证提示；Operator 执行受控动作；Policy 控制来源、预算、验证深度与停止条件。
- 全局采用动态议程与合法状态转换，局部确定性任务可使用 DAG 并行。LLM 只能提出已注册算子及参数，程序负责校验范围、权限、执行及预算；不允许任意 SQL 或未经授权的代码执行。
- ResearchState 保存候选、观测引用、评估快照引用、议程、缺口、预算和修订提案；不拥有正式 EvidenceLink 评估写入权。覆盖审计检查问题、时间、实体、视角、反证，并允许修订研究议程。
- 终止包括证据足够、预算耗尽、继续检索无有效增量、用户取消或错误；预算覆盖工具、模型、验证及渲染。不存在固定覆盖分数即可保证完整的规则。

### 7.3 八种文学分析视角
| Lens | 分析关注 |
|---|---|
| Narrative | 叙事结构、时间、视角、情节、伏笔 |
| Psychology | 动机、欲望、心理冲突与行为变化 |
| Relationship | 人物关系、情感、利益、权力 |
| Stylistics | 用词、句式、话语、统计比较 |
| Rhetoric | 隐喻、意象、象征、反讽 |
| SocioHistorical | 制度、阶层、文化与历史语境 |
| Philosophy | 哲学、伦理、价值观与主题 |
| Criticism | 文学批评、多义解读、不同观点与反证 |

Lens 可组合，不拥有独立存储、控制流或写入权。研究算子示例：retrieve、read、query_narrative、compute、scan、resolve_entity。直接检索、多跳、全局扫描、长上下文和 RLM 为可替换策略，不要求每次问题都经过完整研究循环。

### 7.4 检索、证据与交付
- 四通道：词法（FTS/Grep/短词）、语义（向量及可选重排）、结构（实体/事件/断言）、确定性计算（统计/NLP）。任何衍生索引都不得成为原文访问的唯一入口。
- 检索单位（Chunk）、推理单位（Scene/Chapter）、证据单位（Anchor）分离；使用多粒度索引及上下文恢复。RRF、Top-K、切片长度等均为可调实验参数；复杂问题使用覆盖控制和迭代补检，不固定 Top15。
- Evidence Engine 校验四项：完整性、基础接地闭包、语义支持、同源依赖。支持路径必须最终追溯到适用原始来源或具有可追溯输入的计算；不允许循环自证。评估可保留争议与不足，不以图无环或引文真实代替语义正确性。
- 交付采用 Assertion-Guided Structured Rendering：先锁定可用断言及限定条件，再逐块生成 DeliverableBlock（block_id、content、assertion_revision_ids、evidence_link_ids、block_type）。输出校验检查事实偷渡、确定性升级、范围扩大、无支持综合；新增实质性断言必须回流评估或删除。
- 渲染重试上限由 Policy 控制，建议默认 1 次；仍失败则仅保留已有可靠断言的受控表达及必要 uncertainty 块，不降低验证标准。任何未校验的流式草稿不得作为正式答案展示。

## 8. 架构不变量（冻结合同）

| ID | 不变量及验收约束 |
|---|---|
| INV-01 | 原文不可变：修改正文产生新快照。 |
| INV-02 | 坐标唯一：正式引用仅依赖稳定原文范围。 |
| INV-03 | 范围隔离：所有查询、统计、断言具有明确 Scope。 |
| INV-04 | 跨版本隔离：通过 Alignment 对应，不盲目合并身份。 |
| INV-05 | 身份演化可追溯：拆合保留历史并重新验证归属。 |
| INV-06 | 命题归属隔离：言说、信念、叙述和命题真实性不自动互推。 |
| INV-07 | 事实解读隔离：解释不得自动升级为事实。 |
| INV-08 | 证据关系化：证明力属于具体 EvidenceLink。 |
| INV-09 | 统一溯源：L2/L3 共享验证及依赖协议。 |
| INV-10 | 基础接地闭包：禁止无基础证据的循环自证。 |
| INV-11 | 语义支持校验：可追溯和可复现不等于正确。 |
| INV-12 | 统计可复现：固定输入、算法、参数与样本口径。 |
| INV-13 | 快照一致：研究、评估与交付绑定输入版本；提交检查相关依赖。 |
| INV-14 | 单一提交权：Knowledge 管正式知识，在线离线共享提交规则。 |
| INV-15 | 派生可重建：索引、图谱、Wiki 不充当唯一事实来源。 |
| INV-16 | 检索独立：始终保留绕过衍生索引的原文访问能力。 |
| INV-17 | 研究可控：程序约束权限、状态、预算与终止。 |
| INV-18 | 输出一致：断言引导生成，禁止四类语义越界；保留实质性不确定性。 |

## 9. 技术边界与非功能需求

已确认部署形态（PRD D01–D16）：Tauri + Vue 3 + Python，macOS/Windows 独立桌面应用，全部业务数据本机保存；无产品账号、支付、云同步及公共远程维护后台。五引擎仍为 Python 模块化单体。参考实现（非冻结技术）：FastAPI + Pydantic + SQLAlchemy/Alembic；SQLite + FTS5、NumPy 或 SQLite 向量适配器；模型网关、持久化任务、pytest 评测；图谱组件可替换。Embedding、Reranker、Agent 框架、RLM、GraphRAG、长上下文均以评测决定，不写死厂商。

- 可靠性：导入、抽取与提交支持幂等、失败恢复；知识提交检查与依赖失效须保持事务一致，历史可查。无可用模型时保留原文阅读与确定性搜索能力。
- 数据安全：本机私有书库与精选来源逻辑隔离；所有工具按授权与 Scope 过滤，文档内容视为数据而非可执行指令；密钥由系统凭据设施保管，模型调用不得发送超范围或未经授权的内容。支持用户数据清理、权限撤销及按授权范围展示引文。
- 可观测性：记录 trace_id、快照、模型/Prompt/算子版本、检索与评估摘要、Token、时延、终止原因及错误分类；日志不得记录密钥、私有思维链或不必要全文。
- 性能与成本：记录 P50/P95、单次成本、缓存命中及工具调用数；简单事实与深度研究分别衡量，支持可取消、超时和预算降级。具体 SLA 由部署环境、模型与基线实测确定，不把示例数值当承诺。
- 兼容性：逻辑数据契约与物理存储分离；模型或检索后端可替换。语言、版本、文本规范化、分词和算法均版本化。

### 9.1 桌面部署约束（实现附录，不改变冻结架构）

- Tauri/Vue 为 Application；Python sidecar 或等效本地进程承载既有五引擎。通过受控 IPC 或仅绑定 loopback 的本地接口调用；若采用 HTTP，需每次启动生成会话凭据、限制 Origin/调用权限、禁止非本地监听，不将端口随机化或 CORS 当成身份校验。具体进程生命周期、接口、安全测试由 SDD 定义。应用退出应安全结束或持久化任务；重启恢复不可重复提交。
- 桌面长任务可经应用级常驻 Agent Router 调度。Tauri 以带会话凭据的 stdio 连接 Router，按任务启动隔离的 Python Worker 并保留既有业务命令。Router 写任务、建议与派生检查点。五引擎及 Knowledge 的正式提交权不变。一次性查询和 WorkBuddy Broker 使用原有路径。Router 拒绝无发送授权的模型任务。恢复时核对快照以及适用的引文坐标与哈希，模型任务须重新确认。默认启用，可通过 `SUBTEXT_ROUTER=0` 回退直连。双平台发行按 T19 验收。
- 系统用户目录存放本地业务数据，密钥进入系统 Keychain/Credential Manager；不建账号库或支付服务。无模型、断网、拒绝云端传输时保留本地已就绪能力。研究与复核按次预览并确认发送，外部向量操作标明端点与发送内容后由用户发起。模型调用遵守 Scope、最小传输、任务级调用边界及超时。外部资料不得扩大工具权限。
- 本地 Embedding 默认，云端替换显式确认；向量索引按模型、配置、规范化及文本快照隔离。精选包仍走 §7.1 Knowledge 提交及验证契约，不允许直接发布未经评估的静态知识。
- 备份使用一致性快照及格式版本清单，覆盖可重放的原始数据、知识依赖及研究资产；系统凭据排除。恢复时验证完整性与引用闭包，保留稳定 ID/坐标；冲突不静默合并或覆盖。恢复后的外部调用继续按次发起，索引可重建。安装/升级及跨平台迁移不改变 INV-01–18。
- 双平台运行时、最低系统版本、架构矩阵、签名/公证与模型分发许可属于 SDD/发行设计待落实事项。此附录约束实现，不增加领域、引擎、知识层或架构不变量。

## 11. 变更规则

冻结四大领域、五大引擎、三层知识空间、两条知识构建路径、统一认识论协议及18条不变量。物理表、技术框架、模型、索引、Prompt 和阈值不冻结。涉及架构变更应有实际证据、影响分析及经确认的最小修正方案。
