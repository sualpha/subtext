//! Request and response handling for direct and router-backed workers.
use super::{spawn_worker, TaskSpec, WorkerHandle, WorkerStdin, WorkerStdout};
use crate::python::{EngineReply, PROCESS_ERROR};
use serde_json::Value;
use std::io::{BufReader, Read, Write};
use tauri::AppHandle;

// The caller retains stdin in its job registry. Dropping it signals cancellation.
pub(crate) fn start_interactive(
    app: &AppHandle,
    script: &'static str,
    spec: TaskSpec<'_>,
    error: &'static str,
) -> Result<(WorkerHandle, WorkerStdin), String> {
    let mut request = serde_json::to_vec(spec.payload).map_err(|_| error)?;
    request.push(b'\n');
    let mut worker = spawn_worker(app, script, spec)?;
    let pipe = worker.write_request(&request, error)?;
    Ok((worker, pipe))
}

pub(crate) fn run_worker(
    app: &AppHandle,
    script: &'static str,
    spec: TaskSpec<'_>,
) -> Result<Value, String> {
    let request = serde_json::to_vec(spec.payload).map_err(|_| PROCESS_ERROR)?;
    let mut worker = spawn_worker(app, script, spec)?;
    drop(worker.write_request(&request, PROCESS_ERROR)?);
    worker.finish()
}

impl WorkerHandle {
    fn write_request(&mut self, request: &[u8], error: &str) -> Result<WorkerStdin, String> {
        if let Some(mut pipe) = self.stdin.take() {
            if pipe.write_all(request).is_ok() {
                return Ok(pipe);
            }
        }
        let _ = self.kill();
        let _ = self.wait();
        Err(error.into())
    }

    pub(crate) fn finish(self) -> Result<Value, String> {
        self.finish_stream(|mut output| {
            let mut bytes = Vec::new();
            output.read_to_end(&mut bytes).map_err(|_| PROCESS_ERROR)?;
            serde_json::from_slice(&bytes).map_err(|_| PROCESS_ERROR.into())
        })
    }

    pub(crate) fn finish_stream(
        mut self,
        read: impl FnOnce(BufReader<WorkerStdout>) -> Result<EngineReply, String>,
    ) -> Result<Value, String> {
        let reply = self
            .stdout
            .take()
            .ok_or_else(|| PROCESS_ERROR.to_owned())
            .and_then(|stdout| read(BufReader::new(stdout)));
        if reply.is_err() {
            let _ = self.kill();
        }
        if !self.wait().map_err(|error| error.to_string())?.success() {
            return Err(PROCESS_ERROR.into());
        }
        reply?.into_result()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::python::{read_progress, resolve_python_executable, BlankLines};
    use crate::task_bridge::WorkerProcess;
    use serde_json::json;
    use std::process::{Command, Stdio};

    fn direct(script: &str) -> WorkerHandle {
        let executable = resolve_python_executable(std::env::var_os("SUBTEXT_PYTHON"), None);
        let mut child = Command::new(executable)
            .args(["-I", "-X", "utf8", "-c", script])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        WorkerHandle {
            stdin: child.stdin.take().map(WorkerStdin::Direct),
            stdout: child.stdout.take().map(WorkerStdout::Direct),
            process: WorkerProcess::Direct(child),
        }
    }

    #[test]
    fn interactive_request_keeps_input_until_cancellation() {
        let mut worker = direct(
            r#"
import json, sys
print(json.dumps({"progress": json.loads(sys.stdin.readline())}), flush=True)
print(json.dumps({"status": "success", "data": sys.stdin.read()}))
"#,
        );
        let pipe = worker
            .write_request("\"到第七回\"\n".as_bytes(), PROCESS_ERROR)
            .unwrap();
        let mut input = Some(pipe);
        let mut progress = Vec::new();
        let result = worker.finish_stream(|output| {
            read_progress(output, BlankLines::Reject, |value| {
                progress.push(value);
                input.take();
            })
        });
        assert_eq!(progress, [json!("到第七回")]);
        assert_eq!(result, Ok(json!("")));
    }

    #[test]
    fn one_shot_rejects_success_from_failed_process() {
        let worker = direct(
            r#"
print('{"status":"success","data":1}')
raise SystemExit(3)
"#,
        );
        assert_eq!(worker.finish(), Err(PROCESS_ERROR.into()));
    }
}
