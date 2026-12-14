"""作品规模与体裁自动画像探针（BookProfiler）及二维自适应策略路由（Harness v2.0）。

纯 Python 3.10+ 标准库实现，零 Token 开销，按 (document_id, snapshot_hash) 缓存画像，
结合当前模型的有效精读窗口与问题意图推荐最佳研究范式（直读 / LLM-Wiki / 混合长窗RAG / Safe RLM）。
"""

import json
import re
from datetime import datetime, timezone

PROFILE_GENRE_LABELS = {
    "fiction_narrative": "小说/虚构叙事",
    "philosophy_psychology": "哲学/心理学/思想专著",
    "biography_nonfiction": "人物传记/历史纪实",
    "mixed_literary": "随笔/综合文集",
}

PROFILE_SHORT_LABELS = {
    "fiction_narrative": "小说",
    "philosophy_psychology": "思想专著",
    "biography_nonfiction": "传记纪实",
    "mixed_literary": "随笔文集",
}

STRATEGY_MODE_LABELS = {
    "auto": "智能自适应",
    "direct_full": "全文直读",
    "llm_wiki": "LLM-Wiki 概念深挖",
    "hybrid_rag": "混合长窗 RAG",
    "safe_rlm": "RLM 全书穷尽扫描",
}

LENGTH_TIER_LABELS = {
    "short": "短篇直读级",
    "medium": "中篇/标准专著级",
    "long": "长篇级",
    "mega": "超长篇巨著级",
}

GRAPH_MODE_LABELS = {
    "compact_short": "书内脉络",
    "concept_argument": "概念与论证",
    "chronicle_network": "编年与人物",
    "narrative_ledger": "人物与关系",
}


def resolve_graph_mode(length_tier, primary_genre):
    if length_tier == "short":
        return "compact_short", GRAPH_MODE_LABELS["compact_short"], True
    if primary_genre == "philosophy_psychology":
        return "concept_argument", GRAPH_MODE_LABELS["concept_argument"], False
    if primary_genre == "biography_nonfiction":
        return "chronicle_network", GRAPH_MODE_LABELS["chronicle_network"], False
    return "narrative_ledger", GRAPH_MODE_LABELS["narrative_ledger"], False

_BP_DIALOGUE_RE = re.compile(r"(?:“[^”]{1,500}”|「[^」]{1,500}」|『[^』]{1,500}』|\"[^\"]{1,500}\")")
_BP_FICTION_TITLE_RE = re.compile(r"(?:第[一二三四五六七八九十百千万0-9]+[回幕折]|楔子|尾声)")
_BP_FICTION_CUE_RE = re.compile(
    r"(?:笑道|说道|问道|叹道|冷笑|低声道|沉声道|点头道|摇头道|心中暗道|眼神|身影|眉头|走廊|客栈|剑光|转身|望向)"
)
_BP_PHILO_TITLE_RE = re.compile(
    r"(?:导论|绪论|序言|引言|导言|总论|结论|附录|命题|公理|原理|哲学|心理|伦理|认识论|存在|逻辑|方法论|论[^\s]{1,10})"
)
_BP_PHILO_CUE_RE = re.compile(
    r"(?:概念|命题|先验|本体|存在主义|理性|感性|潜意识|无意识|防御机制|超我|本我|自我认同|"
    r"意识形态|自由意志|伦理|道德律|价值判断|逻辑推演|前提假设|悖论|二律背反|现象学|物自体|"
    r"辩证|范式|心理机制|认知失调|焦虑|投射|移情|压抑|原型|集体无意识|行为主义|实证|"
    r"所谓|意味着|换言之|由此可见|综上所述|综上所述|反观|批判|论证|假说|学说|定理)"
)
_BP_BIO_TITLE_RE = re.compile(
    r"(?:生平|童年|早年|青年|中年|晚年|流亡|归国|年谱|传记|自传|回忆录|书信|日记|时代|岁月|生涯)"
)
_BP_BIO_CUE_RE = re.compile(
    r"(?:生于|卒于|出生于|逝世于|公元|民国|清末|世纪|年间|传记|年谱|回忆录|书信|日记|"
    r"就任|辞去|出任|毕业|赴美|赴欧|留学|教授|总统|总理|将军|学者|作家|历史学家|史料|考证|手稿)"
)
_BP_YEAR_RE = re.compile(r"(?:1[0-9]{3}|20[0-2][0-9])年")
_BP_EXHAUSTIVE_QUERY_RE = re.compile(
    r"(?:全书所有|所有提到|每一次|历次|全部出现|逐章|穷举|无遗漏|一共出现|全书演变|"
    r"贯穿全书|系统梳理所有|全书各阶段|从头到尾|所有章节|每次出现|全部伏笔|所有人物|"
    r"列出全部|完整统计|全书范围内所有|全面排查)"
)
_BP_SLASH_OVERRIDE_RE = re.compile(r"^\s*/(full|direct|wiki|rag|hybrid|rlm)\b", re.IGNORECASE)


def prepare_book_profile_tables(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS book_profiles (
            document_id TEXT NOT NULL,
            snapshot_hash TEXT NOT NULL,
            char_count INTEGER NOT NULL,
            chapter_count INTEGER NOT NULL,
            length_tier TEXT NOT NULL,
            primary_genre TEXT NOT NULL,
            secondary_genre TEXT NOT NULL,
            dialogue_ratio REAL NOT NULL,
            conceptual_density REAL NOT NULL,
            chronicle_density REAL NOT NULL,
            recommended_strategy TEXT NOT NULL,
            should_suggest_wiki INTEGER NOT NULL DEFAULT 0,
            profile_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (document_id, snapshot_hash)
        )
    """)


def estimate_effective_context_chars(model_name=None, provider=None):
    """估算当前模型在保持高注意力精度下的有效中文字符直读窗口。"""
    if not isinstance(model_name, str) and model_name is not None:
        model_name = getattr(model_name, "model", None)
    if not isinstance(provider, str) and provider is not None:
        provider = getattr(provider, "provider", None)
    name = model_name.lower().strip() if isinstance(model_name, str) else ""
    if any(k in name for k in ("gemini-2", "gemini-3", "gemini-1.5", "claude-3", "claude-4", "sonnet", "opus", "gpt-4.1", "gpt-5", "o3", "o4")):
        return 180_000
    if any(k in name for k in ("deepseek", "qwen", "glm", "kimi", "moonshot", "gpt-4o", "codex", "mistral", "llama-3.3", "llama-4")):
        return 110_000
    if provider in ("codex", "workbuddy"):
        return 120_000
    return 90_000


def compute_short_direct_limit(model_name=None, provider=None):
    """计算当前模型安全的整书直读阈值（默认 35,000 字起，按有效窗口 40% 上浮，硬顶 80,000 字）。"""
    effective = estimate_effective_context_chars(model_name, provider)
    dynamic = int(effective * 0.40)
    return max(35_000, min(80_000, dynamic))


def _sample_text_for_profiling(text, max_sample=45_000):
    """等距抽取前、中、后三个区段样本，保证百万字巨著也能在毫秒级完成画像。"""
    total = len(text)
    if total <= max_sample:
        return text
    part = max_sample // 3
    mid_start = max(part, (total - part) // 2)
    tail_start = max(mid_start + part, total - part)
    return text[:part] + "\n" + text[mid_start:mid_start + part] + "\n" + text[tail_start:]


def compute_book_profile(db, document_id, *, model_name=None, provider=None, force=False):
    """计算或读取缓存的书籍画像（零 Token、按 snapshot_hash 隔离）。"""
    prepare_book_profile_tables(db)
    doc = db.execute("""
        SELECT document_id, title, filename, text_hash, char_count, normalized_text
        FROM source_documents WHERE document_id = ?
    """, (document_id,)).fetchone()
    if doc is None:
        return None

    snapshot_hash = doc["text_hash"]
    short_limit = compute_short_direct_limit(model_name, provider)

    cached = db.execute("""
        SELECT * FROM book_profiles
        WHERE document_id = ? AND snapshot_hash = ?
    """, (document_id, snapshot_hash)).fetchone()
    cached_extra = (json.loads(cached["profile_json"]) if cached and cached["profile_json"] else {}) if cached else {}
    user_locked_genre = cached["primary_genre"] if (cached and cached_extra.get("user_override") and cached["primary_genre"] in PROFILE_GENRE_LABELS) else None

    if not force and cached is not None:
        char_count = int(cached["char_count"])
        length_tier = _classify_length_tier(char_count, short_limit)
        p_genre = cached["primary_genre"]
        recommended = _default_strategy_for_profile(length_tier, p_genre)
        graph_mode, graph_tab_label, skip_bg_idx = resolve_graph_mode(length_tier, p_genre)
        return {
            "document_id": document_id,
            "snapshot_hash": snapshot_hash,
            "title": doc["title"],
            "char_count": char_count,
            "chapter_count": int(cached["chapter_count"]),
            "length_tier": length_tier,
            "length_tier_label": LENGTH_TIER_LABELS[length_tier],
            "short_direct_limit": short_limit,
            "primary_genre": p_genre,
            "primary_genre_label": PROFILE_GENRE_LABELS.get(p_genre, p_genre),
            "short_genre_label": PROFILE_SHORT_LABELS.get(p_genre, "文学"),
            "user_override": bool(cached_extra.get("user_override")),
            "secondary_genre": cached["secondary_genre"],
            "dialogue_ratio": float(cached["dialogue_ratio"]),
            "conceptual_density": float(cached["conceptual_density"]),
            "chronicle_density": float(cached["chronicle_density"]),
            "recommended_strategy": recommended,
            "recommended_strategy_label": STRATEGY_MODE_LABELS[recommended],
            "graph_mode": graph_mode,
            "graph_tab_label": graph_tab_label,
            "skip_background_index": skip_bg_idx,
            "should_suggest_wiki": int(cached["char_count"]) > 12_000,
            "signals": cached_extra.get("signals") or {},
            "updated_at": cached["updated_at"],
        }

    text = doc["normalized_text"] or ""
    char_count = int(doc["char_count"] or len(text))
    chapters = db.execute("""
        SELECT title, start_offset FROM document_chapters
        WHERE document_id = ? ORDER BY start_offset ASC
    """, (document_id,)).fetchall()
    chapter_count = len(chapters)
    chapter_titles = " ".join(str(r["title"] or "") for r in chapters[:160])
    title_and_file = f"{doc['title'] or ''} {doc['filename'] or ''} {chapter_titles}"

    sample = _sample_text_for_profiling(text)
    sample_len = max(1, len(sample))
    per_10k = 10_000.0 / sample_len

    dialogue_chars = sum(len(m.group(0)) for m in _BP_DIALOGUE_RE.finditer(sample))
    dialogue_ratio = round(min(1.0, dialogue_chars / sample_len), 4)
    fiction_cue_rate = len(_BP_FICTION_CUE_RE.findall(sample)) * per_10k
    philo_cue_rate = len(_BP_PHILO_CUE_RE.findall(sample)) * per_10k
    bio_cue_rate = (len(_BP_BIO_CUE_RE.findall(sample)) + len(_BP_YEAR_RE.findall(sample)) * 0.8) * per_10k

    fiction_title_hits = len(_BP_FICTION_TITLE_RE.findall(title_and_file))
    philo_title_hits = len(_BP_PHILO_TITLE_RE.findall(title_and_file))
    bio_title_hits = len(_BP_BIO_TITLE_RE.findall(title_and_file))

    fiction_score = (
        dialogue_ratio * 95.0
        + min(45.0, fiction_cue_rate * 1.4)
        + min(28.0, fiction_title_hits * 3.5)
    )
    philo_score = (
        min(70.0, philo_cue_rate * 2.2)
        + min(30.0, philo_title_hits * 4.5)
        + (12.0 if dialogue_ratio < 0.08 else 0.0)
    )
    bio_score = (
        min(60.0, bio_cue_rate * 2.0)
        + min(32.0, bio_title_hits * 5.0)
        + (8.0 if 0.02 <= dialogue_ratio <= 0.20 else 0.0)
    )

    ranked = sorted(
        [
            ("fiction_narrative", fiction_score),
            ("philosophy_psychology", philo_score),
            ("biography_nonfiction", bio_score),
        ],
        key=lambda item: item[1],
        reverse=True,
    )
    top_genre, top_score = ranked[0]
    second_genre, second_score = ranked[1]
    if user_locked_genre:
        primary_genre = user_locked_genre
        secondary_genre = top_genre if top_genre != primary_genre else second_genre
    elif top_score < 14.0:
        primary_genre = "mixed_literary"
        secondary_genre = top_genre
    else:
        primary_genre = top_genre
        secondary_genre = second_genre if second_score >= 12.0 else "mixed_literary"

    length_tier = _classify_length_tier(char_count, short_limit)
    recommended = _default_strategy_for_profile(length_tier, primary_genre)
    should_suggest_wiki = char_count > 12_000

    conceptual_density = round(philo_cue_rate, 2)
    chronicle_density = round(bio_cue_rate, 2)
    signals = {
        "fiction_score": round(fiction_score, 2),
        "philo_score": round(philo_score, 2),
        "bio_score": round(bio_score, 2),
        "fiction_cue_rate": round(fiction_cue_rate, 2),
        "philo_title_hits": philo_title_hits,
        "bio_title_hits": bio_title_hits,
    }
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    profile_meta = {"signals": signals, "user_override": bool(user_locked_genre)}
    with db:
        db.execute("""
            INSERT INTO book_profiles (
                document_id, snapshot_hash, char_count, chapter_count, length_tier,
                primary_genre, secondary_genre, dialogue_ratio, conceptual_density,
                chronicle_density, recommended_strategy, should_suggest_wiki,
                profile_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(document_id, snapshot_hash) DO UPDATE SET
                char_count = excluded.char_count,
                chapter_count = excluded.chapter_count,
                length_tier = excluded.length_tier,
                primary_genre = excluded.primary_genre,
                secondary_genre = excluded.secondary_genre,
                dialogue_ratio = excluded.dialogue_ratio,
                conceptual_density = excluded.conceptual_density,
                chronicle_density = excluded.chronicle_density,
                recommended_strategy = excluded.recommended_strategy,
                should_suggest_wiki = excluded.should_suggest_wiki,
                profile_json = excluded.profile_json,
                updated_at = excluded.updated_at
        """, (
            document_id, snapshot_hash, char_count, chapter_count, length_tier,
            primary_genre, secondary_genre, dialogue_ratio, conceptual_density,
            chronicle_density, recommended, 1 if should_suggest_wiki else 0,
            json.dumps(profile_meta, ensure_ascii=False), now,
        ))

    graph_mode, graph_tab_label, skip_bg_idx = resolve_graph_mode(length_tier, primary_genre)
    return {
        "document_id": document_id,
        "snapshot_hash": snapshot_hash,
        "title": doc["title"],
        "char_count": char_count,
        "chapter_count": chapter_count,
        "length_tier": length_tier,
        "length_tier_label": LENGTH_TIER_LABELS[length_tier],
        "short_direct_limit": short_limit,
        "primary_genre": primary_genre,
        "primary_genre_label": PROFILE_GENRE_LABELS.get(primary_genre, primary_genre),
        "short_genre_label": PROFILE_SHORT_LABELS.get(primary_genre, "文学"),
        "user_override": bool(user_locked_genre),
        "secondary_genre": secondary_genre,
        "dialogue_ratio": dialogue_ratio,
        "conceptual_density": conceptual_density,
        "chronicle_density": chronicle_density,
        "recommended_strategy": recommended,
        "recommended_strategy_label": STRATEGY_MODE_LABELS[recommended],
        "graph_mode": graph_mode,
        "graph_tab_label": graph_tab_label,
        "skip_background_index": skip_bg_idx,
        "should_suggest_wiki": should_suggest_wiki,
        "signals": signals,
        "updated_at": now,
    }


def set_book_genre(db, document_id, primary_genre):
    """允许用户显式指定/修正书籍类型标识（如小说、传记纪实、思想专著、随笔文集），持久化锁定。"""
    clean_genre = str(primary_genre or "").strip()
    if clean_genre not in PROFILE_GENRE_LABELS:
        raise ValueError("不支持的书籍类型标识。")
    prof = compute_book_profile(db, document_id)
    if prof is None:
        return None
    snapshot_hash = prof["snapshot_hash"]
    length_tier = prof["length_tier"]
    recommended = _default_strategy_for_profile(length_tier, clean_genre)
    should_suggest_wiki = prof["char_count"] > 12_000
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    meta = {"signals": prof.get("signals") or {}, "user_override": True}
    with db:
        db.execute("""
            UPDATE book_profiles
            SET primary_genre = ?, recommended_strategy = ?, should_suggest_wiki = ?,
                profile_json = ?, updated_at = ?
            WHERE document_id = ? AND snapshot_hash = ?
        """, (
            clean_genre, recommended, 1 if should_suggest_wiki else 0,
            json.dumps(meta, ensure_ascii=False), now, document_id, snapshot_hash,
        ))
    return compute_book_profile(db, document_id)


def _classify_length_tier(char_count, short_limit=35_000):
    if char_count <= short_limit:
        return "short"
    if char_count <= 180_000:
        return "medium"
    if char_count <= 600_000:
        return "long"
    return "mega"


def _default_strategy_for_profile(length_tier, primary_genre):
    if length_tier == "short":
        return "direct_full"
    if primary_genre in ("philosophy_psychology", "biography_nonfiction"):
        return "llm_wiki"
    if primary_genre == "mixed_literary" and length_tier == "medium":
        return "llm_wiki"
    return "hybrid_rag"


def parse_strategy_override_from_question(question):
    """支持用户在提问开头使用 /full、/wiki、/rag、/rlm 快捷指令覆盖本轮主导策略。"""
    text = (question or "").strip()
    m = _BP_SLASH_OVERRIDE_RE.match(text)
    if not m:
        return None, text
    tag = m.group(1).lower()
    mapping = {
        "full": "direct_full",
        "direct": "direct_full",
        "wiki": "llm_wiki",
        "rag": "hybrid_rag",
        "hybrid": "hybrid_rag",
        "rlm": "safe_rlm",
    }
    cleaned = text[m.end():].strip() or text
    return mapping.get(tag), cleaned


def resolve_research_strategy(profile, scope_chars, question, depth="deep", requested_mode="auto",
                              model_name=None, provider=None, multi_doc=False):
    """综合「作品画像 × 授权范围字数 × 问题意图 × 用户指导」决议本轮主导策略 Skill。"""
    short_limit = compute_short_direct_limit(model_name, provider)
    effective_tier = _classify_length_tier(scope_chars, short_limit)
    genre = (profile or {}).get("primary_genre", "fiction_narrative")
    genre_label = PROFILE_GENRE_LABELS.get(genre, "文学作品")

    slash_override, cleaned_question = parse_strategy_override_from_question(question)
    mode = (requested_mode or "auto").strip().lower()
    if slash_override and mode == "auto":
        mode = slash_override
    if mode not in STRATEGY_MODE_LABELS:
        mode = "auto"

    exhaustive_query = bool(_BP_EXHAUSTIVE_QUERY_RE.search(cleaned_question or ""))

    if mode != "auto":
        if mode == "direct_full" and scope_chars > 80_000:
            # 超过硬顶安全上限时仍告知原因并建议混合长窗或 RLM，但尊重意图优先给高上下文窗口策略
            resolved = "hybrid_rag"
            reason = (
                f"当前授权范围达 {scope_chars:,} 字（超过单次直读上限 80,000 字），"
                "自动升级为混合长窗 RAG（仍可随时调用 RLM 扫章）。"
            )
        else:
            resolved = mode
            reason = f"按用户显式指导启用「{STRATEGY_MODE_LABELS[resolved]}」（全套工具仍可自由组合）。"
        return {
            "requested_mode": mode,
            "resolved_strategy": resolved,
            "strategy_label": STRATEGY_MODE_LABELS[resolved],
            "genre": genre,
            "genre_label": genre_label,
            "length_tier": effective_tier,
            "length_tier_label": LENGTH_TIER_LABELS[effective_tier],
            "scope_chars": scope_chars,
            "short_direct_limit": short_limit,
            "is_exhaustive_query": exhaustive_query,
            "reason": reason,
            "cleaned_question": cleaned_question,
        }

    # Auto 自适应二维决策
    if not multi_doc and scope_chars <= short_limit:
        resolved = "direct_full"
        reason = f"授权范围共 {scope_chars:,} 字（≤ 直读阈值 {short_limit:,} 字），采用全文直读零检索损耗通读。"
    elif depth == "exhaustive" or (exhaustive_query and effective_tier in ("long", "mega")):
        resolved = "safe_rlm"
        reason = (
            f"识别为{genre_label}（{scope_chars:,} 字）的全局穷尽/全书演变类问题，"
            "启用受控 RLM 并发逐章扫描 + 重点深读。"
        )
    elif genre in ("philosophy_psychology", "biography_nonfiction") or (
        not multi_doc and effective_tier == "medium" and genre == "mixed_literary"
    ):
        resolved = "llm_wiki"
        reason = (
            f"识别为{genre_label}（{scope_chars:,} 字），优先依托 LLM-Wiki 复利概念/论证/人物脉络"
            " + 原文精读核验，答后自动回写知识网。"
        )
    else:
        resolved = "hybrid_rag"
        reason = (
            f"识别为长篇{genre_label}（{scope_chars:,} 字），优先采用混合多路召回 + "
            "4,000–8,000 字长下文场景融合 RAG + Agentic Search 多跳追查。"
        )

    return {
        "requested_mode": "auto",
        "resolved_strategy": resolved,
        "strategy_label": STRATEGY_MODE_LABELS[resolved],
        "genre": genre,
        "genre_label": genre_label,
        "length_tier": effective_tier,
        "length_tier_label": LENGTH_TIER_LABELS[effective_tier],
        "scope_chars": scope_chars,
        "short_direct_limit": short_limit,
        "is_exhaustive_query": exhaustive_query,
        "reason": reason,
        "cleaned_question": cleaned_question,
    }
