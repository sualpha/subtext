"""The six book research operations used by both tool transports."""
import hashlib
import re

from book_spine import chapter_at, coordinate, load_book_spine, stratum_bounds
from hybrid_long_rag import execute_hybrid_long_rag
from llm_wiki_engine import map_digest_cards
from pattern_scan import scan_research_patterns
from rlm_runner import execute_rlm_map_chapters
from verifier import coverage, required_gaps

PRIMITIVES = ("get_book_map", "scan_timeline", "search_passages", "read_passages", "map_chapters", "record_note")
_PARAGRAPH = re.compile(r"\n[ \t　]*\n|\n|[。！？!?][”」』’]?")
_PROTAGONIST_QUERY = re.compile(r"主角|主人公|男主(?:角)?|女主(?:角)?|传主|第一主角|核心人物")
_GENERIC_ROLE_ENTITIES = frozenset({
    "爸爸", "妈妈", "父亲", "母亲", "爷爷", "奶奶", "外公", "外婆",
    "骑士", "公主", "伯爵", "公主殿下", "皇帝", "医生", "老师", "教授",
})
DIRECT_READ_LIMIT = 6000


def inferred_question_targets(spine, question):
    """Resolve explicit entity mentions or dominant protagonist + aliases for unnamed protagonist queries."""
    question_text = str(question or "")
    explicit = [entry["name"] for entry in spine.get("entities", ()) if entry["name"] in question_text]
    targets = list(explicit)
    if not targets and _PROTAGONIST_QUERY.search(question_text):
        persons = [entry for entry in spine.get("entities", ()) if entry.get("kind") == "person"]
        if persons and persons[0]["name"] not in _GENERIC_ROLE_ENTITIES:
            if len(persons) == 1 or persons[0]["count"] >= persons[1]["count"] * 1.5:
                targets.append(persons[0]["name"])
    if targets:
        for pair in spine.get("aliases", ()):
            names = pair.get("names") or ()
            if any(name in targets for name in names):
                for name in names:
                    if name not in targets:
                        targets.append(name)
    return targets[:6]


def _terms(value):
    return list(dict.fromkeys(x.strip() for x in value[:16]
                              if isinstance(x, str) and 0 < len(x.strip()) <= 80)) if isinstance(value, list) else []


def _clip(chapter, doc, *, allow_paratext=False):
    if chapter["discourse_role"] == "paratext" and not allow_paratext:
        return None
    lo = max(doc.scope_start, chapter["body_start"])
    hi = min(doc.scope_end, chapter["end_offset"] if allow_paratext else chapter["body_end"])
    return (lo, hi) if lo < hi else None


class ResearchPrimitives:
    def book_spine(self, doc):
        if doc.document_id not in self.spines:
            self.spines[doc.document_id] = load_book_spine(self.db, doc, self._doc_text(doc))
        return self.spines[doc.document_id]

    def op_get_book_map(self, args):
        doc = self._resolve_doc(args.get("document_id"))
        spine = self.book_spine(doc)
        scope = [c for c in spine["chapters"] if _clip(c, doc, allow_paratext=True)]
        size = spine["char_count"]
        names = _terms(args.get("names"))
        volume = str(args.get("volume") or "").strip()[:80]
        sid = str(args.get("stratum_id") or "")
        title_query = str(args.get("title_query") or "").strip()[:100]
        allowed_ids = {ch["global_index"] for ch in scope if doc.scope_start <= ch["body_start"] < doc.scope_end}
        scope_ids = {ch["global_index"] for ch in scope}
        if volume:
            scope = [c for c in scope if any(volume in name for name in c["path"])]
        if title_query:
            scope = [c for c in scope if title_query.casefold() in c["title"].casefold()]
        if sid in {f"S{i}" for i in range(1, 6)}:
            lo, hi = stratum_bounds(int(sid[1]), size)
            scope = [c for c in scope if c["start_offset"] < hi and c["end_offset"] > lo]
        visible_ids = {ch["global_index"] for ch in scope}
        entities = []
        for entry in spine["entities"]:
            hits = [(index, count) for index, count in entry["chapters"] if index in allowed_ids
                    and spine["chapters"][index-1]["body_end"] <= doc.scope_end]
            if hits and (not names or any(name in entry["name"] for name in names)):
                counts = [0, 0, 0, 0, 0]
                for index, count in hits:
                    counts[int(spine["chapters"][index-1]["stratum_id"][1:])-1] += count
                entity = {**entry, "count": sum(counts), "strata_counts": counts, "first_chapter": hits[0][0],
                          "last_chapter": hits[-1][0]}
                entity["chapters"] = [hit for hit in hits if hit[0] in visible_ids][:120] if names else []
                entities.append(entity)
        aliases = [alias for alias in spine["aliases"] if doc.scope_start <= alias["start_offset"] < alias["end_offset"] <= doc.scope_end
                   and (not names or any(name in alias["names"] for name in names))]
        if names:
            targets = {index for entity in entities for index, _count in entity["chapters"]}
            scope = [c for c in scope if c["global_index"] in targets]
        landmarks = {item["global_index"]: item["kind"] for item in spine["landmarks"]}
        volumes = {}
        for ch in scope:
            label = ch["volume"] if ch["volume"] and ch["global_index"] in allowed_ids else ""
            volume_info = volumes.setdefault(label or "正文", [ch["global_index"], ch["global_index"]])
            volume_info[1] = ch["global_index"]
        limit = min(100, max(1, int(args.get("limit") or 24)))
        first = max(1, int(args.get("from_chapter") or 1))
        page = [ch for ch in scope if ch["global_index"] >= first][:limit]
        def describe(ch):
            return {**ch, "title": ch["title"] if ch["global_index"] in allowed_ids else "授权片段",
                    "path": ch["path"] if ch["global_index"] in allowed_ids else ["授权片段"],
                    "volume": ch["volume"] if ch["global_index"] in allowed_ids else "",
                    "start_offset": max(doc.scope_start, ch["start_offset"]),
                    "end_offset": min(doc.scope_end, ch["end_offset"]),
                    "body_start": max(doc.scope_start, ch["body_start"]),
                    "body_end": min(doc.scope_end, ch["body_end"])}
        # L1 prose was derived from entire sections. Send it only on full-work grants.
        digest = map_digest_cards(self.db, doc, page, names, text=self._doc_text(doc), volumes=volumes) if (
            doc.scope_start == 0 and doc.scope_end == doc.char_count and doc.max_chapter_index is None
        ) else []
        return {
            "ok": True, "document_id": doc.document_id, "title": doc.title,
            "scope": [doc.scope_start, doc.scope_end], "char_count": size,
            "chapter_count": len(scope), "volumes": volumes, "chapters": [describe(ch) for ch in page],
            "next_chapter": page[-1]["global_index"] + 1 if page and page[-1] is not scope[-1] else None,
            "landmarks": [{**describe(ch), "kind": landmarks[ch["global_index"]]} for ch in scope
                          if ch["global_index"] in landmarks and ch["global_index"] in allowed_ids][:36],
            "entities": entities[:15], "alias_candidates": aliases, "chapter_cards": digest,
            "viewpoint_markers": [v for v in spine["viewpoint_markers"] if v["global_index"] in scope_ids & allowed_ids][:30],
            "direct_read_possible": doc.scope_end - doc.scope_start <= DIRECT_READ_LIMIT,
        }

    def op_scan_timeline(self, args):
        doc = self._resolve_doc(args.get("document_id"))
        start = max(doc.scope_start, int(args.get("start_offset", doc.scope_start)))
        end = min(doc.scope_end, int(args.get("end_offset", doc.scope_end)))
        if end <= start:
            return {"ok": False, "error": "所请求区间超出授权范围。"}
        spine = self.book_spine(doc)
        text = self._doc_text(doc)
        aliases = list(args.get("alias_groups") or ())[:8]
        terms = _terms(args.get("terms"))
        for group in aliases:
            terms.extend(_terms(group))
        scoped = []
        for chapter in spine["chapters"]:
            if bounds := _clip(chapter, doc, allow_paratext=args.get("include_paratext") is True):
                lo, hi = max(bounds[0], start), min(bounds[1], end)
                if lo < hi:
                    scoped.append({**chapter, "start_offset": lo, "end_offset": hi})
        result = scan_research_patterns(text, scoped, start, end, {**args, "terms": _terms(terms),
                                        "chapter_only": True, "book_size": len(text)})
        self._emit_trace("scan_timeline", f"本地扫描《{doc.title}》{len(scoped)} 个授权区段")
        return {**result, "document_id": doc.document_id}

    def op_search_passages(self, args):
        doc = self._resolve_doc(args.get("document_id"))
        start = max(doc.scope_start, int(args.get("start_offset", doc.scope_start)))
        end = min(doc.scope_end, int(args.get("end_offset", doc.scope_end)))
        if end <= start:
            return {"ok": False, "error": "所请求区间超出授权范围。"}
        spine = self.book_spine(doc)
        terms = _terms(args.get("terms") or args.get("queries"))
        query = str(args.get("query") or "")[:1000]
        for pair in spine["aliases"]:
            if start <= pair["start_offset"] and pair["end_offset"] <= end and any(
                name in terms or name in query for name in pair["names"]
            ):
                terms.extend(name for name in pair["names"] if name not in terms)
        result = execute_hybrid_long_rag(
            self.db, doc, self._doc_text(doc), spine["chapters"], terms, cue_terms=_terms(args.get("cue_terms")),
            semantic_query=query, range_start=start, range_end=end, window_chars=4000,
            top_windows=min(10, max(1, int(args.get("limit") or 5))),
            merge_gap=0, max_merged_chars=6000, spine=spine, stratified=args.get("mode") == "stratified",
        )
        # Ranked results are navigation previews. Only read_passages/map_chapters count as close reading.
        for hit in result.get("windows", ()):
            if hit["end_offset"] > hit["start_offset"] and not hit.get("landmark_only"):
                self.seen_passages.append((doc.document_id, hit["start_offset"], min(hit["start_offset"] + 280, hit["end_offset"])))
            hit["preview"] = hit.pop("text", "")[:280]
        self.used_hybrid_rag = True
        self._emit_trace("search_passages", f"检索《{doc.title}》，返回 {result.get('window_count', 0)} 个导航窗口")
        if end - start <= DIRECT_READ_LIMIT:
            result["hint"] = "此授权区间可以用 read_passages 一次直读。"
        return result

    def op_read_passages(self, args):
        doc = self._resolve_doc(args.get("document_id"))
        text = self._doc_text(doc)
        spine = self.book_spine(doc)
        chapter = None
        requested = args.get("chapter_index")
        if requested is not None:
            i = int(requested)
            chapter = spine["chapters"][i-1] if 1 <= i <= len(spine["chapters"]) else None
            if chapter is None:
                return {"ok": False, "error": "找不到指定的全局章序。"}
        remaining = self.manifest.max_total_read_chars - self.total_read_chars
        budget = min(6000, self.manifest.max_single_read_chars, remaining)
        if budget <= 0:
            return {"ok": False, "error": "本轮原文精读预算已用尽。"}
        if args.get("whole_scope") and doc.scope_end - doc.scope_start <= budget:
            lo, hi = doc.scope_start, doc.scope_end
            self.used_direct_full = doc.scope_start == 0 and doc.scope_end == doc.char_count
        else:
            center = args.get("around_offset")
            start = args.get("start_offset")
            if chapter is None and start is None and center is None:
                return {"ok": False, "error": "需要全局章序、start_offset、around_offset 或 whole_scope。"}
            anchor = int(center if center is not None else start if start is not None else chapter["body_start"])
            if not doc.scope_start <= anchor < doc.scope_end and chapter is None:
                return {"ok": False, "error": "请求坐标超出授权范围。"}
            chapter = chapter or chapter_at(spine["chapters"], anchor)
            allowed = _clip(chapter, doc, allow_paratext=args.get("include_paratext") is True) if chapter else (doc.scope_start, doc.scope_end)
            if not allowed:
                return {"ok": False, "error": "该位置无授权正文。查序跋或作者附注时可显式传 include_paratext。"}
            left, right = allowed
            length = min(budget, max(2000, int(args.get("length") or 4000)))
            anchor = max(left, min(right-1, anchor))
            lo = max(left, min(right-length, anchor - length//2 if center is not None else anchor))
            if lo > left:
                lo = next((m.end() for m in _PARAGRAPH.finditer(text, max(left, lo-220), lo+120)
                           if m.end() >= lo-80), lo)
            hi = min(right, lo + length)
            if hi < right:
                ends = list(_PARAGRAPH.finditer(text, max(lo, hi-300), hi))
                if ends and ends[-1].end() - lo >= min(2000, length):
                    hi = ends[-1].end()
        return self.remember_read(doc, lo, hi, "read_passages", include_text=True)

    def remember_read(self, doc, start, end, reason, *, include_text=False):
        spine = self.book_spine(doc)
        chapter = chapter_at(spine["chapters"], start)
        spot = coordinate(chapter, start, doc.char_count)
        if reason == "map_chapters":
            self.rlm_read_chars = getattr(self, "rlm_read_chars", 0) + (end - start)
        else:
            self.total_read_chars += end - start
        snippet = self._doc_text(doc)[start:end]
        row = {"quote_hash": hashlib.sha256(snippet.encode("utf-8")).hexdigest(), "document_id": doc.document_id, "start_offset": start, "end_offset": end,
               "chapter": " › ".join(spot["path"]) if spot.get("path") else "正文", "coordinate": spot,
               "index": len(self.read_windows), "reason": reason}
        if chapter and start >= chapter["body_end"]:
            row["coordinate"]["discourse_role"] = "paratext"
        self.read_windows.append(row)
        self.visited_chapters.add((doc.document_id, spot.get("global_index", 0)))
        if include_text:
            self._emit_trace("read_passages", f"精读《{doc.title}》{spot['label']}（{end-start} 字）")
            return {**row, "ok": True, "text": snippet,
                    "next_offset": end if end < doc.scope_end else None}
        return row

    async def op_map_chapters(self, args, model):
        doc = self._resolve_doc(args.get("document_id"))
        question = str(args.get("question") or args.get("map_question") or "").strip()[:500]
        if not question or model is None:
            return {"ok": False, "error": "需要具体核查问题及可用的研究模型。"}
        from rlm_runner import _rlm_select_target_chapters, _rlm_split_chapter_chunks
        spine, text = self.book_spine(doc), self._doc_text(doc)
        chapters = [{**c, "start_offset": bounds[0], "end_offset": bounds[1]} for c in spine["chapters"]
                    if (bounds := _clip(c, doc))]
        cap = min(80, self.manifest.max_rlm_chapters - self.mapped_chapters,
                  max(1, int(args.get("max_chapters") or 16)))
        if cap <= 0:
            return {"ok": False, "error": "逐章精读次数已用尽。"}
        proposed, _ = _rlm_select_target_chapters(chapters, text, chapter_indices=args.get("chapter_indices"),
                                                 prefilter_terms=_terms(args.get("terms")), max_chapters=cap)
        selected = []
        rlm_limit = getattr(self.manifest, "max_rlm_read_chars", self.manifest.max_total_read_chars)
        room = max(0, rlm_limit - getattr(self, "rlm_read_chars", 0))
        for chapter in proposed:
            start, end = chapter["start_offset"], chapter["end_offset"]
            cost = sum(len(chunk[2]) for chunk in _rlm_split_chapter_chunks(text[start:end], start))
            if cost <= room:
                selected.append(chapter)
                room -= cost
        if not selected:
            return {"ok": False, "error": "授权范围内没有可在剩余预算精读的目标章。"}
        self.mapped_chapters += len(selected)
        self._emit_trace("map_chapters", f"并发精读《{doc.title}》{len(selected)} 章")
        def on_read(start, end):
            self.remember_read(doc, start, end, "map_chapters")
        result = await execute_rlm_map_chapters(
            doc, text, selected, model, map_question=question,
            chapter_indices=[ch["chapter_index"] for ch in selected], max_chapters=len(selected),
            max_concurrency=4, report_progress=self.report_event, report_read=on_read,
        )
        self.used_rlm = True
        self.subagent_calls += result.get("scanned_chapters", 0)
        self.chapter_digests.setdefault(doc.document_id, {}).update(
            (result["chapter_index"], result) for result in result.pop("chapter_digests", []))
        for chapter in result.get("chapter_results", []):
            for finding in chapter["findings"]:
                pinned = self.op_pin_evidence({
                    "document_id": doc.document_id, "quote": finding["verbatim_quote"],
                    "start_hint": finding["start_offset"], "proposition": finding["point"],
                    "claim_type": finding["claim_type"], "attribution": finding["attribution"],
                }, exact_range=(finding["start_offset"], finding["end_offset"]))
                finding["evidence_id"] = pinned.get("evidence_id")
        return result

    def op_record_note(self, args):
        citations = args.get("citations")
        if not isinstance(citations, list):
            citations = [args] if args.get("quote") else []
        pins = []
        for index, item in enumerate(citations[:12]):
            if not isinstance(item, dict):
                continue
            pin = self.op_pin_evidence(item)
            if not pin.get("ok"):
                pin = {**pin, "index": index}
                self.quote_errors.append(pin)
            pins.append(pin)
        ids = [p["evidence_id"] for p in pins if p.get("ok")]
        ids.extend(key for key in _terms(args.get("evidence_ids")) if key in self.pinned or key in self.pinned_web)
        situation = str(args.get("situation") or "").strip()[:180]
        observation = str(args.get("observation") or "").strip()[:220]
        if ids and (situation or observation) and len(self.notes) < 48:
            strata = list(dict.fromkeys(self.pinned[eid].get("stratum_id", "") for eid in ids if eid in self.pinned))
            self.notes.append({"strata": [s for s in strata if s], "situation": situation,
                               "observation": observation, "evidence_ids": list(dict.fromkeys(ids))})
        plan = args.get("plan")
        update = args.get("plan_update")
        plan_result = self.agenda.plan(self, plan) if isinstance(plan, dict) else None
        if isinstance(update, dict):
            plan_result = self.agenda.update(self, update)
        return {"ok": all(p.get("ok") for p in pins) and (not plan_result or plan_result["ok"]),
                "citations": pins, "notes": self.notes[-12:], "plan": plan_result}

    def coverage_report(self):
        return {doc.document_id: coverage(self.book_spine(doc),
                    [w for w in self.read_windows if w["document_id"] == doc.document_id],
                    doc.scope_start, doc.scope_end) for doc in self.manifest.docs.values()}

    def priority_chapters(self, question, doc):
        named = [name.strip() for name in re.findall(r"[《「『]([^》」』]{2,40})[》」』]", question)]
        all_chapters = self.book_spine(doc)["chapters"]
        main = [ch for ch in all_chapters if ch["discourse_role"] == "main_text" and _clip(ch, doc)]
        picked = [ch for ch in main if any(name in ch["title"] and name != doc.title for name in named)]
        if main and not doc.scope_start and doc.scope_end == doc.char_count and re.search(r"结尾|末章|终章|尾声|最后|收束", question):
            if main[-1] not in picked:
                picked.insert(0, main[-1])
        return picked[:5]

    def _read_budget_available(self):
        return self.tool_calls_used < self.manifest.max_tool_calls and self.total_read_chars < self.manifest.max_total_read_chars

    def recover_priority_chapters(self, question):
        recovered = []
        for doc in self.manifest.docs.values():
            for chapter in self.priority_chapters(question, doc):
                if not self._read_budget_available():
                    return recovered
                lo, hi = _clip(chapter, doc)
                budget = min(6000, self.manifest.max_single_read_chars, self.manifest.max_total_read_chars - self.total_read_chars)
                start = max(lo, hi-budget) if re.search(r"末尾|终章|尾声", chapter["title"]) else lo
                end = min(hi, start+budget)
                spans = [w for w in self.read_windows if w["document_id"] == doc.document_id]
                if any(w["start_offset"] <= start < end <= w["end_offset"] for w in spans):
                    continue
                self.tool_calls_used += 1
                recovered.append(self.remember_read(doc, start, end, "read_passages", include_text=True))
        return recovered

    def missing_priority_evidence(self, question, evidences, *, include_previews=False):
        missing = []
        for doc in self.manifest.docs.values():
            for chapter in self.priority_chapters(question, doc):
                lo, hi = _clip(chapter, doc)
                if any(ev.get("document_id") == doc.document_id and lo <= ev["start_offset"] < ev["end_offset"] <= hi
                       for ev in evidences):
                    continue
                item = {"chapter": " › ".join(chapter["path"]), "global_index": chapter["global_index"],
                        "document_id": doc.document_id}
                if include_previews:
                    for window in reversed(self.read_windows):
                        start, end = max(lo, window["start_offset"]), min(hi, window["end_offset"])
                        if window["document_id"] == doc.document_id and start < end:
                            if re.search(r"末尾|终章|尾声", chapter["title"]):
                                start = max(start, end-2100)
                            else:
                                end = min(end, start+2100)
                            item.update(start_offset=start, end_offset=end, text=self._doc_text(doc)[start:end])
                            break
                missing.append(item)
        return missing

    def completion_reserve(self, question):
        if not self.global_question:
            return 0
        needed = []
        for did, values in self.coverage_report().items():
            doc = self.manifest.docs[did]
            if doc.scope_start or doc.scope_end != doc.char_count:
                continue
            seen = {w["coordinate"].get("global_index") for w in self.read_windows
                    if w["document_id"] == did and w.get("coordinate")}
            priority = [ch for ch in self.priority_chapters(question, doc) if ch["global_index"] not in seen]
            gaps = set(required_gaps(values)) - {c["stratum_id"] for c in priority}
            needed.append(len(gaps) + len(priority))
        return min(8, sum(needed))

    def recover_coverage(self, question):
        if not self._read_budget_available():
            return None
        covering = self.coverage_report()
        if not self.global_question and len(covering) == 1:
            return None
        recovery = []
        for did, covered in covering.items():
            doc = self.manifest.docs[did]
            if doc.scope_start or doc.scope_end != doc.char_count:
                continue
            gaps = required_gaps(covered) if self.global_question else []
            if not gaps and len(covering) > 1 and not any(w["document_id"] == did for w in self.read_windows):
                gaps = [next((sid for sid, item in covered.items() if item["main_chars"]), "S1")]
            if not gaps:
                continue
            if did not in self.coverage_candidates:
                terms = inferred_question_targets(self.book_spine(doc), question)
                hits = self.op_search_passages({"document_id": did, "mode": "stratified", "terms": terms, "query": question})
                self.coverage_candidates[did] = {w["coordinate"]["stratum_id"]: w for w in hits.get("windows", [])}
            spine = self.book_spine(doc)
            by_index = {ch["global_index"]: ch for ch in spine["chapters"]}
            landmarks = [by_index[item["global_index"]] for item in spine["landmarks"]]
            book_close = next((by_index[item["global_index"]] for item in spine["landmarks"]
                               if item["kind"] == "book_close" and item["global_index"] in by_index), None)
            for sid in reversed(gaps):
                if self.tool_calls_used >= self.manifest.max_tool_calls:
                    return recovery or None
                left, right = stratum_bounds(int(sid[1]), doc.char_count)
                reachable = [c for c in landmarks if c["body_start"] < right and c["body_end"] > left]
                landmark = reachable[-1] if reachable else None
                item = self.coverage_candidates[did].get(sid)
                if item is None and landmark:
                    item = {"start_offset": landmark["body_start"], "end_offset": landmark["body_end"]}
                if not item:
                    continue
                lo = max(left, item["start_offset"])
                length = min(4000, self.manifest.max_single_read_chars, self.manifest.max_total_read_chars - self.total_read_chars)
                hi = min(right, item["end_offset"], lo + length)
                if hi > lo:
                    self.tool_calls_used += 1
                    read = self.remember_read(doc, lo, hi, "read_passages", include_text=True)
                    if landmark:
                        read["landmark"] = {"title": landmark["title"], "global_index": landmark["global_index"],
                                            "body_start": max(left, landmark["body_start"])}
                    recovery.append(read)
                # Ensure full-book trajectory questions also inspect the book_close ending tail when S5 was empty.
                if self.global_question and sid == "S5" and book_close and self._read_budget_available():
                    close_bounds = _clip(book_close, doc)
                    if close_bounds:
                        close_len = min(4000, self.manifest.max_single_read_chars,
                                        self.manifest.max_total_read_chars - self.total_read_chars)
                        close_hi = close_bounds[1]
                        close_lo = max(close_bounds[0], close_hi - close_len)
                        already = any(
                            w["document_id"] == did and w["start_offset"] <= close_lo and w["end_offset"] >= close_hi
                            for w in self.read_windows
                        )
                        if close_hi > close_lo and not already:
                            self.tool_calls_used += 1
                            close_read = self.remember_read(doc, close_lo, close_hi, "read_passages", include_text=True)
                            close_read["landmark"] = {
                                "title": book_close["title"], "global_index": book_close["global_index"],
                                "body_start": close_lo, "kind": "book_close",
                            }
                            recovery.append(close_read)
        return recovery or None
