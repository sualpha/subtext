use super::task_bridge::{spawn_worker, TaskSpec, WorkerStdin};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Write},
    sync::Mutex,
};
use tauri::{AppHandle, Manager, State};

// Research Sessions & Genre-Adaptive Agent Harness IPC bridge (novels route to Knowledge Ledger; non-fiction routes to LLM-Wiki)
const RESEARCH_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_runtime.py"),
    "\n",
    include_str!("../../backend/core/markdown_export.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"),
    "\n",
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    include_str!("../../backend/library/semantic_index.py"),
    "\n",
    include_str!("../../backend/research/hybrid_long_rag.py"),
    "\n",
    include_str!("../../backend/research/harness_context.py"),
    "\n",
    include_str!("../../backend/knowledge/llm_wiki_engine.py"),
    "\n",
    include_str!("../../backend/knowledge/symbolic_rules.py"),
    "\n",
    include_str!("../../backend/knowledge/discern_projection.py"),
    "\n",
    include_str!("../../backend/knowledge/knowledge_store.py"),
    "\n",
    include_str!("../../backend/knowledge/knowledge_projection.py"),
    "\n",
    include_str!("../../backend/research/rlm_runner.py"),
    "\n",
    include_str!("../../backend/research/historical_search.py"),
    "\n",
    include_str!("../../backend/research/research_harness_spec.py"),
    "\n",
    include_str!("../../backend/research/research_harness.py"),
    "\n",
    include_str!("../../backend/research/research_sessions.py"),
);
const STATE_ERROR: &str = "研究任务状态不可用，请重试。";

#[derive(Clone, Deserialize, Serialize)]
pub struct TraceStep {
    pub step_index: u32,
    pub tool: String,
    #[serde(default)]
    pub label: String,
    pub summary: String,
    pub chapter_hint: Option<String>,
    #[serde(default)]
    pub pinned_count: u32,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct StrategyEvent {
    #[serde(default)]
    pub requested_mode: String,
    pub resolved_strategy: String,
    pub strategy_label: String,
    #[serde(default)]
    pub genre: String,
    pub genre_label: String,
    #[serde(default)]
    pub length_tier: String,
    pub reason: String,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct RlmProgressEvent {
    pub completed_chapters: u32,
    pub total_chapters: u32,
    pub matched_chapters: u32,
    pub verified_quotes: u32,
    #[serde(default)]
    pub in_flight: u32,
    #[serde(default)]
    pub discarded_quotes: u32,
    #[serde(default)]
    pub current_chapter: Option<String>,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct UserQuestionEvent {
    pub request_id: String,
    pub question: String,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub options: Vec<String>,
    #[serde(default)] // 首次提问和历史事件采用默认状态。
    pub reminder: bool, // 标记独立查证结束后的提醒。
}

struct Job {
    document_id: String,
    pipe: Option<WorkerStdin>,
    cancelled: bool,
    phase: ResearchPhase,
    strategy: Option<StrategyEvent>,
    rlm_progress: Option<RlmProgressEvent>,
    pending_question: Option<UserQuestionEvent>,
    trace: Vec<TraceStep>,
    outcome: Option<Result<Value, String>>,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum ResearchPhase {
    Exploring,
    WaitingUser,
    Retrieving,
    Generating,
    Reviewing,
    ReviewingRemaining,
    Saving,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum ResearchOutput {
    QuestionClosed { closed_question_id: String }, // 对应请求收尾或原文已澄清时关闭卡片。
    AskUser {
        #[allow(dead_code)]
        kind: String,
        #[serde(flatten)]
        question: UserQuestionEvent,
    },
    StrategyResolved {
        #[allow(dead_code)]
        kind: String,
        #[serde(flatten)]
        strategy: StrategyEvent,
    },
    RlmProgress {
        #[allow(dead_code)]
        kind: String,
        #[serde(flatten)]
        rlm: RlmProgressEvent,
    },
    TraceStep {
        #[allow(dead_code)]
        kind: String,
        #[serde(flatten)]
        step: TraceStep,
    },
    Progress { phase: ResearchPhase },
    Reply(super::EngineReply),
}

#[derive(Default)]
struct Jobs {
    next_id: u64,
    by_id: std::collections::HashMap<u64, Job>,
}

impl Jobs {
    fn reserve(&mut self, document_id: String) -> Result<u64, String> {
        if self.by_id.values().any(|job| job.document_id == document_id && job.outcome.is_none()) {
            return Err("该版本已有文学研究任务正在运行。".into());
        }
        self.next_id += 1;
        let id = self.next_id;
        // Keep recent terminal results for callers still polling after a different book starts.
        self.by_id.retain(|job_id, job| job.outcome.is_none() || id.saturating_sub(*job_id) <= 32);
        self.by_id.insert(id, Job {
            document_id,
            pipe: None,
            cancelled: false,
            phase: ResearchPhase::Exploring,
            strategy: None,
            rlm_progress: None,
            pending_question: None,
            trace: Vec::new(),
            outcome: None,
        });
        Ok(id)
    }
}

#[derive(Default)]
pub struct ResearchJobs(Mutex<Jobs>);

#[derive(Deserialize, Serialize)]
pub struct AttachedRange {
    start_offset: u32,
    end_offset: u32,
}

#[derive(Deserialize, Serialize)]
pub struct SessionCreateInput {
    document_id: String,
    title: Option<String>,
    scope_kind: Option<String>,
    scope_start: Option<u32>,
    scope_end: Option<u32>,
    scope_label: Option<String>,
    depth: Option<String>,
}

#[derive(Deserialize, Serialize)]
pub struct SessionUpdateInput {
    document_id: String,
    session_id: String,
    title: Option<String>,
    scope_kind: Option<String>,
    scope_start: Option<u32>,
    scope_end: Option<u32>,
    scope_label: Option<String>,
    depth: Option<String>,
}

#[derive(Deserialize, Serialize)]
pub struct TurnRunInput {
    resume_task_id: Option<String>,
    document_id: String,
    session_id: String,
    question: String,
    depth: Option<String>,
    scope_kind: Option<String>,
    scope_start: Option<u32>,
    scope_end: Option<u32>,
    scope_label: Option<String>,
    focus_keywords: Option<String>,
    attached_range: Option<AttachedRange>,
    include_external_refs: Option<bool>,
    #[serde(default)]
    enable_web_fact_check: bool,
    mode: Option<String>,
    strategy_mode: Option<String>,
    max_chapter_index: Option<u32>,
    preview_id: Option<String>,
    authorized: bool,
}

#[tauri::command]
pub async fn get_book_profile(
    app: AppHandle,
    document_id: String,
    force: Option<bool>,
) -> Result<Value, String> {
    super::call_python(
        app,
        RESEARCH_ENGINE,
        json!({
            "command": "get_book_profile",
            "document_id": document_id,
            "force": force.unwrap_or(false),
        }),
    )
    .await
}

#[tauri::command]
pub async fn list_research_sessions(app: AppHandle, document_id: String) -> Result<Value, String> {
    super::call_python(
        app,
        RESEARCH_ENGINE,
        json!({ "command": "list_sessions", "document_id": document_id }),
    )
    .await
}

#[tauri::command]
pub async fn create_research_session(
    app: AppHandle,
    input: SessionCreateInput,
) -> Result<Value, String> {
    let mut payload = serde_json::to_value(input).map_err(|_| STATE_ERROR)?;
    payload["command"] = json!("create_session");
    super::call_python(app, RESEARCH_ENGINE, payload).await
}

#[tauri::command]
pub async fn get_research_session(
    app: AppHandle,
    document_id: String,
    session_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        RESEARCH_ENGINE,
        json!({ "command": "get_session", "document_id": document_id, "session_id": session_id }),
    )
    .await
}

#[tauri::command]
pub async fn update_research_session(
    app: AppHandle,
    input: SessionUpdateInput,
) -> Result<Value, String> {
    let mut payload = serde_json::to_value(input).map_err(|_| STATE_ERROR)?;
    payload["command"] = json!("update_session");
    super::call_python(app, RESEARCH_ENGINE, payload).await
}

#[tauri::command]
pub async fn delete_research_session(
    app: AppHandle,
    document_id: String,
    session_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        RESEARCH_ENGINE,
        json!({ "command": "delete_session", "document_id": document_id, "session_id": session_id }),
    )
    .await
}

#[tauri::command]
pub fn start_research_turn(app: AppHandle, request: TurnRunInput) -> Result<u64, String> {
    if !request.authorized {
        return Err("请先预览并确认本次发送的原文范围。".into());
    }
    let document_id = request.document_id.clone();
    let mut payload = serde_json::to_value(request).map_err(|_| STATE_ERROR)?;
    payload["command"] = json!("run_turn");
    payload["stream_progress"] = json!(true);
    let job_id = {
        let state = app.state::<ResearchJobs>();
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        jobs.reserve(document_id)?
    };
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = run_job(&app, job_id, payload);
        let state = app.state::<ResearchJobs>();
        if let Ok(mut jobs) = state.0.lock() {
            if let Some(job) = jobs.by_id.get_mut(&job_id) {
                job.pipe.take();
                job.pending_question = None;
                job.outcome = Some(outcome);
            }
        };
    });
    Ok(job_id)
}

fn read_research_output(
    reader: impl BufRead,
    mut report_phase: impl FnMut(ResearchPhase),
    mut report_trace: impl FnMut(TraceStep),
    mut report_strategy: impl FnMut(StrategyEvent),
    mut report_rlm: impl FnMut(RlmProgressEvent),
    mut report_question: impl FnMut(UserQuestionEvent),
    mut close_question: impl FnMut(String), // 按请求 ID 转发关闭事件。
) -> Result<super::EngineReply, String> {
    let mut reply = None;
    for line in reader.lines() {
        let line = line.map_err(|_| super::PROCESS_ERROR)?;
        if line.trim().is_empty() {
            continue;
        }
        if reply.is_some() {
            return Err("本地文本引擎输出了多余响应，请重试。".into());
        }
        match serde_json::from_str(&line).map_err(|_| "本地文本引擎返回了无法识别的事件流，请重试。")? {
            ResearchOutput::QuestionClosed { closed_question_id } => close_question(closed_question_id), // 关闭指定问题即可。
            ResearchOutput::AskUser { question, .. } => report_question(question),
            ResearchOutput::StrategyResolved { strategy, .. } => report_strategy(strategy),
            ResearchOutput::RlmProgress { rlm, .. } => report_rlm(rlm),
            ResearchOutput::TraceStep { step, .. } => report_trace(step),
            ResearchOutput::Progress { phase } => report_phase(phase),
            ResearchOutput::Reply(result) => reply = Some(result),
        }
    }
    reply.ok_or_else(|| "本地文本引擎提前结束且未返回结果，请重试。".into())
}

#[cfg(test)]
mod output_tests {
    use super::read_research_output;
    use crate::EngineReply;
    use serde_json::json;

    #[test]
    fn reserves_independent_jobs_for_separate_snapshots() {
        let mut jobs = super::Jobs::default();
        let first = jobs.reserve("snapshot-a".into()).unwrap();
        let other = jobs.reserve("snapshot-b".into()).unwrap();
        assert!(jobs.reserve("snapshot-a".into()).is_err());

        let first_job = jobs.by_id.get_mut(&first).unwrap();
        first_job.cancelled = true;
        assert!(!jobs.by_id[&other].cancelled);
        assert!(jobs.reserve("snapshot-a".into()).is_err());

        jobs.by_id.get_mut(&first).unwrap().outcome = Some(Err("cancelled".into()));
        let next = jobs.reserve("snapshot-a".into()).unwrap();
        assert_ne!(next, first);
        assert!(jobs.by_id[&first].outcome.is_some());
        assert!(jobs.by_id[&other].outcome.is_none());
    }

    #[test]
    fn streams_worker_phases_before_the_final_result() {
        let input = concat!(
            "{\"phase\":\"exploring\"}\n",
            "{\"kind\":\"strategy_resolved\",\"requested_mode\":\"auto\",\"resolved_strategy\":\"llm_wiki\",\"strategy_label\":\"LLM-Wiki 概念深挖\",\"genre\":\"philosophy_psychology\",\"genre_label\":\"哲学/心理学/思想专著\",\"length_tier\":\"medium\",\"reason\":\"测试\"}\n",
            "{\"kind\":\"trace_step\",\"step_index\":1,\"tool\":\"search_lexical\",\"label\":\"检索\",\"summary\":\"命中 3 处\",\"chapter_hint\":\"第一回\",\"pinned_count\":0}\n",
            "{\"kind\":\"ask_user\",\"request_id\":\"ask_1\",\"question\":\"你想看哪一本古书？\",\"reason\":\"书中有两本\",\"options\":[\"古卷A\",\"残册B\"]}\n",
            "{\"kind\":\"rlm_progress\",\"completed_chapters\":2,\"total_chapters\":10,\"matched_chapters\":1,\"verified_quotes\":2,\"current_chapter\":\"第二章\"}\n",
            "{\"kind\":\"ask_user\",\"request_id\":\"ask_1\",\"question\":\"你想看哪一本古书？\",\"reminder\":true}\n", // 同一请求可在查证后提醒。
            "{\"phase\":\"waiting_user\"}\n", // 仅收尾阶段进入等待状态。
            "{\"kind\":\"ask_user_closed\",\"closed_question_id\":\"ask_1\"}\n", // 收尾显式关闭同一请求。
            "{\"phase\":\"reviewing\"}\n",
            "{\"phase\":\"saving\"}\n",
            "{\"status\":\"success\",\"data\":{}}\n"
        )
        .as_bytes();
        let mut phases = Vec::new();
        let mut traces = Vec::new();
        let mut strategies = Vec::new();
        let mut rlm_done = Vec::new();
        let mut asks = Vec::new();
        let mut closed = Vec::new(); // 收集被关闭的追问 ID。
        let reply = read_research_output(
            &input[..],
            |phase| phases.push(json!(phase)),
            |step| traces.push(step.tool),
            |st| strategies.push(st.resolved_strategy),
            |rlm| rlm_done.push(rlm.completed_chapters),
            |ask| asks.push((ask.request_id, ask.reminder)), // 区分同一请求的首次追问和提醒。
            |closed_id| closed.push(closed_id), // 接收工作进程发送的关闭事件。
        )
        .unwrap();
        assert_eq!(phases, [json!("exploring"), json!("waiting_user"), json!("reviewing"), json!("saving")]); // 查证后才进入等待阶段。
        assert_eq!(traces, ["search_lexical"]);
        assert_eq!(strategies, ["llm_wiki"]);
        assert_eq!(rlm_done, [2]);
        assert_eq!(asks, [(String::from("ask_1"), false), (String::from("ask_1"), true)]); // 确认提醒沿用同一请求。
        assert_eq!(closed, ["ask_1"]); // 确认关闭事件被正确解析。
        assert!(matches!(reply, EngineReply::Success { .. }));
        assert!(read_research_output(&b"{\"phase\":\"saving\"}\n"[..], |_| {}, |_| {}, |_| {}, |_| {}, |_| {}, |_| {}).is_err()); // 缺少最终结果仍报错。
        let with_blank = b"\n{\"phase\":\"saving\"}\n\n{\"status\":\"success\",\"data\":{}}\n";
        assert!(matches!(
            read_research_output(&with_blank[..], |_| {}, |_| {}, |_| {}, |_| {}, |_| {}, |_| {}).unwrap(), // 空行仍可跳过。
            EngineReply::Success { .. }
        ));
    }
}

fn run_job(app: &AppHandle, job_id: u64, payload: Value) -> Result<Value, String> {
    let mut bytes = serde_json::to_vec(&payload).map_err(|_| STATE_ERROR)?;
    bytes.push(b'\n');
    let state = app.state::<ResearchJobs>();
    let mut child = spawn_worker(
        app, RESEARCH_ENGINE,
        TaskSpec { kind: "research_turn", label: "文学研究", payload: &payload, legacy_job: Some(job_id) },
    )?;
    let write = (|| -> Result<(), String> {
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        let job = jobs.by_id.get_mut(&job_id).ok_or(STATE_ERROR)?;
        if job.cancelled {
            return Err("研究任务已取消。".into());
        }
        let mut pipe = child.stdin.take().ok_or(STATE_ERROR)?;
        pipe.write_all(&bytes).map_err(|_| STATE_ERROR)?;
        pipe.flush().map_err(|_| STATE_ERROR)?;
        job.pipe = Some(pipe);
        Ok(())
    })();
    if let Err(error) = write {
        let _ = child.kill();
        let _ = child.wait();
        return Err(error);
    }
    let reply = child.stdout.take()
        .ok_or_else(|| super::PROCESS_ERROR.into())
        .and_then(|stdout| {
            read_research_output(
                BufReader::new(stdout),
                |phase| {
                    if let Ok(mut jobs) = state.0.lock() {
                        if let Some(job) = jobs.by_id.get_mut(&job_id) {
                            job.phase = phase;
                        }
                    }
                },
                |step| {
                    if let Ok(mut jobs) = state.0.lock() {
                        if let Some(job) = jobs.by_id.get_mut(&job_id) {
                            if job.trace.len() < 80 {
                                job.trace.push(step);
                            }
                        }
                    }
                },
                |strategy| {
                    if let Ok(mut jobs) = state.0.lock() {
                        if let Some(job) = jobs.by_id.get_mut(&job_id) {
                            job.strategy = Some(strategy);
                        }
                    }
                },
                |rlm| {
                    if let Ok(mut jobs) = state.0.lock() {
                        if let Some(job) = jobs.by_id.get_mut(&job_id) {
                            job.rlm_progress = Some(rlm);
                        }
                    }
                },
                |question| {
                    if let Ok(mut jobs) = state.0.lock() {
                        if let Some(job) = jobs.by_id.get_mut(&job_id) {
                            job.pending_question = Some(question);
                        }
                    }
                },
                |closed_id| { // 关闭事件可能在另一个问题之后被处理。
                    if let Ok(mut jobs) = state.0.lock() { // 更新任务状态并交给前端轮询。
                        if let Some(job) = jobs.by_id.get_mut(&job_id) { // 仅访问对应的研究任务。
                            if job.pending_question.as_ref().map(|question| question.request_id.as_str()) == Some(closed_id.as_str()) { // 校验请求身份。
                                job.pending_question = None; // 收起与关闭事件匹配的卡片。
                            }
                        }
                    }
                },
            )
        });
    if let Ok(mut jobs) = state.0.lock() {
        if let Some(job) = jobs.by_id.get_mut(&job_id) {
            job.pipe.take();
        }
    }
    if let Err(err) = reply {
        let _ = child.kill();
        let status = child.wait().map_err(|error| error.to_string())?;
        if !status.success() {
            if let Some(code) = status.code() {
                return Err(format!("本地文本引擎异常退出（代码 {code}），请重试。"));
            }
        }
        return Err(err);
    }
    let status = child.wait().map_err(|error| error.to_string())?;
    if !status.success() {
        return Err(match status.code() {
            Some(code) => format!("本地文本引擎异常退出（代码 {code}），请重试。"),
            None => super::PROCESS_ERROR.into(),
        });
    }
    match reply? {
        super::EngineReply::Success { data } => Ok(data),
        super::EngineReply::Failure { error } => Err(error),
    }
}

#[tauri::command]
pub fn research_turn_status(jobs: State<'_, ResearchJobs>, job_id: u64) -> Result<Value, String> {
    let guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard
        .by_id.get(&job_id)
        .ok_or(STATE_ERROR)?;
    Ok(match &job.outcome {
        None if job.cancelled => json!({
            "state": "cancelling",
            "phase": job.phase,
            "strategy": job.strategy,
            "rlm_progress": job.rlm_progress,
            "pending_question": job.pending_question,
            "trace": job.trace,
        }),
        None => json!({
            "state": "running",
            "phase": job.phase,
            "strategy": job.strategy,
            "rlm_progress": job.rlm_progress,
            "pending_question": job.pending_question,
            "trace": job.trace,
        }),
        Some(Ok(session)) => json!({ "state": "finished", "session": session }),
        Some(Err(_)) if job.cancelled => json!({ "state": "cancelled" }),
        Some(Err(error)) => json!({ "state": "failed", "error": error }),
    })
}

#[tauri::command]
pub fn reply_research_question(
    jobs: State<'_, ResearchJobs>,
    job_id: u64,
    request_id: String,
    answer: String,
) -> Result<(), String> {
    let mut guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard
        .by_id.get_mut(&job_id)
        .ok_or(STATE_ERROR)?;
    if job.outcome.is_some() || job.cancelled {
        return Err("研究任务已结束。".into());
    }
    if job.pending_question.as_ref().map(|question| question.request_id.as_str()) != Some(request_id.as_str()) {
        return Err("这条追问已结束，研究正在继续。".into());
    }
    let pipe = job.pipe.as_mut().ok_or("研究交互通道暂不可用。")?;
    let mut line = serde_json::to_vec(&json!({
        "kind": "user_reply",
        "request_id": request_id,
        "answer": answer,
    }))
    .map_err(|_| STATE_ERROR)?;
    line.push(b'\n');
    pipe.write_all(&line).map_err(|_| "无法向研究任务发送回复。")?;
    pipe.flush().map_err(|_| "无法刷新研究交互通道。")?;
    job.pending_question = None;
    if matches!(job.phase, ResearchPhase::WaitingUser) { // 初查阶段保持后端报告的真实进度。
        job.phase = ResearchPhase::Exploring; // 用户回复后可继续研究。
    }
    Ok(())
}

#[tauri::command]
pub fn steer_research_turn(
    jobs: State<'_, ResearchJobs>,
    job_id: u64,
    message: String,
) -> Result<(), String> {
    let trimmed = message.trim();
    if trimmed.is_empty() {
        return Ok(());
    }
    let mut guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard
        .by_id.get_mut(&job_id)
        .ok_or(STATE_ERROR)?;
    if job.outcome.is_some() || job.cancelled {
        return Err("研究任务已结束。".into());
    }
    let pipe = job.pipe.as_mut().ok_or("研究交互通道暂不可用。")?;
    let mut line = serde_json::to_vec(&json!({
        "kind": "steer",
        "message": trimmed,
    }))
    .map_err(|_| STATE_ERROR)?;
    line.push(b'\n');
    pipe.write_all(&line).map_err(|_| "无法向研究任务发送补充线索。")?;
    pipe.flush().map_err(|_| "无法刷新研究交互通道。")?;
    Ok(())
}

#[tauri::command]
pub fn cancel_research_turn(jobs: State<'_, ResearchJobs>, job_id: u64) -> Result<(), String> {
    let mut guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard
        .by_id.get_mut(&job_id)
        .ok_or(STATE_ERROR)?;
    if job.outcome.is_none() {
        job.cancelled = true;
        job.pipe.take();
    }
    Ok(())
}

#[tauri::command]
pub async fn save_research_turn_feedback(
    app: AppHandle,
    document_id: String,
    turn_id: String,
    verdict: String,
    category: Option<String>,
    note: Option<String>,
) -> Result<Value, String> {
    super::call_python(
        app,
        RESEARCH_ENGINE,
        json!({
            "command": "save_feedback",
            "document_id": document_id,
            "turn_id": turn_id,
            "verdict": verdict,
            "category": category.unwrap_or_default(),
            "note": note.unwrap_or_default(),
        }),
    )
    .await
}

#[tauri::command]
pub async fn export_research_session(
    app: AppHandle,
    document_id: String,
    session_id: String,
) -> Result<Option<Value>, String> {
    super::export_markdown(
        app,
        "导出研究会话",
        "研究会话",
        &session_id,
        RESEARCH_ENGINE,
        json!({
            "command": "export_session",
            "document_id": document_id,
            "session_id": session_id,
        }),
    )
    .await
}
