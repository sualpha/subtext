use rusqlite::{params, Connection, OpenFlags};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::Mutex,
};
use tauri::{AppHandle, Manager};

pub(crate) const LEXICON_DB_FILENAME: &str = "subtext_lexicon_zh.sqlite3";
pub(crate) const REFERENCE_PARSER_VERSION: i64 = 2;
const READER_PAGE_LENGTH: i64 = 6_000;
const MAX_CUSTOM_LEXICON_BYTES: usize = 8 * 1024 * 1024;
const MAX_CUSTOM_LEXICON_ENTRIES: usize = 50_000;

struct LoadedLexicon {
    path: PathBuf,
    conn: Connection,
    trad_to_simp: HashMap<char, char>,
}

#[derive(Default)]
pub(crate) struct LexiconStore(Mutex<Option<LoadedLexicon>>);

pub(crate) fn resolve_lexicon_db(resource_dir: Option<&Path>) -> Option<PathBuf> {
    if let Some(custom) = std::env::var_os("SUBTEXT_LEXICON_DB") {
        let p = PathBuf::from(custom);
        if p.is_file() {
            return Some(p);
        }
    }
    if let Some(res_dir) = resource_dir {
        let bundled = res_dir.join("lexicon").join(LEXICON_DB_FILENAME);
        if bundled.is_file() {
            return Some(bundled);
        }
    }
    let dev_path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("resources")
        .join("lexicon")
        .join(LEXICON_DB_FILENAME);
    if dev_path.is_file() {
        return Some(dev_path);
    }
    None
}

fn open_readonly_db(path: &Path) -> Result<Connection, String> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .map_err(|e| format!("无法打开只读词典库：{e}"))?;
    let _ = conn.busy_timeout(std::time::Duration::from_millis(1500));
    Ok(conn)
}

fn load_lexicon_inner(path: PathBuf) -> Result<LoadedLexicon, String> {
    let conn = open_readonly_db(&path)?;
    let mut trad_to_simp = HashMap::new();
    if let Ok(mut stmt) = conn.prepare("SELECT trad, simp FROM trad_to_simp") {
        if let Ok(rows) = stmt.query_map([], |row| {
            let t: String = row.get(0)?;
            let s: String = row.get(1)?;
            Ok((t, s))
        }) {
            for item in rows.flatten() {
                if let (Some(tc), Some(sc)) = (item.0.chars().next(), item.1.chars().next()) {
                    trad_to_simp.insert(tc, sc);
                }
            }
        }
    }
    Ok(LoadedLexicon {
        path,
        conn,
        trad_to_simp,
    })
}

fn clean_lookup_term(raw: &str) -> String {
    let trimmed = raw.trim();
    let is_edge_punct = |c: char| {
        c.is_whitespace()
            || matches!(
                c,
                '“' | '”'
                    | '‘'
                    | '’'
                    | '「'
                    | '」'
                    | '『'
                    | '』'
                    | '《'
                    | '》'
                    | '〈'
                    | '〉'
                    | '（'
                    | '）'
                    | '('
                    | ')'
                    | '['
                    | ']'
                    | '【'
                    | '】'
                    | '〔'
                    | '〕'
                    | '，'
                    | '。'
                    | '、'
                    | '；'
                    | '：'
                    | '！'
                    | '？'
                    | '—'
                    | '…'
                    | ','
                    | '.'
                    | ';'
                    | ':'
                    | '!'
                    | '?'
                    | '"'
                    | '\''
            )
    };
    trimmed.trim_matches(is_edge_punct).trim().to_owned()
}

fn is_cjk(c: char) -> bool {
    let cp = c as u32;
    (0x4E00..=0x9FFF).contains(&cp)
        || (0x3400..=0x4DBF).contains(&cp)
        || (0x20000..=0x2A6DF).contains(&cp)
        || (0xF900..=0xFAFF).contains(&cp)
}

fn query_idiom(conn: &Connection, word: &str) -> Option<Value> {
    conn.query_row(
        "SELECT word, pinyin, explanation, derivation, example FROM lexicon_idioms WHERE word = ?",
        params![word],
        |row| {
            Ok(json!({
                "word": row.get::<_, String>(0)?,
                "pinyin": row.get::<_, String>(1)?,
                "explanation": row.get::<_, String>(2)?,
                "derivation": row.get::<_, String>(3)?,
                "example": row.get::<_, String>(4)?,
            }))
        },
    )
    .ok()
}

fn query_word(conn: &Connection, word: &str) -> Option<Value> {
    conn.query_row(
        "SELECT word, explanation FROM lexicon_words WHERE word = ?",
        params![word],
        |row| {
            Ok(json!({
                "word": row.get::<_, String>(0)?,
                "explanation": row.get::<_, String>(1)?,
            }))
        },
    )
    .ok()
}

fn query_char(conn: &Connection, ch: char) -> Option<Value> {
    let s = ch.to_string();
    conn.query_row(
        "SELECT ch, pinyin, radical, strokes, oldword, explanation FROM lexicon_chars WHERE ch = ?",
        params![s],
        |row| {
            Ok(json!({
                "ch": row.get::<_, String>(0)?,
                "pinyin": row.get::<_, String>(1)?,
                "radical": row.get::<_, String>(2)?,
                "strokes": row.get::<_, i64>(3)?,
                "oldword": row.get::<_, String>(4)?,
                "explanation": row.get::<_, String>(5)?,
            }))
        },
    )
    .ok()
}

fn query_char_pinyin(conn: &Connection, ch: char) -> Option<String> {
    let s = ch.to_string();
    conn.query_row(
        "SELECT pinyin FROM lexicon_chars WHERE ch = ?",
        params![s],
        |row| row.get::<_, String>(0),
    )
    .ok()
    .filter(|p| !p.is_empty())
}

fn build_joined_pinyin(conn: &Connection, text: &str) -> String {
    let mut parts = Vec::new();
    for ch in text.chars() {
        if !is_cjk(ch) {
            continue;
        }
        if let Some(py) = query_char_pinyin(conn, ch) {
            parts.push(py);
        }
    }
    parts.join(" ")
}

fn find_context_spanning_words(
    loaded: &LoadedLexicon,
    before_raw: &str,
    cleaned_orig: &str,
    after_raw: &str,
) -> Vec<Value> {
    let norm_str = |s: &str| -> Vec<char> {
        s.chars()
            .map(|c| *loaded.trad_to_simp.get(&c).unwrap_or(&c))
            .collect()
    };
    let sel_chars = norm_str(cleaned_orig);
    if sel_chars.is_empty() || sel_chars.len() > 8 || !sel_chars.iter().all(|c| is_cjk(*c)) {
        return Vec::new();
    }

    // 只取紧邻选区两侧的连续汉字（最多各 6 字），避免跨越标点或跨句误拼
    let before_cjk: Vec<char> = before_raw
        .chars()
        .rev()
        .take_while(|c| is_cjk(*c))
        .take(6)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
        .map(|c| *loaded.trad_to_simp.get(&c).unwrap_or(&c))
        .collect();
    let after_cjk: Vec<char> = after_raw
        .chars()
        .take_while(|c| is_cjk(*c))
        .take(6)
        .map(|c| *loaded.trad_to_simp.get(&c).unwrap_or(&c))
        .collect();

    if before_cjk.is_empty() && after_cjk.is_empty() {
        return Vec::new();
    }

    let sel_start = before_cjk.len();
    let sel_end = sel_start + sel_chars.len();
    let mut combined = Vec::with_capacity(sel_end + after_cjk.len());
    combined.extend_from_slice(&before_cjk);
    combined.extend_from_slice(&sel_chars);
    combined.extend_from_slice(&after_cjk);

    let total = combined.len();
    let mut candidates: Vec<(usize, usize, usize, String)> = Vec::new();
    let mut seen = HashSet::new();

    for s in 0..total {
        for e in (s + 2)..=(s + 8).min(total) {
            // 必须与用户选区存在交集，且不能就是选区本身
            if e <= sel_start || s >= sel_end {
                continue;
            }
            if s == sel_start && e == sel_end {
                continue;
            }
            let sub: String = combined[s..e].iter().collect();
            if seen.contains(&sub) {
                continue;
            }
            seen.insert(sub.clone());
            // 优先级：完整包裹选区的更长词 > 部分重叠的更长词
            let covers_all = usize::from(s <= sel_start && e >= sel_end);
            let overlap = e.min(sel_end) - s.max(sel_start);
            candidates.push((covers_all, e - s, overlap, sub));
        }
    }

    candidates.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.cmp(&a.1)).then(b.2.cmp(&a.2)));

    let mut out = Vec::new();
    let mut chosen_words: Vec<String> = Vec::new();
    for (_covers, _len, _ov, sub) in candidates {
        // 避免已被更长已选词完全包含的子词重复刷屏
        if chosen_words.iter().any(|w| w.contains(&sub)) {
            continue;
        }
        if let Some(idiom) = query_idiom(&loaded.conn, &sub) {
            chosen_words.push(sub);
            out.push(json!({
                "word": idiom["word"],
                "kind": "idiom",
                "pinyin": idiom["pinyin"],
                "explanation": idiom["explanation"],
                "derivation": idiom["derivation"],
            }));
        } else if let Some(word) = query_word(&loaded.conn, &sub) {
            let py = build_joined_pinyin(&loaded.conn, &sub);
            chosen_words.push(sub);
            out.push(json!({
                "word": word["word"],
                "kind": "word",
                "pinyin": py,
                "explanation": word["explanation"],
                "derivation": "",
            }));
        }
        if out.len() >= 3 {
            break;
        }
    }
    out
}

fn lookup_with_conn(
    loaded: &LoadedLexicon,
    raw_term: &str,
    context_before: &str,
    context_after: &str,
) -> Value {
    let cleaned = clean_lookup_term(raw_term);
    if cleaned.is_empty() {
        return json!({
            "available": true,
            "query": "",
            "normalized": "",
            "pinyin": "",
            "exact_idiom": null,
            "exact_word": null,
            "context_words": [],
            "segments": [],
            "char_entries": [],
        });
    }

    let normalized: String = cleaned
        .chars()
        .map(|c| *loaded.trad_to_simp.get(&c).unwrap_or(&c))
        .collect();
    let chars: Vec<char> = normalized.chars().collect();
    let orig_chars: Vec<char> = cleaned.chars().collect();

    let exact_idiom = query_idiom(&loaded.conn, &cleaned)
        .or_else(|| (normalized != cleaned).then(|| query_idiom(&loaded.conn, &normalized)).flatten());

    let exact_word = if exact_idiom.is_none() && chars.len() >= 2 {
        query_word(&loaded.conn, &cleaned)
            .or_else(|| (normalized != cleaned).then(|| query_word(&loaded.conn, &normalized)).flatten())
    } else {
        None
    };

    // 当选区是单字、或未直接命中整词（例如误拖选了“地方主义”中的“方主”或“布尔什维克”中的“布尔”）时，
    // 自动在紧邻上下文中识别包含选区的完整词典词条（整词优先）。
    let context_words = if exact_idiom.is_none() && exact_word.is_none() {
        find_context_spanning_words(loaded, context_before, &cleaned, context_after)
    } else {
        Vec::new()
    };

    let mut segments: Vec<Value> = Vec::new();
    if exact_idiom.is_none() && exact_word.is_none() && chars.len() >= 2 && chars.len() <= 18 {
        let mut seen = HashSet::new();
        let mut idx = 0usize;
        while idx < chars.len() && segments.len() < 4 {
            let mut matched = false;
            let max_len = (chars.len() - idx).min(6);
            for len in (2..=max_len).rev() {
                let sub: String = chars[idx..idx + len].iter().collect();
                if seen.contains(&sub) {
                    continue;
                }
                if let Some(idiom) = query_idiom(&loaded.conn, &sub) {
                    seen.insert(sub);
                    segments.push(json!({
                        "word": idiom["word"],
                        "kind": "idiom",
                        "pinyin": idiom["pinyin"],
                        "explanation": idiom["explanation"],
                        "derivation": idiom["derivation"],
                    }));
                    idx += len;
                    matched = true;
                    break;
                }
                if let Some(word) = query_word(&loaded.conn, &sub) {
                    let py = build_joined_pinyin(&loaded.conn, &sub);
                    seen.insert(sub);
                    segments.push(json!({
                        "word": word["word"],
                        "kind": "word",
                        "pinyin": py,
                        "explanation": word["explanation"],
                        "derivation": "",
                    }));
                    idx += len;
                    matched = true;
                    break;
                }
            }
            if !matched {
                idx += 1;
            }
        }
    }

    let mut char_entries: Vec<Value> = Vec::new();
    // 始终为单字查字义；多字词仅在无整词/切词命中时提供按需折叠的逐字兜底数据，避免逐字刷屏
    let need_chars = chars.len() == 1
        || (exact_idiom.is_none() && exact_word.is_none() && segments.is_empty());
    if need_chars {
        let mut seen_ch = HashSet::new();
        for (i, ch) in chars.iter().enumerate() {
            if !is_cjk(*ch) || seen_ch.contains(ch) {
                continue;
            }
            seen_ch.insert(*ch);
            if let Some(mut entry) = query_char(&loaded.conn, *ch) {
                if let Some(orig) = orig_chars.get(i) {
                    if orig != ch && entry["oldword"].as_str().unwrap_or("").is_empty() {
                        entry["oldword"] = json!(orig.to_string());
                    }
                }
                char_entries.push(entry);
                if char_entries.len() >= 4 {
                    break;
                }
            }
        }
    }

    let pinyin = if let Some(ref idiom) = exact_idiom {
        idiom["pinyin"].as_str().unwrap_or("").to_owned()
    } else if chars.len() == 1 {
        char_entries
            .first()
            .and_then(|e| e["pinyin"].as_str())
            .unwrap_or("")
            .to_owned()
    } else if chars.len() <= 12 {
        build_joined_pinyin(&loaded.conn, &normalized)
    } else {
        String::new()
    };

    json!({
        "available": true,
        "query": cleaned,
        "normalized": normalized,
        "pinyin": pinyin,
        "exact_idiom": exact_idiom,
        "exact_word": exact_word,
        "context_words": context_words,
        "segments": segments,
        "char_entries": char_entries,
    })
}

pub(crate) fn lookup_lexicon_term(
    app: &AppHandle,
    raw_term: &str,
    context_before: &str,
    context_after: &str,
) -> Value {
    let store = app.state::<LexiconStore>();
    let mut guard = match store.0.lock() {
        Ok(g) => g,
        Err(_) => {
            return json!({
                "available": false,
                "error": "词典状态不可用。",
                "query": clean_lookup_term(raw_term),
            });
        }
    };
    let resource_dir = app.path().resource_dir().ok();
    let resolved = resolve_lexicon_db(resource_dir.as_deref());
    let Some(db_path) = resolved else {
        return json!({
            "available": false,
            "query": clean_lookup_term(raw_term),
            "normalized": "",
            "pinyin": "",
            "exact_idiom": null,
            "exact_word": null,
            "context_words": [],
            "segments": [],
            "char_entries": [],
        });
    };

    let needs_reload = guard.as_ref().is_none_or(|loaded| loaded.path != db_path);
    if needs_reload {
        match load_lexicon_inner(db_path) {
            Ok(loaded) => *guard = Some(loaded),
            Err(err) => {
                return json!({
                    "available": false,
                    "error": err,
                    "query": clean_lookup_term(raw_term),
                });
            }
        }
    }

    match guard.as_ref() {
        Some(loaded) => lookup_with_conn(loaded, raw_term, context_before, context_after),
        None => json!({ "available": false, "query": clean_lookup_term(raw_term) }),
    }
}

pub(crate) fn read_page_references_fast(
    library_path: &Path,
    document_id: &str,
    start_offset: i64,
    end_offset: i64,
) -> Option<Value> {
    let conn = open_readonly_db(library_path).ok()?;
    let snap: String = conn
        .query_row(
            "SELECT text_hash FROM source_documents WHERE document_id = ?",
            params![document_id],
            |row| row.get(0),
        )
        .ok()?;
    let state_ok: Option<(String, i64, i64)> = conn
        .query_row(
            "SELECT snapshot_hash, parser_version, link_count FROM document_reference_index_state WHERE document_id = ?",
            params![document_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .ok();
    let (indexed_hash, parser_ver, total_count) = state_ok?;
    if indexed_hash != snap || parser_ver != REFERENCE_PARSER_VERSION {
        return None;
    }

    let mut stmt = conn
        .prepare(
            "SELECT ref_id, ref_kind, marker_text, source_start, source_end, source_quote_hash,
                    target_start, target_end, target_label, preview_text, resolution_tier,
                    alt_targets_json
             FROM document_reference_links
             WHERE document_id = ? AND snapshot_hash = ?
               AND source_start < ? AND source_end > ?
             ORDER BY source_start ASC, source_end ASC",
        )
        .ok()?;
    let rows = stmt
        .query_map(params![document_id, snap, end_offset, start_offset], |row| {
            let raw_alts: String = row.get(11).unwrap_or_else(|_| "[]".into());
            let alt_targets: Value = serde_json::from_str(&raw_alts).unwrap_or_else(|_| json!([]));
            Ok(json!({
                "ref_id": row.get::<_, String>(0)?,
                "ref_kind": row.get::<_, String>(1)?,
                "marker_text": row.get::<_, String>(2)?,
                "source_start": row.get::<_, i64>(3)?,
                "source_end": row.get::<_, i64>(4)?,
                "source_quote_hash": row.get::<_, String>(5)?,
                "target_start": row.get::<_, i64>(6)?,
                "target_end": row.get::<_, i64>(7)?,
                "target_label": row.get::<_, String>(8)?,
                "preview_text": row.get::<_, String>(9)?,
                "resolution_tier": row.get::<_, String>(10)?,
                "alt_targets": alt_targets,
            }))
        })
        .ok()?;

    let mut links = Vec::new();
    for item in rows.flatten() {
        links.push(item);
    }
    Some(json!({
        "document_id": document_id,
        "snapshot_hash": snap,
        "total_links": total_count,
        "links": links,
    }))
}

/// 在 Rust 侧纯本机快速读取当前书本快照的个人词表命中、伴读缓存、授权设置、防剧透书内实体及跨书原典匹配（< 5ms）。
pub(crate) fn read_local_book_context_fast(
    library_path: &Path,
    document_id: &str,
    cleaned_term: &str,
    normalized_term: &str,
    start_offset: i64,
    end_offset: i64,
    current_chapter_index: i64,
) -> Value {
    let Ok(conn) = open_readonly_db(library_path) else {
        return json!({
            "custom_entry": null,
            "book_entities": [],
            "local_quote_matches": [],
            "cache": null,
            "settings": null,
        });
    };
    let Ok(snap): Result<String, _> = conn.query_row(
        "SELECT text_hash FROM source_documents WHERE document_id = ?",
        params![document_id],
        |row| row.get(0),
    ) else {
        return json!({
            "custom_entry": null,
            "book_entities": [],
            "local_quote_matches": [],
            "cache": null,
            "settings": null,
        });
    };

    // 0) 优先匹配用户导入的本机个人扩展词表
    let term_trimmed = cleaned_term.trim();
    let norm_trimmed = normalized_term.trim();
    let custom_entry = if !term_trimmed.is_empty() && term_trimmed.chars().count() <= 24 {
        conn.query_row(
            "SELECT word, pinyin, explanation, source_name
             FROM custom_lexicon_entries
             WHERE word = ? OR word = ?
             LIMIT 1",
            params![term_trimmed, norm_trimmed],
            |row| {
                Ok(json!({
                    "word": row.get::<_, String>(0)?,
                    "pinyin": row.get::<_, String>(1)?,
                    "explanation": row.get::<_, String>(2)?,
                    "source_name": row.get::<_, String>(3)?,
                }))
            },
        )
        .ok()
    } else {
        None
    };

    // 1) 读取本机伴读缓存（同一位置命中即零延迟还原）
    let cache = conn
        .query_row(
            "SELECT selected_text, encyclopedia_json, ai_summary, provider, model, updated_at
             FROM quick_lookup_cache
             WHERE document_id = ? AND snapshot_hash = ? AND start_offset = ? AND end_offset = ?",
            params![document_id, snap, start_offset, end_offset],
            |row| {
                let enc_str: String = row.get(1)?;
                let enc: Value = serde_json::from_str(&enc_str).unwrap_or_else(|_| json!([]));
                Ok(json!({
                    "selected_text": row.get::<_, String>(0)?,
                    "encyclopedia": enc,
                    "ai_summary": row.get::<_, String>(2)?,
                    "provider": row.get::<_, Option<String>>(3)?,
                    "model": row.get::<_, Option<String>>(4)?,
                    "updated_at": row.get::<_, String>(5)?,
                }))
            },
        )
        .ok();

    // 2) 读取本书伴读授权设置
    let settings = conn
        .query_row(
            "SELECT allow_encyclopedia, allow_ai_summary, auto_expand_context,
                    granted_provider, granted_model, granted_endpoint, updated_at
             FROM book_lookup_settings
             WHERE document_id = ?",
            params![document_id],
            |row| {
                Ok(json!({
                    "allow_encyclopedia": row.get::<_, i64>(0)? != 0,
                    "allow_ai_summary": row.get::<_, i64>(1)? != 0,
                    "auto_expand_context": row.get::<_, i64>(2)? != 0,
                    "granted_provider": row.get::<_, Option<String>>(3)?,
                    "granted_model": row.get::<_, Option<String>>(4)?,
                    "granted_endpoint": row.get::<_, Option<String>>(5)?,
                    "updated_at": row.get::<_, String>(6)?,
                }))
            },
        )
        .ok();

    // 3) 防剧透书内实体匹配：仅展示当前阅读章节及之前已出场且未泄露后期真名的实体
    let mut book_entities = Vec::new();
    if !term_trimmed.is_empty() && term_trimmed.chars().count() <= 20 {
        if let Ok(mut stmt) = conn.prepare(
            "SELECT entity_id, name, aliases_json, entity_kind, role_summary, alias_reveals_json
             FROM knowledge_entities
             WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active'
             LIMIT 400",
        ) {
            if let Ok(rows) = stmt.query_map(params![document_id, snap], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                    row.get::<_, String>(3)?,
                    row.get::<_, String>(4)?,
                    row.get::<_, String>(5).unwrap_or_else(|_| "[]".into()),
                ))
            }) {
                for row in rows.flatten() {
                    let (entity_id, canonical, aliases_raw, kind, summary, reveals_raw) = row;
                    let aliases: Vec<String> =
                        serde_json::from_str(&aliases_raw).unwrap_or_default();
                    let reveals: Vec<Value> =
                        serde_json::from_str(&reveals_raw).unwrap_or_default();

                    let mut visible_names: Vec<String> = Vec::new();
                    let mut masked_display: Option<String> = None;
                    let mut earliest_chapter: Option<i64> = None;

                    if !reveals.is_empty() {
                        for rv in &reveals {
                            let al = rv.get("alias").and_then(|v| v.as_str()).unwrap_or("").trim();
                            if al.is_empty() {
                                continue;
                            }
                            let first_ch = rv
                                .get("first_chapter_index")
                                .and_then(|v| v.as_i64())
                                .unwrap_or(1);
                            let reveal_ch = rv
                                .get("reveal_chapter_index")
                                .and_then(|v| v.as_i64())
                                .unwrap_or(first_ch);
                            if first_ch <= current_chapter_index && reveal_ch <= current_chapter_index {
                                visible_names.push(al.to_owned());
                                if earliest_chapter.is_none_or(|cur| first_ch < cur) {
                                    earliest_chapter = Some(first_ch);
                                    masked_display = Some(al.to_owned());
                                }
                            }
                        }
                        if visible_names.is_empty() {
                            continue;
                        }
                    } else {
                        visible_names.push(canonical.clone());
                        for a in &aliases {
                            if !a.trim().is_empty() {
                                visible_names.push(a.trim().to_owned());
                            }
                        }
                    }

                    let matched = visible_names
                        .iter()
                        .any(|n| n == term_trimmed || (term_trimmed.chars().count() >= 2 && n.contains(term_trimmed)));
                    if !matched {
                        continue;
                    }

                    // 若真名尚未在当前章揭晓，强制使用已揭晓的早期称呼防剧透
                    let display_name = if !reveals.is_empty() && !visible_names.iter().any(|n| n == &canonical) {
                        masked_display.unwrap_or_else(|| visible_names[0].clone())
                    } else {
                        canonical.clone()
                    };

                    let kind_label = match kind.as_str() {
                        "person" => "本书人物",
                        "item_rule" => "本书器物",
                        "org_place" => "势力/地点",
                        "concept" => "核心概念",
                        _ => "本书设定",
                    };
                    // 若真名被遮蔽，不展示可能剧透后期真名的全书 summary
                    let safe_summary = if display_name != canonical && summary.contains(&canonical) {
                        "该称呼已在本书当前进度前出现，为避免剧透已隐藏后期信息。".to_owned()
                    } else {
                        summary
                    };
                    book_entities.push(json!({
                        "entity_id": entity_id,
                        "display_name": display_name,
                        "entity_kind": kind,
                        "kind_label": kind_label,
                        "summary": safe_summary,
                        "visible_aliases": visible_names,
                    }));
                    if book_entities.len() >= 2 {
                        break;
                    }
                }
            }
        }
    }

    // 4) 纯本机跨书原典精确匹配（长句/诗词溯源 0 延迟直出，无需联网）
    let mut local_quote_matches = Vec::new();
    if term_trimmed.chars().count() >= 6 {
        let probe: String = term_trimmed.chars().take(24).collect();
        if let Ok(mut stmt) = conn.prepare(
            "SELECT document_id, title, normalized_text
             FROM source_documents
             WHERE document_id != ? AND instr(normalized_text, ?) > 0
             LIMIT 3",
        ) {
            if let Ok(rows) = stmt.query_map(params![document_id, &probe], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                ))
            }) {
                for (other_doc_id, other_title, other_text) in rows.flatten() {
                    if let Some(byte_idx) = other_text.find(&probe) {
                        let start_cp = other_text[..byte_idx].chars().count() as i64;
                        let probe_cp = probe.chars().count() as i64;
                        let end_cp = start_cp + probe_cp;
                        let all_chars: Vec<char> = other_text.chars().collect();
                        let ctx_start = (start_cp as usize).saturating_sub(24);
                        let ctx_end = ((end_cp as usize) + 60).min(all_chars.len());
                        let excerpt: String =
                            all_chars[ctx_start..ctx_end].iter().collect::<String>().trim().to_owned();
                        local_quote_matches.push(json!({
                            "document_id": other_doc_id,
                            "title": other_title,
                            "start_offset": start_cp,
                            "end_offset": end_cp,
                            "match": probe,
                            "excerpt": excerpt,
                        }));
                    }
                }
            }
        }
    }

    json!({
        "custom_entry": custom_entry,
        "book_entities": book_entities,
        "local_quote_matches": local_quote_matches,
        "cache": cache,
        "settings": settings,
    })
}

fn ensure_custom_lexicon_table(conn: &Connection) -> Result<(), String> {
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS custom_lexicon_entries (
            word TEXT PRIMARY KEY,
            pinyin TEXT NOT NULL DEFAULT '',
            explanation TEXT NOT NULL,
            source_name TEXT NOT NULL DEFAULT '',
            imported_at TEXT NOT NULL
        ) WITHOUT ROWID;",
    )
    .map_err(|e| format!("初始化本机个人词表失败：{e}"))
}

fn open_writable_library(path: &Path) -> Result<Connection, String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("无法访问本机书库目录：{e}"))?;
    }
    let conn = Connection::open(path).map_err(|e| format!("无法打开本机书库：{e}"))?;
    let _ = conn.busy_timeout(std::time::Duration::from_secs(10));
    Ok(conn)
}

pub(crate) fn parse_custom_lexicon_bytes(
    filename: &str,
    raw: &[u8],
) -> Result<Vec<(String, String, String)>, String> {
    if raw.len() > MAX_CUSTOM_LEXICON_BYTES {
        return Err("个人词表文件不能超过 8 MiB。".into());
    }
    let text = std::str::from_utf8(raw)
        .map_err(|_| "个人词表需为 UTF-8 编码的 .json 或 .tsv 文件。".to_owned())?
        .trim_start_matches('\u{feff}');
    let ext = Path::new(filename)
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();

    let mut out: Vec<(String, String, String)> = Vec::new();
    if ext == "json" || text.trim_start().starts_with('[') || text.trim_start().starts_with('{') {
        let parsed: Value =
            serde_json::from_str(text).map_err(|_| "JSON 词表格式无效，请检查语法。".to_owned())?;
        if let Some(arr) = parsed.as_array() {
            for item in arr {
                let Some(obj) = item.as_object() else {
                    continue;
                };
                let word = obj
                    .get("word")
                    .or_else(|| obj.get("term"))
                    .or_else(|| obj.get("ci"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim();
                let explanation = obj
                    .get("explanation")
                    .or_else(|| obj.get("definition"))
                    .or_else(|| obj.get("gloss"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim();
                let pinyin = obj
                    .get("pinyin")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim();
                if !word.is_empty() && word.chars().count() <= 24 && !explanation.is_empty() {
                    out.push((
                        word.to_owned(),
                        pinyin.chars().take(64).collect(),
                        explanation.chars().take(640).collect(),
                    ));
                    if out.len() >= MAX_CUSTOM_LEXICON_ENTRIES {
                        break;
                    }
                }
            }
        } else if let Some(map) = parsed.as_object() {
            for (k, v) in map {
                let word = k.trim();
                let explanation = v.as_str().unwrap_or("").trim();
                if !word.is_empty() && word.chars().count() <= 24 && !explanation.is_empty() {
                    out.push((
                        word.to_owned(),
                        String::new(),
                        explanation.chars().take(640).collect(),
                    ));
                    if out.len() >= MAX_CUSTOM_LEXICON_ENTRIES {
                        break;
                    }
                }
            }
        } else {
            return Err("JSON 词表须为对象数组或“词条: 释义”键值对象。".into());
        }
    } else {
        for (line_idx, raw_line) in text.lines().enumerate() {
            let line = raw_line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let cols: Vec<&str> = line.split('\t').map(str::trim).collect();
            if cols.len() < 2 {
                continue;
            }
            if line_idx == 0
                && matches!(
                    cols[0].to_ascii_lowercase().as_str(),
                    "word" | "term" | "词条" | "词语"
                )
            {
                continue;
            }
            let (word, pinyin, explanation) = if cols.len() >= 3 {
                (cols[0], cols[1], cols[2])
            } else {
                (cols[0], "", cols[1])
            };
            if !word.is_empty() && word.chars().count() <= 24 && !explanation.is_empty() {
                out.push((
                    word.to_owned(),
                    pinyin.chars().take(64).collect(),
                    explanation.chars().take(640).collect(),
                ));
                if out.len() >= MAX_CUSTOM_LEXICON_ENTRIES {
                    break;
                }
            }
        }
    }

    if out.is_empty() {
        return Err("未能从所选文件中识别到有效词条（请确认 .json 或制表符分隔的 .tsv 格式）。".into());
    }
    Ok(out)
}

pub(crate) fn get_custom_lexicon_status(library_path: &Path) -> Result<Value, String> {
    let Ok(conn) = open_readonly_db(library_path) else {
        return Ok(json!({ "total_count": 0, "sources": [] }));
    };
    let total: i64 = conn
        .query_row("SELECT COUNT(*) FROM custom_lexicon_entries", [], |r| r.get(0))
        .unwrap_or(0);
    let mut sources = Vec::new();
    if total > 0 {
        if let Ok(mut stmt) = conn.prepare(
            "SELECT source_name, COUNT(*) FROM custom_lexicon_entries GROUP BY source_name ORDER BY COUNT(*) DESC LIMIT 12",
        ) {
            if let Ok(rows) = stmt.query_map([], |r| {
                Ok(json!({
                    "source_name": r.get::<_, String>(0)?,
                    "count": r.get::<_, i64>(1)?,
                }))
            }) {
                for item in rows.flatten() {
                    sources.push(item);
                }
            }
        }
    }
    Ok(json!({ "total_count": total, "sources": sources }))
}

pub(crate) fn import_custom_lexicon_file(library_path: &Path, file_path: &Path) -> Result<Value, String> {
    let filename = file_path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("custom.tsv")
        .to_owned();
    let raw = std::fs::read(file_path).map_err(|_| "无法读取所选词表文件，请检查文件权限。".to_owned())?;
    let entries = parse_custom_lexicon_bytes(&filename, &raw)?;
    let imported_count = entries.len();

    let mut conn = open_writable_library(library_path)?;
    ensure_custom_lexicon_table(&conn)?;
    let now = format!(
        "{}",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0)
    );

    let tx = conn
        .transaction()
        .map_err(|e| format!("开启词表写入事务失败：{e}"))?;
    {
        let mut stmt = tx
            .prepare(
                "INSERT INTO custom_lexicon_entries (word, pinyin, explanation, source_name, imported_at)
                 VALUES (?1, ?2, ?3, ?4, ?5)
                 ON CONFLICT(word) DO UPDATE SET
                   pinyin = excluded.pinyin,
                   explanation = excluded.explanation,
                   source_name = excluded.source_name,
                   imported_at = excluded.imported_at",
            )
            .map_err(|e| format!("准备词表写入失败：{e}"))?;
        for (word, pinyin, explanation) in entries {
            stmt.execute(params![word, pinyin, explanation, filename, now])
                .map_err(|e| format!("写入词条失败：{e}"))?;
        }
    }
    tx.commit()
        .map_err(|e| format!("提交个人词表失败：{e}"))?;
    let status = get_custom_lexicon_status(library_path)?;
    Ok(json!({
        "imported_count": imported_count,
        "source_name": filename,
        "total_count": status["total_count"],
        "sources": status["sources"],
    }))
}

pub(crate) fn clear_custom_lexicon(library_path: &Path) -> Result<Value, String> {
    let conn = open_writable_library(library_path)?;
    ensure_custom_lexicon_table(&conn)?;
    conn.execute("DELETE FROM custom_lexicon_entries", [])
        .map_err(|e| format!("清空个人词表失败：{e}"))?;
    Ok(json!({ "total_count": 0, "sources": [] }))
}

fn guide_provider_label(provider: Option<&str>) -> &'static str {
    match provider {
        Some("codex") => "Codex CLI",
        Some("workbuddy") => "WorkBuddy",
        Some("openai_compat") => "OpenAI 兼容 / 本机模型",
        _ => "未配置",
    }
}

fn is_valid_provider(provider: &str) -> bool {
    matches!(provider, "codex" | "workbuddy" | "openai_compat")
}

/// 在 Rust 侧纯本机 `< 1ms` 只读直查分页正文（`include_catalog = false` 翻页主路径）；异常或越界回退 Python。
pub(crate) fn read_document_page_fast(
    library_path: &Path,
    document_id: &str,
    start_offset: u32,
) -> Option<Value> {
    let conn = open_readonly_db(library_path).ok()?;
    let start = start_offset as i64;
    let (char_count, text): (i64, String) = conn
        .query_row(
            "SELECT char_count, substr(normalized_text, ?, ?) FROM source_documents WHERE document_id = ?",
            params![start + 1, READER_PAGE_LENGTH, document_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .ok()?;
    if start < 0 || start >= char_count {
        return None;
    }
    let end_offset = start + text.chars().count() as i64;
    let previous_offset: Option<i64> = if start > 0 {
        Some((start - READER_PAGE_LENGTH).max(0))
    } else {
        None
    };
    let next_offset: Option<i64> = if end_offset < char_count {
        Some(end_offset)
    } else {
        None
    };
    Some(json!({
        "start_offset": start,
        "end_offset": end_offset,
        "previous_offset": previous_offset,
        "next_offset": next_offset,
        "text": text,
    }))
}

/// 在 Rust 侧纯本机 `< 2ms` 只读直查伴读气泡授权与伴读极速引擎状态。
pub(crate) fn read_quick_lookup_state_fast(
    library_path: &Path,
    document_id: &str,
) -> Option<Value> {
    let conn = open_readonly_db(library_path).ok()?;
    let snap: String = conn
        .query_row(
            "SELECT text_hash FROM source_documents WHERE document_id = ?",
            params![document_id],
            |row| row.get(0),
        )
        .ok()?;

    let (allow_enc, allow_ai, auto_expand, granted_provider, granted_model, granted_endpoint, updated_at): (
        bool,
        bool,
        bool,
        Option<String>,
        Option<String>,
        Option<String>,
        Option<String>,
    ) = match conn.query_row(
        "SELECT allow_encyclopedia, allow_ai_summary, auto_expand_context,
                granted_provider, granted_model, granted_endpoint, updated_at
         FROM book_lookup_settings WHERE document_id = ?",
        params![document_id],
        |row| {
            Ok((
                row.get::<_, i64>(0)? != 0,
                row.get::<_, i64>(1)? != 0,
                row.get::<_, i64>(2)? != 0,
                row.get::<_, Option<String>>(3)?,
                row.get::<_, Option<String>>(4)?,
                row.get::<_, Option<String>>(5)?,
                row.get::<_, Option<String>>(6)?,
            ))
        },
    ) {
        Ok(vals) => vals,
        Err(rusqlite::Error::QueryReturnedNoRows) => (false, false, false, None, None, None, None),
        Err(_) => return None,
    };

    let read_route = |role: &str| -> Option<(String, Option<String>, Option<String>)> {
        conn.query_row(
            "SELECT provider, model, effort FROM ai_task_routing WHERE role = ?",
            params![role],
            |row| {
                Ok((
                    row.get::<_, Option<String>>(0)?,
                    row.get::<_, Option<String>>(1)?,
                    row.get::<_, Option<String>>(2)?,
                ))
            },
        )
        .ok()
        .and_then(|(p, m, e)| p.filter(|s| !s.is_empty()).map(|prov| (prov, m, e)))
    };

    let (provider, model, effort, route_role): (Option<String>, Option<String>, Option<String>, &str) =
        if let Some((p, m, e)) = read_route("companion") {
            if p == "openai_compat" && m.as_deref().unwrap_or("").is_empty() {
                return None;
            }
            (Some(p), m, e, "companion")
        } else if let Some((p, m, e)) = read_route("subagent") {
            if p == "openai_compat" && m.as_deref().unwrap_or("").is_empty() {
                return None;
            }
            (Some(p), m, e, "subagent")
        } else if let Some((p, m, e)) = read_route("research") {
            if p == "openai_compat" && m.as_deref().unwrap_or("").is_empty() {
                return None;
            }
            (Some(p), m, e, "primary")
        } else {
            let pref = conn
                .query_row(
                    "SELECT provider, model, effort FROM ai_engine_preferences WHERE selected = 1 LIMIT 1",
                    [],
                    |row| {
                        Ok((
                            row.get::<_, String>(0)?,
                            row.get::<_, Option<String>>(1)?,
                            row.get::<_, Option<String>>(2)?,
                        ))
                    },
                )
                .ok();
            match pref {
                Some((p, m, e)) => (Some(p), m, e, "primary"),
                None => (None, None, None, "primary"),
            }
        };

    let (compat_base_url, is_local): (String, bool) = if provider.as_deref() == Some("openai_compat") {
        conn.query_row(
            "SELECT base_url, is_local FROM ai_compat_endpoints WHERE id = 1",
            [],
            |row| Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)? != 0)),
        )
        .unwrap_or_else(|_| ("http://127.0.0.1:11434/v1".to_string(), true))
    } else {
        (String::new(), false)
    };

    let engine_error: Option<&str> = match provider.as_deref() {
        Some(p) if is_valid_provider(p) => {
            if p == "openai_compat" && model.as_deref().unwrap_or("").is_empty() {
                Some("请在「AI 引擎」填写并保存 OpenAI 兼容模型标识。")
            } else {
                None
            }
        }
        _ => Some("请先在「AI 引擎」选择并保存首选引擎。"),
    };
    let engine_ready = engine_error.is_none();

    let effective_effort: Option<String> = match effort.as_deref() {
        Some("medium" | "high" | "xhigh" | "max") => {
            if provider.as_deref() == Some("workbuddy") {
                None
            } else {
                Some("low".to_string())
            }
        }
        Some(other) => Some(other.to_string()),
        None => None,
    };

    let cur_prov = provider.as_deref().unwrap_or("");
    let cur_ep = compat_base_url.trim();
    let needs_reconfirm = if !allow_ai || !engine_ready || is_local {
        false
    } else {
        let old_p = granted_provider.as_deref().unwrap_or("");
        let old_e = granted_endpoint.as_deref().unwrap_or("").trim();
        old_p.is_empty() || cur_prov != old_p || (cur_prov == "openai_compat" && cur_ep != old_e)
    };

    Some(json!({
        "document_id": document_id,
        "snapshot_hash": snap,
        "settings": {
            "allow_encyclopedia": allow_enc,
            "allow_ai_summary": allow_ai,
            "auto_expand_context": auto_expand,
            "granted_provider": granted_provider,
            "granted_model": granted_model,
            "granted_endpoint": granted_endpoint,
            "updated_at": updated_at,
        },
        "engine": {
            "provider": provider,
            "provider_label": guide_provider_label(provider.as_deref()),
            "model": model,
            "effort": effective_effort,
            "route_role": route_role,
            "compat_base_url": compat_base_url,
            "is_local": is_local,
            "ready": engine_ready,
            "error": engine_error,
        },
        "needs_reconfirm": needs_reconfirm,
    }))
}

#[cfg(test)]
mod tests {
    use super::{
        clean_lookup_term, clear_custom_lexicon, get_custom_lexicon_status,
        import_custom_lexicon_file, load_lexicon_inner, lookup_with_conn,
        parse_custom_lexicon_bytes, read_document_page_fast,
        read_local_book_context_fast, read_quick_lookup_state_fast,
    };
    use rusqlite::{params, Connection};
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn lexicon_exact_prefix_and_trad_lookup_works() {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let db_path = std::env::temp_dir().join(format!("subtext-lex-test-{stamp}.sqlite3"));
        let conn = Connection::open(&db_path).unwrap();
        conn.execute_batch(
            "
            CREATE TABLE trad_to_simp (trad TEXT PRIMARY KEY, simp TEXT NOT NULL) WITHOUT ROWID;
            CREATE TABLE lexicon_chars (
                ch TEXT PRIMARY KEY, pinyin TEXT NOT NULL, radical TEXT NOT NULL,
                strokes INTEGER NOT NULL, oldword TEXT NOT NULL, explanation TEXT NOT NULL
            ) WITHOUT ROWID;
            CREATE TABLE lexicon_idioms (
                word TEXT PRIMARY KEY, pinyin TEXT NOT NULL, explanation TEXT NOT NULL,
                derivation TEXT NOT NULL, example TEXT NOT NULL
            ) WITHOUT ROWID;
            CREATE TABLE lexicon_words (word TEXT PRIMARY KEY, explanation TEXT NOT NULL) WITHOUT ROWID;
            INSERT INTO trad_to_simp VALUES ('風', '风');
            INSERT INTO lexicon_chars VALUES ('风', 'fēng', '风', 4, '風', '空气流动的现象。');
            INSERT INTO lexicon_chars VALUES ('雪', 'xuě', '雨', 11, '', '空中降落的白色结晶。');
            INSERT INTO lexicon_words VALUES ('风雪', '大风和大雪。');
            INSERT INTO lexicon_idioms VALUES ('风雪交加', 'fēng xuě jiāo jiā', '大风和大雪同时袭来。', '清·示例', '那夜风雪交加。');
            ",
        )
        .unwrap();
        drop(conn);

        let loaded = load_lexicon_inner(db_path.clone()).unwrap();
        assert_eq!(clean_lookup_term("“風雪”"), "風雪");

        let w = lookup_with_conn(&loaded, "“風雪”", "", "");
        assert_eq!(w["exact_word"]["word"], "风雪");
        assert_eq!(w["pinyin"], "fēng xuě");

        let idiom = lookup_with_conn(&loaded, "风雪交加", "", "");
        assert_eq!(idiom["exact_idiom"]["derivation"], "清·示例");

        let seg = lookup_with_conn(&loaded, "风雪中的归人", "", "");
        assert_eq!(seg["segments"][0]["word"], "风雪");
        assert_eq!(seg["char_entries"].as_array().unwrap().len(), 0);

        // 选区仅落在“风雪交加”的中间两字“雪交”，自动按上下文整词匹配到“风雪交加”
        let ctx_snap = lookup_with_conn(&loaded, "雪交", "那夜风", "加不止");
        assert_eq!(ctx_snap["context_words"][0]["word"], "风雪交加");

        let ch = lookup_with_conn(&loaded, "風", "", "");
        assert_eq!(ch["char_entries"][0]["ch"], "风");
        assert_eq!(ch["char_entries"][0]["oldword"], "風");

        let _ = std::fs::remove_file(db_path);
    }

    #[test]
    fn custom_lexicon_import_query_and_cross_book_quote_match_work() {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let lib_path = std::env::temp_dir().join(format!("subtext-custom-lex-{stamp}.sqlite3"));
        let tsv_path = std::env::temp_dir().join(format!("subtext-custom-{stamp}.tsv"));
        let json_path = std::env::temp_dir().join(format!("subtext-custom-{stamp}.json"));

        let conn = Connection::open(&lib_path).unwrap();
        conn.execute_batch(
            "CREATE TABLE source_documents (
                document_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                normalized_text TEXT NOT NULL,
                text_hash TEXT NOT NULL
            );
            INSERT INTO source_documents VALUES ('doc_a', '谈艺录', '席间引用满纸荒唐言，一把辛酸泪以叹世事。', 'ha');
            INSERT INTO source_documents VALUES ('doc_b', '石头记原典', '卷首云：满纸荒唐言，一把辛酸泪。都云作者痴。', 'hb');",
        )
        .unwrap();
        drop(conn);

        std::fs::write(&tsv_path, "词条\t拼音\t释义\n冷香丸\tlěng xiāng wán\t薛宝钗所服奇方药丸。\n").unwrap();
        let imp = import_custom_lexicon_file(&lib_path, &tsv_path).unwrap();
        assert_eq!(imp["imported_count"], 1);
        assert_eq!(imp["total_count"], 1);

        std::fs::write(&json_path, r#"{"江宁织造": "清代内务府驻南京皇室织造官署。"}"#).unwrap();
        let imp2 = import_custom_lexicon_file(&lib_path, &json_path).unwrap();
        assert_eq!(imp2["total_count"], 2);

        let parsed = parse_custom_lexicon_bytes(
            "demo.json",
            r#"[{"word":"金陵","pinyin":"jīn líng","explanation":"南京古称"}]"#.as_bytes(),
        )
        .unwrap();
        assert_eq!(parsed.len(), 1);

        let ctx = read_local_book_context_fast(&lib_path, "doc_a", "冷香丸", "冷香丸", 0, 3, 1);
        assert_eq!(ctx["custom_entry"]["word"], "冷香丸");
        assert_eq!(ctx["custom_entry"]["pinyin"], "lěng xiāng wán");

        let quote_ctx = read_local_book_context_fast(
            &lib_path,
            "doc_a",
            "满纸荒唐言，一把辛酸泪",
            "满纸荒唐言，一把辛酸泪",
            4,
            15,
            1,
        );
        let hits = quote_ctx["local_quote_matches"].as_array().unwrap();
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0]["document_id"], "doc_b");
        assert_eq!(hits[0]["start_offset"], 4);

        let st = get_custom_lexicon_status(&lib_path).unwrap();
        assert_eq!(st["total_count"], 2);
        let cleared = clear_custom_lexicon(&lib_path).unwrap();
        assert_eq!(cleared["total_count"], 0);

        let _ = std::fs::remove_file(lib_path);
        let _ = std::fs::remove_file(tsv_path);
        let _ = std::fs::remove_file(json_path);
    }

    #[test]
    fn fast_reader_page_and_quick_lookup_state_match_python_contract() {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let lib_path = std::env::temp_dir().join(format!("subtext-fast-read-{stamp}.sqlite3"));
        let page_text = "第一章 寒夜\n林青推开木门，风雪扑面而来。";
        let char_count = page_text.chars().count() as i64;

        let conn = Connection::open(&lib_path).unwrap();
        conn.execute_batch(
            "CREATE TABLE source_documents (
                document_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                normalized_text TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                char_count INTEGER NOT NULL
            );
            CREATE TABLE document_chapters (
                document_id TEXT NOT NULL,
                start_offset INTEGER NOT NULL,
                title TEXT NOT NULL,
                level INTEGER NOT NULL
            );
            CREATE TABLE ai_engine_preferences (
                provider TEXT PRIMARY KEY,
                model TEXT,
                effort TEXT,
                selected INTEGER NOT NULL
            );
            CREATE TABLE ai_task_routing (
                role TEXT PRIMARY KEY,
                provider TEXT,
                model TEXT,
                effort TEXT
            );
            CREATE TABLE ai_compat_endpoints (
                id INTEGER PRIMARY KEY,
                base_url TEXT NOT NULL,
                label TEXT NOT NULL,
                is_local INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE knowledge_entities (
                entity_id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                snapshot_hash TEXT NOT NULL,
                name TEXT NOT NULL,
                aliases_json TEXT NOT NULL,
                entity_kind TEXT NOT NULL,
                role_summary TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                alias_reveals_json TEXT NOT NULL
            );
            CREATE TABLE book_lookup_settings (
                document_id TEXT PRIMARY KEY,
                snapshot_hash TEXT NOT NULL,
                allow_encyclopedia INTEGER NOT NULL,
                allow_ai_summary INTEGER NOT NULL,
                auto_expand_context INTEGER NOT NULL,
                granted_provider TEXT,
                granted_model TEXT,
                granted_endpoint TEXT,
                updated_at TEXT NOT NULL
            );",
        )
        .unwrap();
        conn.execute(
            "INSERT INTO source_documents VALUES ('d1', '寒夜', ?, 'snap1', ?)",
            params![page_text, char_count],
        )
        .unwrap();
        conn.execute("INSERT INTO document_chapters VALUES ('d1', 0, '第一章 寒夜', 1)", [])
            .unwrap();
        conn.execute(
            "INSERT INTO ai_compat_endpoints VALUES (1, 'http://127.0.0.1:11434/v1', '本机', 1, '2026-01-01')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO ai_task_routing VALUES ('companion', 'openai_compat', 'qwen-fast', 'high')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO book_lookup_settings VALUES ('d1', 'snap1', 0, 1, 0, 'openai_compat', 'qwen-fast', 'http://127.0.0.1:11434/v1', '2026-01-01')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO knowledge_entities VALUES ('e1', 'd1', 'snap1', '陆尘', '[\"林青\"]', 'person', '主角', 'active', '[{\"alias\":\"林青\",\"first_chapter_index\":1,\"reveal_chapter_index\":1},{\"alias\":\"陆尘\",\"first_chapter_index\":2,\"reveal_chapter_index\":2}]')",
            [],
        )
        .unwrap();
        drop(conn);

        let page_fast = read_document_page_fast(&lib_path, "d1", 0).expect("fast page read");
        assert_eq!(page_fast["text"], page_text);
        assert_eq!(page_fast["start_offset"], 0);
        assert_eq!(page_fast["end_offset"], char_count);
        assert!(page_fast["previous_offset"].is_null());
        assert!(page_fast["next_offset"].is_null());

        let ql_fast = read_quick_lookup_state_fast(&lib_path, "d1").expect("fast lookup state");
        assert_eq!(ql_fast["engine"]["route_role"], "companion");
        assert_eq!(ql_fast["engine"]["model"], "qwen-fast");
        assert_eq!(ql_fast["settings"]["allow_ai_summary"], true);
        assert_eq!(ql_fast["needs_reconfirm"], false);

        let local_ctx = read_local_book_context_fast(&lib_path, "d1", "林青", "林青", 6, 8, 1);
        assert_eq!(local_ctx["book_entities"].as_array().unwrap().len(), 1);
        assert_eq!(local_ctx["book_entities"][0]["display_name"], "林青");

        let _ = std::fs::remove_file(lib_path);
    }
}
