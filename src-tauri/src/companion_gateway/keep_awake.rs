#[cfg(target_os = "macos")]
use std::process::{Child, Command, Stdio};

pub(crate) const SUPPORTED: bool = cfg!(target_os = "macos");

/// 仅在 macOS 上启用的零权限防空闲休眠守卫（允许屏幕正常熄屏省电）。
/// Drop 时自动终止托管的 caffeinate 进程，避免残留。
pub(crate) struct KeepAwakeGuard {
    #[cfg(target_os = "macos")]
    child: Option<Child>,
}

impl KeepAwakeGuard {
    pub(crate) fn acquire() -> Option<Self> {
        #[cfg(target_os = "macos")]
        {
            let pid = std::process::id().to_string();
            // -i 阻止空闲睡眠，-s 插电时阻止系统睡眠，-w 随本进程退出自动结束；不传 -d 以允许熄屏省电。
            let child = Command::new("/usr/bin/caffeinate")
                .args(["-i", "-s", "-w", &pid])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .ok()?;
            Some(Self { child: Some(child) })
        }
        #[cfg(not(target_os = "macos"))]
        {
            None
        }
    }
}

impl Drop for KeepAwakeGuard {
    fn drop(&mut self) {
        #[cfg(target_os = "macos")]
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keep_awake_guard_is_macos_only_and_drops_cleanly() {
        let guard = KeepAwakeGuard::acquire();
        #[cfg(target_os = "macos")]
        {
            assert!(SUPPORTED);
            assert!(guard.is_some());
        }
        #[cfg(not(target_os = "macos"))]
        {
            assert!(!SUPPORTED);
            assert!(guard.is_none());
        }
        drop(guard);
    }
}
