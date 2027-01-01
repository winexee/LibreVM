use crate::model::VmState;
use crate::storage::atomic_write;
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::fs;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::path::Path;
#[cfg(unix)]
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncWrite, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;
#[cfg(unix)]
use tokio::net::UnixStream;

static QMP_COMMAND_ID: AtomicU64 = AtomicU64::new(1);

fn next_qmp_id() -> u64 {
    QMP_COMMAND_ID.fetch_add(1, Ordering::Relaxed)
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct QmpTcpInfo {
    pub host: String,
    pub port: u16,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum QmpEndpoint {
    #[cfg(unix)]
    Unix(PathBuf),
    Tcp(SocketAddr),
}

impl QmpEndpoint {
    pub fn display_label(&self) -> String {
        match self {
            #[cfg(unix)]
            QmpEndpoint::Unix(p) => p.to_string_lossy().to_string(),
            QmpEndpoint::Tcp(addr) => format!("tcp:{addr}"),
        }
    }
}

pub fn write_qmp_tcp_info(path: &Path, port: u16) -> Result<()> {
    let info = QmpTcpInfo {
        host: "127.0.0.1".to_string(),
        port,
    };
    let bytes = serde_json::to_vec_pretty(&info).context("Failed to serialize qmp.json")?;
    atomic_write(path, &bytes).context("Failed to write qmp.json")
}

pub fn read_qmp_tcp_info(path: &Path) -> Option<QmpTcpInfo> {
    let content = fs::read_to_string(path).ok()?;
    let info: QmpTcpInfo = serde_json::from_str(&content).ok()?;
    if info.port == 0 {
        return None;
    }
    Some(info)
}

pub fn resolve_qmp_endpoint(qmp_socket: &Path, qmp_tcp_path: &Path) -> Option<QmpEndpoint> {
    #[cfg(unix)]
    {
        if qmp_socket.exists() {
            return Some(QmpEndpoint::Unix(qmp_socket.to_path_buf()));
        }
    }
    #[cfg(not(unix))]
    {
        let _ = qmp_socket;
    }
    read_qmp_tcp_info(qmp_tcp_path).map(|info| {
        let ip = info
            .host
            .parse::<IpAddr>()
            .unwrap_or(IpAddr::V4(Ipv4Addr::LOCALHOST));
        QmpEndpoint::Tcp(SocketAddr::new(ip, info.port))
    })
}

pub struct QmpClient {
    reader: BufReader<Box<dyn AsyncRead + Unpin + Send>>,
    writer: Box<dyn AsyncWrite + Unpin + Send>,
}

impl QmpClient {
    pub async fn connect(endpoint: &QmpEndpoint) -> Result<Self> {
        match endpoint {
            #[cfg(unix)]
            QmpEndpoint::Unix(socket_path) => {
                let stream =
                    tokio::time::timeout(Duration::from_secs(5), UnixStream::connect(socket_path))
                        .await
                        .context("Timed out connecting to QMP Unix socket")?
                        .with_context(|| {
                            format!("Failed to connect to QMP socket {}", socket_path.display())
                        })?;
                let (r, w) = tokio::io::split(stream);
                Self::handshake(Box::new(r), Box::new(w)).await
            }
            QmpEndpoint::Tcp(addr) => {
                let stream = tokio::time::timeout(Duration::from_secs(5), TcpStream::connect(addr))
                    .await
                    .context("Timed out connecting to QMP TCP endpoint")?
                    .with_context(|| format!("Failed to connect to QMP TCP endpoint {addr}"))?;
                let _ = stream.set_nodelay(true);
                let (r, w) = tokio::io::split(stream);
                Self::handshake(Box::new(r), Box::new(w)).await
            }
        }
    }

    async fn handshake(
        reader_stream: Box<dyn AsyncRead + Unpin + Send>,
        writer: Box<dyn AsyncWrite + Unpin + Send>,
    ) -> Result<Self> {
        let mut client = Self {
            reader: BufReader::new(reader_stream),
            writer,
        };

        let mut greeting = String::new();
        tokio::time::timeout(
            Duration::from_secs(5),
            client.reader.read_line(&mut greeting),
        )
        .await
        .context("Timed out waiting for QMP greeting")?
        .context("Failed to read QMP greeting")?;
        if !greeting.contains("QMP") {
            anyhow::bail!("Invalid QMP greeting: {}", greeting.trim());
        }

        let _ = client.execute("qmp_capabilities").await?;
        Ok(client)
    }

    pub async fn execute(&mut self, command: &str) -> Result<serde_json::Value> {
        self.execute_with_args(command, None).await
    }

    pub async fn execute_with_args(
        &mut self,
        command: &str,
        arguments: Option<serde_json::Value>,
    ) -> Result<serde_json::Value> {
        let id = next_qmp_id();
        let body = match arguments {
            Some(args) => serde_json::json!({
                "execute": command,
                "arguments": args,
                "id": id,
            }),
            None => serde_json::json!({
                "execute": command,
                "id": id,
            }),
        };
        let mut payload =
            serde_json::to_string(&body).context("Failed to serialize QMP command")?;
        payload.push('\n');
        self.writer
            .write_all(payload.as_bytes())
            .await
            .with_context(|| format!("Failed to send QMP command '{command}'"))?;
        self.writer
            .flush()
            .await
            .with_context(|| format!("Failed to flush QMP command '{command}'"))?;

        self.read_response(id).await
    }

    async fn read_response(&mut self, expected_id: u64) -> Result<serde_json::Value> {
        for _ in 0..32 {
            let mut line = String::new();
            let bytes =
                tokio::time::timeout(Duration::from_secs(5), self.reader.read_line(&mut line))
                    .await
                    .context("Timed out waiting for QMP response")?
                    .context("Failed to read QMP response")?;
            if bytes == 0 {
                anyhow::bail!("QMP connection closed unexpectedly");
            }
            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }
            let value: serde_json::Value =
                serde_json::from_str(trimmed).context("Failed to parse QMP JSON response")?;
            if value.get("event").is_some() {
                continue;
            }
            if value.get("id").and_then(|v| v.as_u64()) == Some(expected_id)
                || value.get("return").is_some()
                || value.get("error").is_some()
            {
                if let Some(err) = value.get("error") {
                    anyhow::bail!("QMP command returned error: {err}");
                }
                return Ok(value);
            }
        }
        anyhow::bail!("Exceeded maximum QMP messages without matching response")
    }

    pub async fn query_status(&mut self) -> Result<VmState> {
        let json = self.execute("query-status").await?;
        let status = json
            .get("return")
            .and_then(|r| r.get("status"))
            .and_then(|s| s.as_str())
            .unwrap_or("unknown");
        Ok(parse_qmp_status(status))
    }

    pub async fn system_powerdown(&mut self) -> Result<()> {
        let _ = self.execute("system_powerdown").await?;
        Ok(())
    }

    pub async fn system_reset(&mut self) -> Result<()> {
        let _ = self.execute("system_reset").await?;
        Ok(())
    }

    pub async fn pause(&mut self) -> Result<()> {
        let _ = self.execute("stop").await?;
        Ok(())
    }

    pub async fn resume(&mut self) -> Result<()> {
        let _ = self.execute("cont").await?;
        Ok(())
    }

    pub async fn set_link(&mut self, name: &str, up: bool) -> Result<()> {
        let _ = self
            .execute_with_args(
                "set_link",
                Some(serde_json::json!({
                    "name": name,
                    "up": up,
                })),
            )
            .await?;
        Ok(())
    }

    pub async fn screendump(&mut self, filename: &Path) -> Result<()> {
        let path_str = filename
            .to_str()
            .context("Screendump output path must be valid UTF-8")?;
        if path_str.is_empty() || path_str.chars().any(|c| c.is_control()) {
            anyhow::bail!("Screendump output path contains invalid control characters");
        }
        let _ = self
            .execute_with_args(
                "screendump",
                Some(serde_json::json!({
                    "filename": path_str,
                })),
            )
            .await?;
        Ok(())
    }

    pub async fn quit(&mut self) -> Result<()> {
        let _ = self.execute("quit").await?;
        Ok(())
    }
}

pub fn parse_qmp_status(status: &str) -> VmState {
    match status {
        "running" => VmState::Running,
        "paused" => VmState::Paused,
        "shutdown" | "shutting-down" | "postmigrate" => VmState::Stopped,
        "inmigrate" | "finish-migrate" => VmState::Unknown,
        _ => VmState::Unknown,
    }
}
