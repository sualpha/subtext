//! JSON framing shared by direct Python processes and routed workers.
use super::PROCESS_ERROR;
use serde::Deserialize;
use serde_json::Value;
use std::io::BufRead;

#[derive(Debug, Deserialize)]
#[serde(tag = "status", rename_all = "lowercase")]
pub(crate) enum EngineReply {
    Success { data: Value },
    Failure { error: String },
}

impl EngineReply {
    pub(crate) fn into_result(self) -> Result<Value, String> {
        match self {
            Self::Success { data } => Ok(data),
            Self::Failure { error } => Err(error),
        }
    }

    pub(crate) fn decode(bytes: &[u8]) -> Result<Value, String> {
        serde_json::from_slice::<Self>(bytes)
            .map_err(|_| PROCESS_ERROR)?
            .into_result()
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum ProgressOutput {
    Progress { progress: Value },
    Reply(EngineReply),
}

pub(crate) enum BlankLines {
    Skip,
    Reject,
}

// Wiki uses strict NDJSON. Reading helpers also accept empty keep-alive lines.
// Research has additional typed events and its own single-reply validation.
pub(crate) fn read_progress(
    reader: impl BufRead,
    blanks: BlankLines,
    mut report: impl FnMut(Value),
) -> Result<EngineReply, String> {
    let mut reply = None;
    for line in reader.lines() {
        let line = line.map_err(|_| PROCESS_ERROR)?;
        if matches!(blanks, BlankLines::Skip) && line.trim().is_empty() {
            continue;
        }
        match serde_json::from_str(&line).map_err(|_| PROCESS_ERROR)? {
            ProgressOutput::Progress { progress } => report(progress),
            ProgressOutput::Reply(result) => reply = Some(result),
        }
    }
    reply.ok_or_else(|| PROCESS_ERROR.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn progress_and_terminal_reply_use_separate_channels() {
        let input =
            "\n{\"progress\":\"雪\"}\r\n{\"progress\":2}\n{\"status\":\"success\",\"data\":[1]}";
        let mut events = Vec::new();
        let reply = read_progress(input.as_bytes(), BlankLines::Skip, |p| events.push(p)).unwrap();
        assert_eq!(events, [json!("雪"), json!(2)]);
        assert_eq!(reply.into_result(), Ok(json!([1])));
        assert!(read_progress(input.as_bytes(), BlankLines::Reject, |_| {}).is_err());
    }

    #[test]
    fn malformed_or_incomplete_output_cannot_become_a_reply() {
        for input in [
            "",
            "{\"progress\":true}",
            "not-json",
            "{\"status\":\"failure\"}",
        ] {
            assert!(read_progress(input.as_bytes(), BlankLines::Skip, |_| {}).is_err());
        }
        let failure = r#"{"status":"failure","error":"已取消"}"#.as_bytes();
        let streamed = read_progress(failure, BlankLines::Reject, |_| {}).unwrap();
        assert_eq!(streamed.into_result(), Err("已取消".into()));
        assert_eq!(EngineReply::decode(failure), Err("已取消".into()));
    }
}
