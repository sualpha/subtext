"""Deterministic coverage, exact anchoring and discourse checks (ARCH v2)."""
import hashlib
import re

from book_spine import (
    chapter_at, clean_speaker_clause, coordinate, is_valid_person_candidate, stratum_bounds,
)

_GLOBAL = re.compile(
    r"全书|全篇|通篇|整(?:本|部)|始终|从未|从不|有没有|是否有过|演变|变化|转变|转折|催化|"
    r"前后|阶段|各章|从头到尾|早晚年|早期.{0,12}后期|如何.{0,8}(?:发展|形成)|后来.{0,12}(?:成为|变成)|越来越|"
    r"(?i:\b(?:throughout|never|entire|evolv\w*|turning point|over time)\b)"
)
_SPEECH_CUES = (
    r"说道|问道|答道|笑道|冷笑道|苦笑道|微笑道|喊道|叫道|叹道|喝道|吼道|回道|骂道|哼道|"
    r"低声说|低声道|轻声道|沉声道|冷声道|小声说|大声说|高声道|自语道|心想|想道|"
    r"反问|追问|回答|解释道?|补充道?|说|问|答|想|写道"
)
_BEFORE = re.compile(rf"([\u3400-\u9fffA-Za-z·]{{1,20}}?)(?:{_SPEECH_CUES})\s*[,，：:]?\s*$")
_AFTER = re.compile(rf"^\s*[,，。:：]?\s*([\u3400-\u9fffA-Za-z·]{{1,18}}?)(?:{_SPEECH_CUES})")
_SPEAKER_PREP = re.compile(r"(?:对|向|朝|冲|望着|看着|盯着)")
_QUOTES = {"“": "”", "「": "」", "『": "』", "‘": "’", '"': '"'}


def is_global_question(question):
    return bool(_GLOBAL.search(question or ""))


def locate_quote(text, quote, start, end, *, hint=None, hint_end=None, exact_range=None):
    if exact_range is not None:
        start, end = exact_range
    if isinstance(hint, int) and exact_range is None and start <= hint < end:
        if text.startswith(quote, hint, end):
            return hint, None
        hi = hint_end if isinstance(hint_end, int) and hint_end > hint else hint + 2400
        lo, hi = max(start, hint - 260), min(end, hi + 260)
        pos = text.find(quote, lo, hi)
        if pos >= 0 and text.find(quote, pos + 1, hi) < 0:
            return pos, None
    pos = text.find(quote, start, end)
    if pos < 0:
        return -1, "引文未在授权原文中逐字匹配，请从已读原文准确复制。"
    if text.find(quote, pos + 1, end) >= 0:
        return -1, "引文在授权范围内多次出现，请附准确起点或扩展引文。"
    return pos, None


def discourse(text, spine, start, end, scope_start, scope_end):
    chapter = chapter_at(spine["chapters"], start)
    place = coordinate(chapter, start, len(text))
    if chapter and (chapter["discourse_role"] == "paratext" or start >= chapter["body_end"]):
        return {**place, "discourse_role": "paratext", "speaker_hint": ""}
    # Local pairing works across wrapped lines. Crossing a pair boundary is mixed.
    left = max(scope_start, start - 3200, chapter["body_start"] if chapter else 0)
    right = min(scope_end, end + 160, chapter["body_end"] if chapter else len(text))
    stack = []
    pairs = []
    for offset in range(left, right):
        char = text[offset]
        if stack and char == _QUOTES[stack[-1][0]]:
            _, opened = stack.pop()
            pairs.append((opened, offset))
        elif char in _QUOTES:
            stack.append((char, offset))
    contains = [(lo, hi) for lo, hi in pairs if lo <= start and end <= hi + 1]
    contains.extend((lo, right) for _, lo in stack if lo <= start and end <= right)
    if contains:
        lo, hi = max(contains)
        before = text[max(left, lo - 64):lo].rsplit("\n", 1)[-1]
        after = text[hi+1:min(right, hi+53)].split("\n", 1)[0]
        # Prefer adjacent names already corroborated by the book spine.
        known = sorted((item["name"] for item in spine["entities"] if item["kind"] == "person"), key=len, reverse=True)
        before_match = _BEFORE.search(before)
        after_match = _AFTER.search(after)
        attribution = before_match or after_match
        raw_hint = attribution[1] if attribution else ""
        speaker = clean_speaker_clause(_SPEAKER_PREP.split(raw_hint, maxsplit=1)[0])
        hint = next((name for name in known if name in speaker), "")
        if not hint and before_match and not speaker:
            sentence = re.split(r"[。！？；]", before[:before_match.start()])[-1]
            prior_clause = clean_speaker_clause(_SPEAKER_PREP.split(sentence.split("，")[0].split(",")[0], maxsplit=1)[0])
            hint = next((name for name in known if name in prior_clause), "")
        if not hint and 2 <= len(speaker) <= 5 and is_valid_person_candidate(speaker):
            hint = speaker
        return {**place, "discourse_role": "dialogue", "speaker_hint": hint}
    mixed = any(a < end and b >= start for a, b in pairs)
    if chapter and start < chapter["body_end"] < end:
        mixed = True
    return {**place, "discourse_role": "mixed" if mixed else "narration", "speaker_hint": ""}


def nearby_original(text, windows, quote, hint=None):
    candidates = []
    for window in windows[-16:]:
        start, end = window["start_offset"], window["end_offset"]
        if isinstance(hint, int) and start <= hint < end:
            lo, hi = max(start, hint - 120), min(end, hint + 240)
            return {"start_offset": lo, "end_offset": hi, "text": text[lo:hi]}
        for length in (12, 8, 4):
            token = quote[:length] if len(quote) >= length else ""
            if token and (position := text.find(token, start, end)) >= 0:
                candidates.append((length, position, start, end))
                break
    if candidates:
        _, position, start, end = max(candidates)
        lo, hi = max(start, position - 80), min(end, position + 190)
    elif windows:
        lo, hi = windows[-1]["start_offset"], min(windows[-1]["end_offset"], windows[-1]["start_offset"] + 240)
    else:
        return None
    return {"start_offset": lo, "end_offset": hi, "text": text[lo:hi]}


def anchor_is_exact(evidence, text, lo, hi):
    start, end = evidence.get("start_offset"), evidence.get("end_offset")
    return (type(start) is int and type(end) is int and lo <= start < end <= hi
            and text[start:end] == evidence.get("quote")
            and hashlib.sha256(text[start:end].encode("utf-8")).hexdigest() == evidence.get("quote_hash"))


def coverage(spine, windows, lo, hi):
    size = spine["char_count"]
    if hi <= lo:
        return {}
    covered = {}
    for index in range(1, 6):
        left, right = stratum_bounds(index, size)
        left, right = max(lo, left), min(hi, right)
        if right <= left:
            continue
        spans = sorted((max(left, w["start_offset"]), min(right, w["end_offset"])) for w in windows
                       if w["start_offset"] < right and w["end_offset"] > left)
        relevant = [(max(left, c["body_start"]), min(right, c["body_end"]))
                    for c in spine["chapters"] if c["discourse_role"] == "main_text"
                    and c["body_start"] < right and c["body_end"] > left]
        total = sum(max(0, b - a) for a, b in relevant)
        visited = 0
        for a, b in relevant:
            cursor = a
            for start, end in spans:
                visited += max(0, min(b, end) - max(cursor, start))
                cursor = max(cursor, min(b, end))
        covered[f"S{index}"] = {"read_chars": visited, "main_chars": total}
    return covered


def required_gaps(covered):
    absent = [sid for sid, values in covered.items() if values["main_chars"] and not values["read_chars"]]
    return sorted({sid for sid in absent if sid in {"S4", "S5"}}
                  | {sid for sid in absent if f"S{int(sid[1:]) - 1}" in absent or f"S{int(sid[1:]) + 1}" in absent})


def verified_draft(runtime, answer, question, normalize):
    """Retain sections with exact, authorized co-located anchors and return repair targets."""
    summary, limitations, sections, followups = normalize(answer, runtime)
    exact = {}
    for key, ev in runtime.pinned.items():
        if ev["source_kind"] == "reference":
            source = runtime.manifest.refs.get(ev["ref_id"])
            if source and ev["snapshot_hash"] == source.snapshot_hash:
                text = runtime._ref_text(source)
                if anchor_is_exact(ev, text, 0, len(text)):
                    exact[key] = ev
        else:
            doc = runtime.manifest.docs.get(ev["document_id"])
            if doc and ev["snapshot_hash"] == doc.snapshot_hash and anchor_is_exact(ev, runtime._doc_text(doc), doc.scope_start, doc.scope_end):
                exact[key] = ev
    external = {eid: ev for eid, ev in runtime.pinned_web.items()
                if runtime.manifest.enable_web_fact_check and isinstance(ev.get("snippet"), str)
                and hashlib.sha256(ev["snippet"].encode("utf-8")).hexdigest() == ev.get("snippet_hash")}
    valid = exact | external
    kept = []
    for section in sections:
        refs = set(re.findall(r"\[([EW]\d+)\]", section["content"])) | set(section["evidence_ids"])
        if refs and refs <= valid.keys() and not section.get("unknown_evidence_ids"):
            kept.append({"heading": section["heading"], "content": section["content"], "evidence_ids": sorted(refs)})
    used = {eid for sec in kept for eid in sec["evidence_ids"]}
    used.update(re.findall(r"\[([EW]\d+)\]", " ".join(sec["content"] for sec in kept)))
    summary_ids = set(re.findall(r"\[([EW]\d+)\]", summary))
    if summary_ids:
        if summary_ids <= valid.keys():
            used.update(summary_ids)
        else:
            summary = kept[0]["content"][:800] if kept else ""
    elif kept:
        summary = summary or kept[0]["content"][:800]
    elif not sections and summary and valid:
        used.update(valid.keys())
    else:
        summary = ""
    evidence = [ev for eid, ev in exact.items() if eid in used]
    web = [ev for eid, ev in external.items() if eid in used]
    full = all(any(ev["document_id"] == did for ev in evidence) for did in runtime.manifest.docs)
    return {
        "status": "completed" if (kept or summary) and full else "partial" if kept or summary else "insufficient_evidence",
        "summary": summary or "本轮暂未找到足以支撑结论的原文依据。",
        "limitations": limitations if kept or summary else "在本次授权范围内暂未找到充分依据。", "sections": kept, "follow_up_suggestions": followups,
        "verified_evidences": evidence, "verified_web_evidences": web,
        "omitted": len(sections) - len(kept), "review_attempts": 0, "needs_revision": False,
        "missing_document_ids": [did for did in runtime.manifest.docs if not any(ev["document_id"] == did for ev in evidence)],
    }
