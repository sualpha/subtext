"""神经符号规则校验与三层关系本体（CREDI + RelPrior + SymbolicThought + Risk-triggered Review）。

核心职责：
1) 维护三层标准关系体系 {rel_category, rel_type, display_label} 与既有 relation_kind 双向映射；
2) 拦截一次性物理/对话动作短句混入关系表；
3) 基于关系逻辑元属性矩阵（对称性、传递性、逆向谓词、硬/软冲突集）执行符号检查，仅对命中高风险信号的条目触发局部语境 LLM 复核；
4) 提供只读 Horn 子句安全推导视图（显式标注 is_derived=True，不伪造原文证据）。
"""

import re
from collections import defaultdict


REL_CATEGORIES = {
    "kinship": "亲属姻亲",
    "social": "师承与统属",
    "stance": "阵营与立场",
    "emotional": "情感与信任",
    "epistemic": "身份与护持",
    "argumentation": "概念论证",
}

# 标准二级谓词逻辑元属性表（参考 SymbolicThought 逻辑结构，区分对称/传递/逆向/硬互斥/软冲突）
REL_TYPE_SPECS = {
    # --- kinship ---
    "parent_child": {
        "category": "kinship", "label_zh": "父母子女", "legacy_kind": "kinship",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "child_parent",
        "hard_conflicts": {"siblings", "spouse_lover"}, "soft_conflicts": set(),
    },
    "ancestor_descendant": {
        "category": "kinship", "label_zh": "先祖后裔", "legacy_kind": "kinship",
        "directed": True, "symmetric": False, "transitive": True, "inverse": "descendant_ancestor",
        "hard_conflicts": {"siblings"}, "soft_conflicts": set(),
    },
    "siblings": {
        "category": "kinship", "label_zh": "兄弟姐妹", "legacy_kind": "kinship",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "siblings",
        "hard_conflicts": {"parent_child", "ancestor_descendant"}, "soft_conflicts": {"spouse_lover"},
    },
    "spouse_lover": {
        "category": "kinship", "label_zh": "伴侣挚爱", "legacy_kind": "emotion",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "spouse_lover",
        "hard_conflicts": {"parent_child"}, "soft_conflicts": {"siblings"},
    },
    "kin_other": {
        "category": "kinship", "label_zh": "亲属羁绊", "legacy_kind": "kinship",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "kin_other",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    # --- social ---
    "mentor_disciple": {
        "category": "social", "label_zh": "师徒传承", "legacy_kind": "master_disciple",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "disciple_mentor",
        "hard_conflicts": set(), "soft_conflicts": {"mentor_disciple"},
    },
    "superior_subordinate": {
        "category": "social", "label_zh": "上下统属", "legacy_kind": "hierarchy",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "subordinate_superior",
        "hard_conflicts": set(), "soft_conflicts": {"superior_subordinate"},
    },
    "sworn_sibling": {
        "category": "social", "label_zh": "结义金兰", "legacy_kind": "sworn",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "sworn_sibling",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    "colleague": {
        "category": "social", "label_zh": "同僚共事", "legacy_kind": "colleague",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "colleague",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    # --- stance ---
    "ally": {
        "category": "stance", "label_zh": "生死同盟", "legacy_kind": "alliance",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "ally",
        "hard_conflicts": set(), "soft_conflicts": {"hostile", "betrayal"},
    },
    "temp_coop": {
        "category": "stance", "label_zh": "临时协作", "legacy_kind": "alliance",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "temp_coop",
        "hard_conflicts": set(), "soft_conflicts": {"hostile"},
    },
    "rival_probe": {
        "category": "stance", "label_zh": "戒备试探", "legacy_kind": "conflict",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "rival_probe",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    "hostile": {
        "category": "stance", "label_zh": "敌对交锋", "legacy_kind": "conflict",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "hostile",
        "hard_conflicts": set(), "soft_conflicts": {"ally", "temp_coop"},
    },
    "betrayal": {
        "category": "stance", "label_zh": "反目背叛", "legacy_kind": "conflict",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "betrayed_by",
        "hard_conflicts": set(), "soft_conflicts": {"ally"},
    },
    # --- emotional ---
    "trust": {
        "category": "emotional", "label_zh": "深度信任", "legacy_kind": "emotion",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "trusted_by",
        "hard_conflicts": set(), "soft_conflicts": {"distrust"},
    },
    "distrust": {
        "category": "emotional", "label_zh": "猜忌提防", "legacy_kind": "conflict",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "distrusted_by",
        "hard_conflicts": set(), "soft_conflicts": {"trust"},
    },
    "affection": {
        "category": "emotional", "label_zh": "倾心爱慕", "legacy_kind": "emotion",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "admired_by",
        "hard_conflicts": set(), "soft_conflicts": {"resentment"},
    },
    "gratitude": {
        "category": "emotional", "label_zh": "救命感激", "legacy_kind": "emotion",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "benefactor_of",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    "guilt": {
        "category": "emotional", "label_zh": "愧疚亏欠", "legacy_kind": "emotion",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "wronged_by",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    "resentment": {
        "category": "emotional", "label_zh": "怨恨仇视", "legacy_kind": "conflict",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "resented_by",
        "hard_conflicts": set(), "soft_conflicts": {"affection"},
    },
    # --- epistemic ---
    "impersonates": {
        "category": "epistemic", "label_zh": "冒充身份", "legacy_kind": "conflict",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "impersonated_by",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    "protects": {
        "category": "epistemic", "label_zh": "护持庇佑", "legacy_kind": "alliance",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "protected_by",
        "hard_conflicts": set(), "soft_conflicts": {"hostile"},
    },
    "manipulates": {
        "category": "epistemic", "label_zh": "算计利用", "legacy_kind": "conflict",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "manipulated_by",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    # --- argumentation (哲学/专著专用) ---
    "supports_arg": {
        "category": "argumentation", "label_zh": "推导支持", "legacy_kind": "supports",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "supported_by",
        "hard_conflicts": set(), "soft_conflicts": {"critiques_arg"},
    },
    "critiques_arg": {
        "category": "argumentation", "label_zh": "批判反驳", "legacy_kind": "critiques",
        "directed": True, "symmetric": False, "transitive": False, "inverse": "critiqued_by",
        "hard_conflicts": set(), "soft_conflicts": {"supports_arg"},
    },
    "depends_on": {
        "category": "argumentation", "label_zh": "前提依赖", "legacy_kind": "depends_on",
        "directed": True, "symmetric": False, "transitive": True, "inverse": "basis_of",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
    "contrasts_arg": {
        "category": "argumentation", "label_zh": "对立辨析", "legacy_kind": "contrasts",
        "directed": False, "symmetric": True, "transitive": False, "inverse": "contrasts_arg",
        "hard_conflicts": set(), "soft_conflicts": set(),
    },
}

LEGACY_KIND_TO_REL_TYPE = {
    "kinship": ("kinship", "kin_other"),
    "sworn": ("social", "sworn_sibling"),
    "master_disciple": ("social", "mentor_disciple"),
    "hierarchy": ("social", "superior_subordinate"),
    "colleague": ("social", "colleague"),
    "mentor": ("social", "mentor_disciple"),
    "alliance": ("stance", "ally"),
    "conflict": ("stance", "hostile"),
    "political_rival": ("stance", "hostile"),
    "emotion": ("emotional", "trust"),
    "supports": ("argumentation", "supports_arg"),
    "critiques": ("argumentation", "critiques_arg"),
    "depends_on": ("argumentation", "depends_on"),
    "contrasts": ("argumentation", "contrasts_arg"),
    "inferred": ("stance", "rival_probe"),
    "cooccurrence": ("stance", "temp_coop"),
    "possesses": ("epistemic", "protects"),
    "participates_in": ("social", "colleague"),
}

FICTION_REL_TYPES = [
    "parent_child", "ancestor_descendant", "siblings", "spouse_lover", "kin_other",
    "mentor_disciple", "superior_subordinate", "sworn_sibling", "colleague",
    "ally", "temp_coop", "rival_probe", "hostile", "betrayal",
    "trust", "distrust", "affection", "gratitude", "guilt", "resentment",
    "impersonates", "protects", "manipulates",
]

BIO_REL_TYPES = [
    "parent_child", "siblings", "spouse_lover", "kin_other",
    "mentor_disciple", "superior_subordinate", "colleague",
    "ally", "hostile", "rival_probe", "trust", "affection", "protects",
]

PHILO_REL_TYPES = [
    "supports_arg", "critiques_arg", "depends_on", "contrasts_arg",
    "mentor_disciple", "ally", "hostile",
]

# 一次性琐碎动作短语拦截正则（禁止把单次物理/对话动作塞进关系标签）
_TRANSIENT_ACTION_LABEL_RE = re.compile(
    r"(?:打开|递交|递给|拿取|拿起|拔出|开枪|射向|射击|击落|砸向|进入|冲进|前往|启动|拉下|关闭|"
    r"提醒|提示|指出|告知|汇报|反馈|询问|质问预知|安排留守|战术指令|观测太阳|提出方案|点燃|携带|护送|走向|拍了拍)"
)

_UNCERTAIN_EPISTEMIC_CUE_RE = re.compile(
    r"(?:听说|传闻|据说|谣传|以为|怀疑|莫非|可能|或许|也许|猜测|推测|梦见|梦中|幻觉|假装|谎称|自称|声称|难道)"
)


def is_transient_action_label(label):
    """判定关系标签是否实质为一次性物理/对话动作短句。"""
    clean = str(label or "").strip()
    if not clean:
        return True
    if len(clean) >= 7:
        return True
    if _TRANSIENT_ACTION_LABEL_RE.search(clean):
        return True
    return False


def normalize_rel_triple(rel_category=None, rel_type=None, display_label=None, legacy_kind=None, primary_genre="fiction_narrative"):
    """将三层关系字段与既有 relation_kind 对齐归一，确保符号规则层始终拿到标准谓词。"""
    rt = str(rel_type or "").strip()
    if rt not in REL_TYPE_SPECS:
        lk = str(legacy_kind or "").strip()
        if primary_genre in {"fiction_narrative", "mixed_literary"} and lk in {"supports", "critiques", "contrasts"}:
            rt = "ally" if lk == "supports" else "hostile"
        elif lk in LEGACY_KIND_TO_REL_TYPE:
            _, rt = LEGACY_KIND_TO_REL_TYPE[lk]
        else:
            rt = "ally" if primary_genre in {"fiction_narrative", "mixed_literary"} else "supports_arg"

    spec = REL_TYPE_SPECS[rt]
    cat = spec["category"]
    out_legacy = spec["legacy_kind"]
    if primary_genre in {"fiction_narrative", "mixed_literary"} and cat == "argumentation":
        rt = "ally" if rt == "supports_arg" else "hostile"
        spec = REL_TYPE_SPECS[rt]
        cat = spec["category"]
        out_legacy = spec["legacy_kind"]

    clean_lbl = str(display_label or "").strip()[:20]
    if not clean_lbl or is_transient_action_label(clean_lbl):
        clean_lbl = spec["label_zh"]
    return {
        "rel_category": cat,
        "rel_type": rt,
        "display_label": clean_lbl,
        "relation_kind": out_legacy,
        "directed": spec["directed"],
    }


def _quote_inside_dialogue(source_text, start_offset, end_offset, quote):
    if not quote:
        return False
    if (quote.startswith(("“", "「", "\"")) and quote.endswith(("”", "」", "\""))) or quote.count("“") >= 1 and quote.count("”") >= 1 and len(quote) <= 60:
        return True
    win_l = max(0, start_offset - 24)
    win_r = min(len(source_text), end_offset + 24)
    left_ctx = source_text[win_l:start_offset]
    right_ctx = source_text[end_offset:win_r]
    if left_ctx.count("“") > left_ctx.count("”") and right_ctx.count("”") > right_ctx.count("“"):
        return True
    if left_ctx.count("「") > left_ctx.count("」") and right_ctx.count("」") > right_ctx.count("「"):
        return True
    return False


def validate_symbolic_and_risk(
    entity_facts,
    relationships,
    identity_links,
    source_text,
    *,
    existing_rels=None,
    cannot_pairs=None,
    co_dialogue_counts=None,
    mention_counts=None,
):
    """SymbolicThought 神经符号校验器 + Risk-triggered LLM Review 精准触发器。

    不擅自删改特殊剧情，而是精确标记硬约束违背、软约束冲突与言说越界风险，
    仅将高风险候选交由轻量级 ±120 字局部语境复核模型仲裁。
    """
    flags = []
    risky_fact_indices = set()
    risky_rel_indices = set()
    risky_link_indices = set()
    hard_blocked_rel_indices = set()
    hard_blocked_link_indices = set()

    cannot_set = {tuple(sorted((a, b))) for a, b in (cannot_pairs or ())}
    co_dlg = co_dialogue_counts or {}
    mentions = mention_counts or {}

    # 1) 实体断言认识论风险检查（R2：台词/不确定语境冒充 explicit_fact）
    for i, f in enumerate(entity_facts):
        if f.get("claim_type") == "explicit_fact":
            q = f.get("quote") or ""
            s_off = int(f.get("start_offset") or 0)
            e_off = int(f.get("end_offset") or s_off)
            if _quote_inside_dialogue(source_text, s_off, e_off, q) or _UNCERTAIN_EPISTEMIC_CUE_RE.search(q):
                risky_fact_indices.add(i)
                flags.append({
                    "subject_kind": "entity_fact",
                    "index": i,
                    "rule_code": "RISK_SPEECH_AS_FACT",
                    "severity": "soft",
                    "detail": f"实体「{f.get('entity_name')}」断言标为客观事实，但锚点位于对话引号或不确定语境中。",
                })

    # 2) 关系集合逻辑属性校验（硬约束 & 软冲突 & R2 言说风险）
    pair_stage_records = defaultdict(list)  # sorted(a,b) -> [(idx_or_None, src, dst, rtype, ch_idx)]
    for ex_r in (existing_rels or []):
        s = ex_r.get("source_name") or ""
        t = ex_r.get("target_name") or ""
        if s and t and s != t:
            pair_stage_records[tuple(sorted((s, t)))].append((
                None, s, t, ex_r.get("rel_type") or "ally", int(ex_r.get("chapter_index") or 1),
            ))

    impersonate_pairs = set()
    for i, r in enumerate(relationships):
        src = str(r.get("source_name") or "").strip()
        dst = str(r.get("target_name") or "").strip()
        if not src or not dst or src == dst:
            hard_blocked_rel_indices.add(i)
            continue
        rt = r.get("rel_type") or "ally"
        spec = REL_TYPE_SPECS.get(rt, REL_TYPE_SPECS["ally"])
        ch_idx = int(r.get("chapter_index") or 1)
        pkey = tuple(sorted((src, dst)))

        if rt == "impersonates":
            impersonate_pairs.add(pkey)

        # R2: 关系断言位于对话/传闻语境却标为 explicit_fact
        q = r.get("quote") or ""
        s_off = int(r.get("start_offset") or 0)
        e_off = int(r.get("end_offset") or s_off)
        if r.get("claim_type") == "explicit_fact" and (
            _quote_inside_dialogue(source_text, s_off, e_off, q) or _UNCERTAIN_EPISTEMIC_CUE_RE.search(q)
        ):
            risky_rel_indices.add(i)
            flags.append({
                "subject_kind": "relationship",
                "index": i,
                "rule_code": "RISK_SPEECH_AS_FACT",
                "severity": "soft",
                "detail": f"关系「{src}→{dst} ({rt})」原句位于对话或不确定语境，需复核归属。",
            })

        # 检查与既有/同批关系的硬约束 & 软冲突
        for prev_idx, p_src, p_dst, p_rt, p_ch in pair_stage_records[pkey]:
            # 非对称亲属循环（如 A parent_child B 与 B parent_child A）
            if rt in {"parent_child", "ancestor_descendant"} and p_rt == rt and src == p_dst and dst == p_src:
                hard_blocked_rel_indices.add(i)
                risky_rel_indices.add(i)
                flags.append({
                    "subject_kind": "relationship",
                    "index": i,
                    "rule_code": "HARD_ASYMMETRIC_CYCLE",
                    "severity": "hard",
                    "detail": f"违背反对称硬约束：{src} 与 {dst} 互为 {rt}。",
                })
                continue

            # 硬互斥集（如既是亲生父母又是亲兄妹）
            if p_rt in spec["hard_conflicts"]:
                risky_rel_indices.add(i)
                flags.append({
                    "subject_kind": "relationship",
                    "index": i,
                    "rule_code": "HARD_CONFLICT_PAIR",
                    "severity": "hard",
                    "detail": f"关系硬冲突：{src} 与 {dst} 同时存在 {p_rt} 与 {rt}。",
                })
                continue

            # 软冲突（仅在同一叙事阶段 abs(ch1 - ch2) <= 2 内，或特殊亲属如 siblings + spouse_lover 才触发复核）
            same_stage = abs(ch_idx - p_ch) <= 2
            same_dir = (src == p_src and dst == p_dst) or spec["symmetric"]
            if p_rt in spec["soft_conflicts"]:
                if (rt in {"siblings", "spouse_lover"}) or (same_stage and (same_dir or rt in {"mentor_disciple", "superior_subordinate"})):
                    risky_rel_indices.add(i)
                    flags.append({
                        "subject_kind": "relationship",
                        "index": i,
                        "rule_code": f"SOFT_CONFLICT_{p_rt.upper()}_{rt.upper()}",
                        "severity": "soft",
                        "detail": f"关系软冲突（第{ch_idx}章）：{src} 与 {dst} 同时出现 {p_rt} 与 {rt}，需核实是否为特殊情节或反水。",
                    })

        pair_stage_records[pkey].append((i, src, dst, rt, ch_idx))

    # 3) 身份链接约束检查（Must-link vs Cannot-link / impersonates / 高频同场对话 Soft 排斥）
    for i, lk in enumerate(identity_links):
        if lk.get("link_type") != "must":
            continue
        a = str(lk.get("entity_a") or "").strip()
        b = str(lk.get("entity_b") or "").strip()
        if not a or not b or a == b:
            hard_blocked_link_indices.add(i)
            continue
        pkey = tuple(sorted((a, b)))
        if pkey in cannot_set:
            hard_blocked_link_indices.add(i)
            flags.append({
                "subject_kind": "identity_link",
                "index": i,
                "rule_code": "HARD_CANNOT_LINK_VIOLATION",
                "severity": "hard",
                "detail": f"禁止合并：{a} 与 {b} 存在硬 Cannot-link 排斥约束。",
            })
            continue
        if pkey in impersonate_pairs:
            hard_blocked_link_indices.add(i)
            flags.append({
                "subject_kind": "identity_link",
                "index": i,
                "rule_code": "HARD_IMPERSONATES_NOT_SAME",
                "severity": "hard",
                "detail": f"禁止合并：{a} 与 {b} 存在冒充身份关系（impersonates），不得合并为同一人物。",
            })
            continue
        # R3: 高频双角色且多次同场对话但被软聚类的合并，触发复核确认
        if lk.get("source_origin") != "fsm_explicit":
            if co_dlg.get(pkey, 0) >= 2 and min(mentions.get(a, 0), mentions.get(b, 0)) >= 6:
                risky_link_indices.add(i)
                flags.append({
                    "subject_kind": "identity_link",
                    "index": i,
                    "rule_code": "RISK_HIGH_IMPACT_MERGE",
                    "severity": "soft",
                    "detail": f"高影响身份合并：{a} 与 {b} 同场对话 {co_dlg.get(pkey, 0)} 次，需复核是否为分身/马甲揭晓。",
                })

    return {
        "flags": flags,
        "risky_fact_indices": risky_fact_indices,
        "risky_rel_indices": risky_rel_indices,
        "risky_link_indices": risky_link_indices,
        "hard_blocked_rel_indices": hard_blocked_rel_indices,
        "hard_blocked_link_indices": hard_blocked_link_indices,
    }


def infer_derived_relations(relationships):
    """安全 Horn 子句只读前向推导（仅对严格传递谓词如 ancestor_descendant 产出 is_derived=True 视图，不写库不造假证据）。"""
    derived = []
    # ancestor_descendant(A, B) ∧ ancestor_descendant(B, C) → ancestor_descendant(A, C)
    anc_edges = [r for r in relationships if r.get("rel_type") == "ancestor_descendant"]
    existing_pairs = {(r["source_entity_id"], r["target_entity_id"]) for r in anc_edges}
    adj = defaultdict(list)
    for r in anc_edges:
        adj[r["source_entity_id"]].append(r)

    seen_new = set()
    for r1 in anc_edges:
        a = r1["source_entity_id"]
        b = r1["target_entity_id"]
        for r2 in adj.get(b, ()):
            c = r2["target_entity_id"]
            if c == a or (a, c) in existing_pairs or (a, c) in seen_new:
                continue
            seen_new.add((a, c))
            derived.append({
                "source_entity_id": a,
                "source_name": r1["source_name"],
                "target_entity_id": c,
                "target_name": r2["target_name"],
                "rel_category": "kinship",
                "rel_type": "ancestor_descendant",
                "display_label": "先祖后裔（推导）",
                "is_derived": True,
                "derived_from": [r1.get("rel_id"), r2.get("rel_id")],
            })
    return derived
