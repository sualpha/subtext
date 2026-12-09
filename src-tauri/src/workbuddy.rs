use serde::Deserialize;
use std::{
    io::{BufRead, BufReader},
    path::PathBuf,
    process::Child,
    sync::{mpsc, Mutex},
    thread,
    time::Duration,
};
use tauri::{AppHandle, Manager};

const BROKER: &str = concat!(
    include_str!("../../backend/core/engine_settings.py"),
    "\n",
    include_str!("../../backend/core/workbuddy_lite.py"),
    "\nasyncio.run(serve_workbuddy_lite())\n",
);
const START_ERROR: &str = "无法启动本机 WorkBuddy 登录会话，请检查 Python 运行时。";

#[derive(Clone, Deserialize)]
pub(crate) struct Endpoint {
    pub socket_path: PathBuf,
    pub token: String,
}

struct Broker {
    child: Child,
    endpoint: Endpoint,
}

#[derive(Default)]
pub(crate) struct WorkBuddyBroker(Mutex<Option<Broker>>);

impl WorkBuddyBroker {
    pub(crate) fn endpoint(&self) -> Option<Endpoint> {
        let mut broker = self.0.lock().ok()?;
        let running = broker.as_mut()?;
        if matches!(running.child.try_wait(), Ok(None)) {
            Some(running.endpoint.clone())
        } else {
            *broker = None;
            None
        }
    }
}

pub(crate) fn ensure_started(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<WorkBuddyBroker>();
    let mut broker = state.0.lock().map_err(|_| START_ERROR)?;
    if broker.as_mut().is_some_and(|running| matches!(running.child.try_wait(), Ok(None))) {
        return Ok(());
    }
    *broker = None;
    let mut child = super::spawn_python_with_endpoint(app, BROKER, None)?;
    let endpoint = child.stdout.take().and_then(|stdout| {
        let (send, receive) = mpsc::channel();
        thread::spawn(move || {
            let mut line = String::new();
            if BufReader::new(stdout).read_line(&mut line).is_ok() {
                let _ = send.send(serde_json::from_str::<Endpoint>(&line).ok());
            }
        });
        receive.recv_timeout(Duration::from_secs(8)).ok().flatten()
    });
    if let Some(endpoint) = endpoint {
        *broker = Some(Broker { child, endpoint });
        Ok(())
    } else {
        child.stdin.take();
        let _ = child.kill();
        let _ = child.wait();
        Err(START_ERROR.into())
    }
}
