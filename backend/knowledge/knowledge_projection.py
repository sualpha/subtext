"""叙事世界只读投影、确定性候选预筛与时态知识账本检索层（FR-10 / INV-15）。"""

import json
import re
import sqlite3
from collections import Counter, defaultdict, deque

if "MarkdownExportError" not in globals():
    from markdown_export import chapter_title_at
if "REL_TYPE_SPECS" not in globals():
    from symbolic_rules import normalize_rel_triple
if "prepare_discern_tables" not in globals():
    from discern_projection import compute_read_time_clusters, is_unnamed_generic_person, prepare_discern_tables
if "prepare_knowledge_tables" not in globals():
    from knowledge_store import (
        DIRECTED_RELATION_KINDS, ENTITY_KINDS, EVENT_KINDS, RELATION_KINDS, STATE_CATEGORIES,
        _chapter_marker_at, _compute_scan_coverage, _load_chapter_markers,
        _mask_entity_for_chapter, _parse_year_sort_key, _profile_summary_for_doc,
        load_doc, load_graph_blueprint, prepare_knowledge_tables, sha256_str, verify_anchor_in_doc,
    )


_CAST_SPEAKER_RE = re.compile(
    r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]{2,4})"
    r"(?:说道|问道|笑道|冷笑道|沉声道|开口道|喊道|喝道|叹道|皱眉道|摇头道|点头道|低声道|喃喃道|心道|暗道|催促道|道：[「“]|看向|望着|盯着|转头对|对着)"
)

_CAST_STOP_WORDS = {
    "自己", "他们", "我们", "你们", "她们", "它们", "众人", "大家", "某人", "一人", "两人", "三人",
    "少女", "少年", "老者", "老妪", "中年", "青年", "男子", "女子", "男人", "女人", "孩童", "小孩", "身影",
    "修士", "弟子", "长老", "掌门", "宗主", "仙人", "神子", "真人", "魔头", "妖兽", "考生", "玩家", "考官",
    "皇帝", "陛下", "太子", "殿下", "将军", "士兵", "侍卫", "手下", "属下", "大人", "先生", "小姐", "夫人",
    "前辈", "晚辈", "道友", "师兄", "师姐", "师弟", "师妹", "师父", "老师", "同学", "朋友", "敌人", "对手",
    "父亲", "母亲", "爸爸", "妈妈", "哥哥", "姐姐", "弟弟", "妹妹", "儿子", "女儿", "丈夫", "妻子",
    "目光", "眼神", "脸色", "神色", "表情", "声音", "语气", "心中", "心里", "脑海", "念头", "身体", "双手",
    "片刻", "瞬间", "刹那", "忽然", "突然", "顿时", "立刻", "连忙", "赶紧", "急忙", "慌忙", "随后", "接着", "然后", "终于",
    "猛然", "直接", "快速", "迅速", "慢慢", "悄悄", "低声", "轻声", "大声", "冷声", "沉声", "再次", "再度", "重新",
    "干脆", "索性", "主动", "果断", "随手", "顺手", "抬头", "低头", "转身", "转头", "回头", "微笑", "苦笑", "冷笑", "大笑",
    "只是", "不过", "而且", "并且", "如果", "要是", "因为", "所以", "虽然", "但是", "可是", "然而", "否则",
    "这个", "那个", "这些", "那些", "什么", "怎么", "哪里", "为什么", "多少", "没有", "已经", "正在", "曾经",
    "此时", "此刻", "这时", "那时", "今天", "明天", "昨天", "现在", "刚才", "方才", "缓缓", "微微", "轻轻",
    "淡淡", "冷冷", "静静", "默默", "暗暗", "不禁", "不由", "不由得", "忍不住", "来不及", "顾不上", "恨不得",
    "抬起头", "转过身", "回过头", "深吸气", "摇摇头", "点点头", "皱起眉", "眯起眼", "睁开眼", "松口气",
    "下意识", "无意识", "本能", "扭头", "侧头", "歪头", "仰头", "垂眸", "抬眸", "抬眼", "闭眼", "眯眼",
    "皱眉", "挑眉", "撇嘴", "咬牙", "伸手", "抬手", "挥手", "摆手", "开口", "出声", "沉吟", "半晌", "良久",
    "顺便", "顺势", "反手", "借机", "趁机", "强忍", "死死", "紧紧", "怔怔", "呆呆", "木然", "漠然", "神情",
    "面色", "视线", "眼角", "嘴角", "余光", "呼吸", "脚步", "手臂", "手腕", "手指",
}

_CAST_TRAILING_MODIFIERS = {
    "轻声", "低声", "冷声", "沉声", "大声", "怒声", "厉声", "急声", "柔声", "小声", "高声", "失声", "闷声", "沙哑",
    "冷笑", "微笑", "苦笑", "皱眉", "摇头", "点头", "抬头", "扭头", "侧头", "转头", "回头", "起身", "上前", "后退",
    "伸手", "抬手", "开口", "出声", "反问", "追问", "冷哼", "叹息", "沉默", "犹豫", "面色", "脸色", "神色", "目光", "眼神",
}

_CAST_BAD_BOUNDARY_CHARS = set("的了着过在是和与或把被让给向往从到对跟同但而却又也还就才都只便已曾正要会能可不没无非很太更最这那哪什怎谁每各某")


def _normalize_speaker_candidate(token):
    if not token:
        return ""
    if len(token) == 4 and token[2:] in _CAST_TRAILING_MODIFIERS:
        return token[:2]
    return token


def _is_plausible_character_name(token):
    if not token or not (2 <= len(token) <= 4):
        return False
    if token in _CAST_STOP_WORDS or token in _CAST_TRAILING_MODIFIERS:
        return False
    if token[0] in _CAST_BAD_BOUNDARY_CHARS or token[-1] in _CAST_BAD_BOUNDARY_CHARS:
        return False
    if len(token) >= 3 and token[0] in "他她我你它" and token[1] in "下不忍忽突连赶顿立直猛缓微轻冷沉暗默只竟居甚":
        return False
    if any(sub in token for sub in (
        "什么", "怎么", "没有", "已经", "自己", "他们", "我们", "你们", "不由", "忍不",
        "如果", "因为", "所以", "虽然", "但是", "下意", "无意", "本能", "扭头", "侧头", "转头", "回头", "抬头", "低头",
    )):
        return False
    return True



_NAMING_INTRO_RE = re.compile(
    r"(?:名叫|叫做|叫作|绰号|外号|人称|又名|又叫|唤作|自称|名为|号称|实为|真名[是叫为]?)"
    r"[「“\"']?(?![的了是在有他她我你它为不])([\u4e00-\u9fff]{2,4})"
)
_CORE_RELATION_CUE_RE = re.compile(
    r"(?:生父|生母|亲生|之子|之女|师父|师尊|拜师|收徒|师徒|结拜|结义|道侣|背叛|死敌|仇人|真正身份|副本规则|禁忌|伏笔)"
)
_BIO_CHRONICLE_CUE_RE = re.compile(
    r"(?:(?:公元前?\d{1,4}|1[0-9]{3}|20[0-2][0-9])年|生于|卒于|出生于|逝世于|出任|辞去|就任|流亡|赴欧|赴美|发表|创立|当选)"
)
_PHILO_CONCEPT_CUE_RE = re.compile(
    r"(?:所谓|定义为|意味着|换言之|由此可见|反观|批判|反驳|错误地认为|悖论|二律背反|前提假设|先验|本体|潜意识|自由意志|道德律|防御机制|原型)"
)


def _prescreen_nonfiction_scenes(db, source, start, end, primary_genre):
    """传记/历史与哲学/心理学专著零 Token 关键窗口预筛（按年份编年或概念论证密度定向抓取）。"""
    text = source["normalized_text"]
    span = end - start
    if span <= 4_000:
        return [], None
    cue_re = _BIO_CHRONICLE_CUE_RE if primary_genre == "biography_nonfiction" else _PHILO_CONCEPT_CUE_RE
    bin_size = 1_500
    bin_scores = Counter()
    bin_first_hit = {}
    region = text[start:end]
    for m in cue_re.finditer(region):
        abs_off = start + m.start()
        b = (abs_off - start) // bin_size
        bin_scores[b] += 1
        bin_first_hit.setdefault(b, abs_off)
    if len(bin_scores) < 2:
        return [], None

    win_len = 1_500
    target_count = 20 if span > 60_000 else 14
    chosen_offsets = []

    def try_add(raw_off):
        left = max(start, min(end - min(span, win_len), raw_off))
        nl = text.rfind("\n", max(start, left - 180), left + 1)
        if nl >= start:
            left = nl + 1
        if any(abs(left - ex) < int(win_len * 0.72) for ex in chosen_offsets):
            return False
        chosen_offsets.append(left)
        return True

    try_add(start)
    # 均衡覆盖全书前、中、后三段的高密度编年/论证窗口
    third = max(1, span // 3)
    stage_bins = {0: [], 1: [], 2: []}
    for b, sc in bin_scores.items():
        st = min(2, (b * bin_size) // third)
        stage_bins[st].append((sc, b))
    for st in (0, 1, 2):
        stage_bins[st].sort(reverse=True)
        for _sc, b in stage_bins[st][: max(4, target_count // 3)]:
            if len(chosen_offsets) >= target_count:
                break
            try_add(max(start, bin_first_hit[b] - 240))

    chosen_offsets.sort()
    excerpts = []
    for left in chosen_offsets[:target_count]:
        right = min(end, left + win_len)
        if right < end:
            tail_nl = text.rfind("\n", left + int(win_len * 0.75), min(end, right + 160))
            if tail_nl > left:
                right = tail_nl
        snippet = text[left:right]
        if snippet.strip():
            excerpts.append({
                "index": len(excerpts),
                "start_offset": left,
                "end_offset": right,
                "quote_hash": sha256_str(snippet),
                "chapter": chapter_title_at(db, source["document_id"], left),
                "text": snippet,
            })
    return [], excerpts if excerpts else None


def _prescreen_cast_and_scenes(db, source, start, end, primary_genre="fiction_narrative"):
    """零模型成本全书分体裁核心实体与关键窗口预筛（毫秒级运行，兼顾零漏检亲属/命名/规则/编年/概念窗口）。"""
    if primary_genre in {"biography_nonfiction", "philosophy_psychology"}:
        return _prescreen_nonfiction_scenes(db, source, start, end, primary_genre)

    text = source["normalized_text"]
    span = end - start
    document_id = source["document_id"]

    # 1) 汇总既有已激活人物名 + 对话动作与命名句式高频人物候选
    speaker_counts = Counter()
    try:
        active_rows = db.execute(
            "SELECT name FROM knowledge_entities WHERE document_id = ? AND lifecycle = 'active'",
            (document_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        active_rows = []
    for row in active_rows:
        nm = (row["name"] or "").strip()
        if 2 <= len(nm) <= 6:
            speaker_counts[nm] += 15

    if span <= 1_200_000:
        scan_slices = [(start, end)]
    else:
        # 对超长篇（如 400 万字+）均匀抽取 64 段 × 12,000 字覆盖全书前中后期，保持 <35ms 极速响应
        sample_count = 64
        slice_len = 12_000
        stride = max(slice_len, (span - slice_len) // (sample_count - 1))
        scan_slices = [(start + i * stride, min(end, start + i * stride + slice_len)) for i in range(sample_count)]

    naming_cue_offsets = []
    core_rel_cue_offsets = []
    num_arcs = 8
    arc_span = max(1, span // num_arcs)
    arc_speaker_counts = defaultdict(Counter)
    for s_off, e_off in scan_slices:
        chunk = text[s_off:e_off]
        for m in _CAST_SPEAKER_RE.finditer(chunk):
            raw_cand = m.group(1)
            cand = _normalize_speaker_candidate(raw_cand)
            abs_pos = s_off + m.start()
            arc_idx = min(num_arcs - 1, max(0, (abs_pos - start) // arc_span))
            if _is_plausible_character_name(cand):
                speaker_counts[cand] += 1
                arc_speaker_counts[arc_idx][cand] += 1
            if len(raw_cand) == 4 and raw_cand[:2] in {"对着", "看向", "望着", "听着", "看着", "朝着", "向着"}:
                tail = raw_cand[2:]
                if _is_plausible_character_name(tail):
                    speaker_counts[tail] += 2
                    arc_speaker_counts[arc_idx][tail] += 2
        for m in _NAMING_INTRO_RE.finditer(chunk):
            cand = m.group(1)
            if _is_plausible_character_name(cand):
                speaker_counts[cand] += 3
                if len(naming_cue_offsets) < 24:
                    naming_cue_offsets.append(s_off + m.start())
        for m in _CORE_RELATION_CUE_RE.finditer(chunk):
            if len(core_rel_cue_offsets) < 40:
                core_rel_cue_offsets.append(s_off + m.start())

    min_hits = 4 if span > 120_000 else (2 if span > 12_000 else 1)
    raw_top = [name for name, cnt in speaker_counts.most_common(48) if cnt >= min_hits]
    # 兼顾全书高频主角与「分章/副本单元主角」（某阶段集中挑大梁但全书总频次未进前18的核心人物）
    candidates = []
    for nm in raw_top:
        if len(candidates) >= 20:
            break
        candidates.append(nm)
    local_min_hits = max(2, min_hits - 1)
    for arc_idx in range(num_arcs):
        for nm, local_cnt in arc_speaker_counts[arc_idx].most_common(2):
            if local_cnt >= local_min_hits and nm not in candidates and len(candidates) < 28:
                candidates.append(nm)

    # 若短文或古典文体对话模式命中不足，平滑回退到均匀章回采样
    if len(candidates) < 2 or span <= 6_000:
        return [], None

    # 2) 快速定位候选人物在 [start, end) 内的出现桶（每桶 1,400 字），构建前/中/后三段共现矩阵
    bin_size = 1_400
    bin_chars = defaultdict(set)
    bin_Exact_offsets = defaultdict(list)
    total_mentions = Counter()

    third = max(1, span // 3)
    stage_ranges = [
        (start, start + third),
        (start + third, start + 2 * third),
        (start + 2 * third, end),
    ]
    for nm in candidates:
        for st_s, st_e in stage_ranges:
            sub = text[st_s:st_e]
            pos = sub.find(nm)
            local_hits = 0
            while pos >= 0 and local_hits < 140:
                abs_off = st_s + pos
                b = (abs_off - start) // bin_size
                bin_chars[b].add(nm)
                if len(bin_Exact_offsets[b]) < 6:
                    bin_Exact_offsets[b].append(abs_off)
                total_mentions[nm] += 1
                local_hits += 1
                pos = sub.find(nm, pos + len(nm))

    ranked_cast = [
        {"name": nm, "mentions": int(total_mentions[nm])}
        for nm, _ in total_mentions.most_common(24)
        if total_mentions[nm] >= local_min_hits
    ]
    if len(ranked_cast) < 2:
        return [], None
    valid_names = {c["name"] for c in ranked_cast}

    # 统计人物对跨桶共现与各阶段最佳对手戏窗口
    pair_counts = Counter()
    pair_stage_bins = defaultdict(lambda: {})  # (a, b) -> {stage_idx: (score, bin_id)}
    for b, present in bin_chars.items():
        filtered = sorted(present & valid_names)
        if len(filtered) < 2:
            continue
        stage_idx = min(2, (b * bin_size) // third)
        density = len(filtered) + 0.1 * len(bin_Exact_offsets[b])
        for i in range(len(filtered)):
            for j in range(i + 1, len(filtered)):
                pair = (filtered[i], filtered[j])
                pair_counts[pair] += 1
                prev = pair_stage_bins[pair].get(stage_idx)
                if prev is None or density > prev[0]:
                    pair_stage_bins[pair][stage_idx] = (density, b)

    # 3) 精选高密度对手戏长窗口（每段 1,500 字，对齐自然段边界，兼顾前中后期演变）
    win_len = 1_500
    target_count = 24 if span > 80_000 else (18 if span > 20_000 else 12)
    chosen_offsets = []

    def try_add_offset(raw_off):
        # 对齐到附近自然段起点，避免截断引文
        left = max(start, min(end - min(span, win_len), raw_off))
        nl = text.rfind("\n", max(start, left - 180), left + 1)
        if nl >= start:
            left = nl + 1
        if any(abs(left - existing) < int(win_len * 0.75) for existing in chosen_offsets):
            return False
        chosen_offsets.append(left)
        return True

    # 必选黄金开篇连续窗口（完整覆盖前 2–3 章初始登场人物与世界观，杜绝第 1–2 章漏人）
    try_add_offset(start)
    if span >= 6_000:
        try_add_offset(start + win_len)
    if span >= 15_000:
        try_add_offset(start + 2 * win_len)

    # 零漏检保送：命名/马甲揭晓句与亲属/师门/规则核心句各保送最多 3 个高价值窗口
    for cue_off in naming_cue_offsets[:3]:
        if len(chosen_offsets) >= target_count - 6:
            break
        try_add_offset(max(start, cue_off - 320))
    for cue_off in core_rel_cue_offsets[:: max(1, len(core_rel_cue_offsets) // 3 or 1)][:3]:
        if len(chosen_offsets) >= target_count - 4:
            break
        try_add_offset(max(start, cue_off - 320))

    # 优先覆盖高频共现人物对（同一对若在前、后期均有互动，最多选 2 个不同阶段窗口以捕捉关系演变）
    covered_chars = set()
    for pair, _cnt in pair_counts.most_common(20):
        if len(chosen_offsets) >= target_count - 3:
            break
        stage_map = pair_stage_bins[pair]
        # 取最早互动阶段 + 最晚互动阶段
        ordered_stages = sorted(stage_map.keys())
        pick_stages = [ordered_stages[0]] + ([ordered_stages[-1]] if len(ordered_stages) > 1 else [])
        for st_i in pick_stages:
            _, b = stage_map[st_i]
            center = min(bin_Exact_offsets[b]) if bin_Exact_offsets[b] else (start + b * bin_size)
            if try_add_offset(max(start, center - 320)):
                covered_chars.update(pair)
            if len(chosen_offsets) >= target_count - 3:
                break

    # 为尚未被对手戏覆盖的核心人物补充高密度出场窗口
    for item in ranked_cast[:12]:
        if len(chosen_offsets) >= target_count - 2:
            break
        nm = item["name"]
        if nm in covered_chars:
            continue
        best_b = max(
            (b for b, s in bin_chars.items() if nm in s),
            key=lambda b: len(bin_chars[b] & valid_names),
            default=None,
        )
        if best_b is not None:
            try_add_offset(max(start, start + best_b * bin_size - 200))
            covered_chars.add(nm)

    # 补齐前中后期叙事锚点以确保事件时间轴连续
    if len(chosen_offsets) < target_count:
        anchors = 6
        step = max(win_len, (span - win_len) // max(1, anchors - 1))
        for idx in range(anchors):
            if len(chosen_offsets) >= target_count:
                break
            try_add_offset(start + idx * step)

    chosen_offsets.sort()
    excerpts = []
    for left in chosen_offsets[:target_count]:
        right = min(end, left + win_len)
        # 结尾尽量对齐句末或换行，提升逐字引文完整性
        if right < end:
            tail_nl = text.rfind("\n", left + int(win_len * 0.75), min(end, right + 160))
            if tail_nl > left:
                right = tail_nl
        snippet = text[left:right]
        if snippet.strip():
            excerpts.append({
                "index": len(excerpts),
                "start_offset": left,
                "end_offset": right,
                "quote_hash": sha256_str(snippet),
                "chapter": chapter_title_at(db, document_id, left),
                "text": snippet,
            })
    return ranked_cast, excerpts



def get_narrative_world(db, document_id, *, max_chapter_index=None):
    prepare_knowledge_tables(db)
    source = load_doc(db, document_id)
    text = source["normalized_text"]
    char_count = source["char_count"]
    chapter_markers = _load_chapter_markers(db, document_id, char_count)
    profile_summary = _profile_summary_for_doc(db, document_id, char_count)

    max_allowed_offset = None
    if max_chapter_index is not None and chapter_markers:
        clamped = max(1, min(len(chapter_markers), int(max_chapter_index)))
        max_allowed_offset = int(chapter_markers[clamped - 1]["end_offset"])

    builds = [dict(row) for row in db.execute("""
        SELECT * FROM knowledge_builds WHERE document_id = ? ORDER BY created_at DESC
    """, (document_id,))]

    links_by_assertion = {}
    for lk in db.execute("""
        SELECT * FROM knowledge_evidence_links WHERE document_id = ? ORDER BY start_offset ASC
    """, (document_id,)):
        if max_allowed_offset is not None and int(lk["start_offset"]) >= max_allowed_offset:
            continue
        quote = verify_anchor_in_doc(source, lk["start_offset"], lk["end_offset"], lk["quote_hash"])
        links_by_assertion.setdefault(lk["assertion_id"], []).append({
            "link_id": lk["link_id"],
            "start_offset": lk["start_offset"],
            "end_offset": lk["end_offset"],
            "quote_hash": lk["quote_hash"],
            "chapter": lk["chapter"],
            "stance": lk["stance"],
            "quote": quote,
        })

    assertions_map = {}
    all_assertions = []
    for row in db.execute("""
        SELECT * FROM knowledge_assertions WHERE document_id = ? ORDER BY updated_at DESC
    """, (document_id,)):
        ev_list = links_by_assertion.get(row["assertion_id"], [])
        if max_allowed_offset is not None and not ev_list:
            continue
        item = {
            **dict(row),
            "evidence": ev_list,
        }
        assertions_map[row["assertion_id"]] = item
        all_assertions.append(item)

    entity_rows = db.execute("""
        SELECT * FROM knowledge_entities WHERE document_id = ? AND lifecycle = 'active'
        ORDER BY name ASC
    """, (document_id,)).fetchall()
    entity_row_by_id = {row["entity_id"]: row for row in entity_rows}

    # 严格限制在可见进度范围 text[:max_allowed_offset] 内估算提及频次与首现位置，杜绝后期戏份泄露
    scoped_text = text[:max_allowed_offset] if max_allowed_offset is not None else text
    scoped_len = len(scoped_text)
    freq_sample = scoped_text if scoped_len <= 1_500_000 else (scoped_text[:900_000] + "\n" + scoped_text[-600_000:])
    scale_factor = (scoped_len / max(1, len(freq_sample))) if scoped_len > 1_500_000 else 1.0

    # 预扫描每个原始实体的最早可见偏移（汇总断言、关系、状态账本与原文首现），供 DISCERN 读时投影使用
    raw_first_offsets = {}
    for a in all_assertions:
        if a["subject_kind"] == "entity" and a["verification"] != "rejected":
            sid = a["subject_id"]
            for lk in a["evidence"]:
                if isinstance(lk.get("start_offset"), int):
                    off = lk["start_offset"]
                    if sid not in raw_first_offsets or off < raw_first_offsets[sid]:
                        raw_first_offsets[sid] = off

    raw_rel_rows = db.execute("""
        SELECT * FROM knowledge_relationships WHERE document_id = ? ORDER BY created_at ASC
    """, (document_id,)).fetchall()
    for r in raw_rel_rows:
        a = assertions_map.get(r["assertion_id"])
        if not a or a["verification"] == "rejected":
            continue
        ev_offs = [lk["start_offset"] for lk in a["evidence"] if isinstance(lk.get("start_offset"), int)]
        if ev_offs:
            fo = min(ev_offs)
            for eid_k in (r["source_entity_id"], r["target_entity_id"]):
                if eid_k not in raw_first_offsets or fo < raw_first_offsets[eid_k]:
                    raw_first_offsets[eid_k] = fo

    raw_state_rows = db.execute("""
        SELECT * FROM knowledge_state_ledger
        WHERE document_id = ? AND snapshot_hash = ?
        ORDER BY valid_from_chapter ASC, created_at ASC
    """, (document_id, source["text_hash"])).fetchall()
    for sr in raw_state_rows:
        a = assertions_map.get(sr["assertion_id"])
        if not a or a["verification"] == "rejected":
            continue
        ev_offs = [lk["start_offset"] for lk in a["evidence"] if isinstance(lk.get("start_offset"), int)]
        if ev_offs:
            fo = min(ev_offs)
            eid_k = sr["entity_id"]
            if eid_k not in raw_first_offsets or fo < raw_first_offsets[eid_k]:
                raw_first_offsets[eid_k] = fo

    for row in entity_rows:
        eid = row["entity_id"]
        pos = scoped_text.find(row["name"])
        if pos >= 0 and (eid not in raw_first_offsets or pos < raw_first_offsets[eid]):
            raw_first_offsets[eid] = pos
        if eid not in raw_first_offsets:
            raw_first_offsets[eid] = max(0, char_count - 1)

    # DISCERN 读时动态连通分量决策（Python 层按阅读进度上限激活已揭晓的 Must-link，零剧透且随时可撤销）
    try:
        identity_link_rows = db.execute("""
            SELECT * FROM knowledge_identity_links
            WHERE document_id = ? AND snapshot_hash = ? AND status = 'approved'
        """, (document_id, source["text_hash"])).fetchall()
    except sqlite3.OperationalError:
        identity_link_rows = []

    cluster_info = compute_read_time_clusters(
        entity_rows,
        identity_link_rows,
        max_allowed_offset=max_allowed_offset,
        entity_first_offsets=raw_first_offsets,
        max_chapter_index=max_chapter_index,
    )
    member_to_rep = cluster_info["member_to_rep"]
    components = cluster_info["components"]
    active_identity_links = []
    for lk in cluster_info["active_links"]:
        ea_row = entity_row_by_id.get(lk["entity_a_id"])
        eb_row = entity_row_by_id.get(lk["entity_b_id"])
        rev_ch, _ = _chapter_marker_at(chapter_markers, int(lk.get("reveal_offset") or 0))
        active_identity_links.append({
            **lk,
            "entity_a_name": ea_row["name"] if ea_row is not None else "",
            "entity_b_name": eb_row["name"] if eb_row is not None else "",
            "reveal_chapter_index": rev_ch,
        })

    entity_display_names = {}
    entity_masked_meta = {}
    for rep_id, comp_ids in components.items():
        rep_row = entity_row_by_id[rep_id]
        raw_aliases = json.loads(rep_row["aliases_json"] or "[]")
        raw_reveals = json.loads(rep_row["alias_reveals_json"] or "[]") if "alias_reveals_json" in rep_row.keys() else []
        disp_name, vis_aliases, is_masked = _mask_entity_for_chapter(
            rep_row["name"], raw_aliases, raw_reveals, max_chapter_index,
        )
        # 将连通分量内已揭晓的其他原始实体名与别名合并为当前视角下的展示别名
        extra_aliases = list(vis_aliases)
        for m_id in comp_ids:
            if m_id == rep_id:
                continue
            m_row = entity_row_by_id[m_id]
            m_aliases = json.loads(m_row["aliases_json"] or "[]")
            m_reveals = json.loads(m_row["alias_reveals_json"] or "[]") if "alias_reveals_json" in m_row.keys() else []
            m_disp, m_vis, _ = _mask_entity_for_chapter(m_row["name"], m_aliases, m_reveals, max_chapter_index)
            for cand_al in [m_disp, *m_vis]:
                if cand_al and cand_al != disp_name and cand_al not in extra_aliases:
                    extra_aliases.append(cand_al)
        entity_display_names[rep_id] = disp_name
        entity_masked_meta[rep_id] = (disp_name, extra_aliases[:16], raw_reveals, is_masked)

    relationships = []
    degree_by_eid = Counter()
    earliest_rel_offset_by_eid = {}
    active_chapters_by_eid = defaultdict(set)
    years_seen = []
    for row in raw_rel_rows:
        assertion = assertions_map.get(row["assertion_id"])
        if not assertion or assertion["verification"] == "rejected":
            continue
        src_id = member_to_rep.get(row["source_entity_id"])
        dst_id = member_to_rep.get(row["target_entity_id"])
        if not src_id or not dst_id or src_id == dst_id:
            continue
        if src_id not in entity_display_names or dst_id not in entity_display_names:
            continue
        ev_offsets = [lk["start_offset"] for lk in assertion["evidence"] if isinstance(lk.get("start_offset"), int)]
        first_off = min(ev_offsets) if ev_offsets else 0
        last_off = max(ev_offsets) if ev_offsets else first_off
        ch_idx, ch_title = _chapter_marker_at(chapter_markers, first_off)
        last_ch_idx, last_ch_title = _chapter_marker_at(chapter_markers, last_off)
        if max_chapter_index is not None and ch_idx > int(max_chapter_index):
            continue
        ev_chapters = sorted({
            _chapter_marker_at(chapter_markers, off)[0]
            for off in ev_offsets
        }) or [ch_idx]
        active_chapters_by_eid[src_id].update(ev_chapters)
        active_chapters_by_eid[dst_id].update(ev_chapters)
        year_key = row["year_sort_key"] if "year_sort_key" in row.keys() else None
        if year_key is None:
            year_key = _parse_year_sort_key(row["narrative_stage"], assertion["content"])
        if isinstance(year_key, int):
            years_seen.append(year_key)
        ev_cnt = len(assertion["evidence"])
        degree_by_eid[src_id] += 1
        degree_by_eid[dst_id] += 1
        for eid_k in (src_id, dst_id):
            if eid_k not in earliest_rel_offset_by_eid or first_off < earliest_rel_offset_by_eid[eid_k]:
                earliest_rel_offset_by_eid[eid_k] = first_off
        row_keys = set(row.keys())
        raw_rcat = row["rel_category"] if "rel_category" in row_keys else ""
        raw_rtype = row["rel_type"] if "rel_type" in row_keys else ""
        norm_rel = normalize_rel_triple(
            raw_rcat, raw_rtype, row["label"], row["relation_kind"],
            primary_genre=profile_summary["primary_genre"],
        )
        valid_from_off = int(row["valid_from_offset"]) if ("valid_from_offset" in row_keys and row["valid_from_offset"]) else first_off
        valid_to_off = int(row["valid_to_offset"]) if ("valid_to_offset" in row_keys and row["valid_to_offset"] is not None) else None
        ext_src = (row["extract_source"] if "extract_source" in row_keys and row["extract_source"] else "llm")
        relationships.append({
            "rel_id": row["rel_id"],
            "source_entity_id": src_id,
            "source_name": entity_display_names[src_id],
            "target_entity_id": dst_id,
            "target_name": entity_display_names[dst_id],
            "relation_kind": row["relation_kind"],
            "relation_kind_label": RELATION_KINDS.get(row["relation_kind"], row["relation_kind"]),
            "rel_category": norm_rel["rel_category"],
            "rel_type": norm_rel["rel_type"],
            "label": row["label"],
            "narrative_stage": row["narrative_stage"],
            "first_offset": first_off,
            "first_chapter_index": ch_idx,
            "first_chapter_title": ch_title,
            "last_offset": last_off,
            "last_chapter_index": last_ch_idx,
            "last_chapter_title": last_ch_title,
            "valid_from_offset": valid_from_off,
            "valid_to_offset": valid_to_off,
            "extract_source": ext_src,
            "evidence_chapters": ev_chapters,
            "year_sort_key": year_key,
            "evidence_count": ev_cnt,
            "weight": min(5, max(1, ev_cnt + (1 if row["relation_kind"] != "cooccurrence" else 0))),
            "directed": row["relation_kind"] in DIRECTED_RELATION_KINDS or norm_rel["directed"],
            "assertion": assertion,
        })
    relationships.sort(key=lambda r: (r["first_offset"], r["last_offset"], r["rel_id"]))

    # 预先采集状态账本与事件参与者的活跃章回，支持前端分章/分阶段动态主角重排
    eid_by_term = {}
    for rep_id, comp_ids in components.items():
        eid_by_term[entity_display_names[rep_id]] = rep_id
        for m_id in comp_ids:
            eid_by_term[entity_row_by_id[m_id]["name"]] = rep_id
        for al in entity_masked_meta[rep_id][1]:
            if al:
                eid_by_term.setdefault(al, rep_id)

    state_ledger = []
    earliest_state_offset_by_eid = {}
    for row in raw_state_rows:
        assertion = assertions_map.get(row["assertion_id"])
        if not assertion or assertion["verification"] == "rejected":
            continue
        if max_chapter_index is not None and int(row["valid_from_chapter"]) > int(max_chapter_index):
            continue
        eid = member_to_rep.get(row["entity_id"])
        if not eid or eid not in entity_display_names:
            continue
        st_offsets = [lk["start_offset"] for lk in assertion["evidence"] if isinstance(lk.get("start_offset"), int)]
        if st_offsets:
            min_st_off = min(st_offsets)
            if eid not in earliest_state_offset_by_eid or min_st_off < earliest_state_offset_by_eid[eid]:
                earliest_state_offset_by_eid[eid] = min_st_off
        active_chapters_by_eid[eid].add(int(row["valid_from_chapter"]))
        yr = _parse_year_sort_key(row["time_label"], row["state_value"])
        if isinstance(yr, int):
            years_seen.append(yr)
        state_ledger.append({
            "ledger_id": row["ledger_id"],
            "entity_id": eid,
            "entity_name": entity_display_names[eid],
            "state_category": row["state_category"],
            "state_category_label": STATE_CATEGORIES.get(row["state_category"], row["state_category"]),
            "state_key": row["state_key"],
            "state_value": row["state_value"],
            "thread_status": row["thread_status"],
            "valid_from_chapter": int(row["valid_from_chapter"]),
            "valid_to_chapter": int(row["valid_to_chapter"]) if row["valid_to_chapter"] is not None else None,
            "time_label": row["time_label"],
            "year_sort_key": yr,
            "assertion": assertion,
        })

    foreshadowing_open_count = sum(
        1 for st in state_ledger
        if st["state_category"] == "foreshadowing" and st["thread_status"] == "open"
    )

    events = []
    for row in db.execute("""
        SELECT * FROM knowledge_events WHERE document_id = ? ORDER BY narrative_offset ASC
    """, (document_id,)):
        if max_allowed_offset is not None and int(row["narrative_offset"]) >= max_allowed_offset:
            continue
        assertion = assertions_map.get(row["assertion_id"])
        if not assertion or assertion["verification"] == "rejected":
            continue
        ch_idx, ch_title = _chapter_marker_at(chapter_markers, int(row["narrative_offset"]))
        yr = _parse_year_sort_key(row["time_label"], row["title"], row["summary"])
        if isinstance(yr, int):
            years_seen.append(yr)
        participants = json.loads(row["participants_json"])
        for p_name in participants:
            matched_eid = eid_by_term.get(str(p_name).strip())
            if matched_eid:
                active_chapters_by_eid[matched_eid].add(ch_idx)
        events.append({
            "event_id": row["event_id"],
            "title": row["title"],
            "summary": row["summary"],
            "event_kind": row["event_kind"],
            "event_kind_label": EVENT_KINDS.get(row["event_kind"], row["event_kind"]),
            "narrative_offset": row["narrative_offset"],
            "first_chapter_index": ch_idx,
            "first_chapter_title": ch_title,
            "story_order_hint": row["story_order_hint"],
            "time_label": row["time_label"],
            "year_sort_key": yr,
            "location": row["location"],
            "participants": participants,
            "assertion": assertion,
        })

    interpersonal_rel_kinds = {
        "kinship", "sworn", "master_disciple", "alliance", "conflict",
        "emotion", "hierarchy", "colleague", "mentor", "political_rival",
    }
    interpersonal_deg_by_eid = Counter()
    for r in relationships:
        if r["relation_kind"] in interpersonal_rel_kinds:
            interpersonal_deg_by_eid[r["source_entity_id"]] += 1
            interpersonal_deg_by_eid[r["target_entity_id"]] += 1

    _ORG_PLACE_SUFFIXES = (
        "小队", "团队", "组织", "协会", "学院", "集团", "公司", "基地", "帝国", "王朝", "宗门", "门派",
        "空间", "之城", "采集站", "大楼", "大厦", "宫殿", "城堡", "医院", "学校", "车站", "港口", "码头",
        "大厅", "房间", "密室", "祠堂", "寺庙", "教堂",
    )
    _ITEM_CONCEPT_SUFFIXES = (
        "系统", "计划", "规则", "协议", "指令", "机制", "道具", "武器", "装备", "手枪", "步枪",
        "晶石", "穿甲弹", "流炮", "保护罩", "恶魔", "怪物", "异种", "核心", "兑换", "定位", "布局",
        "之剑", "之书", "古镜", "神像", "石像", "雕像", "飞船", "战舰", "匕首", "蜡烛", "钥匙",
        "卷轴", "书页", "传单", "海报", "灯环", "手环", "腕表", "旋涡", "漩涡", "之力", "冲击", "球",
        "设备", "装置", "仪器", "效果", "分数", "积分", "点数", "能力", "技能", "物品", "器物", "工具",
    )
    _NON_PERSON_SUMMARY_ITEM_RE = re.compile(
        r"^(?!擅长|使用|持有|拥有|携带|精通|掌握|操控|研发|制造|寻找|负责|保护|守护|管理).*(?:的.{0,6}|一种|某种)(?:设备|装置|仪器|道具|武器|物品|器物|载具|飞船|规则物?|效果|机制|能力|技能|现象|资源|系统|工具|装备|药剂|卷轴|书页|传单|海报)$"
    )
    _NON_PERSON_SUMMARY_ORG_RE = re.compile(
        r"^(?!擅长|使用|持有|拥有|携带|精通|掌握|操控|负责|保护|守护|管理|隶属|属于|领导|创立).*(?:的.{0,6}|一座|一处|一个)(?:地点|场所|建筑|大楼|大厦|空间|基地|站点|城市|组织|小队|团队|势力|门派|学院|机构)$"
    )
    _ALLUSION_ONLY_SUMMARY_RE = re.compile(
        r"(?:寓言|典故|神话|传说中|宗教典故|宗教人物|圣经|比喻|引述|历史人物|哲学思辨|思想实验|象征符号|假想对象)"
    )

    # 先收集已知人物名与持有关系，用于为非人物实体确定性归属标注（零捏造）
    known_person_names = []
    for rep_id, comp_ids in components.items():
        r0 = entity_row_by_id[rep_id]
        rk = (r0["entity_kind"] if "entity_kind" in r0.keys() and r0["entity_kind"] else "person")
        dn = entity_display_names[rep_id]
        if rk == "person" and not dn.endswith(_ORG_PLACE_SUFFIXES) and not dn.endswith(_ITEM_CONCEPT_SUFFIXES):
            known_person_names.append(dn)
    known_person_names.sort(key=len, reverse=True)

    owner_from_possesses = defaultdict(list)
    for r in relationships:
        if r["relation_kind"] == "possesses":
            if r["source_name"] not in owner_from_possesses[r["target_entity_id"]]:
                owner_from_possesses[r["target_entity_id"]].append(r["source_name"])

    def _derive_entity_profile(comp_ids, role_summary_text, facts_list, first_ch_title, rep_id):
        saved = {}
        for m_id in comp_ids:
            m_row = entity_row_by_id[m_id]
            if "entity_profile_json" in m_row.keys() and m_row["entity_profile_json"]:
                try:
                    d = json.loads(m_row["entity_profile_json"] or "{}")
                    if isinstance(d, dict):
                        for k in ("origin", "function", "owner"):
                            if not saved.get(k) and str(d.get(k) or "").strip():
                                saved[k] = str(d[k]).strip()[:180]
                except ValueError:
                    pass
        origin = saved.get("origin", "")
        function = saved.get("function", "")
        owner = saved.get("owner", "")

        blob_sents = [role_summary_text] + [f["content"] for f in facts_list[:4]]
        blob_all = "；".join(s for s in blob_sents if s)
        if not owner:
            if owner_from_possesses.get(rep_id):
                owner = "、".join(owner_from_possesses[rep_id][:3])
            else:
                # 仅当文本存在明确归属/持有/使用语境时才归属给人物，避免把世界规则/公共地点误归属给路过人物
                owners_found = []
                for pnm in known_person_names:
                    if len(pnm) < 2 or pnm not in blob_all or pnm in owners_found:
                        continue
                    pat = re.compile(
                        rf"(?:{re.escape(pnm)}[的所]?(?:使用|持有|拥有|携带|佩戴|掌控|抢到|拾得|缴获|带入|拿出|借此|武器|道具|手枪|装备|能力|法宝|所属)|(?:归|属于){re.escape(pnm)})"
                    )
                    if pat.search(blob_all):
                        owners_found.append(pnm)
                    if len(owners_found) >= 2:
                        break
                if owners_found:
                    owner = "、".join(owners_found)
        if not origin:
            origin_cue = next(
                (s for s in blob_sents if s and any(k in s for k in ("来自", "出自", "源于", "缴获", "抢到", "拾得", "获得", "兑换", "属于", "位于", "产生", "创建", "由"))),
                "",
            )
            if origin_cue:
                origin = origin_cue[:160]
            elif first_ch_title:
                origin = f"首次出现于 {first_ch_title}"
        if not function:
            function = (role_summary_text or (facts_list[0]["content"] if facts_list else ""))[:180]
        return {
            "origin": origin or "原文暂未明确交代来历",
            "function": function or "原文暂未明确交代作用",
            "owner": owner or "暂无明确归属",
        }

    entities = []
    for rep_id, comp_ids in components.items():
        row = entity_row_by_id[rep_id]
        comp_set = set(comp_ids)
        disp_name, vis_aliases, raw_reveals, is_masked = entity_masked_meta[rep_id]
        ent_kind = (row["entity_kind"] if "entity_kind" in row.keys() and row["entity_kind"] else "person")
        role_summaries = [entity_row_by_id[m]["role_summary"] for m in comp_ids if entity_row_by_id[m]["role_summary"]]
        role_summary_text = role_summaries[0] if role_summaries else ""
        summary_head_clause = re.split(r"[，；。]", role_summary_text.strip())[0] if role_summary_text else ""
        is_org_suffix = disp_name.endswith(_ORG_PLACE_SUFFIXES) or (
            interpersonal_deg_by_eid[rep_id] == 0 and bool(_NON_PERSON_SUMMARY_ORG_RE.search(summary_head_clause))
        )
        is_item_suffix = disp_name.endswith(_ITEM_CONCEPT_SUFFIXES) or (
            interpersonal_deg_by_eid[rep_id] == 0 and bool(_NON_PERSON_SUMMARY_ITEM_RE.search(summary_head_clause))
        )
        is_owned_item = bool(owner_from_possesses.get(rep_id)) and interpersonal_deg_by_eid[rep_id] == 0
        if ent_kind == "person" and is_org_suffix:
            ent_kind = "org_place"
        elif ent_kind == "person" and (is_item_suffix or is_owned_item):
            ent_kind = "item_rule"
        elif not is_org_suffix and not is_item_suffix and not is_owned_item and any((entity_row_by_id[m]["entity_kind"] or "person") == "person" for m in comp_ids):
            ent_kind = "person"
        elif ent_kind != "person" and not is_org_suffix and not is_item_suffix and not is_owned_item and len(row["name"]) <= 4 and interpersonal_deg_by_eid[rep_id] >= 2:
            ent_kind = "person"

        # 过滤没有具体姓名的泛称/外貌/职业/群体人物，以及无叙事互动的寓言/典故/非活体引述对象；
        # 若人物本身有真实姓名、仅因防剧透滑块被临时掩码为早期代号（is_masked=True），则予以保留！
        if ent_kind == "person" and not is_masked:
            if is_unnamed_generic_person(row["name"]):
                continue
            if interpersonal_deg_by_eid[rep_id] == 0 and _ALLUSION_ONLY_SUMMARY_RE.search(role_summary_text):
                continue

        ent_assertions = [
            a for a in all_assertions
            if a["subject_kind"] == "entity" and a["subject_id"] in comp_set and a["verification"] != "rejected"
        ]
        # 严格接地不变量：人物必须有原文事实或关系（0 出处空壳一律不展示）；非人物若全无依据也不展示
        if ent_kind == "person":
            if not ent_assertions and degree_by_eid[rep_id] == 0:
                continue
        elif not ent_assertions and degree_by_eid[rep_id] == 0 and rep_id not in earliest_state_offset_by_eid:
            continue
        facts = [a for a in ent_assertions if a["claim_type"] in {"explicit_fact", "attribution", "structural"}]
        interpretations = [a for a in ent_assertions if a["claim_type"] in {"inference", "interpretation"}]

        ev_offsets = [
            lk["start_offset"]
            for a in ent_assertions
            for lk in a["evidence"]
            if isinstance(lk.get("start_offset"), int)
        ]
        for off in ev_offsets:
            active_chapters_by_eid[rep_id].add(_chapter_marker_at(chapter_markers, off)[0])
        if rep_id in earliest_rel_offset_by_eid:
            ev_offsets.append(earliest_rel_offset_by_eid[rep_id])
        if rep_id in earliest_state_offset_by_eid:
            ev_offsets.append(earliest_state_offset_by_eid[rep_id])
        for term_cand in [disp_name, *vis_aliases[:4]]:
            if len(term_cand) >= 2:
                fpos = scoped_text.find(term_cand)
                if fpos >= 0:
                    ev_offsets.append(fpos)
        if max_allowed_offset is not None and (not ev_offsets or min(ev_offsets) >= max_allowed_offset):
            continue
        first_off = min(ev_offsets) if ev_offsets else max(0, char_count - 1)
        ch_idx, ch_title = _chapter_marker_at(chapter_markers, first_off)

        raw_mentions = freq_sample.count(disp_name)
        for al in vis_aliases[:6]:
            if len(al) >= 2:
                raw_mentions += freq_sample.count(al)
        mention_count = max(len(ent_assertions), int(round(raw_mentions * scale_factor)))
        deg = int(degree_by_eid[rep_id])
        importance_score = round(deg * 14.0 + len(ent_assertions) * 6.0 + min(mention_count, 800) * 0.25, 2)

        ent_profile = (
            _derive_entity_profile(comp_ids, role_summary_text, facts, ch_title, rep_id)
            if ent_kind != "person"
            else None
        )
        entities.append({
            "entity_id": rep_id,
            "member_entity_ids": comp_ids,
            "name": disp_name,
            "entity_kind": ent_kind,
            "entity_kind_label": ENTITY_KINDS.get(ent_kind, ent_kind),
            "aliases": vis_aliases,
            "alias_reveals": raw_reveals,
            "spoiler_masked": is_masked,
            "role_summary": role_summary_text,
            "entity_profile": ent_profile,
            "facts": facts,
            "interpretations": interpretations,
            "assertion_count": len(ent_assertions),
            "degree": deg,
            "mention_count": mention_count,
            "importance_score": importance_score,
            "first_offset": first_off,
            "first_chapter_index": ch_idx,
            "first_chapter_title": ch_title,
            "active_chapters": sorted(active_chapters_by_eid[rep_id]),
        })
    entities.sort(key=lambda e: (-e["importance_score"], e["first_offset"], e["name"]))
    kept_entity_ids = {e["entity_id"] for e in entities}
    relationships = [
        r for r in relationships
        if r["source_entity_id"] in kept_entity_ids and r["target_entity_id"] in kept_entity_ids
    ]

    revisions = [
        {
            "revision_id": row["revision_id"],
            "action": row["action"],
            "from_entities": json.loads(row["from_entity_ids_json"]),
            "to_entities": json.loads(row["to_entity_ids_json"]),
            "reason": row["reason"],
            "created_at": row["created_at"],
        }
        for row in db.execute("""
            SELECT * FROM knowledge_identity_revisions WHERE document_id = ? ORDER BY created_at DESC LIMIT 30
        """, (document_id,))
    ]

    year_bounds = {"min": min(years_seen), "max": max(years_seen)} if years_seen else None
    scan_coverage = _compute_scan_coverage(db, document_id, source["text_hash"], char_count, chapter_markers)

    # 按 DISCERN 连通分量与当前阅读防剧透进度（max_chapter_index / max_allowed_offset）动态投影 AI 构图蓝图
    raw_blueprint = load_graph_blueprint(db, document_id, source["text_hash"])
    projected_blueprint = None
    if raw_blueprint:
        raw_groups = {
            str(g.get("group_id")): dict(g)
            for g in (raw_blueprint.get("groups") or [])
            if g.get("group_id")
        }
        visible_group_ids = set()
        for gid, g in raw_groups.items():
            v_ch = int(g.get("valid_from_chapter") or 1)
            if max_chapter_index is not None and v_ch > int(max_chapter_index):
                continue
            visible_group_ids.add(gid)

        raw_placements = raw_blueprint.get("node_placements") or {}
        proj_placements = {}
        group_member_counts = Counter()
        for ent in entities:
            rep_id = ent["entity_id"]
            comp_ids = ent.get("member_entity_ids") or [rep_id]
            pl = None
            for cand_id in [rep_id, *comp_ids, ent["name"]]:
                if cand_id in raw_placements:
                    pl = dict(raw_placements[cand_id])
                    break
            if not pl:
                continue
            # 防剧透动态阵营解析：按当前进度仅应用已发生的 group_transitions
            eff_gid = pl.get("group_id")
            for tr in (pl.get("group_transitions") or []):
                if not isinstance(tr, dict):
                    continue
                tr_ch = int(tr.get("from_chapter") or 1)
                tr_off = tr.get("from_offset")
                if max_chapter_index is not None and tr_ch > int(max_chapter_index):
                    continue
                if max_allowed_offset is not None and isinstance(tr_off, int) and tr_off >= max_allowed_offset:
                    continue
                if tr.get("to_group_id") in visible_group_ids:
                    eff_gid = tr.get("to_group_id")
            if eff_gid not in visible_group_ids:
                eff_gid = None
            if eff_gid:
                group_member_counts[eff_gid] += 1
            proj_placements[rep_id] = {
                **pl,
                "group_id": eff_gid,
            }

        # 自动裁剪当前进度下 0 人出场的空阵营容器（保留有子容器的父容器）
        nonempty_groups = {gid for gid, cnt in group_member_counts.items() if cnt > 0}
        for gid in list(nonempty_groups):
            pid = raw_groups.get(gid, {}).get("parent_group_id")
            if pid and pid in visible_group_ids:
                nonempty_groups.add(pid)
        proj_groups = [
            raw_groups[gid]
            for gid in raw_groups
            if gid in nonempty_groups
        ]

        proj_edge_styles = {}
        for raw_pk, st_val in (raw_blueprint.get("edge_styles") or {}).items():
            if not isinstance(st_val, dict):
                continue
            parts = str(raw_pk).split("::")
            if len(parts) == 2:
                ra = member_to_rep.get(parts[0], parts[0])
                rb = member_to_rep.get(parts[1], parts[1])
                if ra in kept_entity_ids and rb in kept_entity_ids and ra != rb:
                    pk_new = f"{ra}::{rb}" if ra <= rb else f"{rb}::{ra}"
                    proj_edge_styles[pk_new] = st_val

        proj_focals = []
        for fid in (raw_blueprint.get("focal_entity_ids") or []):
            mapped = member_to_rep.get(fid, fid)
            if mapped in kept_entity_ids and mapped not in proj_focals:
                proj_focals.append(mapped)

        proj_constraints = []
        for c in (raw_blueprint.get("spatial_constraints") or []):
            if not isinstance(c, dict):
                continue
            nc = dict(c)
            valid_c = True
            for fkey in ("entity", "entity_a", "entity_b", "higher", "lower"):
                if fkey in nc:
                    mapped = member_to_rep.get(nc[fkey], nc[fkey])
                    if mapped not in kept_entity_ids:
                        valid_c = False
                        break
                    nc[fkey] = mapped
            for gkey in ("group_a", "group_b"):
                if gkey in nc and nc[gkey] not in nonempty_groups:
                    valid_c = False
            if "groups" in nc:
                kept_gs = [g for g in (nc["groups"] or []) if g in nonempty_groups]
                if len(kept_gs) < 2:
                    valid_c = False
                else:
                    nc["groups"] = kept_gs
            if valid_c:
                proj_constraints.append(nc)

        projected_blueprint = {
            **raw_blueprint,
            "focal_entity_ids": proj_focals,
            "groups": proj_groups,
            "node_placements": proj_placements,
            "edge_styles": proj_edge_styles,
            "spatial_constraints": proj_constraints,
        }

    return {
        "document_id": document_id,
        "snapshot_hash": source["text_hash"],
        "char_count": char_count,
        "book_profile": profile_summary,
        "scan_coverage": scan_coverage,
        "chapter_markers": [
            {"chapter_index": m["chapter_index"], "start_offset": m["start_offset"], "title": m["title"]}
            for m in chapter_markers
        ],
        "builds": builds,
        "entities": entities,
        "relationships": relationships,
        "identity_links": active_identity_links,
        "graph_blueprint": projected_blueprint,
        "state_ledger": state_ledger,
        "foreshadowing_open_count": foreshadowing_open_count,
        "year_bounds": year_bounds,
        "events": events,
        "revisions": revisions,
    }


def query_knowledge_ledger(
    db,
    document_id,
    *,
    keyword="",
    focus_names=None,
    ledger_categories=None,
    year_min=None,
    year_max=None,
    connect_between=None,
    max_chapter_index=None,
    include_events=True,
):
    """统一时态知识账本与关系寻路查询（严格遵守 max_chapter_index 防剧透锁与马甲遮蔽）。"""
    world = get_narrative_world(db, document_id, max_chapter_index=max_chapter_index)
    kw = str(keyword or "").strip()
    focus_list = [str(n).strip() for n in (focus_names or []) if str(n).strip()]
    cat_set = {str(c).strip() for c in (ledger_categories or []) if str(c).strip()}

    def matches_filter(text_blob):
        if kw and kw not in text_blob:
            if not focus_list or not any(fn in text_blob for fn in focus_list):
                return False
        elif focus_list and not any(fn in text_blob for fn in focus_list):
            return False
        return True

    entities_out = []
    for e in world["entities"]:
        blob = " ".join([e["name"], *e["aliases"], e["role_summary"]])
        if not matches_filter(blob):
            continue
        entities_out.append({
            "name": e["name"],
            "entity_kind": e["entity_kind"],
            "entity_kind_label": e["entity_kind_label"],
            "aliases": e["aliases"],
            "role_summary": e["role_summary"],
            "first_chapter_index": e["first_chapter_index"],
            "spoiler_masked": e["spoiler_masked"],
        })

    rels_out = []
    for r in world["relationships"]:
        yr = r.get("year_sort_key")
        if year_min is not None and (yr is None or yr < int(year_min)):
            continue
        if year_max is not None and (yr is None or yr > int(year_max)):
            continue
        blob = f"{r['source_name']} {r['target_name']} {r['label']} {r['narrative_stage']} {r['assertion']['content']}"
        if not matches_filter(blob):
            continue
        ev0 = r["assertion"]["evidence"][0] if r["assertion"]["evidence"] else None
        rels_out.append({
            "source": r["source_name"],
            "target": r["target_name"],
            "relation_kind": r["relation_kind"],
            "relation_kind_label": r["relation_kind_label"],
            "label": r["label"],
            "stage": r["narrative_stage"],
            "chapter_index": r["first_chapter_index"],
            "year_sort_key": yr,
            "verification": r["assertion"]["verification"],
            "lifecycle": r["assertion"]["lifecycle"],
            "content": r["assertion"]["content"],
            "quote": ev0["quote"] if ev0 else None,
            "start_offset": ev0["start_offset"] if ev0 else None,
        })

    ledger_out = []
    for st in world["state_ledger"]:
        if cat_set and st["state_category"] not in cat_set:
            continue
        yr = st.get("year_sort_key")
        if year_min is not None and (yr is None or yr < int(year_min)):
            continue
        if year_max is not None and (yr is None or yr > int(year_max)):
            continue
        blob = f"{st['entity_name']} {st['state_key']} {st['state_value']} {st['time_label']}"
        if not matches_filter(blob):
            continue
        ev0 = st["assertion"]["evidence"][0] if st["assertion"]["evidence"] else None
        ledger_out.append({
            "entity_name": st["entity_name"],
            "state_category": st["state_category"],
            "state_category_label": st["state_category_label"],
            "state_key": st["state_key"],
            "state_value": st["state_value"],
            "thread_status": st["thread_status"],
            "valid_from_chapter": st["valid_from_chapter"],
            "valid_to_chapter": st["valid_to_chapter"],
            "time_label": st["time_label"],
            "year_sort_key": yr,
            "quote": ev0["quote"] if ev0 else None,
            "start_offset": ev0["start_offset"] if ev0 else None,
        })

    events_out = []
    if include_events:
        for ev in world["events"]:
            yr = ev.get("year_sort_key")
            if year_min is not None and (yr is None or yr < int(year_min)):
                continue
            if year_max is not None and (yr is None or yr > int(year_max)):
                continue
            blob = " ".join([ev["title"], ev["summary"], ev["time_label"], *ev["participants"]])
            if not matches_filter(blob):
                continue
            events_out.append({
                "title": ev["title"],
                "event_kind": ev["event_kind"],
                "chapter_index": ev["first_chapter_index"],
                "offset": ev["narrative_offset"],
                "time_label": ev["time_label"],
                "year_sort_key": yr,
                "participants": ev["participants"],
                "verification": ev["assertion"]["verification"],
                "lifecycle": ev["assertion"]["lifecycle"],
            })

    shortest_path = None
    if isinstance(connect_between, list) and len(connect_between) == 2:
        name_a = str(connect_between[0] or "").strip()
        name_b = str(connect_between[1] or "").strip()
        if name_a and name_b and name_a != name_b:
            adj = defaultdict(list)
            id_by_term = {}
            name_by_id = {}
            for e in world["entities"]:
                eid = e["entity_id"]
                name_by_id[eid] = e["name"]
                id_by_term[e["name"]] = eid
                for al in e["aliases"]:
                    id_by_term.setdefault(al, eid)
            for r in world["relationships"]:
                adj[r["source_entity_id"]].append((r["target_entity_id"], r))
                adj[r["target_entity_id"]].append((r["source_entity_id"], r))
            start_id = id_by_term.get(name_a)
            end_id = id_by_term.get(name_b)
            if start_id and end_id:
                queue = deque([start_id])
                parent = {start_id: None}
                while queue:
                    cur = queue.popleft()
                    if cur == end_id:
                        break
                    for nxt, edge in adj.get(cur, []):
                        if nxt not in parent:
                            parent[nxt] = (cur, edge)
                            queue.append(nxt)
                if end_id in parent:
                    hops = []
                    node = end_id
                    while parent[node] is not None:
                        prev_id, edge = parent[node]
                        hops.append({
                            "from": name_by_id.get(prev_id, ""),
                            "to": name_by_id.get(node, ""),
                            "relation_kind": edge["relation_kind"],
                            "label": edge["label"],
                            "stage": edge["narrative_stage"],
                            "chapter_index": edge["first_chapter_index"],
                        })
                        node = prev_id
                    hops.reverse()
                    shortest_path = {
                        "found": True,
                        "hops_count": len(hops),
                        "path": hops,
                    }
                else:
                    shortest_path = {"found": False, "hops_count": 0, "path": []}

    return {
        "book_profile": world["book_profile"],
        "max_chapter_index": max_chapter_index,
        "foreshadowing_open_count": world["foreshadowing_open_count"],
        "year_bounds": world["year_bounds"],
        "entities": entities_out[:24],
        "relationships": rels_out[:24],
        "state_ledger": ledger_out[:24],
        "events": events_out[:20],
        "shortest_path": shortest_path,
    }


