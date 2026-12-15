use std::{
    fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Manager};
use tokio::sync::watch;

const DEFAULT_CONNECT_URL: &str = match option_env!("SUBTEXT_CONNECT_URL") {
    Some(url) => url,
    None => "https://connect.cloudyi.tech",
};

#[derive(Clone, Debug, Default, Serialize)]
pub(crate) struct CloudRuntimeStatus {
    pub(crate) state: String,
    pub(crate) message: String,
    pub(crate) origin: String,
    pub(crate) active_tunnels: Option<u64>,
    pub(crate) max_active_tunnels: Option<u64>,
    pub(crate) idle_reclaim_days: Option<u64>,
    pub(crate) binary_path: Option<String>,
}

#[derive(Clone)]
pub(crate) struct CloudConnectParams {
    pub(crate) control_url: String,
    pub(crate) host_id: String,
    pub(crate) host_secret: String,
    pub(crate) local_port: u16,
    pub(crate) invite_code: String,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct CloudCapacity {
    pub(crate) active_tunnels: u64,
    pub(crate) max_active_tunnels: u64,
    pub(crate) remaining_tunnels: u64,
    pub(crate) idle_reclaim_days: u64,
}

#[derive(Deserialize)]
struct HealthData {
    active_tunnels: u64,
    max_active_tunnels: u64,
    idle_reclaim_days: Option<u64>,
}
#[derive(Deserialize)]
struct ApiEnvelope<T> {
    status: String,
    data: Option<T>,
    error: Option<String>,
}

pub(crate) fn fetch_capacity(control_url: &str) -> Result<CloudCapacity, String> {
    let base = normalize_control_url(control_url)?;
    if base.is_empty() {
        return Err("未配置云端伴读服务地址。".into());
    }
    let url = format!("{base}/api/v1/health");
    let agent = http_agent(Duration::from_secs(8), &url);
    let mut response = agent
        .get(&url)
        .header("User-Agent", "Subtext-Desktop/1.0")
        .call()
        .map_err(|err| format!("无法获取云端槽位状态：{err}"))?;
    let status = response.status().as_u16();
    let text = response
        .body_mut()
        .read_to_string()
        .map_err(|err| format!("读取云端槽位响应失败：{err}"))?;
    let parsed: ApiEnvelope<HealthData> = serde_json::from_str(&text)
        .map_err(|_| format!("云端槽位状态返回格式异常（HTTP {status}）。"))?;
    if status >= 400 || parsed.status != "success" {
        return Err(parsed
            .error
            .unwrap_or_else(|| format!("获取云端槽位状态失败（HTTP {status}）。")));
    }
    let data = parsed
        .data
        .ok_or_else(|| "云端槽位响应缺少数据。".to_owned())?;
    Ok(CloudCapacity {
        active_tunnels: data.active_tunnels,
        max_active_tunnels: data.max_active_tunnels,
        remaining_tunnels: data.max_active_tunnels.saturating_sub(data.active_tunnels),
        idle_reclaim_days: data.idle_reclaim_days.unwrap_or(3),
    })
}

#[derive(Deserialize)]
struct ActivateData {
    origin: String,
    tunnel_token: String,
    heartbeat_interval_sec: Option<u64>,
    idle_reclaim_days: Option<u64>,
    active_tunnels: Option<u64>,
    max_active_tunnels: Option<u64>,
}

#[derive(Deserialize)]
struct HeartbeatData {
    status: String,
    heartbeat_interval_sec: Option<u64>,
}

pub(crate) fn default_control_url() -> String {
    DEFAULT_CONNECT_URL.trim().to_owned()
}

pub(crate) fn normalize_control_url(raw: &str) -> Result<String, String> {
    let raw = raw.trim().trim_end_matches('/');
    if raw.is_empty() {
        return Ok(String::new());
    }
    let is_https = raw.starts_with("https://");
    let is_local_http = raw.starts_with("http://127.0.0.1:") || raw.starts_with("http://localhost:");
    if !is_https && !is_local_http {
        return Err("云端伴读服务地址须以 https:// 开头（本机开发可用 http://127.0.0.1:端口）。".into());
    }
    let rest = raw
        .strip_prefix("https://")
        .or_else(|| raw.strip_prefix("http://"))
        .unwrap_or("");
    if rest.is_empty() || rest.contains(' ') || rest.contains('@') || rest.contains('?') || rest.contains('#') {
        return Err("请输入有效的云端伴读服务地址，例如 https://connect.example.com。".into());
    }
    Ok(raw.to_owned())
}

fn detect_system_proxy(target_url: &str) -> Option<String> {
    if target_url.starts_with("http://127.0.0.1") || target_url.starts_with("http://localhost") {
        return None;
    }
    for key in ["HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"] {
        if let Ok(val) = std::env::var(key) {
            let trimmed = val.trim();
            if !trimmed.is_empty() {
                return Some(trimmed.to_owned());
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(output) = Command::new("/usr/sbin/scutil").arg("--proxy").output() {
            if output.status.success() {
                if let Ok(text) = std::str::from_utf8(&output.stdout) {
                    let mut https_enable = false;
                    let mut https_host = String::new();
                    let mut https_port = String::new();
                    let mut http_enable = false;
                    let mut http_host = String::new();
                    let mut http_port = String::new();
                    for line in text.lines() {
                        let line = line.trim();
                        if let Some((k, v)) = line.split_once(':') {
                            let k = k.trim();
                            let v = v.trim();
                            match k {
                                "HTTPSEnable" => https_enable = v == "1",
                                "HTTPSProxy" => https_host = v.to_owned(),
                                "HTTPSPort" => https_port = v.to_owned(),
                                "HTTPEnable" => http_enable = v == "1",
                                "HTTPProxy" => http_host = v.to_owned(),
                                "HTTPPort" => http_port = v.to_owned(),
                                _ => {}
                            }
                        }
                    }
                    if https_enable && !https_host.is_empty() && !https_port.is_empty() {
                        return Some(format!("http://{https_host}:{https_port}"));
                    }
                    if http_enable && !http_host.is_empty() && !http_port.is_empty() {
                        return Some(format!("http://{http_host}:{http_port}"));
                    }
                }
            }
        }
    }
    None
}

fn http_agent(timeout: Duration, target_url: &str) -> ureq::Agent {
    let tls = ureq::tls::TlsConfig::builder()
        .provider(ureq::tls::TlsProvider::NativeTls)
        .root_certs(ureq::tls::RootCerts::PlatformVerifier)
        .build();
    let mut builder = ureq::Agent::config_builder()
        .timeout_global(Some(timeout))
        .http_status_as_error(false)
        .tls_config(tls);
    if let Some(proxy_url) = detect_system_proxy(target_url) {
        if let Ok(proxy) = ureq::Proxy::new(&proxy_url) {
            builder = builder.proxy(Some(proxy));
        }
    }
    builder.build().into()
}

fn post_control_json<T: for<'de> Deserialize<'de>>(
    control_url: &str,
    path: &str,
    host_secret: &str,
    body: Value,
    timeout: Duration,
) -> Result<T, String> {
    let url = format!("{}{}", control_url.trim_end_matches('/'), path);
    let agent = http_agent(timeout, &url);
    let payload = serde_json::to_string(&body).map_err(|_| "无法构造云端伴读请求。".to_owned())?;
    let mut response = agent
        .post(&url)
        .header("Authorization", &format!("Bearer {host_secret}"))
        .header("Content-Type", "application/json")
        .header("User-Agent", "Subtext-Desktop/1.0")
        .send(payload.as_bytes())
        .map_err(|err| format!("无法连接云端伴读服务：{err}"))?;

    let status = response.status().as_u16();
    let text = response
        .body_mut()
        .read_to_string()
        .map_err(|err| format!("读取云端伴读响应失败：{err}"))?;
    let parsed: ApiEnvelope<T> = serde_json::from_str(&text)
        .map_err(|_| format!("云端伴读服务返回了无法解析的响应（HTTP {status}）。"))?;
    if status >= 400 || parsed.status != "success" {
        return Err(parsed
            .error
            .unwrap_or_else(|| format!("云端伴读服务返回错误（HTTP {status}）。")));
    }
    parsed
        .data
        .ok_or_else(|| "云端伴读服务未返回有效数据。".to_owned())
}

fn activate_remote(params: &CloudConnectParams) -> Result<ActivateData, String> {
    let mut body = json!({
        "host_id": params.host_id,
        "local_port": params.local_port,
    });
    if !params.invite_code.trim().is_empty() {
        body["invite_code"] = json!(params.invite_code.trim());
    }
    post_control_json(
        &params.control_url,
        "/api/v1/connect/activate",
        &params.host_secret,
        body,
        Duration::from_secs(30),
    )
}

fn send_heartbeat(params: &CloudConnectParams) -> Result<HeartbeatData, String> {
    post_control_json(
        &params.control_url,
        "/api/v1/connect/heartbeat",
        &params.host_secret,
        json!({
            "host_id": params.host_id,
            "local_port": params.local_port,
        }),
        Duration::from_secs(15),
    )
}

pub(crate) fn deactivate_remote_best_effort(params: CloudConnectParams) {
    if params.control_url.trim().is_empty() || params.host_id.trim().is_empty() || params.host_secret.trim().is_empty() {
        return;
    }
    std::thread::spawn(move || {
        let _: Result<Value, String> = post_control_json(
            &params.control_url,
            "/api/v1/connect/deactivate",
            &params.host_secret,
            json!({ "host_id": params.host_id }),
            Duration::from_secs(8),
        );
    });
}

fn managed_binary_path(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .app_data_dir()
        .map_err(|_| "无法定位应用数据目录。".to_owned())?
        .join("tools");
    let filename = if cfg!(windows) { "cloudflared.exe" } else { "cloudflared" };
    Ok(dir.join(filename))
}

fn check_executable(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    let mut cmd = Command::new(path);
    cmd.arg("--version")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    apply_no_window(&mut cmd);
    cmd.status().map(|s| s.success()).unwrap_or(false)
}

fn find_existing_cloudflared(app: &AppHandle) -> Option<PathBuf> {
    if let Ok(managed) = managed_binary_path(app) {
        if check_executable(&managed) {
            return Some(managed);
        }
    }
    let candidates: &[&str] = if cfg!(target_os = "macos") {
        &[
            "/opt/homebrew/bin/cloudflared",
            "/usr/local/bin/cloudflared",
            "cloudflared",
        ]
    } else if cfg!(windows) {
        &["cloudflared.exe", "cloudflared"]
    } else {
        &["/usr/local/bin/cloudflared", "/usr/bin/cloudflared", "cloudflared"]
    };
    for candidate in candidates {
        let mut cmd = Command::new(candidate);
        cmd.arg("--version")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        apply_no_window(&mut cmd);
        if cmd.status().map(|s| s.success()).unwrap_or(false) {
            return Some(PathBuf::from(candidate));
        }
    }
    None
}

fn official_download_spec() -> Result<(&'static str, bool), String> {
    match (std::env::consts::OS, std::env::consts::ARCH) {
        ("macos", "aarch64") => Ok((
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-arm64.tgz",
            true,
        )),
        ("macos", "x86_64") => Ok((
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-amd64.tgz",
            true,
        )),
        ("windows", "x86_64" | "aarch64") => Ok((
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe",
            false,
        )),
        ("windows", "x86") => Ok((
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-386.exe",
            false,
        )),
        ("linux", "x86_64") => Ok((
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
            false,
        )),
        ("linux", "aarch64") => Ok((
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64",
            false,
        )),
        (os, arch) => Err(format!("暂不支持自动下载 {os}/{arch} 平台的 cloudflared，请手动安装后重试。")),
    }
}

fn ensure_cloudflared_binary(app: &AppHandle) -> Result<PathBuf, String> {
    if let Some(existing) = find_existing_cloudflared(app) {
        return Ok(existing);
    }

    let (download_url, is_tgz) = official_download_spec()?;
    let target_path = managed_binary_path(app)?;
    let tools_dir = target_path
        .parent()
        .ok_or_else(|| "无法创建隧道工具目录。".to_owned())?;
    fs::create_dir_all(tools_dir).map_err(|err| format!("无法创建隧道工具目录：{err}"))?;

    let stage_dir = tempfile::Builder::new()
        .prefix("cloudflared-dl-")
        .tempdir_in(tools_dir)
        .map_err(|err| format!("无法创建临时下载目录：{err}"))?;

    let agent = http_agent(Duration::from_secs(180), download_url);
    let mut response = agent
        .get(download_url)
        .header("User-Agent", "Subtext-Desktop/1.0")
        .call()
        .map_err(|err| format!("自动下载官方 cloudflared 失败（请检查网络或代理）：{err}"))?;

    let status = response.status().as_u16();
    if status >= 400 {
        return Err(format!("下载官方 cloudflared 返回 HTTP {status}，请稍后重试或手动安装。"));
    }

    let download_file = stage_dir.path().join(if is_tgz { "cloudflared.tgz" } else { "cloudflared.bin" });
    {
        let mut out = fs::File::create(&download_file)
            .map_err(|err| format!("无法写入 cloudflared 下载文件：{err}"))?;
        let mut reader = response.body_mut().as_reader();
        let mut buffer = [0u8; 64 * 1024];
        loop {
            let read = reader
                .read(&mut buffer)
                .map_err(|err| format!("读取 cloudflared 下载流失败：{err}"))?;
            if read == 0 {
                break;
            }
            out.write_all(&buffer[..read])
                .map_err(|err| format!("写入 cloudflared 下载文件失败：{err}"))?;
        }
        out.flush().map_err(|err| format!("保存 cloudflared 文件失败：{err}"))?;
    }

    let extracted_bin = if is_tgz {
        let mut tar_cmd = Command::new("tar");
        tar_cmd
            .arg("-xzf")
            .arg(&download_file)
            .arg("-C")
            .arg(stage_dir.path())
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped());
        apply_no_window(&mut tar_cmd);
        let output = tar_cmd
            .output()
            .map_err(|err| format!("解压 cloudflared 失败：{err}"))?;
        if !output.status.success() {
            return Err("解压 cloudflared 压缩包失败，请重试或手动安装。".into());
        }
        stage_dir.path().join("cloudflared")
    } else {
        download_file
    };

    if !extracted_bin.is_file() {
        return Err("下载包中未找到 cloudflared 可执行文件。".into());
    }

    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let perms = fs::Permissions::from_mode(0o755);
        fs::set_permissions(&extracted_bin, perms)
            .map_err(|err| format!("无法设置 cloudflared 执行权限：{err}"))?;
    }

    if target_path.exists() {
        let _ = fs::remove_file(&target_path);
    }
    fs::rename(&extracted_bin, &target_path)
        .or_else(|_| fs::copy(&extracted_bin, &target_path).map(|_| ()))
        .map_err(|err| format!("保存 cloudflared 二进制失败：{err}"))?;

    if !check_executable(&target_path) {
        let _ = fs::remove_file(&target_path);
        return Err("已下载的 cloudflared 校验未通过，请重试或手动安装。".into());
    }

    Ok(target_path)
}

#[cfg(windows)]
fn apply_no_window(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
fn apply_no_window(_command: &mut Command) {}

fn spawn_cloudflared(binary: &Path, token: &str) -> io::Result<Child> {
    let mut command = Command::new(binary);
    // 通过环境变量传递 TUNNEL_TOKEN，避免敏感 Token 暴露在系统进程命令行参数中。
    command
        .arg("tunnel")
        .arg("--no-autoupdate")
        .arg("run")
        .env("TUNNEL_TOKEN", token)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    apply_no_window(&mut command);
    command.spawn()
}

fn set_status(
    slot: &Arc<Mutex<CloudRuntimeStatus>>,
    state: &str,
    message: impl Into<String>,
) {
    if let Ok(mut guard) = slot.lock() {
        guard.state = state.to_owned();
        guard.message = message.into();
    }
}

pub(crate) fn spawn_supervisor<F>(
    app: AppHandle,
    params: CloudConnectParams,
    status_slot: Arc<Mutex<CloudRuntimeStatus>>,
    shutdown: watch::Receiver<bool>,
    on_origin_ready: F,
) where
    F: Fn(String) + Send + Sync + 'static,
{
    let on_origin_ready = Arc::new(on_origin_ready);
    std::thread::Builder::new()
        .name("subtext-cloud-connect".into())
        .spawn(move || {
            let status_on_panic = status_slot.clone();
            if std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || {
                run_supervisor_loop(app, params, status_slot, shutdown, on_origin_ready);
            }))
            .is_err()
            {
                set_status(
                    &status_on_panic,
                    "error",
                    "云端隧道守护线程发生异常中断，请关闭网关后重试。",
                );
            }
        })
        .ok();
}

fn sleep_or_shutdown(shutdown: &watch::Receiver<bool>, total: Duration) -> bool {
    let deadline = Instant::now() + total;
    while Instant::now() < deadline {
        if *shutdown.borrow() {
            return true;
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        std::thread::sleep(remaining.min(Duration::from_millis(250)));
    }
    *shutdown.borrow()
}

fn kill_child(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
}

fn run_supervisor_loop<F>(
    app: AppHandle,
    params: CloudConnectParams,
    status_slot: Arc<Mutex<CloudRuntimeStatus>>,
    shutdown: watch::Receiver<bool>,
    on_origin_ready: Arc<F>,
) where
    F: Fn(String) + Send + Sync + 'static,
{
    let mut backoff_secs = 3u64;

    loop {
        if *shutdown.borrow() {
            return;
        }

        set_status(&status_slot, "downloading_binary", "正在检查或下载官方 cloudflared 隧道组件…");
        let binary = match ensure_cloudflared_binary(&app) {
            Ok(path) => {
                if let Ok(mut guard) = status_slot.lock() {
                    guard.binary_path = Some(path.display().to_string());
                }
                path
            }
            Err(error) => {
                set_status(&status_slot, "error", error);
                if sleep_or_shutdown(&shutdown, Duration::from_secs(backoff_secs)) {
                    return;
                }
                backoff_secs = (backoff_secs * 2).min(30);
                continue;
            }
        };

        if *shutdown.borrow() {
            return;
        }

        set_status(&status_slot, "activating", "正在向云端伴读服务申请专属固定地址…");
        let activated = match activate_remote(&params) {
            Ok(data) => data,
            Err(error) => {
                set_status(&status_slot, "error", error);
                if sleep_or_shutdown(&shutdown, Duration::from_secs(backoff_secs)) {
                    return;
                }
                backoff_secs = (backoff_secs * 2).min(30);
                continue;
            }
        };

        let origin = activated.origin.trim().to_owned();
        on_origin_ready(origin.clone());
        if let Ok(mut guard) = status_slot.lock() {
            guard.origin = origin.clone();
            guard.active_tunnels = activated.active_tunnels;
            guard.max_active_tunnels = activated.max_active_tunnels;
            guard.idle_reclaim_days = activated.idle_reclaim_days;
            guard.state = "connecting".to_owned();
            guard.message = "正在建立加密隧道连接…".to_owned();
        }

        if *shutdown.borrow() {
            return;
        }

        let mut child = match spawn_cloudflared(&binary, &activated.tunnel_token) {
            Ok(child) => child,
            Err(error) => {
                set_status(&status_slot, "error", format!("启动 cloudflared 失败：{error}"));
                if sleep_or_shutdown(&shutdown, Duration::from_secs(backoff_secs)) {
                    return;
                }
                backoff_secs = (backoff_secs * 2).min(30);
                continue;
            }
        };

        // 确认进程至少稳定存活 1.5 秒再标记为在线
        let mut early_exit = false;
        let warmup_end = Instant::now() + Duration::from_millis(1500);
        while Instant::now() < warmup_end {
            if *shutdown.borrow() {
                kill_child(&mut child);
                return;
            }
            if let Ok(Some(_)) = child.try_wait() {
                early_exit = true;
                break;
            }
            std::thread::sleep(Duration::from_millis(150));
        }

        if early_exit {
            set_status(&status_slot, "reconnecting", "隧道连接意外中断，正在自动重连…");
            if sleep_or_shutdown(&shutdown, Duration::from_secs(backoff_secs)) {
                return;
            }
            backoff_secs = (backoff_secs * 2).min(30);
            continue;
        }

        backoff_secs = 3;
        set_status(&status_slot, "online", "云端隧道已在线，手机扫码或打开链接即可伴读。");

        let mut heartbeat_interval = Duration::from_secs(activated.heartbeat_interval_sec.unwrap_or(900).clamp(60, 3600));
        let mut next_heartbeat = Instant::now() + heartbeat_interval;

        loop {
            if *shutdown.borrow() {
                kill_child(&mut child);
                return;
            }

            match child.try_wait() {
                Ok(Some(_)) => {
                    set_status(&status_slot, "reconnecting", "隧道进程已退出，正在重新建立连接…");
                    break;
                }
                Ok(None) => {}
                Err(_) => {
                    kill_child(&mut child);
                    set_status(&status_slot, "reconnecting", "隧道状态检测异常，正在重连…");
                    break;
                }
            }

            if Instant::now() >= next_heartbeat {
                match send_heartbeat(&params) {
                    Ok(hb) => {
                        if let Some(sec) = hb.heartbeat_interval_sec {
                            heartbeat_interval = Duration::from_secs(sec.clamp(60, 3600));
                        }
                        if hb.status != "active" {
                            // 休眠过久导致槽位被回收：立刻终止旧进程，外层循环自动冷启动重建同一域名！
                            kill_child(&mut child);
                            set_status(&status_slot, "reconnecting", "检测到休眠回收，正在使用原域名自动重建隧道…");
                            break;
                        }
                    }
                    Err(_) => {
                        // 网络瞬断不立刻杀死正在工作的隧道，等下一轮心跳或进程退出再恢复
                    }
                }
                next_heartbeat = Instant::now() + heartbeat_interval;
            }

            std::thread::sleep(Duration::from_millis(400));
        }

        if sleep_or_shutdown(&shutdown, Duration::from_secs(2)) {
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn health_capacity_computes_saturating_remaining_slots() {
        let ok_json = r#"{"status":"success","data":{"active_tunnels":180,"max_active_tunnels":180,"idle_reclaim_days":3}}"#;
        let parsed: ApiEnvelope<HealthData> = serde_json::from_str(ok_json).unwrap();
        let data = parsed.data.unwrap();
        assert_eq!(data.max_active_tunnels.saturating_sub(data.active_tunnels), 0);

        let over_json = r#"{"status":"success","data":{"active_tunnels":185,"max_active_tunnels":180}}"#;
        let parsed: ApiEnvelope<HealthData> = serde_json::from_str(over_json).unwrap();
        let data = parsed.data.unwrap();
        assert_eq!(data.max_active_tunnels.saturating_sub(data.active_tunnels), 0);
    }

    #[test]
    fn http_agent_uses_native_tls_without_panicking() {
        let agent = http_agent(Duration::from_secs(5), "https://connect.example.com");
        // Verify agent builds cleanly with NativeTls provider (no rustls feature required).
        let _ = agent;
    }

    #[test]
    fn control_url_validation_accepts_https_and_local_dev() {
        assert_eq!(
            normalize_control_url(" https://connect.subtext.app/ ").unwrap(),
            "https://connect.subtext.app"
        );
        assert_eq!(
            normalize_control_url("http://127.0.0.1:8787/").unwrap(),
            "http://127.0.0.1:8787"
        );
        assert!(normalize_control_url("http://connect.example.com").is_err());
        assert!(normalize_control_url("https://bad host.com").is_err());
        assert_eq!(normalize_control_url("   ").unwrap(), "");
    }
}
