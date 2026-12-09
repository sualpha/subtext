use rusqlite::{params, Connection, OpenFlags};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::Mutex,
};
use tauri::{AppHandle, Manager};

pub(crate) const LEXICON_DB_FILENAME: &str = "subtext_lexicon_zh.sqlite3";
pub(crate) const REFERENCE_PARSER_VERSION: i64 = 2;
const GUIDE_PAGE_LENGTH: i64 = 6_000;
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

fn sha256_hex_str(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

fn verify_watch_points_fast(page_text: &str, page_start: i64, watch_points: Value) -> Vec<Value> {
    let Some(items) = watch_points.as_array() else {
        return Vec::new();
    };
    let chars: Vec<char> = page_text.chars().collect();
    let page_len = chars.len() as i64;
    let mut verified = Vec::new();
    for item in items {
        let Some(obj) = item.as_object() else { continue };
        let tip = obj
            .get("tip")
            .and_then(|v| v.as_str())
            .map(str::trim)
            .unwrap_or("");
        if tip.is_empty() {
            continue;
        }
        let mut checked_anchor = Value::Null;
        if let Some(anchor) = obj.get("anchor").and_then(|v| v.as_object()) {
            let s = anchor.get("start_offset").and_then(|v| v.as_i64()).unwrap_or(-1);
            let e = anchor.get("end_offset").and_then(|v| v.as_i64()).unwrap_or(-1);
            let qh = anchor
                .get("quote_hash")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            if s >= page_start && s < e && e <= page_start + page_len {
                let rel_s = (s - page_start) as usize;
                let rel_e = (e - page_start) as usize;
                let live: String = chars[rel_s..rel_e].iter().collect();
                if sha256_hex_str(&live) == qh {
                    checked_anchor = json!({
                        "start_offset": s,
                        "end_offset": e,
                        "quote_hash": qh,
                        "quote": live,
                        "verified_against_snapshot": true,
                    });
                } else {
                    checked_anchor = json!({
                        "start_offset": s,
                        "end_offset": e,
                        "quote_hash": qh,
                        "quote": null,
                        "verified_against_snapshot": false,
                    });
                }
            }
        }
        verified.push(json!({
            "tip": tip,
            "anchor": checked_anchor,
        }));
    }
    verified
}

fn local_page_cast_fast(
    conn: &Connection,
    document_id: &str,
    snap: &str,
    page_text: &str,
    page_end: i64,
    limit: usize,
) -> Vec<Value> {
    if page_text.trim().is_empty() {
        return Vec::new();
    }
    let max_chapter: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM document_chapters WHERE document_id = ? AND start_offset < ?",
            params![document_id, page_end],
            |row| row.get::<_, i64>(0),
        )
        .unwrap_or(1)
        .max(1);
    let Ok(mut stmt) = conn.prepare(
        "SELECT name, aliases_json, entity_kind, role_summary, alias_reveals_json
         FROM knowledge_entities
         WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active'
         LIMIT 400",
    ) else {
        return Vec::new();
    };
    let Ok(rows) = stmt.query_map(params![document_id, snap], |row| {
        Ok((
            row.get::<_, String>(0)?,
            row.get::<_, String>(1).unwrap_or_else(|_| "[]".into()),
            row.get::<_, String>(2).unwrap_or_default(),
            row.get::<_, String>(3).unwrap_or_default(),
            row.get::<_, String>(4).unwrap_or_else(|_| "[]".into()),
        ))
    }) else {
        return Vec::new();
    };

    let mut found: Vec<(usize, Value)> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    for item in rows.flatten() {
        let (canonical_raw, aliases_raw, kind, summary_raw, reveals_raw) = item;
        let canonical = canonical_raw.trim().to_string();
        if canonical.is_empty() {
            continue;
        }
        let aliases: Vec<String> = serde_json::from_str(&aliases_raw).unwrap_or_default();
        let reveals: Vec<Value> = serde_json::from_str(&reveals_raw).unwrap_or_default();

        let mut visible_names: Vec<String> = Vec::new();
        let mut masked_name: Option<String> = None;
        let mut earliest_ch: Option<i64> = None;
        if !reveals.is_empty() {
            let mut revealed_any = false;
            for rv in &reveals {
                let nm = rv
                    .get("alias")
                    .or_else(|| rv.get("name"))
                    .and_then(|v| v.as_str())
                    .map(str::trim)
                    .unwrap_or("");
                let first_ch = rv
                    .get("first_chapter_index")
                    .or_else(|| rv.get("first_chapter"))
                    .and_then(|v| v.as_i64())
                    .unwrap_or(1);
                let rev_ch = rv
                    .get("reveal_chapter_index")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(first_ch);
                if !nm.is_empty() && first_ch <= max_chapter && rev_ch <= max_chapter {
                    visible_names.push(nm.to_string());
                    revealed_any = true;
                    if earliest_ch.is_none_or(|cur| first_ch < cur) {
                        earliest_ch = Some(first_ch);
                        masked_name = Some(nm.to_string());
                    }
                }
            }
            if !revealed_any {
                continue;
            }
        } else {
            visible_names.push(canonical.clone());
            for al in aliases {
                let s = al.trim().to_string();
                if !s.is_empty() && !visible_names.contains(&s) {
                    visible_names.push(s);
                }
            }
        }

        let display_name = masked_name.unwrap_or(canonical);
        if seen.contains(&display_name) {
            continue;
        }
        let mut matched_pos: Option<usize> = None;
        for cand in &visible_names {
            if cand.chars().count() < 2 {
                continue;
            }
            if let Some(pos) = page_text.find(cand.as_str()) {
                matched_pos = Some(matched_pos.map_or(pos, |prev| prev.min(pos)));
            }
        }
        let Some(pos) = matched_pos else { continue };
        seen.insert(display_name.clone());
        let tag = match kind.as_str() {
            "person" => "人物",
            "concept" => "概念",
            "item_rule" => "器物",
            "org_place" => "地点/组织",
            _ => "登场",
        };
        let short_name: String = display_name.chars().take(32).collect();
        let short_note: String = summary_raw.trim().chars().take(60).collect();
        found.push((
            pos,
            json!({
                "name": short_name,
                "tag": tag,
                "note": short_note,
                "source": "local",
            }),
        ));
    }
    found.sort_by_key(|(pos, _)| *pos);
    found.into_iter().take(limit).map(|(_, v)| v).collect()
}

fn guide_genre_labels(genre: &str) -> (&'static str, &'static str) {
    match genre {
        "philosophy_psychology" => ("思想专著", "命题思考"),
        "biography_nonfiction" => ("传记纪实", "处境与抉择"),
        "mixed_literary" => ("随笔文集", "场景与笔意"),
        _ => ("小说叙事", "悬念追问"),
    }
}

/// 在 Rust 侧纯本机 `< 2ms` 只读直查本页导览状态、缓存与防剧透登场人物；缺表或异常时返回 None 自动回退 Python。
pub(crate) fn read_chapter_guide_state_fast(
    library_path: &Path,
    document_id: &str,
    _guide_mode: Option<&str>,
    page_start: Option<u32>,
    page_end: Option<u32>,
) -> Option<Value> {
    let conn = open_readonly_db(library_path).ok()?;
    let (snap, char_count): (String, i64) = conn
        .query_row(
            "SELECT text_hash, char_count FROM source_documents WHERE document_id = ?",
            params![document_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .ok()?;

    let genre: String = conn
        .query_row(
            "SELECT primary_genre FROM book_profiles WHERE document_id = ? AND snapshot_hash = ?",
            params![document_id, snap],
            |row| row.get(0),
        )
        .unwrap_or_else(|_| "fiction_narrative".to_string());
    let (genre_label, genre_lens_label) = guide_genre_labels(&genre);

    let (enabled, default_collapsed, granted_provider, granted_model, granted_endpoint, updated_at): (
        bool,
        bool,
        Option<String>,
        Option<String>,
        Option<String>,
        Option<String>,
    ) = match conn.query_row(
        "SELECT enabled, default_collapsed, granted_provider, granted_model, granted_endpoint, updated_at
         FROM book_guide_settings WHERE document_id = ?",
        params![document_id],
        |row| {
            Ok((
                row.get::<_, i64>(0)? != 0,
                row.get::<_, i64>(1)? != 0,
                row.get::<_, Option<String>>(2)?,
                row.get::<_, Option<String>>(3)?,
                row.get::<_, Option<String>>(4)?,
                row.get::<_, Option<String>>(5)?,
            ))
        },
    ) {
        Ok(vals) => vals,
        Err(rusqlite::Error::QueryReturnedNoRows) => (false, true, None, None, None, None),
        Err(_) => return None,
    };

    let setting_mode = "inquiry";
    let active_mode = "inquiry";

    // 解析伴读极速通道：companion -> subagent -> research -> 首选引擎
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
                return None; // 交由 Python 抛出与 T20 一致的显式路由错误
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

    let (compat_base_url, is_local): (Option<String>, bool) = if provider.as_deref() == Some("openai_compat") {
        conn.query_row(
            "SELECT base_url, is_local FROM ai_compat_endpoints WHERE id = 1",
            [],
            |row| Ok((Some(row.get::<_, String>(0)?), row.get::<_, i64>(1)? != 0)),
        )
        .unwrap_or_else(|_| (Some("http://127.0.0.1:11434/v1".to_string()), true))
    } else {
        (None, false)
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
    let cur_ep = compat_base_url.as_deref().unwrap_or("");
    let needs_reconfirm = if !enabled || !engine_ready || (cur_prov == "openai_compat" && is_local) {
        false
    } else {
        let gp = granted_provider.as_deref().unwrap_or("");
        let ge = granted_endpoint.as_deref().unwrap_or("");
        gp.is_empty() || cur_prov != gp || (cur_prov == "openai_compat" && cur_ep != ge)
    };

    let endpoint_already_granted = if !engine_ready {
        false
    } else if cur_prov == "openai_compat" && is_local {
        true
    } else {
        conn.query_row(
            "SELECT allow_ai_summary, granted_provider, granted_endpoint
             FROM book_lookup_settings WHERE document_id = ?",
            params![document_id],
            |row| {
                Ok((
                    row.get::<_, i64>(0)? != 0,
                    row.get::<_, Option<String>>(1)?,
                    row.get::<_, Option<String>>(2)?,
                ))
            },
        )
        .ok()
        .is_some_and(|(allowed, gp, ge)| {
            if !allowed {
                return false;
            }
            let old_p = gp.as_deref().unwrap_or("");
            let old_e = ge.as_deref().unwrap_or("").trim();
            !old_p.is_empty() && cur_prov == old_p && (cur_prov != "openai_compat" || cur_ep.trim() == old_e)
        })
    };

    let mut guide = Value::Null;
    let mut next_page = Value::Null;
    let mut local_cast: Vec<Value> = Vec::new();

    if page_start.is_some() || page_end.is_some() {
        let (Some(ps), Some(pe)) = (page_start, page_end) else {
            return None;
        };
        let ps_i = ps as i64;
        let pe_i = pe as i64;
        if ps_i < 0 || ps_i >= char_count || pe_i != (ps_i + GUIDE_PAGE_LENGTH).min(char_count) {
            return None;
        }
        let page_text: String = conn
            .query_row(
                "SELECT substr(normalized_text, ?, ?) FROM source_documents WHERE document_id = ?",
                params![ps_i + 1, pe_i - ps_i, document_id],
                |row| row.get(0),
            )
            .ok()?;

        let mode_key = format!("page:{active_mode}");
        if let Ok(row_val) = conn.query_row(
            "SELECT hook_or_bridge, cast_reminders_json, watch_points_json, verification_tier,
                    provider, model, created_at, updated_at
             FROM chapter_guides
             WHERE document_id = ? AND snapshot_hash = ? AND start_offset = ? AND end_offset = ? AND guide_mode = ?",
            params![document_id, snap, ps_i, pe_i, mode_key],
            |row| {
                let hook: String = row.get(0)?;
                let cast_raw: String = row.get(1)?;
                let watch_raw: String = row.get(2)?;
                let tier: String = row.get::<_, Option<String>>(3)?.unwrap_or_else(|| "navigational_guide".into());
                let g_prov: Option<String> = row.get(4)?;
                let g_model: Option<String> = row.get(5)?;
                let created_at: String = row.get(6)?;
                let g_updated_at: String = row.get(7)?;
                let cast_reminders: Value = serde_json::from_str(&cast_raw).unwrap_or_else(|_| json!([]));
                let watch_raw_val: Value = serde_json::from_str(&watch_raw).unwrap_or_else(|_| json!([]));
                let watch_points = verify_watch_points_fast(&page_text, ps_i, watch_raw_val);
                Ok(json!({
                    "document_id": document_id,
                    "snapshot_hash": snap,
                    "start_offset": ps_i,
                    "end_offset": pe_i,
                    "guide_mode": active_mode,
                    "hook_or_bridge": hook,
                    "cast_reminders": if cast_reminders.is_array() { cast_reminders } else { json!([]) },
                    "watch_points": watch_points,
                    "verification_tier": if tier.is_empty() { "navigational_guide".to_string() } else { tier },
                    "provider": g_prov,
                    "model": g_model,
                    "created_at": created_at,
                    "updated_at": g_updated_at,
                }))
            },
        ) {
            guide = row_val;
        }

        local_cast = local_page_cast_fast(&conn, document_id, &snap, &page_text, pe_i, 5);

        if pe_i < char_count {
            let next_end = (pe_i + GUIDE_PAGE_LENGTH).min(char_count);
            let cached: bool = conn
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM chapter_guides
                     WHERE document_id = ? AND snapshot_hash = ? AND start_offset = ? AND end_offset = ? AND guide_mode = ?)",
                    params![document_id, snap, pe_i, next_end, mode_key],
                    |row| Ok(row.get::<_, i64>(0)? != 0),
                )
                .unwrap_or(false);
            next_page = json!({
                "start_offset": pe_i,
                "end_offset": next_end,
                "cached": cached,
            });
        }
    }

    Some(json!({
        "document_id": document_id,
        "snapshot_hash": snap,
        "genre": genre,
        "genre_label": genre_label,
        "genre_lens_label": genre_lens_label,
        "settings": {
            "document_id": document_id,
            "snapshot_hash": snap,
            "enabled": enabled,
            "guide_mode": setting_mode,
            "default_collapsed": default_collapsed,
            "granted_provider": granted_provider,
            "granted_model": granted_model,
            "granted_endpoint": granted_endpoint,
            "updated_at": updated_at,
        },
        "active_mode": active_mode,
        "engine": {
            "provider": provider,
            "provider_label": guide_provider_label(provider.as_deref()),
            "model": model,
            "effort": effective_effort,
            "compat_base_url": compat_base_url,
            "is_local": is_local,
            "route_role": route_role,
            "ready": engine_ready,
            "error": engine_error,
        },
        "needs_reconfirm": needs_reconfirm,
        "endpoint_already_granted": endpoint_already_granted,
        "guide": guide,
        "local_cast": local_cast,
        "next_page": next_page,
    }))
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
            params![start + 1, GUIDE_PAGE_LENGTH, document_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .ok()?;
    if start < 0 || start >= char_count {
        return None;
    }
    let end_offset = start + text.chars().count() as i64;
    let previous_offset: Option<i64> = if start > 0 {
        Some((start - GUIDE_PAGE_LENGTH).max(0))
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

/// 在 Rust 侧纯本机 `< 2ms` 只读直查伴读气泡授权与伴读极速引擎状态（含与本页导览的同书端点共享）。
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
    let shared_guide_grant = if !engine_ready {
        false
    } else {
        conn.query_row(
            "SELECT enabled, granted_provider, granted_endpoint
             FROM book_guide_settings WHERE document_id = ?",
            params![document_id],
            |row| {
                Ok((
                    row.get::<_, i64>(0)? != 0,
                    row.get::<_, Option<String>>(1)?,
                    row.get::<_, Option<String>>(2)?,
                ))
            },
        )
        .ok()
        .is_some_and(|(enabled, gp, ge)| {
            if !enabled {
                return false;
            }
            if is_local {
                return true;
            }
            let old_p = gp.as_deref().unwrap_or("");
            let old_e = ge.as_deref().unwrap_or("").trim();
            !old_p.is_empty() && cur_prov == old_p && (cur_prov != "openai_compat" || cur_ep == old_e)
        })
    };

    let mut eff_allow_ai = allow_ai;
    let mut eff_gp = granted_provider.clone();
    let mut eff_gm = granted_model.clone();
    let mut eff_ge = granted_endpoint.clone();
    if shared_guide_grant && !eff_allow_ai {
        eff_allow_ai = true;
        eff_gp = provider.clone();
        eff_gm = model.clone();
        eff_ge = Some(compat_base_url.clone());
    }

    let needs_reconfirm = if shared_guide_grant || !allow_ai || !engine_ready || is_local {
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
            "allow_ai_summary": eff_allow_ai,
            "auto_expand_context": auto_expand,
            "granted_provider": eff_gp,
            "granted_model": eff_gm,
            "granted_endpoint": eff_ge,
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
        parse_custom_lexicon_bytes, read_chapter_guide_state_fast, read_document_page_fast,
        read_local_book_context_fast, read_quick_lookup_state_fast, sha256_hex_str,
    };
    use rusqlite::{params, Connection};
    use serde_json::json;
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
    fn fast_chapter_guide_state_matches_python_contract_and_verifies_quotes() {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let lib_path = std::env::temp_dir().join(format!("subtext-guide-fast-{stamp}.sqlite3"));
        let page_text = "第一章 寒夜\n林青推开木门，风雪扑面而来。";
        let char_count = page_text.chars().count() as i64;
        let quote = "林青推开木门";
        let q_start = page_text
            .char_indices()
            .position(|(b, _)| b == page_text.find(quote).unwrap())
            .unwrap() as i64;
        let q_end = q_start + quote.chars().count() as i64;
        let q_hash = sha256_hex_str(quote);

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
            CREATE TABLE book_profiles (
                document_id TEXT NOT NULL,
                snapshot_hash TEXT NOT NULL,
                primary_genre TEXT NOT NULL
            );
            CREATE TABLE book_guide_settings (
                document_id TEXT PRIMARY KEY,
                snapshot_hash TEXT NOT NULL,
                enabled INTEGER NOT NULL,
                guide_mode TEXT NOT NULL,
                default_collapsed INTEGER NOT NULL,
                granted_provider TEXT,
                granted_model TEXT,
                granted_endpoint TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE chapter_guides (
                document_id TEXT NOT NULL,
                snapshot_hash TEXT NOT NULL,
                start_offset INTEGER NOT NULL,
                end_offset INTEGER NOT NULL,
                guide_mode TEXT NOT NULL,
                chapter_index INTEGER NOT NULL,
                chapter_title TEXT NOT NULL,
                hook_or_bridge TEXT NOT NULL,
                cast_reminders_json TEXT NOT NULL,
                watch_points_json TEXT NOT NULL,
                verification_tier TEXT NOT NULL,
                provider TEXT,
                model TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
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
            "INSERT INTO book_guide_settings VALUES ('d1', 'snap1', 1, 'inquiry', 1, 'openai_compat', 'qwen-fast', 'http://127.0.0.1:11434/v1', '2026-01-01')",
            [],
        )
        .unwrap();
        let watch_json = json!([{
            "tip": "留意推门动作。",
            "anchor": { "start_offset": q_start, "end_offset": q_end, "quote_hash": q_hash }
        }])
        .to_string();
        conn.execute(
            "INSERT INTO chapter_guides VALUES ('d1', 'snap1', 0, ?, 'page:inquiry', 0, '本页导览', '风雪夜推门时，谁在暗中留意这道门缝？', '[]', ?, 'navigational_guide', 'openai_compat', 'qwen-fast', '2026-01-01', '2026-01-01')",
            params![char_count, watch_json],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO knowledge_entities VALUES ('e1', 'd1', 'snap1', '陆尘', '[\"林青\"]', 'person', '主角', 'active', '[{\"alias\":\"林青\",\"first_chapter_index\":1,\"reveal_chapter_index\":1},{\"alias\":\"陆尘\",\"first_chapter_index\":2,\"reveal_chapter_index\":2}]')",
            [],
        )
        .unwrap();
        conn.execute_batch(
            "CREATE TABLE book_lookup_settings (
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

        let st = read_chapter_guide_state_fast(&lib_path, "d1", None, Some(0), Some(char_count as u32))
            .expect("fast guide state should succeed");
        assert_eq!(st["engine"]["route_role"], "companion");
        assert_eq!(st["engine"]["model"], "qwen-fast");
        assert_eq!(st["engine"]["effort"], "low");
        assert_eq!(st["genre_label"], "小说叙事");
        assert_eq!(st["genre_lens_label"], "悬念追问");
        assert_eq!(st["active_mode"], "inquiry");
        assert_eq!(st["endpoint_already_granted"], true);
        assert_eq!(st["guide"]["hook_or_bridge"], "风雪夜推门时，谁在暗中留意这道门缝？");
        assert_eq!(st["guide"]["watch_points"][0]["anchor"]["verified_against_snapshot"], true);
        assert_eq!(st["guide"]["watch_points"][0]["anchor"]["quote"], quote);
        assert_eq!(st["local_cast"].as_array().unwrap().len(), 1);
        assert_eq!(st["local_cast"][0]["name"], "林青");

        let _ = std::fs::remove_file(lib_path);
    }
}
