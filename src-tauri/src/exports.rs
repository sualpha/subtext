use crate::python::run_python;
use serde_json::{json, Value};
use tauri::AppHandle;
use tauri_plugin_dialog::DialogExt;

pub(crate) async fn export_markdown(
    app: AppHandle,
    title: &str,
    kind: &str,
    id: &str,
    script: &'static str,
    mut request: Value,
) -> Result<Option<Value>, String> {
    let title = title.to_owned();
    let short: String = id.chars().filter(char::is_ascii_hexdigit).take(8).collect();
    let filename = format!("Subtext-{kind}-{short}.md");
    tauri::async_runtime::spawn_blocking(move || {
        let Some(destination) = app
            .dialog()
            .file()
            .set_title(title)
            .set_file_name(filename)
            .add_filter("Markdown", &["md", "markdown"])
            .blocking_save_file()
        else {
            return Ok(None);
        };
        let path = destination
            .into_path()
            .map_err(|_| "无法打开所选导出位置。")?;
        let path = path.to_str().ok_or("导出路径包含不支持的字符。")?;
        request["path"] = json!(path);
        run_python(&app, script, request).map(Some)
    })
    .await
    .map_err(|_| "Markdown 导出未完成，请重试。")?
}
