//! The Tauri v2 desktop shell (Phase 7 + Phase 8 process-tree safety).
//!
//! The shell owns the FastAPI backend as a child process:
//!
//! * it picks a free localhost port (or falls back to 8000),
//! * it spawns `backend/main.py` with the configured Python interpreter,
//! * on Windows, it attaches the backend child process to a Win32 Job Object
//!   (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) so the entire process tree dies
//!   if the shell exits or crashes,
//! * it polls `/api/health` until the backend answers,
//! * it exposes the `get_backend_url` command, so the frontend can find the
//!   backend it was actually given (the port is dynamic, so it cannot be a
//!   build-time constant),
//! * and it kills the backend process tree cleanly on `ExitRequested` / `Exit`.

use std::collections::HashSet;
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpListener};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::sleep;
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{Manager, RunEvent, State};

#[cfg(windows)]
mod win_job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    type HANDLE = *mut c_void;
    type BOOL = i32;

    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;
    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: i32 = 9;

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    #[derive(Default)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[repr(C)]
    #[derive(Default)]
    struct ThreadEntry {
        size: u32,
        usage: u32,
        thread_id: u32,
        process_id: u32,
        base_priority: i32,
        priority_delta: i32,
        flags: u32,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(lp_job_attributes: *mut c_void, lp_name: *const u16) -> HANDLE;
        fn SetInformationJobObject(
            h_job: HANDLE,
            job_object_information_class: i32,
            lp_job_object_information: *const c_void,
            cb_job_object_information_length: u32,
        ) -> BOOL;
        fn AssignProcessToJobObject(h_job: HANDLE, h_process: HANDLE) -> BOOL;
        fn TerminateJobObject(h_job: HANDLE, u_exit_code: u32) -> BOOL;
        fn CloseHandle(h_object: HANDLE) -> BOOL;
        fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> HANDLE;
        fn Thread32First(snapshot: HANDLE, entry: *mut ThreadEntry) -> BOOL;
        fn Thread32Next(snapshot: HANDLE, entry: *mut ThreadEntry) -> BOOL;
        fn OpenThread(access: u32, inherit: BOOL, id: u32) -> HANDLE;
        fn ResumeThread(thread: HANDLE) -> u32;
    }

    // std::process closes the primary thread handle. A CREATE_SUSPENDED
    // process has one thread, which we reopen only after job assignment.
    pub fn resume_child(child: &Child) -> Result<(), String> {
        const SNAP_THREADS: u32 = 4;
        const SUSPEND_RESUME: u32 = 2;
        let mut entry = ThreadEntry {
            size: std::mem::size_of::<ThreadEntry>() as u32,
            ..Default::default()
        };
        unsafe {
            let snapshot = CreateToolhelp32Snapshot(SNAP_THREADS, 0);
            if snapshot as isize == -1 {
                return Err(std::io::Error::last_os_error().to_string());
            }
            let mut found = Thread32First(snapshot, &mut entry);
            while found != 0 && entry.process_id != child.id() {
                found = Thread32Next(snapshot, &mut entry);
            }
            CloseHandle(snapshot);
            if found != 0 {
                let thread = OpenThread(SUSPEND_RESUME, 0, entry.thread_id);
                if !thread.is_null() {
                    let resumed = ResumeThread(thread);
                    CloseHandle(thread);
                    if resumed == 1 {
                        return Ok(());
                    }
                }
            }
        }
        Err("Could not resume the supervised backend".into())
    }

    /// Win32 Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`.
    pub struct JobObject {
        handle: HANDLE,
    }

    // SAFETY: Win32 kernel handles can be transferred across threads while guarded by a Mutex.
    unsafe impl Send for JobObject {}

    impl JobObject {
        pub fn new_kill_on_close() -> Result<Self, String> {
            let handle = unsafe { CreateJobObjectW(std::ptr::null_mut(), std::ptr::null()) };
            if handle.is_null() {
                return Err("CreateJobObjectW returned NULL".to_string());
            }
            let mut info = JobObjectExtendedLimitInformation::default();
            info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = unsafe {
                SetInformationJobObject(
                    handle,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    (&info as *const JobObjectExtendedLimitInformation).cast::<c_void>(),
                    std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
                )
            };
            if ok == 0 {
                unsafe {
                    CloseHandle(handle);
                }
                return Err("SetInformationJobObject failed".to_string());
            }
            Ok(Self { handle })
        }

        pub fn assign_child(&self, child: &Child) -> Result<(), String> {
            if self.handle.is_null() {
                return Err("JobObject handle is closed".to_string());
            }
            let process_handle = child.as_raw_handle() as HANDLE;
            let ok = unsafe { AssignProcessToJobObject(self.handle, process_handle) };
            if ok == 0 {
                return Err("AssignProcessToJobObject failed".to_string());
            }
            Ok(())
        }

        pub fn terminate_and_close(&mut self) {
            if !self.handle.is_null() {
                unsafe {
                    TerminateJobObject(self.handle, 1);
                    CloseHandle(self.handle);
                }
                self.handle = std::ptr::null_mut();
            }
        }
    }

    impl Drop for JobObject {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                unsafe {
                    CloseHandle(self.handle);
                }
                self.handle = std::ptr::null_mut();
            }
        }
    }
}

/// Owned backend child process + optional Windows Job Object.
pub struct BackendProcess {
    pub child: Child,
    #[cfg(windows)]
    job: Option<win_job::JobObject>,
}

impl BackendProcess {
    fn start(command: &mut Command) -> Result<Self, String> {
        #[cfg(windows)]
        let job = {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            const CREATE_SUSPENDED: u32 = 4;
            command.creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
            win_job::JobObject::new_kill_on_close()?
        };
        let mut child = command.spawn().map_err(|error| error.to_string())?;
        #[cfg(windows)]
        if let Err(error) = job.assign_child(&child).and_then(|_| win_job::resume_child(&child)) {
            let _ = child.kill();
            let _ = child.wait();
            return Err(error);
        }
        Ok(Self {
            child,
            #[cfg(windows)]
            job: Some(job),
        })
    }

    fn shutdown(&mut self) {
        #[cfg(windows)]
        if let Some(mut job) = self.job.take() {
            job.terminate_and_close();
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[derive(Default)]
struct BackendStatusState {
    url: Option<String>,
    port: Option<u16>,
    ready: bool,
    error: Option<String>,
}

#[derive(Default)]
struct BackendInner {
    status: Mutex<BackendStatusState>,
    process: Mutex<Option<BackendProcess>>,
    exiting: AtomicBool,
}

/// The state shared between the Tauri commands, worker thread, and exit handler.
#[derive(Clone, Default)]
pub struct BackendState {
    inner: Arc<BackendInner>,
}

impl BackendState {
    fn set_starting(&self, port: u16) {
        if let Ok(mut guard) = self.inner.status.lock() {
            guard.port = Some(port);
            guard.url = Some(format!("http://127.0.0.1:{port}"));
            guard.ready = false;
            guard.error = None;
        }
    }

    fn set_ready(&self, port: u16) {
        if let Ok(mut guard) = self.inner.status.lock() {
            guard.port = Some(port);
            guard.url = Some(format!("http://127.0.0.1:{port}"));
            guard.ready = true;
            guard.error = None;
        }
    }

    fn set_error(&self, message: String) {
        if let Ok(mut guard) = self.inner.status.lock() {
            guard.ready = false;
            guard.error = Some(message);
        }
    }

    fn is_exiting(&self) -> bool {
        self.inner.exiting.load(Ordering::SeqCst)
    }

    fn store_process(&self, mut process: BackendProcess) -> bool {
        if self.is_exiting() {
            process.shutdown();
            return false;
        }
        if let Ok(mut guard) = self.inner.process.lock() {
            if self.is_exiting() {
                drop(guard);
                process.shutdown();
                return false;
            }
            *guard = Some(process);
            return true;
        }
        process.shutdown();
        false
    }

    fn take_and_shutdown_process(&self) {
        if let Ok(mut guard) = self.inner.process.lock() {
            if let Some(mut process) = guard.take() {
                process.shutdown();
            }
        }
    }

    fn check_process_exited(&self) -> Option<String> {
        let mut guard = self.inner.process.lock().ok()?;
        let process = guard.as_mut()?;
        match process.child.try_wait() {
            Ok(Some(exit_status)) => {
                let mut finished = guard.take();
                drop(guard);
                if let Some(ref mut proc) = finished {
                    proc.shutdown();
                }
                Some(exit_status.to_string())
            }
            _ => None,
        }
    }
}

/// The payload of the `get_backend_url` command.
#[derive(Debug, Serialize)]
pub struct BackendUrl {
    /// The base URL of the backend, e.g. `http://127.0.0.1:8123`.
    pub url: String,
    /// The port the backend listens on.
    pub port: u16,
}

/// The payload of the `get_backend_status` command.
#[derive(Debug, Serialize)]
pub struct BackendStatus {
    /// The base URL of the backend once port selection finishes.
    pub url: String,
    /// The port the backend listens on.
    pub port: u16,
    /// Whether `/api/health` has answered HTTP 200.
    pub ready: bool,
    /// Non-empty when spawning or booting the backend failed.
    pub error: Option<String>,
}

fn has_backend_entry(dir: &Path) -> bool {
    dir.join("backend").join("main.py").exists()
}

/// Locate the application root containing `backend/main.py` without baking in
/// developer-specific paths for installed users.
fn repo_root() -> PathBuf {
    if let Ok(path) = std::env::var("LOCAL_AGENT_ROOT") {
        let candidate = PathBuf::from(path.trim());
        if !path.trim().is_empty() && has_backend_entry(&candidate) {
            return candidate;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors().skip(1) {
            if has_backend_entry(ancestor) {
                return ancestor.to_path_buf();
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        for ancestor in cwd.ancestors() {
            if has_backend_entry(ancestor) {
                return ancestor.to_path_buf();
            }
        }
    }
    if let Some(parent) = Path::new(env!("CARGO_MANIFEST_DIR")).parent() {
        if has_backend_entry(parent) {
            return parent.to_path_buf();
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn parse_dotenv_var(contents: &str, key: &str) -> Option<String> {
    for raw_line in contents.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let line = line.strip_prefix("export ").map(str::trim).unwrap_or(line);
        let Some((lhs, rhs)) = line.split_once('=') else {
            continue;
        };
        if lhs.trim() != key {
            continue;
        }
        let mut value = rhs.trim();
        if value.len() >= 2
            && ((value.starts_with('"') && value.ends_with('"'))
                || (value.starts_with('\'') && value.ends_with('\'')))
        {
            value = &value[1..value.len() - 1];
        }
        let cleaned = value.trim();
        if !cleaned.is_empty() {
            return Some(cleaned.to_string());
        }
    }
    None
}

fn read_dotenv_var(root: &Path, key: &str) -> Option<String> {
    let dotenv_path = root.join(".env");
    let contents = fs::read_to_string(dotenv_path).ok()?;
    parse_dotenv_var(&contents, key)
}

fn non_empty_env_or_dotenv<F>(root: &Path, key: &str, env_lookup: &F) -> Option<String>
where
    F: Fn(&str) -> Option<String>,
{
    if let Some(value) = env_lookup(key) {
        let trimmed = value.trim();
        if !trimmed.is_empty() {
            return Some(trimmed.to_string());
        }
    }
    read_dotenv_var(root, key)
}

fn venv_python(env_dir: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let scripts = env_dir.join("Scripts").join("python.exe");
        if scripts.exists() {
            return scripts;
        }
        // Conda environments on Windows sometimes place python.exe directly in the prefix.
        let direct = env_dir.join("python.exe");
        if direct.exists() {
            return direct;
        }
        scripts
    }
    #[cfg(not(windows))]
    {
        env_dir.join("bin").join("python")
    }
}

fn is_windowsapps_stub(path: &str) -> bool {
    path.to_ascii_lowercase().contains("\\microsoft\\windowsapps\\")
}

// Only the trusted backend needs application settings. Discovery probes and
// unrelated child tools must not inherit credentials or Python import paths.
fn child_command(executable: &str, backend: bool) -> Command {
    const OS_KEYS: &[&str] = &[
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
        "USERNAME", "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
        "HOME", "LANG", "LC_ALL", "CUDA_PATH", "CUDA_VISIBLE_DEVICES",
    ];
    const SETTINGS: &[&str] = &[
        "AGENT_HOST", "AGENT_PORT", "AGENT_DB_PATH",
        "AGENT_MODELS_CONFIG", "AGENT_MCP_CONFIG", "AGENT_DEFAULT_PROFILE",
        "AGENT_MAX_STEPS", "LLAMA_SERVER_PATH", "LOCAL_GGUF_PATH",
        "LLAMA_HOST", "LLAMA_PORT", "DSH_API_BASE_URL",
        "DSH_API_KEY", "DSH_MODEL", "OLLAMA_API_URL",
        "OLLAMA_API_KEY", "OLLAMA_MODEL", "OFM_API_URL",
        "OFM_API_KEY", "OFM_DEEPSEEK_MODEL", "OFM_HY4_MODEL",
        "OFM_BIG_PICKLE_MODEL", "NVIDIA_NIM_API_URL", "NVIDIA_NIM_API_KEY",
        "NVIDIA_NIM_MODEL", "GEMINI_API_KEY", "GEMINI_MODEL",
        "AGENT_CB_THRESHOLD", "AGENT_CB_COOLDOWN", "AGENT_DESKTOP_ENABLED",
        "AGENT_DESKTOP_PORT", "DESKTOP_DRY_RUN", "AGENT_BACKGROUND_VRAM_THRESHOLD_MB",
        "AGENT_DISCORD_ENABLED", "RESEARCH_AGENT_PATH", "RESEARCH_AGENT_PYTHON",
        "DISCORD_BOT_TOKEN", "ALLOWED_DISCORD_USER_ID", "ALLOWED_DISCORD_GUILD_ID",
        "DISCORD_REPORTS_CHANNEL_ID", "DISCORD_APPROVALS_CHANNEL_ID", "LOCAL_MOE_GGUF_PATH",
        "LOCAL_GLM_GGUF_PATH", "OPENROUTER_API_KEY", "EXA_API_KEY",
        "TAVILY_API_KEY",
    ];
    let mut command = Command::new(executable);
    command.env_clear();
    for key in OS_KEYS.iter().chain(if backend { SETTINGS } else { &[] }.iter()) {
        if let Some(value) = std::env::var_os(key) {
            command.env(key, value);
        }
    }
    command
}

fn probe(executable: &str, args: &[&str]) -> Result<std::process::Output, String> {
    let mut command = child_command(executable, false);
    command.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
    let process = BackendProcess::start(&mut command)?;
    process.child.wait_with_output().map_err(|error| error.to_string())
}

fn python_has_backend_deps(python: &str) -> bool {
    matches!(
        probe(python, &["-I", "-c", "import fastapi, uvicorn, aiosqlite"]),
        Ok(out) if out.status.success()
    )
}

fn discover_path_pythons() -> Vec<String> {
    let mut found = Vec::new();
    let mut seen = HashSet::new();

    let mut push_unique = |candidate: String| {
        let trimmed = candidate.trim().to_string();
        if trimmed.is_empty() || is_windowsapps_stub(&trimmed) {
            return;
        }
        let key = trimmed.to_ascii_lowercase();
        if seen.insert(key) {
            found.push(trimmed);
        }
    };

    #[cfg(windows)]
    {
        for exe_name in ["python", "python3"] {
            if let Ok(out) = probe("where.exe", &[exe_name]) {
                if out.status.success() {
                    for line in String::from_utf8_lossy(&out.stdout).lines() {
                        push_unique(line.to_string());
                    }
                }
            }
        }
        if let Ok(out) = probe("py", &["-3", "-I", "-c", "import sys; print(sys.executable)"]) {
            if out.status.success() {
                for line in String::from_utf8_lossy(&out.stdout).lines() {
                    push_unique(line.to_string());
                }
            }
        }
    }

    #[cfg(not(windows))]
    {
        for exe_name in ["python3", "python"] {
            if let Ok(out) = probe("which", &[exe_name]) {
                if out.status.success() {
                    for line in String::from_utf8_lossy(&out.stdout).lines() {
                        push_unique(line.to_string());
                    }
                }
            }
        }
    }

    found
}

/// Resolve the Python interpreter that runs the backend without hardcoded developer paths.
///
/// Priority:
/// 1. `LOCAL_AGENT_PYTHON` (process env or `<root>/.env`)
/// 2. `<root>/.venv` or `<root>/venv`
/// 3. `VIRTUAL_ENV` / `CONDA_PREFIX` (process env or `<root>/.env`)
/// 4. Any Python found on `PATH` (or `py -3` on Windows) that has `fastapi`, `uvicorn`, and `aiosqlite`
fn python_interpreter(root: &Path) -> Result<String, String> {
    python_interpreter_with(root, |key| std::env::var(key).ok())
}

fn python_interpreter_with<F>(root: &Path, env_lookup: F) -> Result<String, String>
where
    F: Fn(&str) -> Option<String>,
{
    if let Some(explicit) = non_empty_env_or_dotenv(root, "LOCAL_AGENT_PYTHON", &env_lookup) {
        let candidate = Path::new(&explicit);
        let looks_like_path = explicit.contains('/') || explicit.contains('\\');
        if looks_like_path && !candidate.exists() {
            return Err(format!(
                "LOCAL_AGENT_PYTHON points to a missing file: {explicit}"
            ));
        }
        return Ok(explicit);
    }

    for venv_name in [".venv", "venv"] {
        let candidate = venv_python(&root.join(venv_name));
        if candidate.exists() {
            return Ok(candidate.to_string_lossy().into_owned());
        }
    }

    for env_key in ["VIRTUAL_ENV", "CONDA_PREFIX"] {
        if let Some(prefix) = non_empty_env_or_dotenv(root, env_key, &env_lookup) {
            let candidate = venv_python(Path::new(&prefix));
            if candidate.exists() {
                let path_str = candidate.to_string_lossy().into_owned();
                if python_has_backend_deps(&path_str) {
                    return Ok(path_str);
                }
            }
        }
    }

    let path_candidates = discover_path_pythons();
    for candidate in &path_candidates {
        if python_has_backend_deps(candidate) {
            return Ok(candidate.clone());
        }
    }

    let probed = if path_candidates.is_empty() {
        "none found on PATH".to_string()
    } else {
        path_candidates.join(", ")
    };
    Err(format!(
        "No Python interpreter with backend dependencies (fastapi, uvicorn, aiosqlite) was found (checked .venv, venv, VIRTUAL_ENV, CONDA_PREFIX, PATH: {probed}). Create .venv in {} and run `pip install -r requirements.txt`, or set LOCAL_AGENT_PYTHON in .env.",
        root.display()
    ))
}

/// Pick a free localhost port, preferring 8000.
///
/// Port 8000 is tried first because it is the port the browser dev mode
/// uses; when it is taken, an ephemeral port is handed out by the OS.
fn pick_port() -> u16 {
    let preferred: u16 = std::env::var("LOCAL_AGENT_PORT")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(8000);
    if let Ok(listener) = TcpListener::bind(SocketAddr::from((Ipv4Addr::LOCALHOST, preferred))) {
        drop(listener);
        return preferred;
    }
    TcpListener::bind(SocketAddr::from((Ipv4Addr::LOCALHOST, 0)))
        .ok()
        .and_then(|listener| listener.local_addr().ok())
        .map(|addr| addr.port())
        .unwrap_or(preferred)
}

/// Poll `/api/health` over localhost TCP until the backend returns HTTP 200.
fn backend_is_healthy(port: u16) -> bool {
    use std::io::{Read, Write};
    use std::net::TcpStream;

    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let timeout = Duration::from_millis(500);
    let Ok(mut stream) = TcpStream::connect_timeout(&address, timeout) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    let request = format!(
        "GET /api/health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 256];
    let Ok(n) = stream.read(&mut buf) else {
        return false;
    };
    let head = String::from_utf8_lossy(&buf[..n]);
    head.starts_with("HTTP/1.") && head.contains(" 200 ")
}

fn open_backend_log(root: &Path) -> Option<File> {
    let logs_dir = root.join("data").join("logs");
    fs::create_dir_all(&logs_dir).ok()?;
    let log_path = logs_dir.join("backend-desktop.log");
    OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .ok()
}

fn format_stderr_tail(tail: &str) -> String {
    let trimmed = tail.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    let lines: Vec<&str> = trimmed.lines().rev().take(8).collect();
    let ordered: Vec<&str> = lines.into_iter().rev().collect();
    ordered.join(" | ")
}

/// Spawn the backend, attach it to a Windows Job Object, and drain stderr cleanly.
fn spawn_backend(
    root: &Path,
    port: u16,
) -> Result<(BackendProcess, String, Arc<Mutex<String>>, Option<std::thread::JoinHandle<()>>), String> {
    let script = root.join("backend").join("main.py");
    if !script.exists() {
        return Err(format!("The backend script is missing: {}", script.display()));
    }

    let interpreter = python_interpreter(root)?;
    let log_file = open_backend_log(root);
    let stdout_cfg = log_file
        .as_ref()
        .and_then(|file| file.try_clone().ok())
        .map(Stdio::from)
        .unwrap_or_else(Stdio::null);

    let mut command = child_command(&interpreter, true);
    command
        .args(["-m", "backend.main"])
        .current_dir(root)
        .env("AGENT_HOST", "127.0.0.1")
        .env("AGENT_PORT", port.to_string())
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(stdout_cfg)
        .stderr(Stdio::piped());

    let mut process = BackendProcess::start(&mut command)
        .map_err(|error| format!("Could not start the backend with {interpreter:?}: {error}"))?;

    let stderr_tail = Arc::new(Mutex::new(String::new()));
    let stderr_handle = process.child.stderr.take().map(|stderr_pipe| {
        let tail_ref = Arc::clone(&stderr_tail);
        let mut file_sink = log_file;
        std::thread::spawn(move || {
            let mut reader = BufReader::new(stderr_pipe);
            let mut line = String::new();
            loop {
                line.clear();
                match reader.read_line(&mut line) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {
                        if let Some(ref mut file) = file_sink {
                            let _ = file.write_all(line.as_bytes());
                            let _ = file.flush();
                        }
                        if let Ok(mut buf) = tail_ref.lock() {
                            buf.push_str(&line);
                            if buf.len() > 4096 {
                                let drain_to = buf.len() - 4096;
                                // Advance to a valid UTF-8 char boundary.
                                let safe_idx = buf
                                    .char_indices()
                                    .map(|(i, _)| i)
                                    .find(|&i| i >= drain_to)
                                    .unwrap_or(buf.len());
                                buf.drain(..safe_idx);
                            }
                        }
                    }
                }
            }
        })
    });

    Ok((process, interpreter, stderr_tail, stderr_handle))
}

/// Wait for the backend to become healthy, failing fast if the child exits early.
fn wait_for_backend(
    state: &BackendState,
    port: u16,
    interpreter: &str,
    stderr_tail: &Arc<Mutex<String>>,
    timeout: Duration,
) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if state.is_exiting() {
            return Err("Application is shutting down.".to_string());
        }
        if backend_is_healthy(port) {
            return Ok(());
        }
        if let Some(exit_status) = state.check_process_exited() {
            // Brief yield so the stderr reader flushes final lines after process exit.
            sleep(Duration::from_millis(80));
            let tail = stderr_tail
                .lock()
                .map(|buf| format_stderr_tail(&buf))
                .unwrap_or_default();
            return Err(if tail.is_empty() {
                format!("Backend exited ({exit_status}) using {interpreter}.")
            } else {
                format!("Backend exited ({exit_status}) using {interpreter}: {tail}")
            });
        }
        sleep(Duration::from_millis(200));
    }
    let tail = stderr_tail
        .lock()
        .map(|buf| format_stderr_tail(&buf))
        .unwrap_or_default();
    Err(if tail.is_empty() {
        format!("The backend did not become healthy on port {port} within {}s.", timeout.as_secs())
    } else {
        format!("The backend did not become healthy on port {port}: {tail}")
    })
}

fn start_backend_worker(state: BackendState, root: PathBuf, port: u16) {
    if state.is_exiting() {
        return;
    }
    let (process, interpreter, stderr_tail, _stderr_thread) = match spawn_backend(&root, port) {
        Ok(spawned) => spawned,
        Err(error) => {
            state.set_error(error);
            return;
        }
    };
    if !state.store_process(process) {
        return;
    }
    match wait_for_backend(&state, port, &interpreter, &stderr_tail, Duration::from_secs(60)) {
        Ok(()) => state.set_ready(port),
        Err(error) => {
            state.take_and_shutdown_process();
            state.set_error(error);
        }
    }
}

/// Shut down the backend process tree (idempotent).
fn shutdown_backend(app_handle: &tauri::AppHandle) {
    if let Some(state) = app_handle.try_state::<BackendState>() {
        state.inner.exiting.store(true, Ordering::SeqCst);
        state.take_and_shutdown_process();
    }
}

/// Return the backend URL to the frontend (non-blocking).
#[tauri::command]
fn get_backend_url(state: State<'_, BackendState>) -> BackendUrl {
    let guard = state.inner.status.lock().ok();
    let port = guard.as_ref().and_then(|s| s.port).unwrap_or(8000);
    let url = guard
        .as_ref()
        .and_then(|s| s.url.clone())
        .unwrap_or_else(|| format!("http://127.0.0.1:{port}"));
    BackendUrl { url, port }
}

/// Return the live startup status of the backend without blocking the UI thread.
#[tauri::command]
fn get_backend_status(state: State<'_, BackendState>) -> BackendStatus {
    let guard = state.inner.status.lock().ok();
    let port = guard.as_ref().and_then(|s| s.port).unwrap_or(8000);
    let url = guard
        .as_ref()
        .and_then(|s| s.url.clone())
        .unwrap_or_else(|| format!("http://127.0.0.1:{port}"));
    let ready = guard.as_ref().map(|s| s.ready).unwrap_or(false);
    let error = guard.as_ref().and_then(|s| s.error.clone());
    BackendStatus {
        url,
        port,
        ready,
        error,
    }
}

/// Start the backend in a background thread so the Tauri window never freezes.
pub fn run() {
    let backend_state = BackendState::default();
    let setup_state = backend_state.clone();

    tauri::Builder::default()
        .manage(backend_state)
        .setup(move |app| {
            let _ = app;
            let port = pick_port();
            setup_state.set_starting(port);
            let root = repo_root();
            let worker_state = setup_state.clone();
            std::thread::spawn(move || start_backend_worker(worker_state, root, port));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![get_backend_url, get_backend_status])
        .build(tauri::generate_context!())
        .expect("Could not build the Tauri application")
        .run(|app_handle, event| {
            if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
                shutdown_backend(app_handle);
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = std::env::temp_dir().join(format!("local_agent_{label}_{nanos}"));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[cfg(windows)]
    #[test]
    fn discovery_probe_uses_supervised_output() {
        let out = probe("cmd.exe", &["/D", "/C", "echo ready"]).expect("probe");
        assert!(out.status.success());
        assert_eq!(String::from_utf8_lossy(&out.stdout).trim(), "ready");
        let command = child_command("cmd.exe", false);
        assert!(command.get_envs().all(|(key, _)| !matches!(
            key.to_str(), Some("PYTHONPATH" | "DISCORD_BOT_TOKEN" | "OFM_API_KEY")
        )));
    }

    #[test]
    fn log_survives_reopening() {
        let dir = make_temp_dir("log");
        open_backend_log(&dir).unwrap().write_all(b"one").unwrap();
        open_backend_log(&dir).unwrap().write_all(b"two").unwrap();
        assert_eq!(fs::read(dir.join("data/logs/backend-desktop.log")).unwrap(), b"onetwo");
        let _ = fs::remove_dir_all(dir);
    }

    #[cfg(windows)]
    #[test]
    fn supervised_child_resumes_and_exits_on_shutdown() {
        let dir = make_temp_dir("sidecar");
        let mut command = Command::new("cmd.exe");
        command.current_dir(&dir).args(["/D", "/C", "echo ready>started & for /L %i in (1,1,9999999) do @rem wait"]);
        let mut backend = BackendProcess::start(&mut command).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !dir.join("started").exists() && Instant::now() < deadline {
            sleep(Duration::from_millis(20));
        }
        assert!(dir.join("started").exists());
        assert!(backend.child.try_wait().unwrap().is_none());
        backend.shutdown();
        assert!(backend.child.try_wait().unwrap().is_some());
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn parse_dotenv_var_reads_quoted_and_unquoted_values() {
        let sample = "\
# comment line
LOCAL_AGENT_PYTHON=\"C:/custom/python.exe\"
VIRTUAL_ENV = 'C:/envs/app'
EMPTY_KEY=
";
        assert_eq!(
            parse_dotenv_var(sample, "LOCAL_AGENT_PYTHON").as_deref(),
            Some("C:/custom/python.exe")
        );
        assert_eq!(
            parse_dotenv_var(sample, "VIRTUAL_ENV").as_deref(),
            Some("C:/envs/app")
        );
        assert_eq!(parse_dotenv_var(sample, "EMPTY_KEY"), None);
        assert_eq!(parse_dotenv_var(sample, "MISSING"), None);
    }

    #[test]
    fn python_interpreter_uses_repo_venv_without_hardcoded_paths() {
        let dir = make_temp_dir("venv_test");
        let exe = venv_python(&dir.join(".venv"));
        fs::create_dir_all(exe.parent().expect("parent")).expect("create Scripts/bin");
        fs::write(&exe, b"stub").expect("write stub");

        let resolved = python_interpreter_with(&dir, |_| None).expect("resolve .venv");
        assert_eq!(PathBuf::from(resolved), exe);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn python_interpreter_reads_dotenv_override() {
        let dir = make_temp_dir("dotenv_override");
        let custom_exe = dir.join("custom_python.exe");
        fs::write(&custom_exe, b"stub").expect("write stub");
        fs::write(
            dir.join(".env"),
            format!("LOCAL_AGENT_PYTHON={}\n", custom_exe.display()),
        )
        .expect("write .env");

        let resolved =
            python_interpreter_with(&dir, |_| None).expect("resolve .env LOCAL_AGENT_PYTHON");
        assert_eq!(PathBuf::from(resolved), custom_exe);

        let _ = fs::remove_dir_all(&dir);
    }
}
