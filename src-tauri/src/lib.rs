//! The Tauri v2 desktop shell (Phase 7).
//!
//! The shell owns the FastAPI backend as a child process:
//!
//! * it picks a free localhost port (or falls back to 8000),
//! * it spawns `backend/main.py` with the configured Python interpreter,
//! * it polls `/api/health` until the backend answers,
//! * it exposes the `get_backend_url` command, so the frontend can find the
//!   backend it was actually given (the port is dynamic, so it cannot be a
//!   build-time constant),
//! * and it kills the backend when the window closes.
//!
//! The backend itself owns the Windows Job Objects of `llama-server.exe`,
//! the MCP servers and the desktop controller, so killing the backend
//! process tears the whole tree down.

use std::net::{Ipv4Addr, SocketAddr, TcpListener};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::thread::sleep;
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{Manager, RunEvent, State};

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

/// The repository root — the parent of `src-tauri/`.
fn repo_root() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .map(std::path::Path::to_path_buf)
        .unwrap_or_else(|| std::path::PathBuf::from("."))
}

/// The Python interpreter that runs the backend.
///
/// The `LOCAL_AGENT_PYTHON` environment variable wins; otherwise the
/// `python` on PATH is used.  The variable is what the Tauri settings and
/// the desktop shortcuts set.
fn python_interpreter(root: &std::path::Path) -> String {
    if let Ok(path) = std::env::var("LOCAL_AGENT_PYTHON") {
        let trimmed = path.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    #[cfg(windows)]
    let venv_python = root.join(".venv").join("Scripts").join("python.exe");
    #[cfg(not(windows))]
    let venv_python = root.join(".venv").join("bin").join("python");
    if venv_python.exists() {
        return venv_python.to_string_lossy().into_owned();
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

/// Spawn the backend and wait until it answers.
fn spawn_backend(port: u16) -> Result<Child, String> {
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

    command.spawn().map_err(|error| {
        format!(
            "Could not start the backend with {:?}: {error}",
            interpreter
        )
    })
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
            let mut child = spawn_backend(port)?;

            if !wait_for_backend(port, Duration::from_secs(60)) {
                // The backend did not answer in time — do not leave a
                // half-started process behind.
                let _ = child.kill();
                let _ = child.wait();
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

            // The child is kept alive for the lifetime of the app; the
            // `RunEvent::Exit` handler below kills it.
            app.manage(Mutex::new(Some(child)));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![get_backend_url])
        .build(tauri::generate_context!())
        .expect("Could not build the Tauri application")
        .run(|app_handle, event| {
            if let RunEvent::Exit = event {
                // Kill the backend (and, through its Job Objects, every
                // llama-server / MCP / desktop child).
                if let Some(child) = app_handle.try_state::<Mutex<Option<Child>>>() {
                    if let Ok(mut guard) = child.lock() {
                        if let Some(mut process) = guard.take() {
                            let _ = process.kill();
                            let _ = process.wait();
                        }
                    }
                }
            }
        });
}
