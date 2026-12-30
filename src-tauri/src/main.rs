#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{BufRead, BufReader, Error, ErrorKind};
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Mutex};
use std::time::Duration;
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

struct Engine(Mutex<Child>);

impl Drop for Engine {
    fn drop(&mut self) {
        if let Ok(child) = self.0.get_mut() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn start_engine() -> Result<(Engine, tauri::Url), Box<dyn std::error::Error>> {
    let mut path = std::env::current_exe()?;
    path.set_file_name("session-workbench-engine.exe");
    let mut command = Command::new(path);
    command.arg("--no-browser").stdout(Stdio::piped()).stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    let mut child = command.spawn()?;
    let stdout = child.stdout.take().ok_or_else(|| Error::other("Engine output unavailable"))?;
    let engine = Engine(Mutex::new(child));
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
            app.manage(engine);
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
            if let Some(engine) = handle.try_state::<Engine>() {
                if let Ok(mut child) = engine.0.lock() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
        }
    });
}
