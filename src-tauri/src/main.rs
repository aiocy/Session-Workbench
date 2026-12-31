#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod engine_job;

use engine_job::EngineJob;
use std::io::{BufRead, BufReader, Error, ErrorKind};
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Mutex};
use std::time::{Duration, Instant};
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

struct Engine {
    child: Child,
    job: Option<EngineJob>,
}

impl Engine {
    fn shutdown(&mut self) {
        // The Python process receives EOF and drains requests. Waiting for the
        // PyInstaller launcher also lets it clean up its temporary directory.
        drop(self.child.stdin.take());
        let deadline = Instant::now() + Duration::from_secs(15);
        while Instant::now() < deadline {
            match self.child.try_wait() {
                Ok(Some(_)) => break,
                Ok(None) => std::thread::sleep(Duration::from_millis(50)),
                Err(_) => break,
            }
        }
        drop(self.job.take());
        // Wait for the launcher even when closing the job had to stop it.
        let _ = self.child.wait();
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn start_engine() -> Result<(Engine, tauri::Url), Box<dyn std::error::Error>> {
    use std::os::windows::process::CommandExt;

    let mut path = std::env::current_exe()?;
    path.set_file_name("session-workbench-engine.exe");
    let job = EngineJob::new()?;
    let mut child = Command::new(path)
        .args(["--no-browser", "--exit-on-stdin-eof"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(0x08000000)
        .spawn()?;
    if let Err(error) = job.attach(&child) {
        // Even if the launcher has already spawned Python, EOF also reaches it.
        drop(child.stdin.take());
        return Err(error.into());
    }
    let mut engine = Engine {
        child,
        job: Some(job),
    };
    let stdout = engine
        .child
        .stdout
        .take()
        .ok_or_else(|| Error::other("Engine output unavailable"))?;
    let (send, recv) = mpsc::sync_channel(1);
    std::thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut line = String::new();
        let result = reader.read_line(&mut line).map(|_| line);
        let _ = send.send(result);
        let _ = std::io::copy(&mut reader, &mut std::io::sink());
    });
    let line = recv.recv_timeout(Duration::from_secs(45))??;
    let url = tauri::Url::parse(line.trim())?;
    if url.scheme() != "http" || url.host_str() != Some("127.0.0.1") || url.fragment().is_none() {
        return Err(Error::new(ErrorKind::InvalidData, "Invalid local engine address").into());
    }
    Ok((engine, url))
}

fn main() {
    let app = tauri::Builder::default()
        .setup(|app| {
            let (engine, url) = start_engine()?;
            app.manage(Mutex::new(Some(engine)));
            WebviewWindowBuilder::new(app, "reader", WebviewUrl::External(url))
                .title("Session Workbench")
                .inner_size(1320.0, 860.0)
                .min_inner_size(760.0, 540.0)
                .build()?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Failed to initialize Session Workbench");
    app.run(|handle, event| {
        if let tauri::RunEvent::Exit = event {
            if let Some(state) = handle.try_state::<Mutex<Option<Engine>>>() {
                let engine = state.lock().ok().and_then(|mut engine| engine.take());
                drop(engine);
            }
        }
    });
}
