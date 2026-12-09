"""Knowledge Engine 入口门面（供 Research Harness 查询人物/事实与复利回写）。

统一复用 `knowledge_store` 与 `knowledge_projection`，保持原文锚点与版本隔离不变量（INV-01–INV-18）；
独立「人物关系图谱」界面已全面退役，面向人类的主题理解与关系可视化已统一收敛至右侧 AI 研究侧栏的十形态「主题导图」（`backend/research/topic_maps.py` 与 `render_topic_map`）。
"""

import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

if "CancelToken" not in globals():
    from agent_runtime import CancelToken, ctl, read_agent_request, run_cancellable
if "MarkdownExportError" not in globals():
    from markdown_export import chapter_title_at
if "EngineError" not in globals():
    from engine_settings import (
        EngineError, MeteredModel, StructuredModel, resolve_task_profile, structured_schema, task_model_error,
    )
if "compute_book_profile" not in globals():
    try:
        from book_profiler import compute_book_profile, resolve_graph_mode
    except ImportError:
        compute_book_profile = None
        resolve_graph_mode = None
if "REL_TYPE_SPECS" not in globals():
    from symbolic_rules import (
        BIO_REL_TYPES, FICTION_REL_TYPES, PHILO_REL_TYPES,
        REL_CATEGORIES, REL_TYPE_SPECS,
        is_transient_action_label, normalize_rel_triple, validate_symbolic_and_risk,
    )
if "prepare_discern_tables" not in globals():
    from discern_projection import (
        apply_graphiti_edge_invalidation, compute_read_time_clusters,
        is_unnamed_generic_person, prepare_discern_tables, record_rule_flag,
        revoke_identity_link, strip_person_title_affix, upsert_identity_link,
    )
if "commit_knowledge_proposal" not in globals():
    from knowledge_store import (
        CLAIM_TYPES_ALLOWED, DIRECTED_RELATION_KINDS, ENTITY_KINDS, EVENT_KINDS, EXTRACT_PROMPT,
        EXTRACT_PROMPT_BY_GENRE, EXTRACT_REVIEW_PROMPT, EXTRACT_REVIEW_SCHEMA,
        GENRE_RELATION_KINDS, KNOWLEDGE_METHOD_VERSION, KnowledgeError, RELATION_KINDS,
        RISK_REVIEW_PROMPT, RISK_REVIEW_SCHEMA, STATE_CATEGORIES, _ACTION_VERB_DEMOTE_RE,
        _chapter_marker_at, _compute_scan_coverage, _interval_overlap_len,
        _load_chapter_markers, _locate_from_segments_or_quote, _mask_entity_for_chapter,
        _merge_intervals, _normalize_alias_reveals, _parse_year_sort_key,
        _profile_summary_for_doc, _segment_excerpt_sentences, build_extract_schema,
        commit_knowledge_proposal, deduplicate_evidence_anchors, import_curated_bundle,
        load_doc, load_graph_blueprint, merge_entities, prepare_knowledge_tables,
        resolve_quote_anchor, review_assertion, save_graph_blueprint, sha256_str,
        split_entity, validate_grounding_closure,
        verify_anchor_in_doc, writeback_verified_turn_to_knowledge,
    )
if "get_narrative_world" not in globals():
    from knowledge_projection import (
        _prescreen_cast_and_scenes, _prescreen_nonfiction_scenes,
        get_narrative_world, query_knowledge_ledger,
    )


def _unscanned_subranges(text, merged_intervals, start, end, min_span=40):
    if not merged_intervals:
        return [(start, end)]
    out = []
    cursor = start
    for s, e in merged_intervals:
        if e <= cursor:
            continue
        if s >= end:
            break
        if s > cursor:
            seg_e = min(s, end)
            if seg_e - cursor >= min_span and text[cursor:seg_e].strip():
                out.append((cursor, seg_e))
        cursor = max(cursor, e)
    if cursor < end and end - cursor >= min_span and text[cursor:end].strip():
        out.append((cursor, end))
    return out


def _build_fulltext_excerpts(db, source, subranges, chapter_markers, max_excerpt_chars=3_200):
    """按自然章回与换行边界构建 100% 连续无漏字的全文本精扫窗口。"""
    text = source["normalized_text"]
    document_id = source["document_id"]
    excerpts = []

    def append_piece(p_start, p_end, ch_title):
        cur = p_start
        while cur < p_end:
            if p_end - cur <= max_excerpt_chars:
                right = p_end
            else:
                target = cur + int(max_excerpt_chars * 0.86)
                nl = text.rfind("\n", cur + int(max_excerpt_chars * 0.55), min(p_end, cur + max_excerpt_chars))
                if nl > cur:
                    right = nl + 1
                else:
                    right = min(p_end, target)
            snippet = text[cur:right]
            if snippet.strip():
                excerpts.append({
                    "index": len(excerpts),
                    "start_offset": cur,
                    "end_offset": right,
                    "quote_hash": sha256_str(snippet),
                    "chapter": ch_title or chapter_title_at(db, document_id, cur),
                    "text": snippet,
                })
            cur = right

    for r_start, r_end in subranges:
        if chapter_markers:
            overlapping = [m for m in chapter_markers if m["end_offset"] > r_start and m["start_offset"] < r_end]
            if overlapping:
                for idx, m in enumerate(overlapping):
                    cs = r_start if (idx == 0 and m["start_offset"] - r_start <= 240) else max(r_start, m["start_offset"])
                    if idx == 0 and cs > r_start and text[r_start:cs].strip():
                        append_piece(r_start, cs, None)
                    ce = min(r_end, m["end_offset"])
                    if ce > cs:
                        append_piece(cs, ce, m["title"])
                continue
        append_piece(r_start, r_end, None)
    return excerpts


def _group_excerpts_into_batches(all_excerpts, scan_mode="sample"):
    if not all_excerpts:
        return [[]]
    if scan_mode != "full_text":
        batch_size = 6
        return [all_excerpts[i:i + batch_size] for i in range(0, len(all_excerpts), batch_size)]
    batches = []
    cur_batch = []
    cur_chars = 0
    max_batch_chars = 9_600
    max_batch_items = 4
    for ex in all_excerpts:
        ex_len = ex["end_offset"] - ex["start_offset"]
        discontiguous = bool(cur_batch and (ex["start_offset"] - cur_batch[-1]["end_offset"] > 240))
        if cur_batch and (discontiguous or len(cur_batch) >= max_batch_items or cur_chars + ex_len > max_batch_chars):
            batches.append(cur_batch)
            cur_batch = []
            cur_chars = 0
        cur_batch.append(ex)
        cur_chars += ex_len
    if cur_batch:
        batches.append(cur_batch)
    return batches


def _normalize_relation_kind_for_genre(raw_kind, primary_genre):
    kind = str(raw_kind or "inferred").strip()
    if primary_genre in {"fiction_narrative", "mixed_literary"}:
        if kind == "supports":
            return "alliance"
        if kind in {"critiques", "contrasts"}:
            return "conflict"
        if kind == "cooccurrence":
            return "inferred"
    return kind if kind in RELATION_KINDS else "inferred"


def _load_existing_entity_seeds(db, document_id):
    seeds = []
    for row in db.execute("""
        SELECT name, entity_kind, aliases_json, role_summary
        FROM knowledge_entities
        WHERE document_id = ? AND lifecycle = 'active'
        ORDER BY updated_at DESC
        LIMIT 48
    """, (document_id,)):
        seeds.append({
            "name": row["name"],
            "entity_kind": row["entity_kind"] or "person",
            "aliases": [str(a).strip() for a in json.loads(row["aliases_json"] or "[]") if str(a).strip()],
            "role_summary": row["role_summary"] or "",
        })
    return seeds


def preview_knowledge_build(
    db,
    document_id,
    scope_start=0,
    scope_end=None,
    scope_label="全链路 AI 建图与语义构图",
    *,
    scan_mode="sample",
    resume_unscanned=False,
):
    prepare_knowledge_tables(db)
    source = load_doc(db, document_id)
    char_count = source["char_count"]
    start = max(0, int(scope_start))
    end = char_count if scope_end is None else min(char_count, int(scope_end))
    if not 0 <= start < end <= char_count:
        raise KnowledgeError("构建范围超出当前原文快照。")

    chapter_markers = _load_chapter_markers(db, document_id, char_count)
    profile_summary = _profile_summary_for_doc(db, document_id, char_count)
    primary_genre = profile_summary["primary_genre"]
    clean_mode = "full_text" if scan_mode == "full_text" else "sample"

    if clean_mode == "full_text":
        candidate_cast = []
        if resume_unscanned:
            rows = db.execute("""
                SELECT start_offset, end_offset FROM knowledge_scan_ranges
                WHERE document_id = ? AND snapshot_hash = ? AND scan_mode = 'full_text'
                ORDER BY start_offset ASC
            """, (document_id, source["text_hash"])).fetchall()
            merged = _merge_intervals([(r["start_offset"], r["end_offset"]) for r in rows], gap_tolerance=64)
            subranges = _unscanned_subranges(source["normalized_text"], merged, start, end)
            if not subranges:
                raise KnowledgeError("所选范围已完成 100% 全文本覆盖；如需重绘请选择「重新全书构图」或指定单章。")
        else:
            subranges = [(start, end)]
        excerpts = _build_fulltext_excerpts(db, source, subranges, chapter_markers)
    else:
        candidate_cast, smart_excerpts = _prescreen_cast_and_scenes(db, source, start, end, primary_genre=primary_genre)
        if smart_excerpts:
            excerpts = smart_excerpts
        elif end - start <= 18_000:
            excerpts = _build_fulltext_excerpts(db, source, [(start, end)], chapter_markers)
        else:
            window = 1_200
            span = end - start
            max_excerpts = 18 if span > 18_000 else 12
            count = min(max_excerpts, max(1, (span + window - 1) // window))
            excerpts = []
            text = source["normalized_text"]
            chap_rows = db.execute("""
                SELECT start_offset FROM document_chapters
                WHERE document_id = ? AND start_offset >= ? AND start_offset < ?
                ORDER BY start_offset ASC
            """, (document_id, start, end)).fetchall()
            if len(chap_rows) >= count:
                stride = len(chap_rows) / float(count)
                candidate_starts = [chap_rows[min(len(chap_rows) - 1, int(i * stride))]["start_offset"] for i in range(count)]
            else:
                step = max(window, (span - window) // max(1, count - 1)) if count > 1 else 0
                candidate_starts = [min(end - 1, start + idx * step) for idx in range(count)]

            used_starts = set()
            for left in candidate_starts:
                if left in used_starts:
                    continue
                used_starts.add(left)
                right = min(end, left + window)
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

    routed = resolve_task_profile(db, "extraction")
    verify_routed = resolve_task_profile(db, "verification")
    provider = routed["provider"]
    engine_error = task_model_error(routed, verify_routed)
    existing_entities = _load_existing_entity_seeds(db, document_id)

    preview = {
        "document_id": document_id,
        "document_title": source["title"],
        "snapshot_hash": source["text_hash"],
        "primary_genre": primary_genre,
        "graph_mode": profile_summary["graph_mode"],
        "scan_mode": clean_mode,
        "resume_unscanned": bool(resume_unscanned),
        "scope_start": start,
        "scope_end": end,
        "scope_label": (scope_label or "").strip()[:80] or f"选定范围 [{start}, {end})",
        "candidate_cast": candidate_cast,
        "existing_entities": existing_entities,
        "excerpts": excerpts,
        "provider": provider,
        "model": routed.get("model"),
        "effort": routed.get("effort"),
        "compat_base_url": routed.get("compat_base_url"),
        "verify_provider": verify_routed["provider"],
        "verify_model": verify_routed.get("model"),
        "verify_effort": verify_routed.get("effort"),
        "verify_compat_base_url": verify_routed.get("compat_base_url"),
        "engine_error": engine_error,
    }
    preview["preview_id"] = sha256_str(json.dumps({
        k: preview[k] for k in (
            "document_id", "snapshot_hash", "scan_mode", "scope_start", "scope_end",
            "provider", "model", "effort", "compat_base_url", "verify_provider",
            "verify_model", "verify_effort", "verify_compat_base_url", "excerpts",
        )
    }, sort_keys=True, ensure_ascii=False))
    return preview


async def _extract_and_review_single_batch(
    batch,
    batch_idx,
    total_batches,
    preview,
    model,
    reviewer,
    known_registry,
    alias_to_canonical,
    *,
    primary_genre,
    extract_prompt,
    extract_schema,
    report_progress=None,
):
    def resolve_canonical(name, aliases):
        if name in known_registry:
            return name
        if name in alias_to_canonical:
            return alias_to_canonical[name]
        for al in aliases:
            if al in known_registry:
                return al
            if al in alias_to_canonical:
                return alias_to_canonical[al]
        return name

    first_ch = batch[0].get("chapter") or "正文"
    last_ch = batch[-1].get("chapter") or first_ch
    ch_desc = first_ch if first_ch == last_ch else f"{first_ch} ～ {last_ch}"
    if report_progress:
        report_progress(f"正在精读抽取第 {batch_idx + 1}/{total_batches} 批（{ch_desc}）…")

    batch_seg_maps = []
    excerpts_in = []
    for idx, e in enumerate(batch):
        seg_map, numbered = _segment_excerpt_sentences(e)
        batch_seg_maps.append(seg_map)
        excerpts_in.append({
            "excerpt_index": idx,
            "chapter": e["chapter"] or "正文",
            "text": numbered or e["text"],
        })
    extract_payload = {
        "title": preview["document_title"],
        "genre": primary_genre,
        "scope_label": f"{preview['scope_label']}（第 {batch_idx + 1}/{total_batches} 批）",
        "excerpts": excerpts_in,
    }
    if preview.get("candidate_cast"):
        extract_payload["candidate_cast_hints"] = [
            f"{c['name']}（全书高频出场 {c['mentions']} 次，仅在当前摘录明确出现且有编号句依据时提取）"
            for c in preview["candidate_cast"][:16]
        ]
    if known_registry:
        extract_payload["known_entities"] = [
            {"name": e["name"], "entity_kind": e.get("entity_kind", "person"), "aliases": e["aliases"][:6]}
            for e in list(known_registry.values())[-32:]
        ]

    raw = await model.request(extract_prompt, extract_payload, extract_schema)
    attempts = 1

    def locate(excerpt_index, quote, segment_ids=None):
        if type(excerpt_index) is not int or not 0 <= excerpt_index < len(batch):
            return None
        ex = batch[excerpt_index]
        seg_map = batch_seg_maps[excerpt_index]
        return _locate_from_segments_or_quote(ex, seg_map, segment_ids, quote)

    entity_fact_candidates = []
    entity_shells = []
    for ent in raw.get("entities", [])[:16]:
        name = str(ent.get("name", "")).strip()[:60]
        if not name:
            continue
        ent_kind = str(ent.get("entity_kind") or "person").strip()
        if ent_kind not in ENTITY_KINDS:
            ent_kind = "person"
        aliases = [str(a).strip()[:40] for a in (ent.get("aliases") or []) if str(a).strip() and str(a).strip() != name]
        ent_idx = len(entity_shells)
        entity_shells.append({
            "name": name,
            "entity_kind": ent_kind,
            "aliases": aliases,
            "role_summary": str(ent.get("role_summary", "")).strip()[:200],
            "entity_profile": {
                "origin": str(ent.get("origin") or "").strip()[:180],
                "function": str(ent.get("function") or "").strip()[:180],
                "owner": str(ent.get("owner") or "").strip()[:80],
            },
        })
        for f in ent.get("facts", [])[:8]:
            loc = locate(f.get("excerpt_index"), f.get("quote"), f.get("segment_ids"))
            if loc:
                entity_fact_candidates.append({
                    "ent_idx": ent_idx,
                    "entity_name": name,
                    "claim_type": f.get("claim_type", "interpretation"),
                    "content": f.get("content", ""),
                    "attribution": f.get("attribution", ""),
                    "excerpt_index": f.get("excerpt_index"),
                    "quote": loc[2],
                    "start_offset": loc[0],
                    "end_offset": loc[1],
                })

    rel_candidates = []
    for r in raw.get("relationships", [])[:18]:
        loc = locate(r.get("excerpt_index"), r.get("quote"), r.get("segment_ids"))
        if loc:
            norm_kind = _normalize_relation_kind_for_genre(r.get("relation_kind"), primary_genre)
            rel_candidates.append({
                **r,
                "relation_kind": norm_kind,
                "quote": loc[2],
                "start_offset": loc[0],
                "end_offset": loc[1],
            })

    ev_candidates = []
    for ev in raw.get("events", [])[:12]:
        loc = locate(ev.get("excerpt_index"), ev.get("quote"), ev.get("segment_ids"))
        if loc:
            ev_candidates.append({**ev, "quote": loc[2], "start_offset": loc[0], "end_offset": loc[1]})

    state_candidates = []
    for st in raw.get("state_entries", [])[:12]:
        loc = locate(st.get("excerpt_index"), st.get("quote"), st.get("segment_ids"))
        if loc:
            state_candidates.append({**st, "quote": loc[2], "start_offset": loc[0], "end_offset": loc[1]})

    if entity_fact_candidates or rel_candidates or ev_candidates or state_candidates:
        if report_progress:
            report_progress(f"正在独立复核第 {batch_idx + 1}/{total_batches} 批（{ch_desc}）原文证据…")
        review = await reviewer.request(
            EXTRACT_REVIEW_PROMPT,
            {
                "excerpts": excerpts_in,
                "entity_facts": [
                    {
                        "index": i, "entity": c["entity_name"], "claim_type": c["claim_type"],
                        "attribution": c["attribution"], "content": c["content"],
                        "excerpt_index": c["excerpt_index"], "quote": c["quote"],
                    }
                    for i, c in enumerate(entity_fact_candidates)
                ],
                "relationships": [
                    {
                        "index": i, "source": c.get("source_name"), "target": c.get("target_name"),
                        "relation_kind": c.get("relation_kind"), "label": c.get("label"),
                        "claim_type": c.get("claim_type"), "content": c.get("content"),
                        "excerpt_index": c.get("excerpt_index"), "quote": c.get("quote"),
                    }
                    for i, c in enumerate(rel_candidates)
                ],
                "events": [
                    {
                        "index": i, "title": c.get("title"), "event_kind": c.get("event_kind"),
                        "summary": c.get("summary"), "excerpt_index": c.get("excerpt_index"), "quote": c.get("quote"),
                    }
                    for i, c in enumerate(ev_candidates)
                ],
                "state_entries": [
                    {
                        "index": i, "entity_name": c.get("entity_name"), "state_category": c.get("state_category"),
                        "state_key": c.get("state_key"), "state_value": c.get("state_value"),
                        "thread_status": c.get("thread_status"), "excerpt_index": c.get("excerpt_index"), "quote": c.get("quote"),
                    }
                    for i, c in enumerate(state_candidates)
                ],
            },
            EXTRACT_REVIEW_SCHEMA,
        )
        attempts += 1
        ok_facts = set(review.get("approved_entity_facts", []))
        ok_rels = set(review.get("approved_relationships", []))
        ok_evs = set(review.get("approved_events", []))
        ok_states = set(review.get("approved_state_entries", []))
    else:
        ok_facts = ok_rels = ok_evs = ok_states = set()

    batch_ent_facts = {idx: [] for idx in range(len(entity_shells))}
    for i, c in enumerate(entity_fact_candidates):
        if i in ok_facts:
            batch_ent_facts[c["ent_idx"]].append(c)

    batch_entities = {}
    for idx, sh in enumerate(entity_shells):
        facts = batch_ent_facts[idx]
        if not facts:
            continue
        canon = resolve_canonical(sh["name"], sh["aliases"])
        if canon not in known_registry:
            known_registry[canon] = {
                "name": canon,
                "entity_kind": sh["entity_kind"],
                "aliases": list(dict.fromkeys(a for a in sh["aliases"] if a != canon)),
                "role_summary": sh["role_summary"],
            }
        else:
            reg = known_registry[canon]
            extra_al = [sh["name"]] if sh["name"] != canon else []
            reg["aliases"] = [a for a in dict.fromkeys([*reg["aliases"], *extra_al, *sh["aliases"]]) if a != canon]
            if not reg["role_summary"] and sh["role_summary"]:
                reg["role_summary"] = sh["role_summary"]
        for al in known_registry[canon]["aliases"]:
            alias_to_canonical.setdefault(al, canon)

        if canon not in batch_entities:
            batch_entities[canon] = {
                "name": canon,
                "entity_kind": known_registry[canon]["entity_kind"],
                "aliases": list(known_registry[canon]["aliases"]),
                "role_summary": known_registry[canon]["role_summary"],
                "entity_profile": sh.get("entity_profile"),
                "facts": list(facts),
            }
        else:
            batch_entities[canon]["aliases"] = list(known_registry[canon]["aliases"])
            batch_entities[canon]["facts"].extend(facts)

    approved_rels = []
    for i, rel in enumerate(rel_candidates):
        if i in ok_rels:
            src = str(rel.get("source_name") or "").strip()
            tgt = str(rel.get("target_name") or "").strip()
            approved_rels.append({
                **rel,
                "source_name": alias_to_canonical.get(src, src),
                "target_name": alias_to_canonical.get(tgt, tgt),
            })

    approved_events = [ev for i, ev in enumerate(ev_candidates) if i in ok_evs]
    approved_states = []
    for i, st in enumerate(state_candidates):
        if i in ok_states:
            en = str(st.get("entity_name") or "").strip()
            approved_states.append({
                **st,
                "entity_name": alias_to_canonical.get(en, en),
            })

    return {
        "proposal": {
            "entities": list(batch_entities.values()),
            "relationships": approved_rels,
            "events": approved_events,
            "state_entries": approved_states,
        },
        "attempts": attempts,
        "chapter_desc": ch_desc,
    }


async def extract_and_review_knowledge(preview, model, review_model=None, *, report_progress=None, on_batch_proposal=None):
    reviewer = review_model or model
    all_excerpts = preview["excerpts"]
    scan_mode = preview.get("scan_mode") or "sample"
    batches = _group_excerpts_into_batches(all_excerpts, scan_mode=scan_mode)

    attempts = 0
    known_registry = {}
    alias_to_canonical = {}
    for seed in (preview.get("existing_entities") or []):
        nm = str(seed.get("name") or "").strip()
        if not nm:
            continue
        als = [str(a).strip() for a in (seed.get("aliases") or []) if str(a).strip() and str(a).strip() != nm]
        known_registry[nm] = {
            "name": nm,
            "entity_kind": seed.get("entity_kind") or "person",
            "aliases": als,
            "role_summary": seed.get("role_summary") or "",
        }
        for al in als:
            alias_to_canonical.setdefault(al, nm)

    merged_entities = {}
    all_approved_rels = []
    all_approved_events = []
    all_approved_states = []
    primary_genre = preview.get("primary_genre") or "fiction_narrative"
    extract_prompt = EXTRACT_PROMPT_BY_GENRE.get(primary_genre, EXTRACT_PROMPT)
    extract_schema = build_extract_schema(primary_genre)

    for batch_idx, batch in enumerate(batches):
        if not batch:
            continue
        batch_out = await _extract_and_review_single_batch(
            batch,
            batch_idx,
            len(batches),
            preview,
            model,
            reviewer,
            known_registry,
            alias_to_canonical,
            primary_genre=primary_genre,
            extract_prompt=extract_prompt,
            extract_schema=extract_schema,
            report_progress=report_progress,
        )
        attempts += batch_out["attempts"]
        b_prop = batch_out["proposal"]
        if on_batch_proposal is not None:
            on_batch_proposal(batch_idx, len(batches), batch, b_prop, batch_out["chapter_desc"])

        for ent in b_prop["entities"]:
            canon = ent["name"]
            if canon not in merged_entities:
                merged_entities[canon] = {
                    **ent,
                    "aliases": list(ent["aliases"]),
                    "facts": list(ent["facts"]),
                }
            else:
                target = merged_entities[canon]
                target["aliases"] = [a for a in dict.fromkeys([*target["aliases"], *ent["aliases"]]) if a != canon]
                if not target["role_summary"] and ent["role_summary"]:
                    target["role_summary"] = ent["role_summary"]
                target["facts"].extend(ent["facts"])
        all_approved_rels.extend(b_prop["relationships"])
        all_approved_events.extend(b_prop["events"])
        all_approved_states.extend(b_prop["state_entries"])

    proposal = {
        "entities": list(merged_entities.values()),
        "relationships": all_approved_rels,
        "events": all_approved_events,
        "state_entries": all_approved_states,
    }
    models_used = [model] if reviewer is model else [model, reviewer]
    reported = any(getattr(m, "tokens_reported", False) for m in models_used)
    prompt_tokens = sum(getattr(m, "prompt_tokens", 0) or 0 for m in models_used) if reported else None
    completion_tokens = sum(getattr(m, "completion_tokens", 0) or 0 for m in models_used) if reported else None
    return {
        "proposal": proposal,
        "attempts": attempts,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }


def knowledge_main():
    try:
        request = json.loads(read_agent_request())
        command = request["command"]
        db_path = Path(sys.argv[1])
        with closing(sqlite3.connect(db_path, timeout=15.0)) as db:
            db.row_factory = sqlite3.Row
            prepare_knowledge_tables(db)
            if command == "get_world":
                data = get_narrative_world(
                    db, request["document_id"],
                    max_chapter_index=request.get("max_chapter_index"),
                )
            elif command == "precompute_candidates":
                # v3.0 全链路 Agentic 建图不再依赖旧正则自动机预计算缓存，平滑返回 no-op 保持 Router 兼容
                data = {"document_id": request.get("document_id"), "precomputed": False, "mode": "agentic_v3"}
            elif command == "preview_build":
                data = preview_knowledge_build(
                    db,
                    request["document_id"],
                    scope_start=request.get("scope_start", 0),
                    scope_end=request.get("scope_end"),
                    scope_label=request.get("scope_label", "全链路 AI 建图与语义构图"),
                    scan_mode=request.get("scan_mode") or "sample",
                    resume_unscanned=bool(request.get("resume_unscanned")),
                )
            elif command == "import_bundle":
                data = import_curated_bundle(db, request["document_id"], Path(request["path"]))
            elif command == "merge_entities":
                data = merge_entities(
                    db,
                    request["document_id"],
                    request["source_entity_id"],
                    request["target_entity_id"],
                    request.get("reason", ""),
                )
            elif command == "split_entity":
                data = split_entity(
                    db,
                    request["document_id"],
                    request["source_entity_id"],
                    request["new_name"],
                    request.get("move_assertion_ids", []),
                    request.get("reason", ""),
                )
            elif command == "review_assertion":
                data = review_assertion(db, request["document_id"], request["assertion_id"], request["action"])
            elif command == "revoke_identity_link":
                data = revoke_identity_link(
                    db,
                    request["document_id"],
                    request["link_id"],
                    request.get("reason", ""),
                )
            elif command == "run_build":
                raise KnowledgeError("全书人物关系图谱构建已下线，请使用主画布「主题导图」按主题生成多形态导图。")
            else:
                raise KnowledgeError("不支持的叙事知识操作。")
        reply = {"status": "success", "data": data}
    except (KnowledgeError, EngineError) as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, ValueError, TypeError, KeyError, OverflowError, sqlite3.Error) as error:
        reply = {"status": "failure", "error": f"无法完成叙事知识操作（{type(error).__name__}），请检查书库与配置后重试。"}
    except Exception as error:
        reply = {"status": "failure", "error": f"叙事知识引擎内部异常（{type(error).__name__}），请重试。"}
    print(json.dumps(reply, ensure_ascii=True), flush=True)


if __name__ == "__main__" and not globals().get("_SUBTEXT_DEFER_MAIN"):
    knowledge_main()
