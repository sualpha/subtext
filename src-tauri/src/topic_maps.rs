use base64::Engine as _;
use serde_json::{json, Value};
use tauri::AppHandle;
use tauri_plugin_dialog::DialogExt;

const MAX_EXPORT_PNG_BYTES: usize = 32 * 1024 * 1024;
const MAX_EXPORT_SVG_BYTES: usize = 16 * 1024 * 1024;

// Topic Visual Maps IPC bridge (storage, quote re-verification, and Markdown/PNG/SVG export)
pub(crate) const TOPIC_MAPS_ENGINE: &str = concat!(
    include_str!("../../backend/core/markdown_export.py"),
    "\n",
    include_str!("../../backend/research/topic_maps.py"),
);

#[tauri::command]
pub async fn list_topic_maps(app: AppHandle, document_id: String) -> Result<Value, String> {
    super::call_python(
        app,
        TOPIC_MAPS_ENGINE,
        json!({ "command": "list", "document_id": document_id }),
    )
    .await
}

#[tauri::command]
pub async fn get_topic_map(
    app: AppHandle,
    document_id: String,
    map_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        TOPIC_MAPS_ENGINE,
        json!({ "command": "get", "document_id": document_id, "map_id": map_id }),
    )
    .await
}

#[tauri::command]
pub async fn delete_topic_map(
    app: AppHandle,
    document_id: String,
    map_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        TOPIC_MAPS_ENGINE,
        json!({ "command": "delete", "document_id": document_id, "map_id": map_id }),
    )
    .await
}

#[tauri::command]
pub async fn export_topic_map_markdown(
    app: AppHandle,
    document_id: String,
    map_id: String,
    suggested_name: Option<String>,
) -> Result<Value, String> {
    let default_name = suggested_name
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| "主题导图.md".into());
    let picked = app
        .dialog()
        .file()
        .set_title("导出主题导图（Markdown）")
        .set_file_name(&default_name)
        .add_filter("Markdown", &["md"])
        .blocking_save_file();
    let Some(file_path) = picked else {
        return Ok(json!({ "cancelled": true }));
    };
    let path_str = file_path
        .into_path()
        .map_err(|_| "无法解析导出文件路径。".to_string())?
        .to_string_lossy()
        .to_string();
    let mut res = super::call_python(
        app,
        TOPIC_MAPS_ENGINE,
        json!({
            "command": "export_markdown",
            "document_id": document_id,
            "map_id": map_id,
            "target_path": path_str,
        }),
    )
    .await?;
    if let Some(obj) = res.as_object_mut() {
        obj.insert("cancelled".into(), json!(false));
    }
    Ok(res)
}

fn decode_topic_map_asset(format: &str, content: &str) -> Result<Vec<u8>, String> {
    match format {
        "svg" => {
            let trimmed = content.trim();
            if trimmed.is_empty() || !trimmed.starts_with("<svg") {
                return Err("导出的 SVG 内容无效。".into());
            }
            let bytes = trimmed.as_bytes().to_vec();
            if bytes.len() > MAX_EXPORT_SVG_BYTES {
                return Err("SVG 文件体积超出上限。".into());
            }
            Ok(bytes)
        }
        "png" => {
            let raw_b64 = content
                .trim()
                .strip_prefix("data:image/png;base64,")
                .unwrap_or_else(|| content.trim());
            if raw_b64.is_empty() {
                return Err("导出的 PNG 内容为空。".into());
            }
            let bytes = base64::engine::general_purpose::STANDARD
                .decode(raw_b64)
                .map_err(|_| "PNG 图片编码格式无效。".to_string())?;
            if bytes.len() > MAX_EXPORT_PNG_BYTES {
                return Err("PNG 文件体积超出上限。".into());
            }
            if !bytes.starts_with(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]) {
                return Err("导出的二进制内容不是有效的 PNG 图片。".into());
            }
            Ok(bytes)
        }
        _ => Err(format!("不支持的导图下载格式：{format}")),
    }
}

#[tauri::command]
pub async fn save_topic_map_asset(
    app: AppHandle,
    format: String,
    content: String,
    suggested_name: Option<String>,
) -> Result<Value, String> {
    let fmt = format.trim().to_ascii_lowercase();
    let bytes = decode_topic_map_asset(&fmt, &content)?;
    let (title, filter_name, ext) = match fmt.as_str() {
        "png" => ("下载主题导图（高清 PNG）", "PNG 图片", "png"),
        "svg" => ("下载主题导图（矢量 SVG）", "SVG 矢量图", "svg"),
        _ => return Err(format!("不支持的导图下载格式：{fmt}")),
    };
    let mut default_name = suggested_name
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| format!("主题导图.{ext}"));
    if !default_name
        .to_ascii_lowercase()
        .ends_with(&format!(".{ext}"))
    {
        default_name.push('.');
        default_name.push_str(ext);
    }
    let picked = app
        .dialog()
        .file()
        .set_title(title)
        .set_file_name(&default_name)
        .add_filter(filter_name, &[ext])
        .blocking_save_file();
    let Some(file_path) = picked else {
        return Ok(json!({ "cancelled": true }));
    };
    let path = file_path
        .into_path()
        .map_err(|_| "无法解析导出文件路径。".to_string())?;
    std::fs::write(&path, &bytes).map_err(|e| format!("保存导图文件失败：{e}"))?;
    Ok(json!({
        "cancelled": false,
        "path": path.to_string_lossy().to_string(),
        "bytes": bytes.len(),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_topic_map_asset_validates_svg_and_png() {
        let svg = decode_topic_map_asset("svg", "<svg xmlns=\"http://www.w3.org/2000/svg\"></svg>");
        assert!(svg.is_ok());
        assert!(decode_topic_map_asset("svg", "not-svg").is_err());

        let fake_png = [0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 0x00];
        let encoded = format!(
            "data:image/png;base64,{}",
            base64::engine::general_purpose::STANDARD.encode(fake_png)
        );
        let decoded = decode_topic_map_asset("png", &encoded).expect("valid png header");
        assert_eq!(decoded, fake_png);
        assert!(decode_topic_map_asset("png", "aGVsbG8=").is_err());
        assert!(decode_topic_map_asset("exe", "abc").is_err());
    }
}
