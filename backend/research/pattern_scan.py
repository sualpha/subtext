"""按授权原文的连续区段扫描词形变化。仅返回定位线索，不推断情绪或因果。"""
import math
from itertools import accumulate

from book_spine import stratum_bounds


def _pattern_intervals(chapters, start, end):
    # Include prefaces and uncatalogued tails. Split very long chapters for unstructured TXT.
    cuts = sorted({start, end, *(c["start_offset"] for c in chapters if start < c["start_offset"] < end)})
    for a, b in zip(cuts, cuts[1:]):
        step = 4000 if b - a > 12000 else b - a
        for pos in range(a, b, step):
            yield pos, min(pos + step, b)


def pattern_change_candidates(rows, paired, limit=8):
    """Rows hold (start, end, A count, B count, first match). Compare adjacent and flanking windows."""
    a = [0, *accumulate(row[2] for row in rows)]
    b = [0, *accumulate(row[3] for row in rows)]
    n = len(rows)

    def level(i, j):
        hits = a[j] - a[i]
        if paired:
            total = hits + b[j] - b[i]
            return (hits / total, total) if total else (None, 0)
        return (hits * 1000 / (rows[j-1][1] - rows[i][0]), hits)

    candidates = {"transient": [], "shift": []}
    for width in (1, 3, 5, 10, 20, 40, 80):
        for i in range(width, n - width + 1):
            left, nl = level(i-width, i)
            mid, nm = level(i, i+width)
            if left is None or mid is None or left == mid:
                continue
            weight = min(nl, nm) if paired else nl + nm
            score = abs(left - mid) * math.sqrt(min(25, weight))
            candidates["shift"].append((score, i, width))
            if i + 2 * width <= n:
                right, nr = level(i + width, i + 2 * width)
                if right is None:
                    continue
                delta = min(abs(mid - left), abs(mid - right)) - abs(left - right)
                if delta > 0:
                    weight = min(weight, nr) if paired else weight + nr
                    candidates["transient"].append((delta * math.sqrt(min(25, weight)), i, width))
    out = []
    for kind, items in candidates.items():
        spans = []
        for score, i, width in sorted(items, key=lambda v: (-v[0], v[2], v[1])):
            if any(i < hi and i + width > lo for lo, hi in spans):
                continue
            spans.append((i, i + width))
            def window(j):
                return {"start": rows[j][0], "end": rows[j+width-1][1],
                        "counts": [a[j+width]-a[j], b[j+width]-b[j]],
                        "around_offset": next((r[4] for r in rows[j:j+width] if r[4] is not None), rows[j][0])}
            item = {"kind": kind, "width": width, "before": window(i-width), "focus": window(i)}
            if kind == "transient":
                item["after"] = window(i+width)
            out.append(item)
            if len(spans) >= limit // 2:
                break
    return out


def scan_research_patterns(text, chapters, start, end, args):
    def terms(key):
        raw = args.get(key)
        if not isinstance(raw, list):
            return []
        return list(dict.fromkeys(t.strip() for t in raw[:8] if isinstance(t, str) and 1 <= len(t.strip()) <= 32))

    aa, bb = terms("terms"), terms("contrast_terms")
    if not aa or set(aa) & set(bb):
        return {"ok": False, "error": "请提供一至八个短词，两组不得包含相同词。"}
    rows = []
    matches = []
    hist = [{"bin": i, "start": lo, "end": hi, "scanned_chars": 0, "counts": [0, 0], "cooccurrences": 0}
            for i in range(1, 11) for lo, hi in [stratum_bounds(i, args.get("book_size") or len(text), 10)]]
    chapter_only = args.get("chapter_only")
    regions = [(c["start_offset"], c["end_offset"], c.get("global_index"))
               for c in chapters] if chapter_only else [(lo, hi, None) for lo, hi in _pattern_intervals(chapters, start, end)]
    cooccur = terms("cooccur_terms")
    radius = max(8, min(500, int(args.get("near_chars") or 100)))
    term_stats = {term: {"count": 0, "first": None, "last": None} for term in aa + bb}
    first = last = None
    for lo, hi, index in regions:
        for bucket in hist:
            left, right = max(lo, bucket["start"]), min(hi, bucket["end"])
            if left >= right:
                continue
            bucket["scanned_chars"] += right - left
            for a in range(left, right, 4000):
                b = min(a + 4000, right)

                def hits(group):
                    offsets = []
                    for term in group:
                        pos = a
                        while (pos := text.find(term, pos, min(hi, b + len(term) - 1))) >= 0 and pos < b:
                            if not cooccur or any(text.find(t, max(lo, pos-radius), min(hi, pos+len(term)+radius)) >= 0
                                                  for t in cooccur):
                                offsets.append(pos)
                                stat = term_stats[term]
                                stat["count"] += 1
                                found = {"offset": pos, "global_index": index}
                                stat["first"] = stat["first"] or found
                                stat["last"] = found
                            pos += len(term)
                    return offsets

                aa_hits, bb_hits = hits(aa), hits(bb)
                ca, cb = len(aa_hits), len(bb_hits)
                bucket["counts"][0] += ca
                bucket["counts"][1] += cb
                if cooccur:
                    bucket["cooccurrences"] += ca + cb
                hit_positions = aa_hits + bb_hits
                offset = min(hit_positions, default=None)
                if offset is not None:
                    first = first or {"offset": offset, "global_index": index}
                    last = {"offset": max(hit_positions), "global_index": index}
                    matches.append({"around_offset": offset, "counts": [ca, cb], "global_index": index})
                rows.append((a, b, ca, cb, offset))
    for bucket in hist:
        bucket["per_1000_chars"] = [round(count * 1000 / max(1, bucket["scanned_chars"]), 2) for count in bucket["counts"]]
    count = min(len(matches), 12)
    candidates = pattern_change_candidates(rows, bool(bb))
    if bb and not cooccur:
        # A rare opposing action can occur well after the common cue in the same chapter.
        # Locate the group whose share rose, instead of always reading the first common hit.
        def share(region):
            x, y = region["counts"]
            return x / max(1, x+y)
        for candidate in candidates:
            focus = candidate["focus"]
            rose = share(focus) > share(candidate["before"])
            for key in ("before", "focus", "after"):
                if key in candidate:
                    region = candidate[key]
                    group = aa if (key == "focus") == rose else bb
                    region["around_offset"] = min(
                        (pos for term in group if (pos := text.find(term, region["start"], region["end"])) >= 0),
                        default=region["around_offset"],
                    )
    return {
        "ok": True, "scope": [start, end], "terms": aa, "contrast_terms": bb,
        "intervals_scanned": len(rows), "histogram": hist, "term_stats": term_stats, "first_appearance": first, "last_appearance": last, "matching_intervals": len(matches),
        "samples": [matches[round(i*(len(matches)-1)/max(1, count-1))] for i in range(count)],
        "candidates": candidates,
        "basis": "按目录分段，超长段每四千字分隔。段内各词独立计次。双组比较首组占比，缺测跳过；单组比较千字频率。"
                 "transient 为暂时偏离，shift 为前后差异。按叙述顺序定位，回读才能核实归属。",
    }
