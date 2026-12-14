"""可组合的研究方法、受控计划与本轮证据缺口。计划仅用于导航。"""
from dataclasses import dataclass, field

from engine_settings import structured_schema


# The catalogue is cheap to send. Only selected methods contribute detailed instructions.
RESEARCH_METHODS = {
    "lookup": ("事实定位", "核对姓名、称谓和版本。首次出现须检查更早范围，区分首次提及与实际登场。"),
    "close_reading": ("上下文精读", "恢复上下文和说话人，核对反讽、转述、叙述距离与用词。"),
    "longitudinal": ("纵向追踪", "按阶段寻找可比观测，用 scan_timeline 寻找短暂反常与回归。区分叙述顺序、事件时间、番外和追忆。"),
    "comparison": ("对照研究", "按同一问题和语境分别取证，比较相同与不同。多书分别锁证，不把不同版本合成同一事实。"),
    "causality": ("因果考察", "核查前情、事件、作用机制和远期表现，排查替代原因。单凭先后、人物自述不能确认因果。"),
    "argument": ("概念与论证", "追踪定义、前提、推导、反驳与修正。区分作者主张、论敌观点和假设。"),
    "motif": ("意象与主题", "扩展意象的具体变体，按分布回读不同语境。字面频率不能证明象征意义。"),
    "narrative": ("叙事与视角", "辨别回忆、预叙、梦境、叙述者与人物知识边界，分别记录叙述与故事时序。"),
    "psychology": ("人物与动机", "对照可选行动、实际选择、代价和压力，区分自述、心理推断及稳定性格。"),
    "statistics": ("文本统计", "调用 scan_timeline，说明范围、词形和计数口径，回读样本，区分词频与事件次数。"),
    "exhaustive": ("逐段排查", "按目录分段记录已查与未查范围，必要时 map_chapters。抽样或关键词命中不能证明穷尽。"),
    "counterevidence": ("反证检查", "主动寻找相反行动、早期先例和后期例外。用证据限定结论，未命中不等于不存在。"),
    "historical": ("背景与史料", "区分作品叙述和史实，只用获准的资料通路，单独标注出处及缺口。"),
}
_AGENDA_ROUTES = {
    "direct_full": "全文直读", "hybrid_rag": "混合长窗 RAG", "llm_wiki": "LLM-Wiki 概念深挖",
    "safe_rlm": "RLM 分章扫描",
}
_AGENDA_STRING = {"type": "string"}
_AGENDA_LIST = {"type": "array", "items": _AGENDA_STRING}
_AGENDA_METHODS = {"type": "array", "items": {"type": "string", "enum": list(RESEARCH_METHODS)}}
AGENDA_SCHEMA = structured_schema({
    "strategy": {"type": "string", "enum": list(_AGENDA_ROUTES)},
    "methods": _AGENDA_METHODS,
    "questions": {"type": "array", "items": structured_schema({
        "question": _AGENDA_STRING, "evidence_needed": _AGENDA_STRING,
    })},
})
AGENDA_UPDATE_SCHEMA = structured_schema({
    "methods": _AGENDA_METHODS, "open_questions": _AGENDA_LIST,
    "links": {"type": "array", "items": structured_schema({
        "question_id": _AGENDA_STRING, "evidence_ids": _AGENDA_LIST,
    })},
})


def _agenda_text(value, length=100):
    return " ".join(value.split())[:length] if isinstance(value, str) else ""


def _agenda_items(value, limit=5):
    return value[:limit] if isinstance(value, list) else []


@dataclass
class ResearchAgenda:
    goal: str
    methods: list = field(default_factory=list)
    questions: list = field(default_factory=list)
    gaps: list = field(default_factory=list)
    source: str = "default"
    stalled: int = 0
    routes: list = field(default_factory=list)
    strategy: dict = field(default_factory=dict)
    rejected: set = field(default_factory=set)
    leads: dict = field(default_factory=dict)
    reversals: dict = field(default_factory=dict)
    counter_checked: set = field(default_factory=set)

    def add(self, question, need=""):
        question = _agenda_text(question, 140)
        if question and len(self.questions) < 10 and not any(q["question"] == question for q in self.questions):
            self.questions.append({"id": f"Q{len(self.questions)+1}", "question": question,
                                   "evidence_needed": _agenda_text(need), "evidence_ids": []})


    def plan(self, runtime, args):
        choice, methods, questions = (args.get(k) for k in ("strategy", "methods", "questions"))
        if self.source != "default":
            return {"ok": False, "error": "已有议程，可通过 record_note 更新。"}
        if choice not in self.routes:
            return {"ok": False, "error": "策略不在本轮可选范围内。", "available_strategies": list(self.routes)}
        if (not isinstance(methods, list) or not 1 <= len(methods) <= 5
                or any(not isinstance(m, str) or m not in RESEARCH_METHODS for m in methods)
                or not isinstance(questions, list) or not 1 <= len(questions) <= 5
                or any(not isinstance(q, dict) or not _agenda_text(q.get("question"))
                       or not _agenda_text(q.get("evidence_needed")) for q in questions)):
            return {"ok": False, "error": "请选择目录中的方法并提供子问题和所需证据，各一至五项。"}
        self.questions.clear()
        for q in questions:
            self.add(q["question"], q["evidence_needed"])
        self.source = "agent"
        self.methods = list(dict.fromkeys(methods))
        self.strategy["planned_methods"] = list(self.methods)
        if self.strategy["requested_mode"] == "auto":
            self.strategy.update(resolved_strategy=choice, strategy_label=_AGENDA_ROUTES[choice],
                                 reason="、".join(RESEARCH_METHODS[m][0] for m in self.methods))
            if runtime.report_event:
                runtime.report_event({"kind": "strategy_resolved", **{k: self.strategy.get(k) for k in (
                    "requested_mode", "resolved_strategy", "strategy_label", "genre", "genre_label",
                    "length_tier", "reason")}})
        self.announce(runtime, "plan_research")
        return {"ok": True, "agenda": self.context(runtime)}

    def context(self, runtime=None):
        return {
            "goal": self.goal, "source": self.source, "available_strategies": list(self.routes),
            "strategy": self.strategy.get("resolved_strategy"),
            "next_task": self.next_task(runtime) if runtime is not None else None,
            "methods": {m: RESEARCH_METHODS[m][1] for m in self.methods},
            "questions": [{**q, "evidence_ids": list(q["evidence_ids"]),
                           "status": "has_anchors" if q["evidence_ids"] else "open"} for q in self.questions],
            "gaps": list(self.gaps),
            "retry_hint": "连续检索无新增线索，请换方法或标明缺口。" if self.stalled >= 2 else "",
        }

    def report(self, verified):
        """Expose only research tasks and surviving references, never internal prompts or drafts."""
        if self.source == "default":
            return None
        valid = {ev["evidence_id"] for k in ("verified_evidences", "verified_web_evidences")
                 for ev in verified.get(k, [])}
        return {
            "methods": [RESEARCH_METHODS[m][0] for m in self.methods],
            "questions": [{**q, "evidence_ids": [i for i in q["evidence_ids"] if i in valid]} for q in self.questions],
        }

    def announce(self, runtime, tool):
        labels = "、".join(RESEARCH_METHODS[m][0] for m in self.methods)
        runtime._emit_trace(tool, f"{labels}。共 {len(self.questions)} 个查证问题。")

    def update(self, runtime, args):
        if any(not isinstance(args.get(k, []), list) for k in ("methods", "open_questions", "links")):
            return {"ok": False, "error": "请用数组提供方法、子问题和引文关联。"}
        methods = _agenda_items(args.get("methods"))
        if any(not isinstance(m, str) or m not in RESEARCH_METHODS for m in methods):
            return {"ok": False, "error": "请从研究方法目录选择。"}
        by_id = {q["id"]: q for q in self.questions}
        links = []
        for link in _agenda_items(args.get("links"), 10):
            if not isinstance(link, dict):
                return {"ok": False, "error": "关联项格式错误。"}
            q = by_id.get(_agenda_text(link.get("question_id")))
            ids = _agenda_items(link.get("evidence_ids"), 12)
            if not q or not ids or any(not isinstance(i, str) or i in self.rejected or i not in runtime.pinned and i not in runtime.pinned_web for i in ids):
                return {"ok": False, "error": "只能关联已有子问题和本轮锁定的证据。"}
            links.append((q, ids))
        if methods:
            self.methods = list(dict.fromkeys(methods))
            self.strategy["planned_methods"] = list(self.methods)
        for q, ids in links:
            q["evidence_ids"] = list(dict.fromkeys(q["evidence_ids"] + ids))[:12]
        for question in _agenda_items(args.get("open_questions")):
            self.add(question)
        self.source = "agent"
        self.announce(runtime, "update_agenda")
        return {"ok": True, "agenda": self.context(runtime)}

    def revise(self, critique):
        self.rejected.update(critique["rejected_evidence_ids"])
        self.gaps = [_agenda_text(g, 140) for g in critique["missing_angles"] if _agenda_text(g)]
        if not self.gaps:
            self.gaps = [_agenda_text(critique["critique"], 140)]
        for q in self.questions:
            q["evidence_ids"] = [i for i in q["evidence_ids"] if i not in critique["rejected_evidence_ids"]]
        for gap in self.gaps:
            self.add(gap)

    def unread_reversal(self, runtime, did):
        return next((pos for pos in self.reversals.get(did, []) if not any(
            w["document_id"] == did and w["start_offset"] <= pos < w["end_offset"]
            for w in runtime.read_windows)), None)

    def audit(self, runtime, reviewed=None):
        if self.source == "default" and "comparison" not in self.methods and self.stalled < 2:
            return []
        gaps = []
        pool = reviewed if reviewed is not None else runtime.pinned.values()
        work = [e for e in pool if e.get("source_kind") == "work"
                and (reviewed is not None or e.get("evidence_id") not in self.rejected)]
        docs = {e["document_id"] for e in work}
        if len(runtime.manifest.docs) > 1 and len(docs) < len(runtime.manifest.docs):
            gaps.append("比较尚未覆盖所有所选作品")
        if "longitudinal" in self.methods:
            for did, doc in runtime.manifest.docs.items():
                if self.unread_reversal(runtime, did) is not None:
                    gaps.append(f"《{doc.title}》仍有短暂反常线索未经回读")
                offsets = [e["start_offset"] for e in work if e["document_id"] == did and "start_offset" in e]
                if len(offsets) < 2 or max(offsets) - min(offsets) < (doc.scope_end - doc.scope_start) * .2:
                    gaps.append(f"《{doc.title}》的阶段对照依据较集中")
        if any(q["evidence_ids"] for q in self.questions) or self.source == "agent" and len(self.questions) > 1:
            valid = (set(runtime.pinned) | set(runtime.pinned_web)) if reviewed is None else {e["evidence_id"] for e in reviewed}
            missing = [q["id"] for q in self.questions if not valid.intersection(q["evidence_ids"])]
            if missing:
                gaps.append("尚未关联引文的子问题 " + "、".join(missing))
        if "causality" in self.methods and set(runtime.manifest.docs) - self.counter_checked:
            gaps.append("因果假设仍缺定向反证检查")
        if reviewed is None and self.stalled >= 2:
            gaps.append("最近检索未带来新线索")
        return gaps

    def next_task(self, runtime):
        if runtime.tool_calls_used >= runtime.manifest.max_tool_calls or runtime.total_read_chars >= runtime.manifest.max_total_read_chars:
            return {"action": "finish", "reason": "预算已用完，按已锁证据作答并标明缺口"}
        if self.source == "default" and not self.gaps and self.stalled < 2:
            return None
        pending = [q for q in self.questions if not q["evidence_ids"]]
        for q in pending:
            if q["question"] in self.gaps:
                return {"action": "review", "question_id": q["id"], "reason": q["question"]}
        if self.gaps and all(q["question"] not in self.gaps for q in self.questions):
            return {"action": "review", "reason": self.gaps[0]}
        if self.stalled >= 2:
            return {"action": "change_method", "reason": "未获得新线索，改用其他词形、语义检索或分章阅读"}
        docs = runtime.manifest.docs
        for did, doc in docs.items():
            offsets = [e["start_offset"] for eid, e in runtime.pinned.items() if eid not in self.rejected
                       and e["source_kind"] == "work" and e["document_id"] == did and "start_offset" in e]
            if not offsets and len(docs) > 1:
                return {"action": "compare", "document_id": did, "reason": f"补查《{doc.title}》的独立依据"}
            if "longitudinal" in self.methods:
                reversal = self.unread_reversal(runtime, did)
                if reversal is not None:
                    return {"action": "read_passages", "document_id": did, "around_offset": reversal,
                            "reason": "优先核查短暂偏离与回归"}
                windows = [(w["start_offset"], w["end_offset"]) for w in runtime.read_windows if w["document_id"] == did]
                todo = [pos for pos in self.leads.get(did, []) if not any(a <= pos < b for a, b in windows)]
                concentrated = len(offsets) < 2 or max(offsets)-min(offsets) < (doc.scope_end-doc.scope_start)*.2
                if todo and concentrated:
                    pos = max(todo, key=lambda x: min((abs(x-y) for y in offsets), default=0))
                    return {"action": "read_passages", "document_id": did, "around_offset": pos,
                            "reason": "回读未覆盖的阶段或反常区间"}
                if concentrated:
                    return {"action": "scan_timeline", "document_id": did, "reason": "补查可对照的远期或早期表现"}
        if pending:
            q = pending[0]
            return {"action": "link_or_search", "question_id": q["id"], "reason": q["evidence_needed"] or q["question"]}
        if {"causality", "counterevidence"} & set(self.methods):
            for did in docs:
                if did not in self.counter_checked:
                    return {"action": "search_passages", "document_id": did, "reason": "查找早期先例、反例或替代解释"}
        return {"action": "synthesize", "reason": "对照原问题和证据边界，准备交付核验"}

    def observe(self, name, result):
        if name == "scan_timeline" and result.get("ok"):
            did = result["document_id"]
            candidates = result.get("candidates", [])
            peaks = [item["focus"]["around_offset"] for item in candidates if item["kind"] == "transient"]
            self.reversals[did] = list(dict.fromkeys(peaks[:2] + self.reversals.get(did, [])))[:8]
            self.leads[did] = list(dict.fromkeys(
                [item[k]["around_offset"] for item in candidates for k in ("focus", "before", "after") if k in item]
                + [sample["around_offset"] for sample in result["samples"]]))
            if result.get("contrast_terms"):
                self.counter_checked.add(did)
        if name in {"search_passages", "scan_timeline"}:
            empty = not result.get("ok") or result.get("cached") or not (result.get("windows") or result.get("samples"))
            self.stalled = self.stalled + 1 if empty else 0
        elif name in {"record_note", "read_passages"} and result.get("ok"):
            self.stalled = 0


def agenda_catalog():
    return {name: item[0] for name, item in RESEARCH_METHODS.items()}


def prepare_research_agenda(runtime, info, question, *, has_rlm, has_wiki):
    """Expose capabilities at the first ordinary model step. Manual routing remains fixed."""
    routes = ["hybrid_rag"]
    scope = sum(doc.scope_end - doc.scope_start for doc in runtime.manifest.docs.values())
    multi = len(runtime.manifest.docs) > 1
    if not multi and scope <= min(80_000, runtime.manifest.max_total_read_chars):
        routes.append("direct_full")
    if has_rlm:
        routes.append("safe_rlm")
    if has_wiki:
        routes.append("llm_wiki")
    if info["requested_mode"] != "auto":
        routes = [info["resolved_strategy"]]
    runtime.agenda = ResearchAgenda(_agenda_text(question, 240), methods=["comparison"] if multi else [],
                                    routes=routes, strategy=info)
    runtime.agenda.add(question, "核对本轮授权原文")
