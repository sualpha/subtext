"""混合多路召回 + 长下文场景融合 RAG 引擎（Hybrid Long-Context Fusion RAG，Harness v2.1）。

融合四路零依赖信号：
1) 双轴 Okapi BM25 词法召回（核心实体/概念词 queries + 防剧透自动别名展开 + 具象动作/感官/意象扩展词 cue_terms）
   与跨桶邻域双轴协同共现加成（攻克零字面重合的心理/氛围/抽象母题检索）；
2) 本机字符 1/2-gram IDF 加权 TF-IDF 余弦召回（联合 semantic_query 与 cue_terms）；
3) 本书 LLM-Wiki 已核验锚点与叙事知识实体锚点偏移映射；
经倒数秩融合（RRF）定位高价值叙事/论证峰区，向自然段落与句子边界智能扩展至 4,000–8,000 字完整长场景，
并自动合并相邻窗口，消除短切片截断语境的问题。
"""

import json
import math
import re
from collections import Counter, defaultdict

if "hybrid_retrieve_chunks" not in globals():
    try:
        from semantic_index import hybrid_retrieve_chunks
    except ImportError:
        hybrid_retrieve_chunks = None

_HLR_SENTENCE_BOUNDARY_RE = re.compile(r"[。！？；…\n]")
_HLR_ZH_STOPWORDS = frozenset({
    "的", "了", "在", "是", "我", "有", "和", "就", "不", "人", "都", "一", "一个", "上", "也",
    "很", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好", "自己", "这", "那", "什么",
    "怎么", "为什么", "如何", "哪些", "分析", "梳理", "解释", "一下", "全书", "小说", "作品",
})


def _hlr_expand_entity_aliases(db, doc, core_terms, max_aliases=6):
    """零成本从知识图谱自动补全核心实体已揭晓别名（严格遵守防剧透上限，绝不泄露未来真名）。"""
    if not core_terms or db is None:
        return []
    has_ke = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_entities'"
    ).fetchone()
    if has_ke is None:
        return []
    cols = {row[1] for row in db.execute("PRAGMA table_info(knowledge_entities)").fetchall()}
    has_reveals = "alias_reveals_json" in cols
    max_ch = getattr(doc, "max_chapter_index", None)
    sel_sql = (
        "SELECT name, aliases_json, alias_reveals_json FROM knowledge_entities "
        "WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active' LIMIT 120"
        if has_reveals else
        "SELECT name, aliases_json FROM knowledge_entities "
        "WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active' LIMIT 120"
    )
    core_set = set(core_terms)
    aliases_out = []
    seen = set(core_terms)
    for row in db.execute(sel_sql, (doc.document_id, doc.snapshot_hash)):
        name = str(row["name"] or "").strip()
        raw_aliases = [str(a).strip() for a in json.loads(row["aliases_json"] or "[]") if str(a).strip()]
        visible_names = []
        if max_ch is not None and has_reveals:
            reveals = json.loads(row["alias_reveals_json"] or "[]")
            by_al = {
                str(r.get("alias") or "").strip(): int(r.get("reveal_chapter_index", 1))
                for r in reveals if isinstance(r, dict)
            }
            if name and by_al.get(name, 1) <= int(max_ch):
                visible_names.append(name)
            for al in raw_aliases:
                if by_al.get(al, 1) <= int(max_ch):
                    visible_names.append(al)
        else:
            if name:
                visible_names.append(name)
            visible_names.extend(raw_aliases)
        visible_names = [v for v in visible_names if 2 <= len(v) <= 16]
        if not visible_names:
            continue
        if any(v in core_set for v in visible_names):
            added_for_entity = 0
            for v in visible_names:
                if v not in seen:
                    seen.add(v)
                    aliases_out.append(v)
                    added_for_entity += 1
                    if added_for_entity >= 2 or len(aliases_out) >= max_aliases:
                        break
        if len(aliases_out) >= max_aliases:
            break
    return aliases_out


def _hlr_snap_start(full_text, target, min_bound):
    """向自然段落或句末边界微调起点（±240 码点内），避免从半句话开始。"""
    if target <= min_bound:
        return min_bound
    lo = max(min_bound, target - 240)
    hi = min(len(full_text), target + 160)
    chunk = full_text[lo:hi]
    rel = target - lo
    # 优先找换行符
    nl_before = chunk.rfind("\n", 0, rel + 40)
    if nl_before >= 0 and abs((lo + nl_before + 1) - target) <= 240:
        return max(min_bound, lo + nl_before + 1)
    # 其次找句末标点
    best = None
    for m in _HLR_SENTENCE_BOUNDARY_RE.finditer(chunk):
        pos = lo + m.end()
        if best is None or abs(pos - target) < abs(best - target):
            best = pos
    if best is not None and abs(best - target) <= 220:
        return max(min_bound, best)
    return target


def _hlr_snap_end(full_text, target, max_bound):
    """向自然段落或句末边界微调终点（±260 码点内），避免截断人物对话或论证结尾。"""
    if target >= max_bound:
        return max_bound
    lo = max(0, target - 180)
    hi = min(max_bound, target + 260)
    chunk = full_text[lo:hi]
    rel = target - lo
    nl_after = chunk.find("\n", max(0, rel - 40))
    if nl_after >= 0 and lo + nl_after <= max_bound:
        return min(max_bound, lo + nl_after)
    best = None
    for m in _HLR_SENTENCE_BOUNDARY_RE.finditer(chunk):
        pos = lo + m.end()
        if pos <= max_bound and (best is None or abs(pos - target) < abs(best - target)):
            best = pos
    if best is not None and abs(best - target) <= 260:
        return min(max_bound, best)
    return target


def _hlr_chapter_at(chapters, offset):
    found = None
    for ch in chapters:
        if ch["start_offset"] <= offset:
            found = ch["title"]
        else:
            break
    return found


def _hlr_expand_queries(queries, semantic_query=""):
    cleaned = []
    seen = set()
    for q in (queries or []):
        t = str(q or "").strip()
        if 1 <= len(t) <= 40 and t not in seen:
            seen.add(t)
            cleaned.append(t)
    if not cleaned and semantic_query:
        for tok in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,8}", semantic_query):
            if tok not in _HLR_ZH_STOPWORDS and tok not in seen:
                seen.add(tok)
                cleaned.append(tok)
                if len(cleaned) >= 10:
                    break
    return cleaned[:12]


def execute_hybrid_long_rag(
    db,
    doc,
    full_text,
    chapters,
    queries,
    *,
    cue_terms=None,
    semantic_query="",
    range_start=None,
    range_end=None,
    window_chars=5600,
    top_windows=5,
    merge_gap=1200,
    max_merged_chars=11000,
):
    """执行双轴 BM25 + IDF 语义 + 知识锚点 RRF 混合召回与场景边界自适应长上下文合并。"""
    s = doc.scope_start if range_start is None else max(doc.scope_start, int(range_start))
    e = doc.scope_end if range_end is None else min(doc.scope_end, int(range_end))
    if s >= e:
        s, e = doc.scope_start, doc.scope_end

    win_len = max(2400, min(8000, int(window_chars or 5600)))
    max_wins = max(1, min(8, int(top_windows or 5)))
    core_terms = _hlr_expand_queries(queries, semantic_query)
    core_set = set(core_terms)
    cleaned_cues = []
    seen_cues = set(core_set)
    for raw_c in (cue_terms or []):
        c = str(raw_c or "").strip()
        if 1 <= len(c) <= 24 and c not in seen_cues and c not in _HLR_ZH_STOPWORDS:
            seen_cues.add(c)
            cleaned_cues.append(c)
            if len(cleaned_cues) >= 16:
                break
    auto_aliases = _hlr_expand_entity_aliases(db, doc, core_terms, max_aliases=6)
    auto_aliases = [al for al in auto_aliases if al not in seen_cues]
    terms = core_terms
    sem_query = (semantic_query or " ".join(core_terms)).strip()

    bin_size = 800
    lexical_bin_scores = defaultdict(float)
    lexical_bin_terms = defaultdict(set)
    bin_core_terms = defaultdict(set)
    bin_cue_terms = defaultdict(set)
    chapter_hits = Counter()
    channels_used = []

    # --- 通道 1：双轴 Okapi BM25 词法召回 + 自动别名展开 + 跨桶邻域双轴协同加成 ---
    region = full_text[s:e]
    region_len = len(region)
    num_bins = max(1, (region_len + bin_size - 1) // bin_size)
    avg_dl = max(1.0, region_len / float(num_bins))
    k1 = 1.5
    b_norm = 0.75

    weighted_specs = (
        [(t, 1.0, "core") for t in core_terms]
        + [(t, 0.85, "core") for t in auto_aliases]
        + [(t, 0.72, "cue") for t in cleaned_cues]
    )
    if weighted_specs and region_len > 0:
        any_lex_hit = False
        for term, axis_weight, axis_kind in weighted_specs:
            bin_tf = Counter()
            pos = 0
            hits = 0
            while hits < 320:
                idx = region.find(term, pos)
                if idx < 0:
                    break
                b = idx // bin_size
                bin_tf[b] += 1
                if axis_kind == "core":
                    ch_name = _hlr_chapter_at(chapters, s + idx) or "正文"
                    chapter_hits[ch_name] += 1
                hits += 1
                pos = idx + max(1, len(term))
            if not bin_tf:
                continue
            any_lex_hit = True
            df = len(bin_tf)
            bm25_idf = math.log((num_bins - df + 0.5) / (df + 0.5) + 1.0)
            len_bonus = 1.0 + 0.14 * min(len(term), 6)
            for b, tf in bin_tf.items():
                dl = min(bin_size, region_len - b * bin_size)
                denom = tf + k1 * (1.0 - b_norm + b_norm * (dl / avg_dl))
                bm25 = bm25_idf * ((tf * (k1 + 1.0)) / max(1e-9, denom))
                lexical_bin_scores[b] += bm25 * axis_weight * len_bonus
                lexical_bin_terms[b].add(term)
                if axis_kind == "core":
                    bin_core_terms[b].add(term)
                else:
                    bin_cue_terms[b].add(term)

        if any_lex_hit:
            channels_used.append("lexical")
            if cleaned_cues and any(bin_cue_terms.values()):
                channels_used.append("query_expansion")
            # 跨桶邻域（±1 桶 ≈ 2400 字完整场景）协同共现加成：
            # 1) 多核心词同场共现；2) 核心实体/概念 + 具象感官/心理扩展词双轴命中时给予强协同加权！
            boosted_scores = {}
            for b, base_score in lexical_bin_scores.items():
                same_core = bin_core_terms.get(b, set())
                same_cue = bin_cue_terms.get(b, set())
                near_core = set(same_core)
                near_cue = set(same_cue)
                for nb in (b - 1, b + 1):
                    if nb in bin_core_terms:
                        near_core.update(bin_core_terms[nb])
                    if nb in bin_cue_terms:
                        near_cue.update(bin_cue_terms[nb])
                mult = 1.0
                if len(same_core) >= 2:
                    mult *= (1.0 + 0.38 * min(4, len(same_core) - 1))
                elif len(near_core) >= 2:
                    mult *= (1.0 + 0.18 * min(3, len(near_core) - 1))
                if (same_core and near_cue) or (same_cue and near_core):
                    mult *= (1.0 + 0.52 * min(3, len(near_cue)))
                elif len(same_cue) >= 2:
                    mult *= (1.0 + 0.25 * min(3, len(same_cue) - 1))
                boosted_scores[b] = base_score * mult
            lexical_bin_scores = boosted_scores

    # --- 通道 2：统一混合语义召回（FTS5 双列 1/2-gram BM25F + Dense BLOB 精确点积，支持 local_bge 与已配置向量空间） ---
    semantic_bin_scores = defaultdict(float)
    combined_sem_query = " ".join(part for part in (sem_query, " ".join(cleaned_cues)) if part).strip()
    if combined_sem_query and hybrid_retrieve_chunks is not None:
        retrieved = hybrid_retrieve_chunks(
            db,
            doc.document_id,
            combined_sem_query,
            range_start=s,
            range_end=e,
            top_k=80,
            strict=False,
            allow_external_query=False,
        )
        if retrieved.get("hits"):
            channels_used.append("semantic")
            for ch_name in retrieved.get("channels") or ():
                if ch_name not in channels_used:
                    channels_used.append(ch_name)
            for hit in retrieved["hits"]:
                c_start = int(hit["start_offset"])
                c_end = int(hit["end_offset"])
                mid = (max(s, c_start) + min(e, c_end)) // 2
                b = (mid - s) // bin_size
                sim = float(hit.get("score") or 0.0)
                if sim > semantic_bin_scores[b]:
                    semantic_bin_scores[b] = sim

    # --- 通道 3：LLM-Wiki 复利知识锚点 + 叙事知识图谱锚点映射 ---
    knowledge_bin_scores = defaultdict(float)
    search_tokens = [t.lower() for t in (core_terms + auto_aliases + cleaned_cues) if len(t) >= 2]
    if not search_tokens and sem_query:
        search_tokens = [t.lower() for t in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,8}", sem_query)[:8]]

    has_wiki = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'llm_wiki_pages'"
    ).fetchone()
    if has_wiki is not None and search_tokens:
        wiki_rows = db.execute("""
            SELECT title, summary, markdown_body, anchors_json, verification_tier
            FROM llm_wiki_pages
            WHERE document_id = ? AND snapshot_hash = ?
        """, (doc.document_id, doc.snapshot_hash)).fetchall()
        for r in wiki_rows:
            hay = f"{r['title'] or ''} {r['summary'] or ''} {(r['markdown_body'] or '')[:600]}".lower()
            overlap = sum(1 for tok in search_tokens if tok in hay)
            if overlap <= 0:
                continue
            try:
                anchors = json.loads(r["anchors_json"] or "[]")
            except ValueError:
                anchors = []
            tier_boost = 1.4 if r["verification_tier"] == "verified" else 0.9
            for anc in anchors:
                if not isinstance(anc, dict):
                    continue
                a_start = int(anc.get("start_offset", -1))
                if s <= a_start < e:
                    b = (a_start - s) // bin_size
                    knowledge_bin_scores[b] += overlap * tier_boost

    has_ke = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_assertions'"
    ).fetchone()
    has_kel = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_evidence_links'"
    ).fetchone()
    if has_ke is not None and has_kel is not None and search_tokens:
        ke_rows = db.execute("""
            SELECT a.content, l.start_offset, l.end_offset
            FROM knowledge_assertions a
            JOIN knowledge_evidence_links l
              ON l.assertion_id = a.assertion_id
             AND l.assertion_revision = a.revision
            WHERE a.document_id = ? AND a.snapshot_hash = ?
              AND a.lifecycle = 'active' AND a.verification != 'rejected'
              AND l.stance = 'support'
              AND l.start_offset >= ? AND l.start_offset < ?
            LIMIT 200
        """, (doc.document_id, doc.snapshot_hash, s, e)).fetchall()
        for r in ke_rows:
            stmt = (r["content"] or "").lower()
            overlap = sum(1 for tok in search_tokens if tok in stmt)
            if overlap > 0:
                b = (int(r["start_offset"]) - s) // bin_size
                knowledge_bin_scores[b] += overlap * 1.1

    if knowledge_bin_scores:
        channels_used.append("wiki_knowledge")

    # --- RRF（Reciprocal Rank Fusion）跨通道融合 ---
    rrf_scores = defaultdict(float)
    bin_channels = defaultdict(set)
    rrf_k = 50.0

    for chan_name, score_map, weight in (
        ("lexical", lexical_bin_scores, 1.15),
        ("semantic", semantic_bin_scores, 1.0),
        ("wiki_knowledge", knowledge_bin_scores, 0.95),
    ):
        if not score_map:
            continue
        ordered = sorted(score_map.items(), key=lambda kv: kv[1], reverse=True)
        for rank, (b, _) in enumerate(ordered[:100], start=1):
            rrf_scores[b] += weight / (rrf_k + rank)
            bin_channels[b].add(chan_name)

    if not rrf_scores:
        return {
            "ok": True,
            "document_id": doc.document_id,
            "work_title": doc.title,
            "channels_used": channels_used,
            "queries": terms,
            "cue_terms": cleaned_cues,
            "auto_aliases": auto_aliases,
            "window_count": 0,
            "merged_count": 0,
            "chapter_distribution": [],
            "windows": [],
            "hint": "在当前授权范围内未命中相关词法/语义/Wiki 热点，建议补充具象动作或意象扩展词（cue_terms）、更换别名，或调用 rlm_map_chapters 逐章扫描。",
        }

    # --- 峰值选取 + 场景边界自适应膨胀 + 相邻窗口无缝合并 ---
    ranked_bins = sorted(rrf_scores.items(), key=lambda kv: kv[1], reverse=True)
    selected_spans = []
    half = win_len // 2

    for b, score in ranked_bins:
        center = s + b * bin_size + bin_size // 2
        raw_start = max(s, center - half)
        raw_end = min(e, raw_start + win_len)
        raw_start = max(s, raw_end - win_len)
        snapped_start = _hlr_snap_start(full_text, raw_start, s)
        snapped_end = _hlr_snap_end(full_text, raw_end, e)
        if snapped_end <= snapped_start:
            continue

        # 检查是否与已选区间重叠或接近（可合并）
        merged_into_existing = False
        for span in selected_spans:
            gap = max(snapped_start - span["end"], span["start"] - snapped_end)
            if gap <= merge_gap:
                new_start = min(span["start"], snapped_start)
                new_end = max(span["end"], snapped_end)
                if new_end - new_start <= max_merged_chars:
                    span["start"] = new_start
                    span["end"] = new_end
                    span["score"] = max(span["score"], score) + 0.002
                    span["channels"].update(bin_channels[b])
                    span["matched_terms"].update(lexical_bin_terms.get(b, set()))
                    span["merged_parts"] += 1
                    merged_into_existing = True
                    break
        if not merged_into_existing:
            if len(selected_spans) >= max_wins:
                # 仍允许后续更高覆盖度热点合并入已有区间，但不新增槽位
                continue
            selected_spans.append({
                "start": snapped_start,
                "end": snapped_end,
                "score": score,
                "channels": set(bin_channels[b]),
                "matched_terms": set(lexical_bin_terms.get(b, set())),
                "merged_parts": 1,
            })

    # 最终按原文先后顺序排列（便于模型按叙事/论证时间线连贯阅读）
    selected_spans.sort(key=lambda sp: sp["start"])
    windows = []
    merged_count = 0
    for idx, sp in enumerate(selected_spans, start=1):
        if sp["merged_parts"] > 1:
            merged_count += 1
        seg = full_text[sp["start"]:sp["end"]]
        windows.append({
            "window_index": idx,
            "chapter": _hlr_chapter_at(chapters, sp["start"]),
            "start_offset": sp["start"],
            "end_offset": sp["end"],
            "char_length": len(seg),
            "rrf_score": round(sp["score"], 5),
            "channels": sorted(sp["channels"]),
            "matched_terms": sorted(sp["matched_terms"])[:8],
            "merged_parts": sp["merged_parts"],
            "text": seg,
        })

    chapter_dist = [
        {"chapter": ch, "hits": cnt}
        for ch, cnt in chapter_hits.most_common(12)
    ]
    return {
        "ok": True,
        "document_id": doc.document_id,
        "work_title": doc.title,
        "channels_used": channels_used,
        "queries": terms,
        "cue_terms": cleaned_cues,
        "auto_aliases": auto_aliases,
        "window_count": len(windows),
        "merged_count": merged_count,
        "total_chars_returned": sum(w["char_length"] for w in windows),
        "chapter_distribution": chapter_dist,
        "windows": windows,
    }


_PPR_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_PPR_BAD_EDGE_CHARS = frozenset("的了是在有和就不人都一也这那我你他她着过被把让给向从到对跟同与或而但可会能要没无之乎者也矣焉哉所其以于为块枚个只条把张件种些处里中上下前后左右")


def _ppr_extract_clue_ngrams(text_slice):
    """在种子命中邻域内提取 2-4 字中文滑动候选词，避免中文无空格被贪婪正则切碎专名。"""
    out = set()
    for m in _PPR_CJK_RUN_RE.finditer(text_slice):
        run = m.group(0)
        n = len(run)
        for length in (4, 3, 2):
            if n < length:
                continue
            for i in range(n - length + 1):
                tok = run[i:i + length]
                if tok in _HLR_ZH_STOPWORDS:
                    continue
                if tok[0] in _PPR_BAD_EDGE_CHARS or tok[-1] in _PPR_BAD_EDGE_CHARS:
                    continue
                out.add(tok)
    return out


def execute_ppr_multihop_search(
    db,
    doc,
    full_text,
    chapters,
    seed_terms,
    *,
    query_text="",
    range_start=None,
    range_end=None,
    top_windows=4,
    window_chars=3600,
    max_chapter_index=None,
):
    """零依赖 HippoRAG 2 风格二分图 Personalized PageRank（PPR）+ 稀有线索词跨章多跳桥接检索。

    在「实体/概念/稀有桥接词 ↔ 原文场景桶」二分图（叠加知识图谱实体边）上运行阻尼系数 0.85 的 PPR，
    既可用于哲学/心理学专著跨章概念原理联想，也可用于长篇/烧脑小说跨百章伏笔与道具暗线追查。
    严格遵守 doc.scope_start / doc.scope_end 与 max_chapter_index 防剧透硬锁。
    """
    s = doc.scope_start if range_start is None else max(doc.scope_start, int(range_start))
    e = doc.scope_end if range_end is None else min(doc.scope_end, int(range_end))
    if s >= e:
        s, e = doc.scope_start, doc.scope_end

    seeds = _hlr_expand_queries(seed_terms, query_text)
    if not seeds:
        return {
            "ok": False,
            "error": "请提供至少 1 个种子词（seed_terms）或查询描述（query_text）。",
        }

    region = full_text[s:e]
    span = len(region)
    bin_size = 1200
    num_bins = max(1, (span + bin_size - 1) // bin_size)

    # 1) 定位种子词在授权区间内的初始命中桶与局部邻域
    term_bins = defaultdict(set)  # term -> set(bin_id)
    seed_hit_bins = set()
    seed_hit_offsets = []
    for term in seeds:
        pos = 0
        hits = 0
        while hits < 220:
            idx = region.find(term, pos)
            if idx < 0:
                break
            b = idx // bin_size
            term_bins[term].add(b)
            seed_hit_bins.add(b)
            if len(seed_hit_offsets) < 18:
                seed_hit_offsets.append(idx)
            hits += 1
            pos = idx + max(1, len(term))

    # 2) 从知识图谱加载已校验实体与关系（严格遵守防剧透上限，绝不注入未揭晓真名）
    entity_edges = defaultdict(set)  # term_a -> set(term_b)
    has_ke = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_entities'"
    ).fetchone()
    if has_ke is not None:
        id_to_name = {}
        cols = {row[1] for row in db.execute("PRAGMA table_info(knowledge_entities)").fetchall()}
        has_reveals = "alias_reveals_json" in cols
        sel_sql = (
            "SELECT entity_id, name, aliases_json, alias_reveals_json FROM knowledge_entities "
            "WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active' LIMIT 80"
            if has_reveals else
            "SELECT entity_id, name, aliases_json FROM knowledge_entities "
            "WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active' LIMIT 80"
        )
        for row in db.execute(sel_sql, (doc.document_id, doc.snapshot_hash)):
            name = row["name"]
            aliases = json.loads(row["aliases_json"] or "[]")
            if max_chapter_index is not None and has_reveals:
                reveals = json.loads(row["alias_reveals_json"] or "[]")
                by_al = {str(r.get("alias") or ""): int(r.get("reveal_chapter_index", 1)) for r in reveals if isinstance(r, dict)}
                if by_al.get(name, 1) > int(max_chapter_index):
                    known = [a for a in aliases if by_al.get(a, 1) <= int(max_chapter_index)]
                    if not known:
                        continue
                    name = known[0]
            if len(name) >= 2:
                id_to_name[row["entity_id"]] = name

        if id_to_name:
            rel_cols = {row[1] for row in db.execute("PRAGMA table_info(knowledge_relationships)").fetchall()}
            has_rel_ch = "chapter_index" in rel_cols
            for r in db.execute("""
                SELECT r.source_entity_id, r.target_entity_id, a.assertion_id
                FROM knowledge_relationships r
                JOIN knowledge_assertions a ON a.assertion_id = r.assertion_id
                WHERE r.document_id = ? AND r.snapshot_hash = ? AND a.verification != 'rejected'
                LIMIT 160
            """, (doc.document_id, doc.snapshot_hash)):
                if max_chapter_index is not None and has_rel_ch:
                    lk = db.execute(
                        "SELECT MIN(start_offset) FROM knowledge_evidence_links WHERE assertion_id = ?",
                        (r["assertion_id"],),
                    ).fetchone()
                    if lk is None or lk[0] is None or int(lk[0]) >= e:
                        continue
                na = id_to_name.get(r["source_entity_id"])
                nb = id_to_name.get(r["target_entity_id"])
                if na and nb and na != nb:
                    entity_edges[na].add(nb)
                    entity_edges[nb].add(na)

        # 将与种子词直接相连或在种子桶中出现的图谱实体纳入二分图节点
        candidate_entities = set()
        for seed in seeds:
            for nb in entity_edges.get(seed, ()):
                candidate_entities.add(nb)
        for nm in list(id_to_name.values())[:40]:
            if nm in term_bins:
                continue
            if nm in candidate_entities or any(nm in region[b * bin_size:(b + 1) * bin_size] for b in list(seed_hit_bins)[:10]):
                pos = 0
                hits = 0
                while hits < 140:
                    idx = region.find(nm, pos)
                    if idx < 0:
                        break
                    term_bins[nm].add(idx // bin_size)
                    hits += 1
                    pos = idx + len(nm)

    # 3) 零模型成本「稀有桥接线索词」自动发现（Bridge Expansion：在种子命中前后邻域滑动抽 2-4 字稀有专名）
    bridge_candidates = Counter()
    for hit_off in seed_hit_offsets[:12]:
        ctx = region[max(0, hit_off - 160): min(span, hit_off + 200)]
        for tok in _ppr_extract_clue_ngrams(ctx):
            if tok in term_bins or any(tok in sd or sd in tok for sd in seeds):
                continue
            bridge_candidates[tok] += 1

    max_common_bins = max(3, int(num_bins * 0.18))
    # 优先保留更长的稀有复合专名（如「九幽寒玉」优先于子串「九幽」/「寒玉」）
    ranked_cands = sorted(
        bridge_candidates.items(),
        key=lambda item: (-len(item[0]), -item[1], item[0]),
    )
    rare_bridges = []  # list[(tok, bins_set)]
    for tok, _cnt in ranked_cands[:180]:
        if len(rare_bridges) >= 24:
            break
        if any(tok in existing_tok for existing_tok, _ in rare_bridges):
            continue
        bins_for_tok = set()
        pos = 0
        while len(bins_for_tok) <= max_common_bins + 1:
            idx = region.find(tok, pos)
            if idx < 0:
                break
            bins_for_tok.add(idx // bin_size)
            pos = idx + len(tok)
        if 2 <= len(bins_for_tok) <= max_common_bins:
            rare_bridges.append((tok, bins_for_tok))
            term_bins[tok] = bins_for_tok

    # 4) 组装稀疏图并执行 15 轮 Personalized PageRank（alpha = 0.85）
    adj = defaultdict(list)  # node_id -> list[(neighbor_id, weight)]
    bin_terms_map = defaultdict(set)
    for term, bins_set in term_bins.items():
        if not bins_set:
            continue
        t_node = f"T:{term}"
        idf = 1.0 + math.log(1.0 + num_bins / (len(bins_set) + 1.0))
        for b in bins_set:
            b_node = f"B:{b}"
            adj[t_node].append((b_node, idf))
            adj[b_node].append((t_node, idf))
            bin_terms_map[b].add(term)

    for na, nbs in entity_edges.items():
        ta = f"T:{na}"
        if ta not in adj:
            continue
        for nb in nbs:
            tb = f"T:{nb}"
            if tb in adj:
                adj[ta].append((tb, 1.8))

    if not adj:
        return {
            "ok": True,
            "document_id": doc.document_id,
            "work_title": doc.title,
            "seed_terms": seeds,
            "bridge_terms_discovered": [],
            "window_count": 0,
            "total_chars_returned": 0,
            "windows": [],
            "note": "当前授权范围内未命中种子词，建议更换别名或放宽关键词。",
        }

    seed_nodes = [f"T:{t}" for t in seeds if f"T:{t}" in adj]
    if not seed_nodes:
        seed_nodes = list(adj.keys())[:4]

    # 归一化出边权重
    norm_adj = {}
    for u, nbrs in adj.items():
        total_w = sum(w for _, w in nbrs) or 1.0
        norm_adj[u] = [(v, w / total_w) for v, w in nbrs]

    restart = {u: 1.0 / len(seed_nodes) for u in seed_nodes}
    scores = dict(restart)
    alpha = 0.85
    for _ in range(15):
        nxt = {u: (1.0 - alpha) * w for u, w in restart.items()}
        for u, sc in scores.items():
            if sc <= 1e-9:
                continue
            for v, prob in norm_adj.get(u, ()):
                nxt[v] = nxt.get(v, 0.0) + alpha * sc * prob
        scores = nxt

    # 5) 挑选高分多跳场景桶（优先保留至少 1 个跨章多跳桥接桶，避免全部挤在首轮直命桶）
    ranked_bins = sorted(
        [(sc, int(nid[2:])) for nid, sc in scores.items() if nid.startswith("B:")],
        reverse=True,
    )
    direct_bins = [(sc, b) for sc, b in ranked_bins if b in seed_hit_bins]
    bridge_bins = [(sc, b) for sc, b in ranked_bins if b not in seed_hit_bins]

    win_len = max(1800, min(6000, int(window_chars or 3600)))
    max_wins = max(1, min(6, int(top_windows or 4)))

    # 平衡编排：先取高分多跳桥接桶（最多占一半），再补高分直命桶
    ordered_picks = []
    bridge_quota = min(len(bridge_bins), max(1, max_wins // 2))
    ordered_picks.extend((sc, b, True) for sc, b in bridge_bins[:bridge_quota])
    ordered_picks.extend((sc, b, False) for sc, b in direct_bins[:max_wins])
    ordered_picks.extend((sc, b, True) for sc, b in bridge_bins[bridge_quota:max_wins])

    selected = []
    for sc, b, is_bridge in ordered_picks:
        if len(selected) >= max_wins:
            break
        center = s + b * bin_size + bin_size // 2
        half = win_len // 2
        w_s = _hlr_snap_start(full_text, max(s, center - half), s)
        w_e = _hlr_snap_end(full_text, min(e, w_s + win_len), e)
        if any(not (w_e <= prev["start"] or w_s >= prev["end"]) for prev in selected):
            continue
        matched = sorted(bin_terms_map.get(b, set()))
        bridges = [t for t in matched if t not in seeds]
        selected.append({
            "start": w_s,
            "end": w_e,
            "score": sc,
            "is_bridge": is_bridge,
            "matched_terms": matched[:8],
            "bridge_terms": bridges[:6],
        })

    selected.sort(key=lambda item: item["start"])
    top_bridge_terms = [
        nid[2:]
        for nid, _ in sorted(
            [(nid, sc) for nid, sc in scores.items() if nid.startswith("T:") and nid[2:] not in seeds],
            key=lambda x: -x[1],
        )[:12]
    ]
    windows = []
    for idx, sp in enumerate(selected, start=1):
        seg = full_text[sp["start"]:sp["end"]]
        windows.append({
            "window_index": idx,
            "chapter": _hlr_chapter_at(chapters, sp["start"]),
            "start_offset": sp["start"],
            "end_offset": sp["end"],
            "char_length": len(seg),
            "ppr_score": round(sp["score"], 6),
            "is_multihop_bridge": sp["is_bridge"],
            "bridge_terms": sp["bridge_terms"],
            "matched_terms": sp["matched_terms"],
            "text": seg,
        })
    return {
        "ok": True,
        "document_id": doc.document_id,
        "work_title": doc.title,
        "seed_terms": seeds,
        "bridge_terms_discovered": top_bridge_terms,
        "graph_nodes_count": len(norm_adj),
        "window_count": len(windows),
        "total_chars_returned": sum(w["char_length"] for w in windows),
        "windows": windows,
    }
