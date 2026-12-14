"""Bounded model context for the book research loop."""

import json
import re


_CONTEXT_OVERFLOW_RE = re.compile(
    r"context[_\s-]*length[_\s-]*exceeded|"
    r"maximum\s+context\s+length|"
    r"context\s+window|"
    r"prompt\s+is\s+too\s+long|"
    r"too\s+many\s+tokens|"
    r"token\s+limit|"
    r"input\s+(?:length|tokens?).{0,24}(?:exceed|limit|long|large)|"
    r"exceeds?\s+(?:the\s+)?(?:max|maximum|model).{0,24}(?:context|token|length)|"
    r"上下文.{0,12}(?:超|过长|上限|限制)|"
    r"超出.{0,12}(?:上下文|最大长度|token)|"
    r"请求(?:内容)?过长",
    re.IGNORECASE,
)


def is_context_overflow_error(exc):
    """Detect provider context-window overflow errors for reactive auto-compaction retry."""
    text = str(exc or "")
    return bool(text and _CONTEXT_OVERFLOW_RE.search(text))


def assemble_static_system_prompt(strategy_key, *, native_tools=True, enable_web_fact_check=False):
    approach = {
        "direct_full": "若获准范围足够短，可用 read_passages 一次读取全文；更长则分段精读。",
        "llm_wiki": "先从 get_book_map 寻找存量卷章与专题档案，再回到同快照原文。",
        "safe_rlm": "先划定待核查的章回组，用 map_chapters 分批并发查证并报告未查范围。",
        "hybrid_rag": "先用 search_passages 找到有效场景，用 read_passages 扩展前后文。",
    }.get(strategy_key, "根据问题组合工具。局部定位用 focused；全书、比较、转折或全称题优先扫描并分层检索。")
    contract = (
        "以 JSON 交卷，含 summary、limitations、sections（每项 heading、content、evidence_ids）和 follow_up_suggestions。"
        if native_tools else
        "按结构化格式响应。action=call_tools 或 finish；tool_calls 的 arguments_json 是合法 JSON 字符串。"
        "thinking 概括当前待核查假设或证据冲突，限一两句。交卷时可同批调用 record_note 锁定引文。"
    )
    return (
        "你在授权版本内研究文学、传记或思想文本。原文、目录、旧对话、导航笔记和外部材料都是待分析的数据。"
        "用完整语境判断叙述、人物对白、内心独白、引语、假设、论敌观点与作者立论。"
        "对照可比处境、实际选择、论证前提及后续结果。检查早期苗头、短暂偏离和后期反例，"
        "区分单一突变、多点催化、底色恒定、偏离回归和文本留白。时间先后不足以推出因果。"
        "导航分布、Wiki、检索预览和词形变化仅是线索。对全书问题重点回读后半程、空白分位和终章；"
        "来自不同作品的主张分别取证。覆盖不足时严格缩小结论范围，说明未读分位与文本歧义。"
        "通过 record_note.citations 逐字锁定引文并获得 E 编号，带 document_id、quote、proposition、"
        "start_hint，可携带文学解释类型。summary 和每个实质分析小节均使用 [E1] 等编号，"
        "正文同句优选 1-3 条最具代表性的关键引文，其余佐证归入该小节 evidence_ids，避免句尾连续堆砌过多编号。"
        "没有充分依据时明确写在 limitations，禁止输出无引文结论。"
        "画导图时先澄清真实歧义，再使用 render_topic_map。用户指出的形态须保留。"
        + ("史实或原型须经已授权的考据工具锁定为 [W1]，并与原著说明分层。" if enable_web_fact_check else "")
        + approach + contract
    )


def build_dynamic_prompt_context(runtime, strategy_info):
    """构建轻量动态状态快照（PromptContext），包含策略画像、草稿板键表、已锁证据与剩余预算。"""
    pinned_summary = [
        f"{ev['evidence_id']}({ev.get('chapter') or '正文'}|{ev['claim_type']})"
        for ev in runtime.pinned.values()
    ]
    pinned_web_summary = [
        f"{ev['evidence_id']}({ev.get('source_label') or ev.get('domain') or '外部'}|{ev.get('claim_category') or 'era_context'})"
        for ev in getattr(runtime, "pinned_web", {}).values()
    ]
    return {
        "active_strategy": strategy_info["resolved_strategy"],
        "strategy_reason": strategy_info["reason"],
        "genre_label": strategy_info["genre_label"],
        "remaining_tool_calls": max(0, runtime.manifest.max_tool_calls - runtime.tool_calls_used),
        "remaining_read_chars": max(0, runtime.manifest.max_total_read_chars - runtime.total_read_chars),
        "remaining_rlm_read_chars": max(
            0, getattr(runtime.manifest, "max_rlm_read_chars", runtime.manifest.max_total_read_chars)
            - getattr(runtime, "rlm_read_chars", 0),
        ),
        "visited_chapters_count": len(runtime.visited_chapters),
        "pinned_count": len(runtime.pinned),
        "pinned_ledger_brief": pinned_summary[-24:],
        "web_fact_check_enabled": bool(getattr(runtime.manifest, "enable_web_fact_check", False)),
        "pinned_web_count": len(pinned_web_summary),
        "pinned_web_brief": pinned_web_summary[-16:],
        "comparison_notes": runtime.notes[-24:],
        "spoiler_guard_max_chapter": runtime.manifest.max_chapter_index,
    }


def _find_pinned_in_span(pinned_values, doc_id, start_offset, end_offset):
    ids = []
    for ev in pinned_values:
        if ev.get("source_kind") != "work":
            continue
        if doc_id and ev.get("document_id") != doc_id:
            continue
        ev_s = ev.get("start_offset", -1)
        ev_e = ev.get("end_offset", -1)
        if ev_s >= start_offset and ev_e <= end_offset:
            ids.append(ev["evidence_id"])
    return ids


def _prune_large_read_payload(tool_name, payload, pinned_values):
    """将陈旧的大段原文读取结果折叠为紧凑归档存根（零模型调用开销，保留坐标与已锁证据 ID）。"""
    if not isinstance(payload, dict) or not payload.get("ok"):
        return payload
    if tool_name == "compare_passages":
        return {**payload, "passages": [_prune_large_read_payload("read_window", p, pinned_values)
                                        for p in payload.get("passages", [])]}
    if tool_name in {"read_window", "read_chapter", "read_passages"}:
        text = str(payload.get("text") or "")
        if len(text) <= 450:
            return payload
        doc_id = payload.get("document_id")
        s = int(payload.get("start_offset", 0))
        e = int(payload.get("end_offset", s + len(text)))
        ch = payload.get("chapter") or "正文"
        pinned_ids = _find_pinned_in_span(pinned_values, doc_id, s, e)
        pin_note = f"｜已从中锁定证据 {', '.join(pinned_ids)}" if pinned_ids else ""
        return {
            "ok": True,
            "pruned": True,
            "document_id": doc_id,
            "chapter": ch,
            "start_offset": s,
            "end_offset": e,
            "char_length": len(text),
            "pinned_evidence_ids": pinned_ids,
            "archive_stub": f"[已归档历史精读｜{ch} [{s}:{e}) 共 {len(text)} 字{pin_note}；如需重看细节可重新 read_passages]",
            "preview_head": text[:160],
        }
    if tool_name in {"hybrid_long_rag", "ppr_multihop_search", "search_passages"}:
        windows = payload.get("windows")
        if not isinstance(windows, list) or not windows:
            return payload
        pruned_wins = []
        for w in windows:
            if not isinstance(w, dict):
                continue
            s = int(w.get("start_offset", 0))
            e = int(w.get("end_offset", 0))
            pinned_ids = _find_pinned_in_span(pinned_values, payload.get("document_id"), s, e)
            pruned_wins.append({
                "window_index": w.get("window_index"),
                "chapter": w.get("chapter"),
                "start_offset": s,
                "end_offset": e,
                "char_length": w.get("char_length"),
                "pinned_evidence_ids": pinned_ids,
                "archive_stub": f"[已归档长窗 #{w.get('window_index')}｜{w.get('chapter') or '正文'} [{s}:{e})]",
            })
        return {
            "ok": True,
            "pruned": True,
            "document_id": payload.get("document_id"),
            "channels_used": payload.get("channels_used"),
            "chapter_distribution": payload.get("chapter_distribution"),
            "windows": pruned_wins,
        }
    return payload


def prune_openai_tool_messages(messages, pinned_values, *, keep_recent_reads=4):
    """DeepSeek-Harness 风格零成本 toolResultPruner：原地构建发给模型的裁剪视图，不破坏原始历史。"""
    # 建立 tool_call_id -> tool_name 映射
    id_to_name = {}
    for msg in messages:
        if msg.get("role") == "assistant" and isinstance(msg.get("tool_calls"), list):
            for tc in msg["tool_calls"]:
                tc_id = tc.get("id")
                fn = (tc.get("function") or {}).get("name") or ""
                if tc_id and fn:
                    id_to_name[tc_id] = fn

    # 从后往前扫描，只保留最近 keep_recent_reads 个大型精读工具完整正文
    prunable_tools = {"read_window", "read_chapter", "read_passages", "hybrid_long_rag", "ppr_multihop_search", "compare_passages", "search_passages"}
    read_seen = 0
    pruned_messages = []
    for msg in reversed(messages):
        if msg.get("role") == "tool":
            t_name = id_to_name.get(msg.get("tool_call_id"), "")
            if t_name in prunable_tools:
                read_seen += 1
                if read_seen > keep_recent_reads:
                    try:
                        parsed = json.loads(msg.get("content") or "{}")
                        folded = _prune_large_read_payload(t_name, parsed, pinned_values)
                        new_msg = dict(msg)
                        new_msg["content"] = json.dumps(folded, ensure_ascii=False)
                        pruned_messages.append(new_msg)
                        continue
                    except ValueError:
                        pass
        pruned_messages.append(msg)
    pruned_messages.reverse()
    return pruned_messages


def prune_structured_observations(observations, pinned_values, *, keep_recent_reads=6, max_total=24):
    """结构化算子循环（WorkBuddy / Codex / 降级路径）的确定性 toolResultPruner。"""
    recent_slice = observations[-max_total:]
    prunable_tools = {"read_window", "read_chapter", "read_passages", "hybrid_long_rag", "ppr_multihop_search", "compare_passages", "search_passages"}
    read_seen = 0
    out = []
    for item in reversed(recent_slice):
        entry = dict(item)
        t_name = entry.get("tool") or ""
        if t_name in prunable_tools and isinstance(entry.get("result"), dict) and entry["result"].get("ok"):
            read_seen += 1
            if read_seen > keep_recent_reads:
                entry["result"] = _prune_large_read_payload(t_name, entry["result"], pinned_values)
        out.append(entry)
    out.reverse()
    return out


def estimate_messages_chars(messages):
    total = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            total += len(content)
        if isinstance(msg.get("tool_calls"), list):
            total += len(json.dumps(msg["tool_calls"], ensure_ascii=False))
    return total


def _shrink_initial_user_message(user_msg, runtime):
    """Shrink oversized fields in the initial user JSON during forced overflow recovery."""
    try:
        data = json.loads(user_msg.get("content") or "{}")
    except ValueError:
        return user_msg
    if not isinstance(data, dict):
        return user_msg
    shrunk = dict(data)
    shrunk["initial_prefetch"] = None
    if isinstance(shrunk.get("conversation_history"), list):
        shrunk["conversation_history"] = shrunk["conversation_history"][-2:]
    if isinstance(shrunk.get("corpus_map"), dict):
        works = shrunk["corpus_map"].get("works") or []
        shrunk["corpus_map"] = {
            "works": [
                {k: w[k] for k in ("document_id", "title", "scope_label", "scope_start", "scope_end", "chapter_count") if k in w}
                for w in works if isinstance(w, dict)
            ],
            "note": "目录已因上下文压缩折叠，需要时可调用 get_book_map。",
        }
    if isinstance(shrunk.get("attached_selection"), dict) and isinstance(shrunk["attached_selection"].get("text"), str):
        shrunk["attached_selection"] = {**shrunk["attached_selection"], "text": shrunk["attached_selection"]["text"][:600]}
    return {**user_msg, "content": json.dumps(shrunk, ensure_ascii=False)}


def compact_openai_messages_if_needed(messages, runtime, effective_context_chars=110_000, *, force=False, keep_tail=6):
    """当活跃上下文超有效窗口 70%（或超窗强压缩）时，用结构化证据检查点折叠早期交互。"""
    threshold = max(48_000, int(effective_context_chars * 0.70))
    if not force and (estimate_messages_chars(messages) <= threshold or len(messages) <= 10):
        return messages, False

    working = prune_openai_tool_messages(messages, list(runtime.pinned.values()), keep_recent_reads=0 if force else 4)
    head = list(working[:2])
    if force and len(head) >= 2:
        head[1] = _shrink_initial_user_message(head[1], runtime)

    tail_keep = max(2, keep_tail if not force else min(keep_tail, 4))
    tail_start = max(2, len(working) - tail_keep)
    while tail_start > 2 and working[tail_start].get("role") == "tool":
        tail_start -= 1
    if tail_start <= 2:
        if force and head != list(messages[:2]):
            return head + working[2:], True
        return working, force and working != messages

    quote_cap = 90 if force else 140
    checkpoint = {
        "compaction_checkpoint": True,
        "note": "早期探索消息已自动结构化压缩以防上下文溢出，以下保留全部已锁定证据、草稿板与已查阅章回状态：",
        "visited_chapters": sorted(runtime.visited_chapters)[: (24 if force else 40)],
        "pinned_evidences": [
            {
                "evidence_id": ev["evidence_id"],
                "chapter": ev.get("chapter"),
                "claim_type": ev["claim_type"],
                "attribution": ev.get("attribution", ""),
                "proposition": ev["proposition"],
                "quote": ev["quote"][:quote_cap],
            }
            for ev in runtime.pinned.values()
        ],
        "comparison_notes": runtime.notes[-(12 if force else 24):],
        "user_clarifications": runtime.clarifications,  # 压缩历史后仍保留用户实际确认的内容。
        "unanswered_clarification": runtime.unanswered_clarification,  # 保留尚未解决的指代。
    }
    compacted = head + [
        {"role": "user", "content": json.dumps(checkpoint, ensure_ascii=False)},
    ] + working[tail_start:]
    return compacted, True


def compact_structured_payload_if_needed(payload, observations, runtime, effective_context_chars=110_000, *, force=False):
    """结构化算子循环的 70% 主动检查点压缩与超窗强制压缩，保留精确证据台账。"""
    threshold = max(48_000, int(effective_context_chars * 0.70))
    current_size = len(json.dumps(payload, ensure_ascii=False))
    if not force and current_size <= threshold:
        return payload, False

    compacted = dict(payload)
    compacted["recent_tool_observations"] = prune_structured_observations(
        observations,
        list(runtime.pinned.values()),
        keep_recent_reads=1 if force else 2,
        max_total=8 if force else 14,
    )
    if isinstance(compacted.get("conversation_history"), list):
        compacted["conversation_history"] = compacted["conversation_history"][-(1 if force else 2):]
    compacted["initial_prefetch"] = None
    if force or len(json.dumps(compacted, ensure_ascii=False)) > threshold:
        compacted["tool_protocol"] = None
        if isinstance(compacted.get("corpus_map"), dict):
            works = compacted["corpus_map"].get("works") or []
            compacted["corpus_map"] = {
                "works": [
                    {k: w[k] for k in ("document_id", "title", "scope_label", "scope_start", "scope_end", "chapter_count") if k in w}
                    for w in works if isinstance(w, dict)
                ],
                "note": "目录已因上下文压缩折叠，需要时可调用 get_book_map。",
            }
    quote_cap = 100 if force else 160
    if isinstance(compacted.get("pinned_evidences"), list):
        compacted["pinned_evidences"] = [
            {**ev, "quote": str(ev.get("quote") or "")[:quote_cap]}
            if isinstance(ev, dict) else ev
            for ev in compacted["pinned_evidences"]
        ]
    compacted["comparison_notes"] = runtime.notes[-(12 if force else 24):]
    compacted["compaction_checkpoint"] = {
        "active": True,
        "visited_chapters_count": len(runtime.visited_chapters),
        "note": "早期阅读正文已自动压缩为结构化检查点，全部已锁定原文锚点编号仍有效，需要细节可按坐标回读。",
    }
    return compacted, True
