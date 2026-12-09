use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::AppHandle;

const SETTINGS_ENGINE: &str = concat!(
    include_str!("../../backend/research/historical_search.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"),
    "\nmain()\n",
);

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
    let settings = super::call_python(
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
pub async fn probe_engine(app: AppHandle, provider: Provider) -> Result<Value, String> {
    if matches!(provider, Provider::WorkBuddy) {
        let app_wb = app.clone();
        let _ = tauri::async_runtime::spawn_blocking(move || {
            let _ = super::workbuddy::ensure_started(&app_wb);
        })
        .await;
    }
    super::call_python(app, SETTINGS_ENGINE, json!({ "command": "probe", "provider": provider })).await
}

#[tauri::command]
pub async fn start_workbuddy_login(app: AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        super::workbuddy::ensure_started(&app)?;
        super::run_python(&app, SETTINGS_ENGINE, json!({ "command": "workbuddy_login" }))
    })
    .await
    .map_err(|_| super::PROCESS_ERROR)?
}

#[tauri::command]
pub async fn end_workbuddy_login(app: AppHandle) -> Result<Value, String> {
    let app_wb = app.clone();
    let _ = tauri::async_runtime::spawn_blocking(move || {
        let _ = super::workbuddy::ensure_started(&app_wb);
    })
    .await;
    super::call_python(app, SETTINGS_ENGINE, json!({ "command": "workbuddy_logout" })).await
}

#[tauri::command]
pub async fn save_engine_settings(
    app: AppHandle,
    provider: Provider,
    model: Option<String>,
    effort: Option<String>,
) -> Result<Value, String> {
    let result = super::call_python(
        app.clone(),
        SETTINGS_ENGINE,
        json!({ "command": "save", "provider": provider, "model": model, "effort": effort }),
    ).await?;
    super::task_bridge::local_event(&app, "engine.config_changed", json!({}));
    Ok(result)
}

#[tauri::command]
pub async fn load_ai_usage(app: AppHandle) -> Result<Value, String> {
    super::call_python(app, SETTINGS_ENGINE, json!({ "command": "usage_summary" })).await
}

#[tauri::command]
pub async fn load_document_ai_usage(app: AppHandle, document_id: String) -> Result<Value, String> {
    super::call_python(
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
    super::call_python(app, SETTINGS_ENGINE, json!({ "command": "read_compat" })).await
}

#[tauri::command]
pub async fn save_compat_config(
    app: AppHandle,
    config: CompatConfigInput,
) -> Result<Value, String> {
    super::call_python(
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

#[tauri::command]
pub async fn load_task_routing(app: AppHandle) -> Result<Value, String> {
    super::call_python(app, SETTINGS_ENGINE, json!({ "command": "read_task_routing" })).await
}

#[tauri::command]
pub async fn save_task_routing(app: AppHandle, routing: Value) -> Result<Value, String> {
    super::call_python(
        app,
        SETTINGS_ENGINE,
        json!({ "command": "save_task_routing", "routing": routing }),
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
    super::call_python(app, SETTINGS_ENGINE, json!({ "command": "read_fact_search" })).await
}

#[tauri::command]
pub async fn save_fact_search_config(
    app: AppHandle,
    config: FactSearchConfigInput,
) -> Result<Value, String> {
    super::call_python(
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
    super::call_python(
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
