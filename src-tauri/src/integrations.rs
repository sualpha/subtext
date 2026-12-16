use crate::python::bundles::SETTINGS_ENGINE;
use crate::python::{call_python, run_python, PROCESS_ERROR};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::AppHandle;

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Provider {
    Codex,
    WorkBuddy,
    #[serde(rename = "openai_compat")]
    OpenaiCompat,
}

#[tauri::command]
pub async fn load_engine_settings(app: AppHandle) -> Result<Value, String> {
    let settings = call_python(
        app.clone(),
        SETTINGS_ENGINE,
        json!({ "command": "preferences" }),
    )
    .await?;
    if settings.get("active").and_then(|v| v.as_str()) == Some("workbuddy") {
        let app_bg = app.clone();
        tauri::async_runtime::spawn_blocking(move || {
            let _ = super::workbuddy::ensure_started(&app_bg);
        });
    }
    Ok(settings)
}

#[tauri::command]
pub async fn probe_engine( // 支持预览暂选的 Codex 安装。
    app: AppHandle, // 用于读取当前桌面的设置。
    provider: Provider, // 选择要探测的模型提供方。
    codex_path: Option<String>, // 只在暂选 Codex 安装时有值。
) -> Result<Value, String> { // 返回检测结果与模型目录。
    if matches!(provider, Provider::WorkBuddy) {
        let app_wb = app.clone();
        let _ = tauri::async_runtime::spawn_blocking(move || {
            let _ = super::workbuddy::ensure_started(&app_wb);
        })
        .await;
    }
    call_python( // 复用后端模型目录探测入口。
        app, // 使用当前桌面的数据目录。
        SETTINGS_ENGINE, // 沿用固定设置入口。
        json!({ "command": "probe", "provider": provider, "codex_path": codex_path }), // 由后端校验暂选路径。
    ) // 保持现有的异步调用。
    .await // 将探测结果送回设置页。
}

#[tauri::command]
pub async fn start_workbuddy_login(app: AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        super::workbuddy::ensure_started(&app)?;
        run_python(&app, SETTINGS_ENGINE, json!({ "command": "workbuddy_login" }))
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

#[tauri::command]
pub async fn end_workbuddy_login(app: AppHandle) -> Result<Value, String> {
    let app_wb = app.clone();
    let _ = tauri::async_runtime::spawn_blocking(move || {
        let _ = super::workbuddy::ensure_started(&app_wb);
    })
    .await;
    call_python(app, SETTINGS_ENGINE, json!({ "command": "workbuddy_logout" })).await
}

#[tauri::command]
pub async fn save_engine_settings(
    app: AppHandle,
    provider: Provider,
    model: Option<String>,
    effort: Option<String>,
    codex_path: Option<String>, // 与模型偏好一并保存的本机路径。
) -> Result<Value, String> {
    let result = call_python(
        app.clone(),
        SETTINGS_ENGINE,
        json!({ "command": "save", "provider": provider, "model": model, "effort": effort, "codex_path": codex_path }), // 由后端提交同一偏好事务。
    ) // 保留统一引擎的保存流程。
    .await?; // 保存成功后再通知工作区。
    super::task_bridge::local_event(&app, "engine.config_changed", json!({}));
    Ok(result)
}

#[tauri::command]
pub async fn load_ai_usage(app: AppHandle) -> Result<Value, String> {
    call_python(app, SETTINGS_ENGINE, json!({ "command": "usage_summary" })).await
}

#[tauri::command]
pub async fn load_document_ai_usage(app: AppHandle, document_id: String) -> Result<Value, String> {
    call_python(
        app,
        SETTINGS_ENGINE,
        json!({ "command": "document_usage_summary", "document_id": document_id }),
    )
    .await
}

#[derive(Deserialize)]
pub struct CompatConfigInput {
    base_url: String,
    label: Option<String>,
    api_key: Option<String>,
    #[serde(default)]
    clear_key: bool,
}

#[tauri::command]
pub async fn load_compat_config(app: AppHandle) -> Result<Value, String> {
    call_python(app, SETTINGS_ENGINE, json!({ "command": "read_compat" })).await
}

#[tauri::command]
pub async fn save_compat_config(
    app: AppHandle,
    config: CompatConfigInput,
) -> Result<Value, String> {
    call_python(
        app,
        SETTINGS_ENGINE,
        json!({
            "command": "save_compat",
            "base_url": config.base_url,
            "label": config.label.unwrap_or_default(),
            "api_key": config.api_key,
            "clear_key": config.clear_key,
        }),
    )
    .await
}

#[derive(Deserialize)]
pub struct FactSearchConfigInput {
    provider: String,
    base_url: Option<String>,
    api_key: Option<String>,
    #[serde(default)]
    clear_key: bool,
}

#[tauri::command]
pub async fn load_fact_search_config(app: AppHandle) -> Result<Value, String> {
    call_python(app, SETTINGS_ENGINE, json!({ "command": "read_fact_search" })).await
}

#[tauri::command]
pub async fn save_fact_search_config(
    app: AppHandle,
    config: FactSearchConfigInput,
) -> Result<Value, String> {
    call_python(
        app,
        SETTINGS_ENGINE,
        json!({
            "command": "save_fact_search",
            "provider": config.provider,
            "base_url": config.base_url.unwrap_or_default(),
            "api_key": config.api_key,
            "clear_key": config.clear_key,
        }),
    )
    .await
}

#[tauri::command]
pub async fn test_fact_search_config(
    app: AppHandle,
    provider: Option<String>,
    base_url: Option<String>,
) -> Result<Value, String> {
    call_python(
        app,
        SETTINGS_ENGINE,
        json!({
            "command": "test_fact_search",
            "provider": provider,
            "base_url": base_url,
        }),
    )
    .await
}

#[tauri::command]
pub fn open_external_url(url: String) -> Result<(), String> {
    let trimmed = url.trim();
    if !(trimmed.starts_with("https://") || trimmed.starts_with("http://"))
        || trimmed.chars().any(|c| c.is_control() || c.is_whitespace())
        || trimmed.len() > 2048
    {
        return Err("仅支持打开有效的 HTTP(S) 外部链接。".into());
    }
    open::that(trimmed).map_err(|_| "无法调用系统浏览器打开该链接。".into())
}
