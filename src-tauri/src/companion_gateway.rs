mod cloud_connect;
mod keep_awake;
mod rpc;

use std::{
    collections::{HashMap, VecDeque},
    convert::Infallible,
    net::{Ipv4Addr, UdpSocket},
    path::PathBuf,
    sync::{Arc, Mutex},
    time::{Duration, Instant, SystemTime},
};

use axum::{
    body::Body,
    extract::{DefaultBodyLimit, Multipart, Query, Request, State as HttpState},
    http::{header, uri::Authority, HeaderMap, StatusCode},
    middleware::{self, Next},
    response::{sse::{Event, KeepAlive, Sse}, IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;
use tauri::{AppHandle, Emitter, Manager};
use tokio::sync::{broadcast, watch, Semaphore};

use crate::{imports::ImportDrafts, python::PROCESS_ERROR};
use cloud_connect::{CloudCapacity, CloudConnectParams, CloudRuntimeStatus};
use keep_awake::KeepAwakeGuard;

const DEFAULT_PORT: u16 = 17890;
const MAX_UPLOAD: usize = 256 * 1024 * 1024;
const PAIR_AGE: Duration = Duration::from_secs(5 * 60);
const TICKET_AGE: Duration = Duration::from_secs(60);
const AUTH_COOKIE: &str = "__Host-subtext-companion";
const LOCAL_AUTH_COOKIE: &str = "subtext-companion-local";
const DEVICE_COOKIE: &str = "__Host-subtext-companion-device";
const LOCAL_DEVICE_COOKIE: &str = "subtext-companion-local-device";
const SESSION_LIMIT: usize = 8;

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum GatewayMode {
    Lan,
    Cloud,
    Custom,
}

fn default_keep_awake() -> bool {
    true
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(default)]
struct Config {
    enabled: bool,
    mode: Option<GatewayMode>,
    port: u16,
    origin: String,
    cloud_control_url: String,
    cloud_invite_code: String,
    cloud_host_id: String,
    #[serde(default = "default_keep_awake")]
    keep_awake: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            enabled: false,
            mode: None,
            port: DEFAULT_PORT,
            origin: String::new(),
            cloud_control_url: cloud_connect::default_control_url(),
            cloud_invite_code: String::new(),
            cloud_host_id: String::new(),
            keep_awake: true,
        }
    }
}

impl Config {
    fn effective_mode(&self) -> GatewayMode {
        match self.mode {
            Some(mode) => mode,
            // 保留旧版配置兼容：旧版没有 mode 字段但填了自定义 HTTPS origin 时默认进入自定义域名模式
            None if !self.origin.trim().is_empty() => GatewayMode::Custom,
            None => GatewayMode::Lan,
        }
    }
}

#[derive(Default)]
pub(crate) struct CompanionGateway(Mutex<GatewayState>);

#[derive(Default)]
struct GatewayState {
    running: Option<Running>,
    startup_error: Option<String>,
}

#[derive(Default, Deserialize, Serialize)]
struct Settings {
    #[serde(flatten)]
    config: Config,
    #[serde(default)]
    devices: Vec<PairedDevice>,
    #[serde(default)]
    pairing_days: PairingDays,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Serialize)]
#[serde(try_from = "u16")]
struct PairingDays(u16);

impl PairingDays {
    const MAX: Self = Self(365);

    fn duration(self) -> Duration {
        Duration::from_secs(u64::from(self.0) * 24 * 3600)
    }
}

impl Default for PairingDays {
    fn default() -> Self {
        Self(30)
    }
}

impl TryFrom<u16> for PairingDays {
    type Error = &'static str;

    fn try_from(days: u16) -> Result<Self, Self::Error> {
        (1..=Self::MAX.0).contains(&days).then_some(Self(days))
            .ok_or("配对有效期须为 1–365 天。")
    }
}

struct Running {
    state: Arc<Server>,
    shutdown: watch::Sender<bool>,
}

impl Drop for Running {
    fn drop(&mut self) {
        self.shutdown.send_replace(true);
        if let Ok(mut guard) = self.state.keep_awake.lock() {
            guard.take();
        }
    }
}

struct Server {
    app: AppHandle,
    config: Mutex<Config>,
    mode: GatewayMode,
    port: u16,
    local_origin: String,
    active_origin: Mutex<String>,
    cloud_status: Arc<Mutex<CloudRuntimeStatus>>,
    cloud_params: Option<CloudConnectParams>,
    keep_awake: Mutex<Option<KeepAwakeGuard>>,
    session_key: [u8; 32],
    auth: Mutex<Auth>,
    events: broadcast::Sender<(&'static str, Value)>,
    recent_results: Mutex<VecDeque<(&'static str, Value)>>,
    shutdown: watch::Receiver<bool>,
    requests: Semaphore,
    uploads: Semaphore,
}

#[derive(Default)]
struct Auth {
    pairing: Option<Pairing>,
    pairing_days: PairingDays,
    devices: Vec<PairedDevice>,
    sessions: HashMap<TokenHash, Arc<Session>>,
    tickets: HashMap<TokenHash, (TokenHash, Instant)>,
}

type TokenHash = [u8; 32];

#[derive(Clone, Deserialize, Serialize)]
struct PairedDevice {
    token_hash: TokenHash,
    origin: String,
    expires: SystemTime,
}

struct Pairing {
    code: String,
    token: String,
    expires: Instant,
    remaining_attempts: u8,
}

struct Session {
    origin: String,
    expires: Instant,
    imports: ImportDrafts,
    discovered_books: Mutex<VecDeque<(String, String)>>,
}

#[derive(Serialize)]
pub(crate) struct GatewayStatus {
    enabled: bool,
    mode: GatewayMode,
    port: u16,
    origin: String,
    local_url: String,
    lan_url: Option<String>,
    cloud_control_url: String,
    cloud_invite_code: String,
    cloud_status: Option<CloudRuntimeStatus>,
    keep_awake_supported: bool,
    keep_awake: bool,
    keep_awake_active: bool,
    pairing_days: PairingDays,
    paired_devices: usize,
    startup_error: Option<String>,
    pairing_code: Option<String>,
    pairing_url: Option<String>,
    pairing_qr: Option<String>,
}

fn random() -> Result<[u8; 32], String> {
    let mut bytes = [0; 32];
    getrandom::fill(&mut bytes).map_err(|_| "无法生成安全的伴读凭据。")?;
    Ok(bytes)
}

#[derive(Default, Deserialize, Serialize)]
struct LocalSecrets {
    #[serde(default)]
    pairing_secret: String,
    #[serde(default)]
    cloud_connect_secret: String,
}

fn secrets_path(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_config_dir()
        .map(|dir| dir.join("companion-secrets.json"))
        .map_err(|_| "无法定位伴读密钥文件。".into())
}

fn save_local_secrets(path: &PathBuf, secrets: &LocalSecrets) -> Result<(), String> {
    let directory = path.parent().ok_or(PROCESS_ERROR)?;
    let fail = |_| "无法保存伴读本地凭据。".to_owned();
    std::fs::create_dir_all(directory).map_err(fail)?;
    let mut file = tempfile::NamedTempFile::new_in(directory).map_err(fail)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = file.as_file().set_permissions(std::fs::Permissions::from_mode(0o600));
    }
    serde_json::to_writer(file.as_file_mut(), secrets).map_err(|_| "无法保存伴读本地凭据。")?;
    file.as_file().sync_all().map_err(fail)?;
    file.persist(path).map_err(|_| "无法保存伴读本地凭据。")?;
    Ok(())
}

fn load_or_init_secret(app: &AppHandle, is_cloud: bool) -> Result<[u8; 32], String> {
    let path = secrets_path(app)?;
    let mut secrets: LocalSecrets = std::fs::read(&path)
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .unwrap_or_default();
    let encoded = if is_cloud {
        &mut secrets.cloud_connect_secret
    } else {
        &mut secrets.pairing_secret
    };
    if let Ok(raw) = URL_SAFE_NO_PAD.decode(encoded.trim()) {
        if let Ok(bytes) = <[u8; 32]>::try_from(raw) {
            return Ok(bytes);
        }
    }
    let fresh = random()?;
    *encoded = URL_SAFE_NO_PAD.encode(fresh);
    save_local_secrets(&path, &secrets)?;
    Ok(fresh)
}

fn pairing_secret(app: &AppHandle) -> Result<[u8; 32], String> {
    load_or_init_secret(app, false)
}

fn cloud_host_secret(app: &AppHandle) -> Result<String, String> {
    Ok(URL_SAFE_NO_PAD.encode(load_or_init_secret(app, true)?))
}

fn hash(token: &str) -> TokenHash {
    Sha256::digest(token.as_bytes()).into()
}

fn session_token(device_token: &str, session_key: &[u8; 32]) -> String {
    URL_SAFE_NO_PAD.encode(hmac_sha256::HMAC::mac(device_token.as_bytes(), session_key))
}

fn is_private_lan_ipv4(ip: Ipv4Addr) -> bool {
    let [a, b, _, _] = ip.octets();
    a == 10
        || (a == 172 && (16..=31).contains(&b))
        || (a == 192 && b == 168)
        || (a == 100 && (64..=127).contains(&b))
}

fn detect_lan_ipv4() -> Option<Ipv4Addr> {
    // 1. 优先探测私网网段与公网路由（即使开启了 Clash/Surge 等 TUN 代理，私网网段通常直连真实 Wi-Fi/以太网）
    for target in [
        ("192.168.1.1", 80),
        ("192.168.0.1", 80),
        ("10.0.0.1", 80),
        ("172.16.0.1", 80),
        ("223.5.5.5", 80),
        ("1.1.1.1", 80),
        ("192.0.2.1", 80),
    ] {
        if let Ok(socket) = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, 0)) {
            if socket.connect(target).is_ok() {
                if let Ok(std::net::SocketAddr::V4(addr)) = socket.local_addr() {
                    let ip = *addr.ip();
                    if is_private_lan_ipv4(ip) {
                        return Some(ip);
                    }
                }
            }
        }
    }
    // 2. macOS 兜底：直接读取常见物理网卡（Wi-Fi / 有线）地址，规避全局 TUN 路由接管
    #[cfg(target_os = "macos")]
    for iface in ["en0", "en1", "en2"] {
        if let Ok(output) = std::process::Command::new("/usr/sbin/ipconfig")
            .args(["getifaddr", iface])
            .output()
        {
            if output.status.success() {
                if let Ok(text) = std::str::from_utf8(&output.stdout) {
                    if let Ok(ip) = text.trim().parse::<Ipv4Addr>() {
                        if is_private_lan_ipv4(ip) {
                            return Some(ip);
                        }
                    }
                }
            }
        }
    }
    None
}

fn lan_origin_from_host(host: &str, expected_port: u16) -> Option<String> {
    let authority = host.parse::<Authority>().ok()?;
    if authority.port_u16() != Some(expected_port) {
        return None;
    }
    let ip: Ipv4Addr = authority.host().parse().ok()?;
    if !is_private_lan_ipv4(ip) {
        return None;
    }
    Some(format!("http://{ip}:{expected_port}"))
}

impl Pairing {
    fn fresh(app: &AppHandle) -> Result<Self, String> {
        let secret = pairing_secret(app)?;
        let token = hmac_sha256::HMAC::mac(random()?, secret);
        let digits = u32::from_be_bytes(random()?[..4].try_into().unwrap()) % 1_000_000;
        Ok(Self {
            code: format!("{digits:06}"),
            token: URL_SAFE_NO_PAD.encode(token),
            expires: Instant::now() + PAIR_AGE,
            remaining_attempts: 8,
        })
    }
}

impl Auth {
    fn prune(&mut self) {
        let now = Instant::now();
        let wall_time = SystemTime::now();
        self.devices.retain(|device| device.expires > wall_time);
        self.sessions.retain(|_, session| session.expires > now);
        self.tickets.retain(|_, (session, expiry)| *expiry > now && self.sessions.contains_key(session));
    }

    fn open_session(&mut self, device_token: &str, origin: &str, session_key: &[u8; 32]) -> Option<String> {
        self.prune();
        let token_hash = hash(device_token);
        let device = self.devices.iter().find(|device| device.token_hash == token_hash && device.origin == origin)?;
        let remaining = device.expires.duration_since(SystemTime::now()).ok()?;
        let token = session_token(device_token, session_key);
        self.remember_session(&token, origin, Instant::now() + remaining.min(PairingDays::MAX.duration()));
        Some(token)
    }

    fn remember_session(&mut self, token: &str, origin: &str, expires: Instant) {
        self.sessions.entry(hash(token)).or_insert_with(|| Arc::new(Session {
            origin: origin.to_owned(),
            expires,
            imports: ImportDrafts::default(),
            discovered_books: Mutex::new(VecDeque::new()),
        }));
    }
}

fn normalize_origin(raw: &str) -> Result<String, String> {
    let raw = raw.trim();
    if raw.is_empty() {
        return Ok(String::new());
    }
    let invalid = || "请输入完整的 HTTPS 来源，例如 https://read.example.com，省略路径。".to_owned();
    let host = raw.strip_prefix("https://").ok_or_else(invalid)?.trim_end_matches('/');
    let authority = host.parse::<Authority>().map_err(|_| invalid())?;
    let hostname = authority.host().to_ascii_lowercase();
    if !hostname.contains('.') || hostname.split('.').any(|label| {
        label.is_empty() || label.starts_with('-') || label.ends_with('-')
            || !label.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
    }) || authority.port().is_some() && authority.port_u16().is_none() || host.contains('@') {
        return Err(invalid());
    }
    Ok(match authority.port_u16() {
        None | Some(443) => format!("https://{hostname}"),
        Some(port) => format!("https://{hostname}:{port}"),
    })
}

fn config_path(app: &AppHandle) -> Result<PathBuf, String> {
    app.path().app_config_dir().map(|dir| dir.join("companion.json")).map_err(|_| "无法定位伴读设置。".into())
}

fn load_settings(app: &AppHandle) -> Settings {
    let mut settings: Settings = config_path(app).ok().and_then(|path| std::fs::read(path).ok())
        .and_then(|bytes| serde_json::from_slice(&bytes).ok()).unwrap_or_default();
    // 云端伴读固定使用内置官方控制面地址，忽略历史自建地址
    settings.config.cloud_control_url = cloud_connect::default_control_url();
    settings.config.cloud_invite_code.clear();
    settings
}

fn save_settings(app: &AppHandle, config: &Config, devices: &[PairedDevice], pairing_days: PairingDays) -> Result<(), String> {
    let path = config_path(app)?;
    let directory = path.parent().ok_or(PROCESS_ERROR)?;
    let fail = |_| "无法保存伴读设置。".to_owned();
    std::fs::create_dir_all(directory).map_err(fail)?;
    let mut file = tempfile::NamedTempFile::new_in(directory).map_err(fail)?;
    let settings = Settings { config: config.clone(), devices: devices.to_vec(), pairing_days };
    serde_json::to_writer(file.as_file_mut(), &settings).map_err(|_| "无法保存伴读设置。")?;
    file.as_file().sync_all().map_err(fail)?;
    file.persist(path).map_err(|_| "无法保存伴读设置。")?;
    Ok(())
}

fn read_status(app: &AppHandle) -> Result<GatewayStatus, String> {
    let gateway = app.state::<CompanionGateway>();
    let gateway = gateway.0.lock().map_err(|_| PROCESS_ERROR)?;
    let (config, pairing_days, active_origin, cloud_status, keep_awake_active) = if let Some(running) = &gateway.running {
        let cfg = running.state.config.lock().map_err(|_| PROCESS_ERROR)?.clone();
        let origin = running.state.active_origin.lock().map_err(|_| PROCESS_ERROR)?.clone();
        let cloud = if running.state.mode == GatewayMode::Cloud {
            running.state.cloud_status.lock().ok().map(|s| s.clone())
        } else {
            None
        };
        let awake_on = running.state.keep_awake.lock().ok().is_some_and(|g| g.is_some());
        (cfg, PairingDays::default(), origin, cloud, awake_on)
    } else {
        let Settings { config, pairing_days, .. } = load_settings(app);
        let origin = config.origin.clone();
        (config, pairing_days, origin, None, false)
    };
    let mode = config.effective_mode();
    let local_url = format!("http://127.0.0.1:{}", config.port);
    let lan_url = detect_lan_ipv4().map(|ip| format!("http://{ip}:{}", config.port));
    let mut status = GatewayStatus {
        enabled: gateway.running.is_some(),
        mode,
        port: config.port,
        origin: active_origin,
        local_url,
        lan_url,
        cloud_control_url: config.cloud_control_url,
        cloud_invite_code: config.cloud_invite_code,
        cloud_status,
        keep_awake_supported: keep_awake::SUPPORTED,
        keep_awake: config.keep_awake,
        keep_awake_active,
        pairing_days,
        paired_devices: 0,
        startup_error: gateway.startup_error.clone(),
        pairing_code: None,
        pairing_url: None,
        pairing_qr: None,
    };
    if let Some(running) = gateway.running.as_ref() {
        let mut auth = running.state.auth.lock().map_err(|_| PROCESS_ERROR)?;
        auth.prune();
        status.pairing_days = auth.pairing_days;
        status.paired_devices = auth.devices.len();
        if let Some(pairing) = auth.pairing.as_ref().filter(|p| p.expires > Instant::now() && p.remaining_attempts > 0) {
            let base = match status.mode {
                GatewayMode::Lan => status.lan_url.as_deref().unwrap_or(&status.local_url),
                GatewayMode::Cloud => {
                    if status.origin.is_empty() { "" } else { status.origin.as_str() }
                }
                GatewayMode::Custom => {
                    if status.origin.is_empty() { &status.local_url } else { &status.origin }
                }
            };
            if !base.is_empty() {
                let url = format!("{base}/#pair={}", pairing.token);
                status.pairing_qr = qrcode::QrCode::new(url.as_bytes()).ok().map(|qr| {
                    let svg = qr.render::<qrcode::render::svg::Color>().min_dimensions(200, 200).build();
                    format!("data:image/svg+xml;base64,{}", base64::engine::general_purpose::STANDARD.encode(svg))
                });
                status.pairing_url = Some(url);
            }
            status.pairing_code = Some(pairing.code.clone());
        }
    }
    Ok(status)
}

#[tauri::command]
pub(crate) fn companion_gateway_status(app: AppHandle) -> Result<GatewayStatus, String> {
    read_status(&app)
}

#[tauri::command]
pub(crate) async fn cloud_connect_capacity() -> Result<CloudCapacity, String> {
    let url = cloud_connect::default_control_url();
    tauri::async_runtime::spawn_blocking(move || cloud_connect::fetch_capacity(&url))
        .await
        .map_err(|_| PROCESS_ERROR.to_owned())?
}

fn start_gateway(app: &AppHandle, settings: Settings, manual_enable: bool) -> Result<Running, String> {
    let Settings { mut config, devices, pairing_days } = settings;
    let mode = config.effective_mode();
    config.mode = Some(mode);
    if config.port < 1024 {
        return Err("已保存的伴读网关端口无效。".into());
    }
    if mode == GatewayMode::Custom && normalize_origin(&config.origin)? != config.origin {
        return Err("已保存的伴读网关自定义域名无效。".into());
    }
    if mode == GatewayMode::Cloud {
        let normalized_control = cloud_connect::normalize_control_url(&cloud_connect::default_control_url())?;
        if normalized_control.is_empty() {
            return Err("未配置云端伴读服务地址。".into());
        }
        config.cloud_control_url = normalized_control;
        config.cloud_invite_code.clear();
        if config.cloud_host_id.trim().is_empty() {
            config.cloud_host_id = uuid::Uuid::new_v4().to_string();
        }
        if !config.origin.is_empty() && normalize_origin(&config.origin).is_err() {
            config.origin.clear();
        }
    }
    if app.asset_resolver().get("index.html".into()).is_none() {
        return Err("伴读页面缺失，请构建前端或重新安装 Subtext。".into());
    }
    // Restoring existing devices does not require a new pairing code.
    let pairing = manual_enable.then(|| Pairing::fresh(app)).transpose()?;
    let cloud_params = if mode == GatewayMode::Cloud {
        let host_secret = cloud_host_secret(app)?;
        Some(CloudConnectParams {
            control_url: config.cloud_control_url.clone(),
            host_id: config.cloud_host_id.clone(),
            host_secret,
            local_port: config.port,
            invite_code: config.cloud_invite_code.clone(),
        })
    } else {
        None
    };

    let bind_addr = match mode {
        GatewayMode::Lan => (Ipv4Addr::UNSPECIFIED, config.port),
        GatewayMode::Cloud | GatewayMode::Custom => (Ipv4Addr::LOCALHOST, config.port),
    };
    let listener = std::net::TcpListener::bind(bind_addr).map_err(|_| {
        if mode == GatewayMode::Lan {
            "无法监听此局域网端口，请检查端口是否被占用或防火墙设置。"
        } else {
            "无法监听此回环端口，请检查端口是否被占用。"
        }
    })?;
    listener.set_nonblocking(true).map_err(|_| PROCESS_ERROR)?;
    let listener = tokio::net::TcpListener::from_std(listener).map_err(|_| PROCESS_ERROR)?;
    let session_key = random()?;
    let mut auth = Auth { pairing, devices, pairing_days, ..Auth::default() };
    auth.prune();
    if manual_enable {
        save_settings(app, &config, &auth.devices, auth.pairing_days)?;
    }
    let initial_origin = match mode {
        GatewayMode::Lan => String::new(),
        GatewayMode::Cloud | GatewayMode::Custom => config.origin.clone(),
    };
    let cloud_status = Arc::new(Mutex::new(CloudRuntimeStatus {
        state: if mode == GatewayMode::Cloud { "connecting".to_owned() } else { "idle".to_owned() },
        message: if mode == GatewayMode::Cloud { "正在启动云端伴读隧道…".to_owned() } else { String::new() },
        origin: initial_origin.clone(),
        ..CloudRuntimeStatus::default()
    }));
    let (shutdown, signal) = watch::channel(false);
    let port = config.port;
    let keep_awake_guard = if keep_awake::SUPPORTED && config.keep_awake {
        KeepAwakeGuard::acquire()
    } else {
        None
    };
    let state = Arc::new(Server {
        app: app.clone(),
        config: Mutex::new(config),
        mode,
        port,
        local_origin: format!("http://127.0.0.1:{port}"),
        active_origin: Mutex::new(initial_origin),
        cloud_status: cloud_status.clone(),
        cloud_params: cloud_params.clone(),
        keep_awake: Mutex::new(keep_awake_guard),
        session_key,
        auth: Mutex::new(auth),
        events: broadcast::channel(128).0,
        recent_results: Mutex::new(VecDeque::new()),
        shutdown: signal.clone(),
        requests: Semaphore::new(24),
        uploads: Semaphore::new(2),
    });

    if let Some(params) = cloud_params {
        let server_for_cb = state.clone();
        cloud_connect::spawn_supervisor(
            app.clone(),
            params,
            cloud_status,
            signal.clone(),
            move |assigned_origin| {
                let Ok(normalized) = normalize_origin(&assigned_origin) else { return; };
                let changed = if let Ok(mut active) = server_for_cb.active_origin.lock() {
                    let diff = *active != normalized;
                    *active = normalized.clone();
                    diff
                } else {
                    false
                };
                if changed {
                    if let Ok(mut auth) = server_for_cb.auth.lock() {
                        // 云端下载/首次建连耗时后，顺延一次性配对码的 5 分钟有效期，避免刚出二维码就快过期
                        if let Some(pairing) = auth.pairing.as_mut() {
                            pairing.expires = Instant::now() + PAIR_AGE;
                        }
                    }
                }
                let updated_cfg = if let Ok(mut cfg) = server_for_cb.config.lock() {
                    if cfg.origin != normalized {
                        cfg.origin = normalized;
                        Some(cfg.clone())
                    } else {
                        None
                    }
                } else {
                    None
                };
                if let Some(cfg) = updated_cfg {
                    if let Ok(auth) = server_for_cb.auth.lock() {
                        let _ = save_settings(&server_for_cb.app, &cfg, &auth.devices, auth.pairing_days);
                    }
                }
            },
        );
    }

    let http = routes(state.clone());
    // Dropping the serve future closes the listener. Open streams also observe shutdown.
    tauri::async_runtime::spawn(async move {
        let mut signal = signal;
        tokio::select! { _ = axum::serve(listener, http) => {}, _ = signal.changed() => {} }
    });
    Ok(Running { state, shutdown })
}

pub(crate) fn restore_on_startup(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let state = app.state::<CompanionGateway>();
        let Ok(mut gateway) = state.0.lock() else { return; };
        let settings = load_settings(&app);
        if settings.config.enabled && gateway.running.is_none() {
            match start_gateway(&app, settings, false) {
                Ok(running) => gateway.running = Some(running),
                Err(error) => gateway.startup_error = Some(format!("伴读网关自动启动失败。{error}")),
            }
        }
    });
}

#[tauri::command]
pub(crate) async fn configure_companion_gateway(
    app: AppHandle,
    enabled: bool,
    mode: Option<GatewayMode>,
    port: u16,
    origin: String,
    cloud_control_url: Option<String>,
    cloud_invite_code: Option<String>,
    pairing_days: Option<u16>,
    keep_awake: Option<bool>,
) -> Result<GatewayStatus, String> {
    if port < 1024 {
        return Err("端口须在 1024–65535 之间。".into());
    }
    let saved = load_settings(&app);
    let mode = mode.unwrap_or_else(|| saved.config.effective_mode());
    let _ = (cloud_control_url, cloud_invite_code);
    let normalized_control = cloud_connect::normalize_control_url(&cloud_connect::default_control_url())?;
    let normalized_origin = match mode {
        GatewayMode::Lan => String::new(),
        GatewayMode::Custom => normalize_origin(&origin)?,
        GatewayMode::Cloud => {
            if saved.config.effective_mode() == GatewayMode::Cloud
                && saved.config.cloud_control_url == normalized_control
            {
                normalize_origin(&saved.config.origin).unwrap_or_default()
            } else {
                String::new()
            }
        }
    };
    let invite_code = String::new();

    let keep_awake = keep_awake.unwrap_or(saved.config.keep_awake);
    let mut config = Config {
        enabled,
        mode: Some(mode),
        port,
        origin: normalized_origin,
        cloud_control_url: normalized_control,
        cloud_invite_code: invite_code,
        cloud_host_id: saved.config.cloud_host_id.clone(),
        keep_awake,
    };
    if mode == GatewayMode::Cloud && config.cloud_host_id.trim().is_empty() {
        config.cloud_host_id = uuid::Uuid::new_v4().to_string();
    }

    let pairing_days = pairing_days.map(PairingDays::try_from).transpose()?;
    // 准备开启云端伴读前先核查云端剩余槽位；若已满（剩余为 0），直接阻止开启与配对。
    if enabled && mode == GatewayMode::Cloud {
        let already_running = app
            .state::<CompanionGateway>()
            .0
            .lock()
            .map_err(|_| PROCESS_ERROR)?
            .running
            .is_some();
        if !already_running {
            let check_url = config.cloud_control_url.clone();
            if let Ok(Ok(cap)) = tauri::async_runtime::spawn_blocking(move || cloud_connect::fetch_capacity(&check_url)).await {
                if cap.remaining_tunnels == 0 {
                    return Err(format!(
                        "当前云端伴读槽位已满（剩余 0 / {}），暂不可开启配对；请稍后刷新重试，或改用局域网直连 / 自定义域名。",
                        cap.max_active_tunnels
                    ));
                }
            }
        }
    }
    let gateway = app.state::<CompanionGateway>();
    let mut release_cloud_params: Option<CloudConnectParams> = None;
    {
        let mut gateway = gateway.0.lock().map_err(|_| PROCESS_ERROR)?;
        if let Some(running) = &gateway.running {
            let server = &running.state;
            let current_cfg = server.config.lock().map_err(|_| PROCESS_ERROR)?.clone();
            let mut auth = server.auth.lock().map_err(|_| PROCESS_ERROR)?;
            let pairing_days = pairing_days.unwrap_or(auth.pairing_days);
            if enabled {
                let same_target = server.mode == mode
                    && server.port == config.port
                    && (mode != GatewayMode::Custom || current_cfg.origin == config.origin)
                    && (mode != GatewayMode::Cloud || current_cfg.cloud_control_url == config.cloud_control_url);
                if !same_target {
                    return Err("请先关闭伴读网关，再切换连接模式或修改端口/地址。".into());
                }
                let keep_awake_changed = current_cfg.keep_awake != config.keep_awake;
                if pairing_days != auth.pairing_days || keep_awake_changed {
                    let mut next_cfg = current_cfg;
                    next_cfg.enabled = true;
                    next_cfg.keep_awake = config.keep_awake;
                    save_settings(&app, &next_cfg, &auth.devices, pairing_days)?;
                    auth.pairing_days = pairing_days;
                    if let Ok(mut live_cfg) = server.config.lock() {
                        live_cfg.keep_awake = config.keep_awake;
                    }
                    if keep_awake_changed && keep_awake::SUPPORTED {
                        if let Ok(mut guard) = server.keep_awake.lock() {
                            if config.keep_awake {
                                if guard.is_none() {
                                    *guard = KeepAwakeGuard::acquire();
                                }
                            } else {
                                guard.take();
                            }
                        }
                    }
                }
            } else {
                release_cloud_params = server.cloud_params.clone();
                let mut stopped_cfg = config.clone();
                if mode == GatewayMode::Cloud {
                    stopped_cfg.origin = current_cfg.origin;
                }
                save_settings(&app, &stopped_cfg, &[], pairing_days)?;
                running.shutdown.send_replace(true);
            }
        } else {
            let pairing_days = pairing_days.unwrap_or(saved.pairing_days);
            if enabled {
                let same_saved = saved.config.enabled
                    && saved.config.effective_mode() == mode
                    && saved.config.port == config.port
                    && saved.config.origin == config.origin;
                let devices = if same_saved { saved.devices } else { Vec::new() };
                gateway.running = Some(start_gateway(&app, Settings { config, devices, pairing_days }, true)?);
            } else {
                save_settings(&app, &config, &[], pairing_days)?;
            }
        }
        if !enabled {
            gateway.running.take();
        }
        gateway.startup_error = None;
    }
    if let Some(params) = release_cloud_params {
        cloud_connect::deactivate_remote_best_effort(params);
    }
    read_status(&app)
}

#[tauri::command]
pub(crate) fn renew_companion_pairing(app: AppHandle, revoke: bool) -> Result<GatewayStatus, String> {
    {
        let gateway = app.state::<CompanionGateway>();
        let gateway = gateway.0.lock().map_err(|_| PROCESS_ERROR)?;
        let server = &gateway.running.as_ref().ok_or("请先启用伴读网关。")?.state;
        if server.mode == GatewayMode::Cloud {
            let has_origin = server.active_origin.lock().map_err(|_| PROCESS_ERROR).map(|o| !o.is_empty())?;
            if !has_origin {
                let is_full = server
                    .cloud_status
                    .lock()
                    .ok()
                    .is_some_and(|s| {
                        s.max_active_tunnels.is_some_and(|max| {
                            max > 0 && s.active_tunnels.unwrap_or(0) >= max
                        }) || s.message.contains("槽位已满")
                    });
                if is_full {
                    return Err("当前云端伴读槽位已满（剩余 0 个），暂不可生成配对码，请稍后刷新重试。".into());
                }
            }
        }
        let current_cfg = server.config.lock().map_err(|_| PROCESS_ERROR)?.clone();
        let mut auth = server.auth.lock().map_err(|_| PROCESS_ERROR)?;
        let pairing = Pairing::fresh(&app)?;
        if revoke {
            save_settings(&app, &current_cfg, &[], auth.pairing_days)?;
            auth.devices.clear();
            auth.sessions.clear();
            auth.tickets.clear();
            // Wake streams immediately, so revoked sessions cannot receive another event.
            let _ = server.events.send(("companion-revoked", Value::Null));
        }
        auth.pairing = Some(pairing);
    }
    read_status(&app)
}

pub(crate) fn shutdown(app: &AppHandle) {
    if let Ok(mut gateway) = app.state::<CompanionGateway>().0.lock() {
        gateway.running.take();
    }
}

pub(crate) fn emit_all<T: Serialize + Clone>(app: &AppHandle, name: &'static str, payload: T) {
    let _ = app.emit(name, payload.clone());
    if let (Some(gateway), Ok(value)) = (app.try_state::<CompanionGateway>(), serde_json::to_value(payload)) {
        if let Ok(gateway) = gateway.0.lock() {
            if let Some(running) = gateway.running.as_ref() {
                if name == "quick-lookup-finished" {
                    if let Ok(mut results) = running.state.recent_results.lock() {
                        if results.len() == 16 { results.pop_front(); }
                        results.push_back((name, value.clone()));
                    }
                }
                let _ = running.state.events.send((name, value));
            }
        }
    }
}

fn routes(state: Arc<Server>) -> Router {
    Router::new()
        .route("/api/auth/pair", post(pair))
        .route("/api/auth/session", post(restore_session))
        .route("/api/rpc", post(rpc::handle))
        .route("/api/events", get(events))
        .route("/api/import/preview", post(upload).layer(DefaultBodyLimit::max(MAX_UPLOAD + 8192)))
        .fallback(get(assets))
        .layer(middleware::from_fn_with_state(state.clone(), request_guard))
        .with_state(state)
}

fn request_origin(server: &Server, headers: &HeaderMap) -> Option<String> {
    // Only trust the configured HTTP Host. Forwarding headers cannot grant access.
    let host = headers.get(header::HOST)?.to_str().ok()?;
    if server.local_origin.strip_prefix("http://")?.eq_ignore_ascii_case(host) {
        return Some(server.local_origin.clone());
    }
    if host.eq_ignore_ascii_case(&format!("localhost:{}", server.port)) {
        return Some(format!("http://localhost:{}", server.port));
    }
    if server.mode == GatewayMode::Lan {
        if let Some(lan_origin) = lan_origin_from_host(host, server.port) {
            return Some(lan_origin);
        }
    }
    let active_origin = server.active_origin.lock().ok()?.clone();
    let matches = active_origin
        .strip_prefix("https://")
        .is_some_and(|allowed| allowed.eq_ignore_ascii_case(host));
    matches.then_some(active_origin)
}

async fn request_guard(HttpState(server): HttpState<Arc<Server>>, request: Request, next: Next) -> Response {
    let Some(origin) = request_origin(&server, request.headers()) else {
        return failure(StatusCode::FORBIDDEN, "伴读地址未在桌面端登记。");
    };
    if *server.shutdown.borrow() {
        return failure(StatusCode::SERVICE_UNAVAILABLE, "伴读网关已关闭。");
    }
    let client_origin = request.headers().get(header::ORIGIN).and_then(|v| v.to_str().ok());
    let origin_required = request.method() == axum::http::Method::POST;
    if (origin_required || request.headers().contains_key(header::ORIGIN)) && client_origin != Some(origin.as_str()) {
        return failure(StatusCode::FORBIDDEN, "请求来源与伴读地址不符。");
    }
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    headers.insert(header::X_CONTENT_TYPE_OPTIONS, "nosniff".parse().unwrap());
    headers.insert(header::REFERRER_POLICY, "no-referrer".parse().unwrap());
    headers.insert(header::CACHE_CONTROL, "no-store".parse().unwrap());
    response
}

fn failure(status: StatusCode, error: impl Into<String>) -> Response {
    (status, Json(json!({ "status": "failure", "error": error.into() }))).into_response()
}

fn success(data: Value) -> Response {
    Json(json!({ "status": "success", "data": data })).into_response()
}

fn unauthorized() -> Response {
    (StatusCode::UNAUTHORIZED, Json(json!({
        "status": "failure",
        "code": "companion_session_required",
        "error": "需要完成伴读配对验证。",
    }))).into_response()
}

#[derive(Deserialize)]
struct PairRequest {
    secret: String,
}

fn session_cookie_name(origin: &str) -> &'static str {
    if origin.starts_with("https://") { AUTH_COOKIE } else { LOCAL_AUTH_COOKIE }
}

fn device_cookie_name(origin: &str) -> &'static str {
    if origin.starts_with("https://") { DEVICE_COOKIE } else { LOCAL_DEVICE_COOKIE }
}

fn format_cookie(name: &str, origin: &str, token: &str) -> String {
    let secure = if origin.starts_with("https://") { " Secure;" } else { "" };
    format!("{name}={token}; Path=/; HttpOnly;{secure} SameSite=Strict")
}

fn cookie_token<'a>(headers: &'a HeaderMap, expected: &str) -> Option<&'a str> {
    headers.get_all(header::COOKIE).iter().filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(';')).filter_map(|pair| pair.trim().split_once('='))
        .find_map(|(name, token)| (name == expected && token.len() == 43).then_some(token))
}

fn session_response(origin: &str, token: &str) -> Response {
    let mut response = success(Value::Null);
    let cookie = format_cookie(session_cookie_name(origin), origin, token);
    response.headers_mut().insert(header::SET_COOKIE, cookie.parse().unwrap());
    response
}

async fn restore_session(HttpState(server): HttpState<Arc<Server>>, headers: HeaderMap) -> Response {
    let Some(origin) = request_origin(&server, &headers) else { return unauthorized(); };
    let Some(device_token) = cookie_token(&headers, device_cookie_name(&origin)) else { return unauthorized(); };
    let Ok(mut auth) = server.auth.lock() else { return failure(StatusCode::INTERNAL_SERVER_ERROR, PROCESS_ERROR); };
    if *server.shutdown.borrow() {
        return failure(StatusCode::SERVICE_UNAVAILABLE, "伴读网关已关闭。");
    }
    match auth.open_session(device_token, &origin, &server.session_key) {
        Some(token) => session_response(&origin, &token),
        None => unauthorized(),
    }
}

async fn pair(HttpState(server): HttpState<Arc<Server>>, headers: HeaderMap, Json(input): Json<PairRequest>) -> Response {
    let Some(origin) = request_origin(&server, &headers) else { return unauthorized(); };
    let current_cfg = match server.config.lock() {
        Ok(cfg) => cfg.clone(),
        Err(_) => return failure(StatusCode::INTERNAL_SERVER_ERROR, PROCESS_ERROR),
    };
    let Ok(mut auth) = server.auth.lock() else { return failure(StatusCode::INTERNAL_SERVER_ERROR, PROCESS_ERROR); };
    if *server.shutdown.borrow() {
        return failure(StatusCode::SERVICE_UNAVAILABLE, "伴读网关已关闭。");
    }
    auth.prune();
    let previous_token = cookie_token(&headers, device_cookie_name(&origin));
    let previous_device = previous_token.and_then(|token| {
        let token_hash = hash(token);
        auth.devices.iter().position(|device| device.token_hash == token_hash && device.origin == origin)
    });
    if auth.devices.len() >= SESSION_LIMIT && previous_device.is_none() {
        return failure(StatusCode::TOO_MANY_REQUESTS, "配对设备已达上限，请在桌面端撤销旧设备。");
    }
    let Some(pairing) = auth.pairing.as_mut().filter(|p| p.expires > Instant::now() && p.remaining_attempts > 0) else {
        return failure(StatusCode::GONE, "配对码已过期或使用，请在桌面重新生成。");
    };
    let secret = input.secret.trim().as_bytes();
    if !bool::from(pairing.code.as_bytes().ct_eq(secret) | pairing.token.as_bytes().ct_eq(secret)) {
        pairing.remaining_attempts -= 1;
        return failure(StatusCode::UNAUTHORIZED, "配对码不正确。");
    }
    let device_token = match random() {
        Ok(bytes) => URL_SAFE_NO_PAD.encode(bytes),
        Err(error) => return failure(StatusCode::INTERNAL_SERVER_ERROR, error),
    };
    let validity = auth.pairing_days.duration();
    let session_expires = Instant::now() + validity;
    let mut devices = auth.devices.clone();
    if let Some(index) = previous_device {
        devices.swap_remove(index);
    }
    devices.push(PairedDevice {
        token_hash: hash(&device_token),
        origin: origin.clone(),
        expires: SystemTime::now() + validity,
    });
    if let Err(error) = save_settings(&server.app, &current_cfg, &devices, auth.pairing_days) {
        return failure(StatusCode::INTERNAL_SERVER_ERROR, error);
    }
    auth.devices = devices;
    let token = session_token(&device_token, &server.session_key);
    auth.remember_session(&token, &origin, session_expires);
    if let Some(previous_token) = previous_token.filter(|_| previous_device.is_some()) {
        let previous_session = hash(&session_token(previous_token, &server.session_key));
        auth.sessions.remove(&previous_session);
        auth.prune();
        let _ = server.events.send(("companion-revoked", Value::Null));
    }
    auth.pairing = None;
    let cookie = format_cookie(device_cookie_name(&origin), &origin, &device_token);
    let cookie = format!("{cookie}; Max-Age={}", validity.as_secs());
    let mut response = session_response(&origin, &token);
    response.headers_mut().append(header::SET_COOKIE, cookie.parse().unwrap());
    response
}

fn session(server: &Server, headers: &HeaderMap) -> Option<(TokenHash, Arc<Session>)> {
    let origin = request_origin(server, headers)?;
    let cookie = cookie_token(headers, session_cookie_name(&origin))?;
    let id = hash(cookie);
    let mut auth = server.auth.lock().ok()?;
    auth.prune();
    let session = auth.sessions.get(&id).filter(|session| session.origin == origin)?.clone();
    Some((id, session))
}

fn issue_ticket(server: &Server, id: TokenHash) -> Result<Value, String> {
    let token = URL_SAFE_NO_PAD.encode(random()?);
    let mut auth = server.auth.lock().map_err(|_| PROCESS_ERROR)?;
    auth.prune();
    if !auth.sessions.contains_key(&id) {
        return Err("伴读设备已解除配对。".into());
    }
    auth.tickets.retain(|_, (owner, _)| owner != &id);
    auth.tickets.insert(hash(&token), (id, Instant::now() + TICKET_AGE));
    Ok(json!({ "ticket": token }))
}

#[derive(Deserialize)]
struct EventQuery {
    ticket: String,
}

async fn events(HttpState(server): HttpState<Arc<Server>>, headers: HeaderMap, Query(query): Query<EventQuery>) -> Response {
    let Some((id, session)) = session(&server, &headers) else { return unauthorized(); };
    {
        let Ok(mut auth) = server.auth.lock() else { return unauthorized(); };
        let ticket = hash(&query.ticket);
        if !auth.tickets.get(&ticket).is_some_and(|(owner, expires)| owner == &id && *expires > Instant::now()) {
            return unauthorized();
        }
        auth.tickets.remove(&ticket);
    }
    let expires = session.expires;
    let receiver = server.events.subscribe();
    let recent = server.recent_results.lock().map(|results| results.clone()).unwrap_or_default();
    let shutdown = server.shutdown.clone();
    let stream = futures_util::stream::unfold((server, receiver, shutdown, recent), move |(server, mut receiver, mut shutdown, mut recent)| async move {
        loop {
            if *shutdown.borrow() || session_expired(&server, &id) {
                return None;
            }
            let (name, data) = if let Some(frame) = recent.pop_front() { frame } else { tokio::select! {
                _ = shutdown.changed() => return None,
                _ = tokio::time::sleep_until(tokio::time::Instant::from_std(expires)) => return None,
                frame = receiver.recv() => match frame {
                    Ok(frame) => frame,
                    Err(broadcast::error::RecvError::Lagged(_)) => ("companion-refresh", Value::Null),
                    Err(broadcast::error::RecvError::Closed) => return None,
                }
            }};
            if session_expired(&server, &id) || *shutdown.borrow() {
                return None;
            }
            if name != "companion-revoked" {
                return Some((Ok::<_, Infallible>(Event::default().event(name).data(data.to_string())), (server, receiver, shutdown, recent)));
            }
        }
    });
    let mut response = Sse::new(stream).keep_alive(KeepAlive::new().interval(Duration::from_secs(15)).text("ping")).into_response();
    response.headers_mut().insert("x-accel-buffering", "no".parse().unwrap());
    response
}

fn session_expired(server: &Server, id: &TokenHash) -> bool {
    !server.auth.lock().ok().is_some_and(|auth| auth.sessions.get(id).is_some_and(|s| s.expires > Instant::now()))
}

fn upload_filename(name: &str) -> Option<&str> {
    let name = name.rsplit(['/', '\\']).next()?;
    let (stem, extension) = name.rsplit_once('.')?;
    if stem.is_empty() || name.len() > 220 || name.chars().any(|c| c.is_control() || ":*?\"<>|".contains(c)) {
        return None;
    }
    matches!(extension.to_ascii_lowercase().as_str(), "txt" | "md" | "markdown" | "epub").then_some(name)
}

async fn upload(HttpState(server): HttpState<Arc<Server>>, headers: HeaderMap, mut parts: Multipart) -> Response {
    let Some((_, session)) = session(&server, &headers) else { return unauthorized(); };
    let Ok(_permit) = server.uploads.try_acquire() else {
        return failure(StatusCode::TOO_MANY_REQUESTS, "正在处理其他导入，请稍后重试。");
    };
    let mut file = match parts.next_field().await {
        Ok(Some(file)) if file.name() == Some("file") => file,
        _ => return failure(StatusCode::BAD_REQUEST, "请选择一个待导入文件。"),
    };
    let Some(name) = file.file_name().and_then(upload_filename) else {
        return failure(StatusCode::BAD_REQUEST, "请选择有效的 TXT、EPUB 或 Markdown 文件。");
    };
    let Ok(directory) = tempfile::Builder::new().prefix("subtext-companion-").tempdir() else {
        return failure(StatusCode::INTERNAL_SERVER_ERROR, "无法创建临时导入目录。");
    };
    let path = directory.path().join(name);
    let Ok(mut output) = tokio::fs::File::create(&path).await else {
        return failure(StatusCode::INTERNAL_SERVER_ERROR, "无法创建临时导入文件。");
    };
    let mut size = 0;
    use tokio::io::AsyncWriteExt;
    loop {
        match tokio::time::timeout(Duration::from_secs(20), file.chunk()).await {
            Ok(Ok(Some(bytes))) => {
                size += bytes.len();
                if size > MAX_UPLOAD {
                    return failure(StatusCode::PAYLOAD_TOO_LARGE, "单文件上限为 256 MiB。");
                }
                if output.write_all(&bytes).await.is_err() {
                    return failure(StatusCode::INTERNAL_SERVER_ERROR, "无法写入临时导入文件。");
                }
            }
            Ok(Ok(None)) => break,
            Ok(Err(error)) => return failure(error.status(), "上传中断或文件超过 256 MiB。"),
            Err(_) => return failure(StatusCode::REQUEST_TIMEOUT, "上传超时，请重试。"),
        }
    }
    drop(file);
    if !matches!(parts.next_field().await, Ok(None)) {
        return failure(StatusCode::BAD_REQUEST, "每次只允许上传一个文件。");
    }
    if output.flush().await.is_err() {
        return failure(StatusCode::INTERNAL_SERVER_ERROR, "无法写入临时导入文件。");
    }
    drop(output);
    let app = server.app.clone();
    match tauri::async_runtime::spawn_blocking(move || crate::imports::preview_upload(&app, &session.imports, directory, &path)).await {
        Ok(Ok(data)) => success(data),
        Ok(Err(error)) => failure(StatusCode::UNPROCESSABLE_ENTITY, error),
        Err(_) => failure(StatusCode::INTERNAL_SERVER_ERROR, PROCESS_ERROR),
    }
}

async fn assets(HttpState(server): HttpState<Arc<Server>>, request: Request) -> Response {
    let path = request.uri().path().trim_start_matches('/');
    let path = if path.is_empty() { "index.html" } else { path };
    let public = matches!(path,
        "index.html" | "app-icon.png" | "manifest.webmanifest" | "companion-sw.js" | "companion-assets.json"
        | "companion-icon-180.png" | "companion-icon-192.png" | "companion-icon-512.png")
        || path.starts_with("assets/") || path.starts_with("fonts/");
    if !public || path.split('/').any(|part| part.is_empty() || part == "." || part == "..")
        || !path.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_./".contains(&b)) {
        return StatusCode::NOT_FOUND.into_response();
    }
    let Some(asset) = server.app.asset_resolver().get(path.into()) else {
        return StatusCode::NOT_FOUND.into_response();
    };
    if path.starts_with("assets/") && asset.mime_type == "text/html" {
        return StatusCode::NOT_FOUND.into_response();
    }
    let mime = match path {
        "manifest.webmanifest" => "application/manifest+json",
        "companion-assets.json" => "application/json",
        "companion-sw.js" => "text/javascript",
        _ => &asset.mime_type,
    };
    ([
        (header::CONTENT_TYPE, mime),
        (axum::http::HeaderName::from_static("x-subtext-companion"), "1"),
        (header::CONTENT_SECURITY_POLICY, "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ], Body::from(asset.bytes)).into_response()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn companion_origin_and_upload_are_restricted() {
        assert_eq!(normalize_origin(" https://Read.Example.com:443/ ").unwrap(), "https://read.example.com");
        for bad in ["http://read.example.com", "https://a.example.com/path", "https://a.example.com@evil.test", "https://a.example.com?x"] {
            assert!(normalize_origin(bad).is_err(), "{bad}");
        }
        assert_eq!(upload_filename("../../书籍.epub"), Some("书籍.epub"));
        assert_eq!(upload_filename("file.exe"), None);
        assert_eq!(upload_filename("file:stream.txt"), None);
        let origin = "https://read.example.com";
        let https_cookie = format_cookie(session_cookie_name(origin), origin, "abc");
        assert!(https_cookie.starts_with("__Host-subtext-companion=abc;") && https_cookie.contains("Secure;"));
        let origin = "http://127.0.0.1:17890";
        let local_cookie = format_cookie(session_cookie_name(origin), origin, "abc");
        assert!(local_cookie.starts_with("subtext-companion-local=abc;") && !local_cookie.contains("Secure;"));
    }

    #[test]
    fn companion_lan_host_guard_rejects_public_ips_and_dns_rebinding() {
        assert_eq!(lan_origin_from_host("192.168.1.25:17890", 17890).as_deref(), Some("http://192.168.1.25:17890"));
        assert_eq!(lan_origin_from_host("10.0.0.8:17890", 17890).as_deref(), Some("http://10.0.0.8:17890"));
        assert_eq!(lan_origin_from_host("172.16.4.9:17890", 17890).as_deref(), Some("http://172.16.4.9:17890"));
        assert_eq!(lan_origin_from_host("100.88.12.5:17890", 17890).as_deref(), Some("http://100.88.12.5:17890"));
        // 错误端口、公网 IP 或任意域名均被拒绝
        assert!(lan_origin_from_host("192.168.1.25:17891", 17890).is_none());
        assert!(lan_origin_from_host("8.8.8.8:17890", 17890).is_none());
        assert!(lan_origin_from_host("evil.example.com:17890", 17890).is_none());
        assert!(lan_origin_from_host("127.0.0.1:17890", 17890).is_none());
    }

    #[test]
    fn companion_legacy_settings_do_not_enable_gateway() {
        let settings: Settings = serde_json::from_value(json!({"port": 17999, "origin": "https://read.example.com"})).unwrap();
        assert!(!settings.config.enabled);
        assert_eq!(settings.config.effective_mode(), GatewayMode::Custom);
        assert_eq!(settings.config.port, 17999);
        assert_eq!(settings.config.origin, "https://read.example.com");
        assert!(settings.devices.is_empty());
        assert_eq!(settings.pairing_days.0, 30);

        let empty_legacy: Settings = serde_json::from_value(json!({"port": 17890})).unwrap();
        assert_eq!(empty_legacy.config.effective_mode(), GatewayMode::Lan);
    }

    #[test]
    fn custom_pairing_days_are_validated_and_persist_as_days() {
        for days in [1, 7, 60, 365] {
            let settings: Settings = serde_json::from_value(json!({"pairing_days": days})).unwrap();
            assert_eq!(settings.pairing_days.duration().as_secs(), days * 24 * 3600);
            assert_eq!(serde_json::to_value(settings).unwrap()["pairing_days"], days);
        }
        for invalid in [json!(0), json!(366), json!(1.5)] {
            assert!(serde_json::from_value::<Settings>(json!({"pairing_days": invalid})).is_err());
        }
    }

    #[test]
    fn trusted_device_can_resume_but_session_token_changes_after_restart() {
        let device_token = URL_SAFE_NO_PAD.encode([3; 32]);
        let origin = "https://read.example.com";
        let device = PairedDevice {
            token_hash: hash(&device_token),
            origin: origin.to_owned(),
            expires: SystemTime::now() + PairingDays(60).duration(),
        };
        let mut auth = Auth { devices: vec![device], ..Auth::default() };
        let before = auth.open_session(&device_token, origin, &[1; 32]).unwrap();
        let saved = Settings {
            config: Config {
                enabled: true,
                mode: Some(GatewayMode::Custom),
                port: DEFAULT_PORT,
                origin: origin.to_owned(),
                ..Config::default()
            },
            devices: auth.devices,
            pairing_days: PairingDays(7),
        };
        let bytes = serde_json::to_string(&saved).unwrap();
        assert!(!bytes.contains(&device_token));
        let restored: Settings = serde_json::from_str(&bytes).unwrap();
        assert!(restored.config.enabled);
        let mut auth = Auth { devices: restored.devices, pairing_days: restored.pairing_days, ..Auth::default() };
        assert!(auth.open_session(&device_token, "http://127.0.0.1:17890", &[2; 32]).is_none());
        let after = auth.open_session(&device_token, origin, &[2; 32]).unwrap();
        assert!(auth.sessions[&hash(&after)].expires - Instant::now() > PairingDays(59).duration());
        assert_ne!(before, after);
        assert!(!auth.sessions.contains_key(&hash(&before)));
        assert_eq!(auth.open_session(&device_token, origin, &[2; 32]).as_deref(), Some(after.as_str()));
        auth.devices[0].expires = SystemTime::now();
        assert!(auth.open_session(&device_token, origin, &[2; 32]).is_none());
    }
}
