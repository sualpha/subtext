use serde::{Deserialize, Serialize};
use std::{
    collections::HashMap,
    env,
    fs::{self, File},
    io::{Read, Seek, SeekFrom},
    path::{Path, PathBuf},
    sync::OnceLock,
};

const MAX_NAME_TABLE_BYTES: usize = 256 * 1024;
const MAX_CMAP_TABLE_BYTES: usize = 512 * 1024;
const MAX_COLLECTION_FACES: u32 = 64;
const MAX_SCAN_DEPTH: usize = 3;

static SYSTEM_FONTS_CACHE: OnceLock<Vec<SystemFontInfo>> = OnceLock::new();

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub(crate) struct SystemFontInfo {
    pub family: String,
    pub display_name: String,
    pub supports_cjk: bool,
}

#[tauri::command]
pub(crate) async fn list_system_fonts() -> Result<Vec<SystemFontInfo>, String> {
    if let Some(cached) = SYSTEM_FONTS_CACHE.get() {
        return Ok(cached.clone());
    }
    let scanned = tauri::async_runtime::spawn_blocking(scan_system_fonts)
        .await
        .map_err(|_| "读取本机字体列表失败。".to_string())?;
    let _ = SYSTEM_FONTS_CACHE.set(scanned.clone());
    Ok(scanned)
}

fn platform_font_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    #[cfg(target_os = "macos")]
    {
        dirs.push(PathBuf::from("/System/Library/Fonts"));
        dirs.push(PathBuf::from("/System/Library/Fonts/Supplemental"));
        dirs.push(PathBuf::from("/Library/Fonts"));
        if let Ok(home) = env::var("HOME") {
            dirs.push(PathBuf::from(home).join("Library/Fonts"));
        }
    }
    #[cfg(target_os = "windows")]
    {
        let windir = env::var("WINDIR").unwrap_or_else(|_| "C:\\Windows".to_string());
        dirs.push(PathBuf::from(windir).join("Fonts"));
        if let Ok(local_app_data) = env::var("LOCALAPPDATA") {
            dirs.push(PathBuf::from(local_app_data).join("Microsoft\\Windows\\Fonts"));
        }
    }
    #[cfg(all(not(target_os = "macos"), not(target_os = "windows")))]
    {
        dirs.push(PathBuf::from("/usr/share/fonts"));
        dirs.push(PathBuf::from("/usr/local/share/fonts"));
        if let Ok(home) = env::var("HOME") {
            dirs.push(PathBuf::from(&home).join(".local/share/fonts"));
            dirs.push(PathBuf::from(home).join(".fonts"));
        }
    }
    dirs
}

fn collect_font_files(dir: &Path, depth: usize, out: &mut Vec<PathBuf>) {
    if depth > MAX_SCAN_DEPTH {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let Ok(ft) = entry.file_type() else {
            continue;
        };
        let path = entry.path();
        if ft.is_dir() {
            collect_font_files(&path, depth + 1, out);
        } else if ft.is_file() {
            let Some(ext) = path.extension().and_then(|s| s.to_str()) else {
                continue;
            };
            if matches!(ext.to_ascii_lowercase().as_str(), "ttf" | "otf" | "ttc" | "otc") {
                out.push(path);
            }
        }
    }
}

pub(crate) fn is_safe_font_name(name: &str) -> bool {
    let trimmed = name.trim();
    if trimmed.is_empty() || trimmed.chars().count() > 128 {
        return false;
    }
    if trimmed.starts_with('.') || trimmed.starts_with('@') || trimmed.starts_with('#') {
        return false;
    }
    let blocked_families = [
        "apple color emoji",
        "apple braille",
        "apple symbols",
        "lastresort",
        "segoe ui emoji",
        "segoe ui symbol",
        "segoe mdl2 assets",
        "segoe fluent icons",
        "symbol",
        "webdings",
        "wingdings",
        "wingdings 2",
        "wingdings 3",
        "zapf dingbats",
        "hololens mdl2 assets",
        "marlett",
    ];
    let lower = trimmed.to_lowercase();
    if blocked_families.contains(&lower.as_str()) {
        return false;
    }
    !trimmed.chars().any(|ch| {
        ch.is_control() || matches!(ch, ';' | '{' | '}' | '\\' | '"' | '\'' | '<' | '>')
    })
}

fn has_cjk_chars(s: &str) -> bool {
    s.chars().any(|c| ('\u{4E00}'..='\u{9FFF}').contains(&c))
}

fn read_u16_be(buf: &[u8], offset: usize) -> Option<u16> {
    let slice = buf.get(offset..offset + 2)?;
    Some(u16::from_be_bytes([slice[0], slice[1]]))
}

fn read_u32_be(buf: &[u8], offset: usize) -> Option<u32> {
    let slice = buf.get(offset..offset + 4)?;
    Some(u32::from_be_bytes([slice[0], slice[1], slice[2], slice[3]]))
}

fn decode_utf16be(bytes: &[u8]) -> Option<String> {
    if bytes.is_empty() || bytes.len() % 2 != 0 {
        return None;
    }
    let units: Vec<u16> = bytes
        .chunks_exact(2)
        .map(|pair| u16::from_be_bytes([pair[0], pair[1]]))
        .collect();
    String::from_utf16(&units)
        .ok()
        .map(|s| s.trim_matches('\0').trim().to_string())
        .filter(|s| !s.is_empty())
}

fn decode_ascii(bytes: &[u8]) -> Option<String> {
    if bytes.is_empty() || !bytes.iter().all(|b| (0x20..=0x7E).contains(b)) {
        return None;
    }
    std::str::from_utf8(bytes)
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

#[derive(Default)]
struct ExtractedNames {
    id16_en: Option<String>,
    id1_en: Option<String>,
    id16_zh_cn: Option<String>,
    id1_zh_cn: Option<String>,
    id16_zh_tw: Option<String>,
    id1_zh_tw: Option<String>,
}

fn parse_name_table(data: &[u8]) -> Option<(String, String)> {
    let count = read_u16_be(data, 2)? as usize;
    let string_offset = read_u16_be(data, 4)? as usize;
    let capped = count.min(512);
    let mut names = ExtractedNames::default();

    for idx in 0..capped {
        let rec = 6 + idx * 12;
        if rec + 12 > data.len() {
            break;
        }
        let platform_id = read_u16_be(data, rec)?;
        let encoding_id = read_u16_be(data, rec + 2)?;
        let language_id = read_u16_be(data, rec + 4)?;
        let name_id = read_u16_be(data, rec + 6)?;
        if name_id != 1 && name_id != 16 {
            continue;
        }
        let len = read_u16_be(data, rec + 8)? as usize;
        let rel_off = read_u16_be(data, rec + 10)? as usize;
        let start = string_offset.checked_add(rel_off)?;
        let end = start.checked_add(len)?;
        let Some(raw) = data.get(start..end) else {
            continue;
        };

        if platform_id == 3 && (encoding_id == 1 || encoding_id == 10) {
            let Some(text) = decode_utf16be(raw) else {
                continue;
            };
            if !is_safe_font_name(&text) {
                continue;
            }
            if language_id == 0x0804 || language_id == 0x1004 {
                if name_id == 16 && names.id16_zh_cn.is_none() {
                    names.id16_zh_cn = Some(text);
                } else if name_id == 1 && names.id1_zh_cn.is_none() {
                    names.id1_zh_cn = Some(text);
                }
            } else if matches!(language_id, 0x0404 | 0x0C04 | 0x1404) {
                if name_id == 16 && names.id16_zh_tw.is_none() {
                    names.id16_zh_tw = Some(text);
                } else if name_id == 1 && names.id1_zh_tw.is_none() {
                    names.id1_zh_tw = Some(text);
                }
            } else if (language_id & 0xFF) == 0x09 {
                if name_id == 16 && names.id16_en.is_none() {
                    names.id16_en = Some(text);
                } else if name_id == 1 && names.id1_en.is_none() {
                    names.id1_en = Some(text);
                }
            }
        } else if platform_id == 0 {
            let Some(text) = decode_utf16be(raw) else {
                continue;
            };
            if !is_safe_font_name(&text) {
                continue;
            }
            if has_cjk_chars(&text) {
                if name_id == 16 && names.id16_zh_cn.is_none() {
                    names.id16_zh_cn = Some(text);
                } else if name_id == 1 && names.id1_zh_cn.is_none() {
                    names.id1_zh_cn = Some(text);
                }
            } else if name_id == 16 && names.id16_en.is_none() {
                names.id16_en = Some(text);
            } else if name_id == 1 && names.id1_en.is_none() {
                names.id1_en = Some(text);
            }
        } else if platform_id == 1 && encoding_id == 0 {
            let Some(text) = decode_ascii(raw) else {
                continue;
            };
            if !is_safe_font_name(&text) {
                continue;
            }
            if name_id == 16 && names.id16_en.is_none() {
                names.id16_en = Some(text);
            } else if name_id == 1 && names.id1_en.is_none() {
                names.id1_en = Some(text);
            }
        }
    }

    let family = names
        .id16_en
        .clone()
        .or_else(|| names.id1_en.clone())
        .or_else(|| names.id16_zh_cn.clone())
        .or_else(|| names.id1_zh_cn.clone())
        .or_else(|| names.id16_zh_tw.clone())
        .or_else(|| names.id1_zh_tw.clone())?;

    let display_name = names
        .id16_zh_cn
        .or(names.id1_zh_cn)
        .or(names.id16_zh_tw)
        .or(names.id1_zh_tw)
        .unwrap_or_else(|| family.clone());

    if !is_safe_font_name(&family) || !is_safe_font_name(&display_name) {
        return None;
    }
    Some((family, display_name))
}

fn cmap_format4_has_codepoint(sub: &[u8], code: u16) -> bool {
    let Some(seg_count_x2) = read_u16_be(sub, 6) else {
        return false;
    };
    let seg_count = (seg_count_x2 as usize) / 2;
    if seg_count == 0 {
        return false;
    }
    let end_codes_off = 14usize;
    let start_codes_off = end_codes_off + seg_count * 2 + 2;
    let id_delta_off = start_codes_off + seg_count * 2;
    let id_range_off = id_delta_off + seg_count * 2;
    if id_range_off + seg_count * 2 > sub.len() {
        return false;
    }

    let mut lo = 0usize;
    let mut hi = seg_count;
    while lo < hi {
        let mid = (lo + hi) / 2;
        let Some(end_c) = read_u16_be(sub, end_codes_off + mid * 2) else {
            return false;
        };
        if end_c < code {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    if lo >= seg_count {
        return false;
    }
    let Some(start_c) = read_u16_be(sub, start_codes_off + lo * 2) else {
        return false;
    };
    if code < start_c {
        return false;
    }
    let Some(range_offset) = read_u16_be(sub, id_range_off + lo * 2) else {
        return false;
    };
    if range_offset == 0 {
        let Some(delta) = read_u16_be(sub, id_delta_off + lo * 2) else {
            return false;
        };
        return code.wrapping_add(delta) != 0;
    }
    let glyph_addr = (id_range_off + lo * 2)
        .checked_add(range_offset as usize)
        .and_then(|base| base.checked_add(((code - start_c) as usize) * 2));
    let Some(addr) = glyph_addr else {
        return false;
    };
    matches!(read_u16_be(sub, addr), Some(gid) if gid != 0)
}

fn cmap_format12_has_codepoint(sub: &[u8], code: u32) -> bool {
    let Some(num_groups) = read_u32_be(sub, 12) else {
        return false;
    };
    let groups = (num_groups as usize).min(65536);
    if 16 + groups * 12 > sub.len() {
        return false;
    }
    let mut lo = 0usize;
    let mut hi = groups;
    while lo < hi {
        let mid = (lo + hi) / 2;
        let off = 16 + mid * 12;
        let Some(end_c) = read_u32_be(sub, off + 4) else {
            return false;
        };
        if end_c < code {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    if lo >= groups {
        return false;
    }
    let off = 16 + lo * 12;
    let Some(start_c) = read_u32_be(sub, off) else {
        return false;
    };
    let Some(start_gid) = read_u32_be(sub, off + 8) else {
        return false;
    };
    code >= start_c && start_gid.wrapping_add(code - start_c) != 0
}

fn parse_cmap_supports_cjk(data: &[u8]) -> bool {
    let Some(num_tables) = read_u16_be(data, 2) else {
        return false;
    };
    let probes_u16 = [0x4E00u16, 0x4E2Du16, 0x6587u16];
    for idx in 0..(num_tables as usize).min(32) {
        let rec = 4 + idx * 8;
        let Some(sub_off) = read_u32_be(data, rec + 4) else {
            break;
        };
        let off = sub_off as usize;
        let Some(sub) = data.get(off..) else {
            continue;
        };
        let Some(format) = read_u16_be(sub, 0) else {
            continue;
        };
        if format == 4 {
            if probes_u16.iter().all(|&cp| cmap_format4_has_codepoint(sub, cp)) {
                return true;
            }
        } else if format == 12 {
            if probes_u16.iter().all(|&cp| cmap_format12_has_codepoint(sub, cp as u32)) {
                return true;
            }
        }
    }
    false
}

fn parse_face_at<R: Read + Seek>(reader: &mut R, face_offset: u64) -> Option<SystemFontInfo> {
    reader.seek(SeekFrom::Start(face_offset)).ok()?;
    let mut header = [0u8; 12];
    reader.read_exact(&mut header).ok()?;
    let sfnt_ver = &header[0..4];
    if sfnt_ver != [0, 1, 0, 0] && sfnt_ver != b"OTTO" && sfnt_ver != b"true" && sfnt_ver != b"typ1" {
        return None;
    }
    let num_tables = u16::from_be_bytes([header[4], header[5]]) as usize;
    if num_tables == 0 || num_tables > 128 {
        return None;
    }
    let mut dir = vec![0u8; num_tables * 16];
    reader.read_exact(&mut dir).ok()?;

    let mut name_loc: Option<(u64, usize)> = None;
    let mut cmap_loc: Option<(u64, usize)> = None;
    for i in 0..num_tables {
        let base = i * 16;
        let tag = &dir[base..base + 4];
        let offset = read_u32_be(&dir, base + 8)? as u64;
        let len = read_u32_be(&dir, base + 12)? as usize;
        if tag == b"name" && len > 6 && len <= MAX_NAME_TABLE_BYTES {
            name_loc = Some((offset, len));
        } else if tag == b"cmap" && len > 4 && len <= MAX_CMAP_TABLE_BYTES {
            cmap_loc = Some((offset, len));
        }
    }

    let (name_off, name_len) = name_loc?;
    reader.seek(SeekFrom::Start(name_off)).ok()?;
    let mut name_buf = vec![0u8; name_len];
    reader.read_exact(&mut name_buf).ok()?;
    let (family, display_name) = parse_name_table(&name_buf)?;

    let mut supports_cjk = has_cjk_chars(&display_name) || has_cjk_chars(&family);
    if !supports_cjk {
        if let Some((cmap_off, cmap_len)) = cmap_loc {
            if reader.seek(SeekFrom::Start(cmap_off)).is_ok() {
                let mut cmap_buf = vec![0u8; cmap_len];
                if reader.read_exact(&mut cmap_buf).is_ok() {
                    supports_cjk = parse_cmap_supports_cjk(&cmap_buf);
                }
            }
        }
    }

    Some(SystemFontInfo {
        family,
        display_name,
        supports_cjk,
    })
}

pub(crate) fn parse_font_reader<R: Read + Seek>(reader: &mut R) -> Vec<SystemFontInfo> {
    let mut out = Vec::new();
    if reader.seek(SeekFrom::Start(0)).is_err() {
        return out;
    }
    let mut magic = [0u8; 12];
    if reader.read_exact(&mut magic).is_err() {
        return out;
    }
    if &magic[0..4] == b"ttcf" {
        let num_fonts = u32::from_be_bytes([magic[8], magic[9], magic[10], magic[11]])
            .min(MAX_COLLECTION_FACES) as usize;
        let mut offsets_buf = vec![0u8; num_fonts * 4];
        if reader.read_exact(&mut offsets_buf).is_err() {
            return out;
        }
        let offsets: Vec<u64> = (0..num_fonts)
            .filter_map(|i| read_u32_be(&offsets_buf, i * 4).map(|v| v as u64))
            .collect();
        for off in offsets {
            if let Some(info) = parse_face_at(reader, off) {
                out.push(info);
            }
        }
    } else if let Some(info) = parse_face_at(reader, 0) {
        out.push(info);
    }
    out
}

fn scan_system_fonts() -> Vec<SystemFontInfo> {
    let mut files = Vec::new();
    for dir in platform_font_dirs() {
        collect_font_files(&dir, 0, &mut files);
    }
    let mut merged: HashMap<String, SystemFontInfo> = HashMap::new();
    for path in files {
        let Ok(mut file) = File::open(&path) else {
            continue;
        };
        for info in parse_font_reader(&mut file) {
            let key = info.family.to_lowercase();
            merged
                .entry(key)
                .and_modify(|existing| {
                    existing.supports_cjk |= info.supports_cjk;
                    if !has_cjk_chars(&existing.display_name) && has_cjk_chars(&info.display_name) {
                        existing.display_name = info.display_name.clone();
                    }
                })
                .or_insert(info);
        }
    }
    let mut list: Vec<SystemFontInfo> = merged.into_values().collect();
    list.sort_by(|a, b| {
        b.supports_cjk
            .cmp(&a.supports_cjk)
            .then_with(|| a.display_name.to_lowercase().cmp(&b.display_name.to_lowercase()))
    });
    list
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn encode_utf16be(s: &str) -> Vec<u8> {
        let mut out = Vec::new();
        for u in s.encode_utf16() {
            out.extend_from_slice(&u.to_be_bytes());
        }
        out
    }

    fn build_minimal_sfnt(en_family: &str, zh_family: &str, include_cjk_cmap: bool) -> Vec<u8> {
        let en_bytes = encode_utf16be(en_family);
        let zh_bytes = encode_utf16be(zh_family);
        let mut name_table = Vec::new();
        name_table.extend_from_slice(&0u16.to_be_bytes()); // format
        name_table.extend_from_slice(&2u16.to_be_bytes()); // count
        let str_off = (6 + 2 * 12) as u16;
        name_table.extend_from_slice(&str_off.to_be_bytes());

        // Record 1: Windows en-US (0x0409) nameID=1
        name_table.extend_from_slice(&3u16.to_be_bytes());
        name_table.extend_from_slice(&1u16.to_be_bytes());
        name_table.extend_from_slice(&0x0409u16.to_be_bytes());
        name_table.extend_from_slice(&1u16.to_be_bytes());
        name_table.extend_from_slice(&(en_bytes.len() as u16).to_be_bytes());
        name_table.extend_from_slice(&0u16.to_be_bytes());

        // Record 2: Windows zh-CN (0x0804) nameID=16
        name_table.extend_from_slice(&3u16.to_be_bytes());
        name_table.extend_from_slice(&1u16.to_be_bytes());
        name_table.extend_from_slice(&0x0804u16.to_be_bytes());
        name_table.extend_from_slice(&16u16.to_be_bytes());
        name_table.extend_from_slice(&(zh_bytes.len() as u16).to_be_bytes());
        name_table.extend_from_slice(&(en_bytes.len() as u16).to_be_bytes());

        name_table.extend_from_slice(&en_bytes);
        name_table.extend_from_slice(&zh_bytes);

        let mut cmap_table = Vec::new();
        cmap_table.extend_from_slice(&0u16.to_be_bytes());
        cmap_table.extend_from_slice(&1u16.to_be_bytes());
        cmap_table.extend_from_slice(&3u16.to_be_bytes());
        cmap_table.extend_from_slice(&10u16.to_be_bytes());
        cmap_table.extend_from_slice(&12u32.to_be_bytes());
        // Format 12 subtable
        cmap_table.extend_from_slice(&12u16.to_be_bytes());
        cmap_table.extend_from_slice(&0u16.to_be_bytes());
        cmap_table.extend_from_slice(&28u32.to_be_bytes());
        cmap_table.extend_from_slice(&0u32.to_be_bytes());
        cmap_table.extend_from_slice(&1u32.to_be_bytes()); // 1 group
        if include_cjk_cmap {
            cmap_table.extend_from_slice(&0x4E00u32.to_be_bytes());
            cmap_table.extend_from_slice(&0x9FFFu32.to_be_bytes());
            cmap_table.extend_from_slice(&10u32.to_be_bytes());
        } else {
            cmap_table.extend_from_slice(&0x0041u32.to_be_bytes());
            cmap_table.extend_from_slice(&0x005Au32.to_be_bytes());
            cmap_table.extend_from_slice(&1u32.to_be_bytes());
        }

        let mut sfnt = Vec::new();
        sfnt.extend_from_slice(&[0, 1, 0, 0]);
        sfnt.extend_from_slice(&2u16.to_be_bytes());
        sfnt.extend_from_slice(&[0u8; 6]);

        let name_off = (12 + 2 * 16) as u32;
        let cmap_off = name_off + name_table.len() as u32;

        sfnt.extend_from_slice(b"name");
        sfnt.extend_from_slice(&0u32.to_be_bytes());
        sfnt.extend_from_slice(&name_off.to_be_bytes());
        sfnt.extend_from_slice(&(name_table.len() as u32).to_be_bytes());

        sfnt.extend_from_slice(b"cmap");
        sfnt.extend_from_slice(&0u32.to_be_bytes());
        sfnt.extend_from_slice(&cmap_off.to_be_bytes());
        sfnt.extend_from_slice(&(cmap_table.len() as u32).to_be_bytes());

        sfnt.extend_from_slice(&name_table);
        sfnt.extend_from_slice(&cmap_table);
        sfnt
    }

    #[test]
    fn parses_sfnt_names_cjk_and_rejects_unsafe_injections() {
        let bytes = build_minimal_sfnt("Scholarly Serif", "书卷雅宋", true);
        let parsed = parse_font_reader(&mut Cursor::new(bytes));
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].family, "Scholarly Serif");
        assert_eq!(parsed[0].display_name, "书卷雅宋");
        assert!(parsed[0].supports_cjk);

        let latin_only = build_minimal_sfnt("Pure Latin", "", false);
        let parsed_latin = parse_font_reader(&mut Cursor::new(latin_only));
        assert_eq!(parsed_latin.len(), 1);
        assert!(!parsed_latin[0].supports_cjk);

        assert!(!is_safe_font_name(".AppleSystemUIFont"));
        assert!(!is_safe_font_name("@SimSun"));
        assert!(!is_safe_font_name("Bad; color: red"));
        assert!(!is_safe_font_name("Apple Color Emoji"));
        assert!(is_safe_font_name("FZShuSong-Z01S"));
    }
}
