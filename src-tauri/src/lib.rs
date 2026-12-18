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

use std::net::{Ipv4Addr, SocketAddr, TcpListener};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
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
    fn new(child: Child) -> Self {
        #[cfg(windows)]
        let job = match win_job::JobObject::new_kill_on_close() {
            Ok(job) => {
                if job.assign_child(&child).is_ok() {
                    Some(job)
                } else {
                    None
                }
            }
            Err(_) => None,
        };
        Self {
            child,
            #[cfg(windows)]
            job,
        }
    }

    fn shutdown(&mut self) {
        #[cfg(windows)]
        {
            if let Some(mut job) = self.job.take() {
                job.terminate_and_close();
            }
            // Fallback tree kill in case Job Object assignment was unavailable.
            let pid = self.child.id();
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            let _ = Command::new("taskkill")
                .args(["/PID", &pid.to_string(), "/T", "/F"])
                .creation_flags(CREATE_NO_WINDOW)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// The state shared between the Tauri commands and the app.
#[derive(Default)]
pub struct BackendState {
    /// The URL of the running backend (filled once it answers).
    pub url: Mutex<Option<String>>,
    /// The port the backend listens on.
    pub port: Mutex<Option<u16>>,
}

/// The payload of the `get_backend_url` command.
#[derive(Debug, Serialize)]
pub struct BackendUrl {
    /// The base URL of the backend, e.g. `http://127.0.0.1:8123`.
    pub url: String,
    /// The port the backend listens on.
    pub port: u16,
}

fn has_backend_entry(dir: &std::path::Path) -> bool {
    dir.join("backend").join("main.py").exists()
}

/// Locate the application root containing `backend/main.py` without baking in
/// developer-specific paths for installed users.
fn repo_root() -> std::path::PathBuf {
    if let Ok(path) = std::env::var("LOCAL_AGENT_ROOT") {
        let candidate = std::path::PathBuf::from(path.trim());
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
    if let Some(parent) = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).parent() {
        if has_backend_entry(parent) {
            return parent.to_path_buf();
        }
    }
    std::env::current_dir().unwrap_or_else(|_| std::path::PathBuf::from("."))
}

fn venv_python(env_dir: &std::path::Path) -> std::path::PathBuf {
    #[cfg(windows)]
    {
        env_dir.join("Scripts").join("python.exe")
    }
    #[cfg(not(windows))]
    {
        env_dir.join("bin").join("python")
    }
}

/// The Python interpreter that runs the backend.
///
/// Priority:
/// 1. `LOCAL_AGENT_PYTHON` environment variable
/// 2. `<repo_root>/.venv` or `<repo_root>/venv`
/// 3. Active `VIRTUAL_ENV` environment variable
/// 4. `python` on PATH
fn python_interpreter(root: &std::path::Path) -> String {
    if let Ok(path) = std::env::var("LOCAL_AGENT_PYTHON") {
        let trimmed = path.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    for venv_name in [".venv", "venv"] {
        let candidate = venv_python(&root.join(venv_name));
        if candidate.exists() {
            return candidate.to_string_lossy().into_owned();
        }
    }
    if let Ok(venv) = std::env::var("VIRTUAL_ENV") {
        let trimmed = venv.trim();
        if !trimmed.is_empty() {
            let candidate = venv_python(std::path::Path::new(trimmed));
            if candidate.exists() {
                return candidate.to_string_lossy().into_owned();
            }
        }
    }
    "python".to_string()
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

/// Spawn the backend and attach it to a Windows Job Object.
fn spawn_backend(port: u16) -> Result<BackendProcess, String> {
    let root = repo_root();
    let script = root.join("backend").join("main.py");
    if !script.exists() {
        return Err(format!("The backend script is missing: {}", script.display()));
    }

    let interpreter = python_interpreter(&root);
    let mut command = Command::new(&interpreter);
    command
        .args(["-m", "backend.main"])
        .current_dir(&root)
        .env_remove("PYTHONPATH")
        .env("AGENT_HOST", "127.0.0.1")
        .env("AGENT_PORT", port.to_string())
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());

    #[cfg(windows)]
    {
        // No console window for the backend in a release build.
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let child = command.spawn().map_err(|error| {
        format!(
            "Could not start the backend with {:?}: {error}",
            interpreter
        )
    })?;
    Ok(BackendProcess::new(child))
}

/// Wait for the backend to become healthy (or give up).
fn wait_for_backend(port: u16, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if backend_is_healthy(port) {
            return true;
        }
        sleep(Duration::from_millis(250));
    }
    false
}

/// Shut down the backend process tree (idempotent).
fn shutdown_backend(app_handle: &tauri::AppHandle) {
    if let Some(child) = app_handle.try_state::<Mutex<Option<BackendProcess>>>() {
        if let Ok(mut guard) = child.lock() {
            if let Some(mut process) = guard.take() {
                process.shutdown();
            }
        }
    }
}

/// Return the backend URL to the frontend.
///
/// The port is dynamic, so the frontend cannot know it at build time — this
/// command is how it finds out.
#[tauri::command]
fn get_backend_url(state: State<'_, BackendState>) -> BackendUrl {
    let url = state
        .url
        .lock()
        .ok()
        .and_then(|value| value.clone())
        .unwrap_or_else(|| "http://127.0.0.1:8000".to_string());
    let port = state.port.lock().ok().and_then(|value| *value).unwrap_or(8000);
    BackendUrl { url, port }
}

/// Start the backend and register the Tauri command.
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let port = pick_port();
            let mut backend = spawn_backend(port)?;

            if !wait_for_backend(port, Duration::from_secs(60)) {
                // The backend did not answer in time — kill its entire tree.
                backend.shutdown();
                return Err(format!(
                    "The backend did not become healthy on port {port}."
                ).into());
            }

            let url = format!("http://127.0.0.1:{port}");
            let state = BackendState {
                url: Mutex::new(Some(url.clone())),
                port: Mutex::new(Some(port)),
            };
            app.manage(state);

            // The backend is kept alive for the lifetime of the app;
            // `RunEvent::ExitRequested` / `RunEvent::Exit` tears down the tree.
            app.manage(Mutex::new(Some(backend)));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![get_backend_url])
        .build(tauri::generate_context!())
        .expect("Could not build the Tauri application")
        .run(|app_handle, event| {
            if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
                shutdown_backend(app_handle);
            }
        });
}
