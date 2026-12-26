//! Typed, rustls-only HTTP boundary. All JSON/header assumptions are in server/docs/API-CONTRACT.md.
use eventsource_stream::Eventsource;
use futures_util::StreamExt;
use reqwest::{Client as HttpClient, Method, RequestBuilder, Response, StatusCode};
use serde::{de::DeserializeOwned, Serialize};
use std::{
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use thiserror::Error;
use url::Url;

/// `GET api/files/{id}/related`.
#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize, PartialEq, Eq)]
pub struct Related {
    pub files: Vec<RelatedFile>,
}
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize, PartialEq, Eq)]
pub struct RelatedFile {
    pub id: String,
    pub path: String,
    pub title: String,
}
/// `api/files/{id}/shares`: who a list of yours is shared with.
#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize, PartialEq, Eq)]
pub struct FileShares {
    /// Shared with on its own: these can be changed and removed.
    pub shares: Vec<vj_model::collections::CollectionShare>,
    /// Everyone who has it, through a folder it's in too.
    #[serde(default)]
    pub people: Vec<String>,
}
use vj_model::{
    collections::{Collection, CollectionList, CreateCollection, UpdateCollection},
    pins::HomePins,
    ChangeBatch, Device, DeviceAck, DeviceCode, DeviceState, Document, FileMeta, Snapshot, Token,
    WriteRequest,
};
#[derive(Debug, Error)]
pub enum ApiError {
    #[error("HTTP transport failed")]
    Transport(#[source] reqwest::Error),
    #[error("authentication expired or device revoked")]
    Unauthorized,
    #[error("change cursor expired; snapshot required")]
    Gone,
    #[error("file revision conflict")]
    Conflict(Box<Document>),
    #[error("HTTP status {0}")]
    Status(StatusCode),
    #[error("invalid server URL or protocol response: {0}")]
    Protocol(String),
    /// The server ended the nudge stream, as it does every so often: reconnect.
    #[error("nudge stream closed")]
    StreamClosed,
    #[error("refreshed credentials could not be persisted; re-authentication required")]
    CredentialStorage,
    #[error("authorization pending")]
    AuthorizationPending,
    #[error("slow down device polling")]
    SlowDown,
}
impl From<reqwest::Error> for ApiError {
    fn from(e: reqwest::Error) -> Self {
        Self::Transport(e)
    }
}
pub type TokenSink = Arc<dyn Fn(&Token) -> Result<(), String> + Send + Sync>;

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|since| since.as_secs())
        .unwrap_or(0)
}

/// Refresh when this much of a token's life is left: a tenth, at least a
/// minute, but never more than half of a very short-lived token (which would
/// refresh on every request).
fn refresh_skew(expires_in: u64) -> u64 {
    (expires_in / 10).max(60).min(expires_in / 2)
}

fn needs_refresh(token: &Token, now: u64) -> bool {
    token.expires_in > 0
        && token
            .expires_at
            .is_some_and(|at| now.saturating_add(refresh_skew(token.expires_in)) >= at)
}

struct Session {
    token: Option<Token>,
    generation: u64,
    sink: Option<TokenSink>,
}
#[derive(Clone)]
pub struct Client {
    base: Url,
    http: HttpClient,
    stream_http: HttpClient,
    session: Arc<tokio::sync::Mutex<Session>>,
}
impl Client {
    pub fn new(server: &str, token: Option<String>) -> Result<Self, ApiError> {
        let mut base = Url::parse(server).map_err(|_| ApiError::Protocol("invalid URL".into()))?;
        let local = matches!(base.host_str(), Some("localhost" | "127.0.0.1" | "[::1]"));
        if base.scheme() != "https" && !(base.scheme() == "http" && local) {
            return Err(ApiError::Protocol(
                "HTTPS required except loopback mock server".into(),
            ));
        }
        if !base.username().is_empty()
            || base.password().is_some()
            || base.query().is_some()
            || base.fragment().is_some()
        {
            return Err(ApiError::Protocol(
                "URL must not contain credentials, query, or fragment".into(),
            ));
        }
        if !base.path().ends_with('/') {
            base.set_path(&format!("{}/", base.path()));
        }
        let build = || {
            HttpClient::builder()
                .connect_timeout(Duration::from_secs(10))
                .redirect(reqwest::redirect::Policy::none())
                .user_agent(concat!("vj/", env!("CARGO_PKG_VERSION")))
        };
        let http = build().timeout(Duration::from_secs(30)).build()?;
        let stream_http = build().build()?;
        Ok(Self {
            base,
            http,
            stream_http,
            session: Arc::new(tokio::sync::Mutex::new(Session {
                token: token.map(|access_token| Token {
                    access_token,
                    refresh_token: None,
                    expires_in: 0,
                    expires_at: None,
                }),
                generation: 0,
                sink: None,
            })),
        })
    }
    pub fn server(&self) -> String {
        self.base.as_str().to_owned()
    }
    fn request(&self, method: Method, path: &str) -> Result<RequestBuilder, ApiError> {
        let url = self
            .base
            .join(path)
            .map_err(|_| ApiError::Protocol("invalid endpoint".into()))?;
        let r = self.http.request(method, url);
        Ok(r)
    }
    /// Shared across client clones; refresh is serialized and rotated tokens persist before retry.
    pub fn with_session(mut self, token: Token, sink: TokenSink) -> Self {
        self.session = Arc::new(tokio::sync::Mutex::new(Session {
            token: Some(token),
            generation: 0,
            sink: Some(sink),
        }));
        self
    }
    /// Refresh while holding the session lock, so concurrent requests share
    /// one refresh and a rotated token is persisted before anyone uses it.
    async fn refresh(&self, s: &mut Session) -> Result<(), ApiError> {
        let refresh = s
            .token
            .as_ref()
            .and_then(|t| t.refresh_token.clone())
            .ok_or(ApiError::Unauthorized)?;
        let issued_at = unix_now();
        let response = self
            .http
            .post(self.base.join("o/token/").unwrap())
            .form(&[
                ("grant_type", "refresh_token"),
                ("refresh_token", refresh.as_str()),
                ("client_id", "vj-cli"),
            ])
            .send()
            .await?;
        if !response.status().is_success() {
            return Err(match response.status() {
                StatusCode::BAD_REQUEST | StatusCode::UNAUTHORIZED => ApiError::Unauthorized,
                status => ApiError::Status(status),
            });
        }
        let mut token: Token = Self::json_limited(response).await?;
        if token.access_token.is_empty() {
            return Err(ApiError::Protocol("empty refreshed access token".into()));
        }
        if token.refresh_token.is_none() {
            token.refresh_token = Some(refresh);
        }
        if token.expires_in > 0 {
            token.expires_at = Some(issued_at.saturating_add(token.expires_in));
        }
        if let Some(sink) = &s.sink {
            let sink = sink.clone();
            let persisted = token.clone();
            tokio::task::spawn_blocking(move || sink(&persisted))
                .await
                .map_err(|_| ApiError::CredentialStorage)?
                .map_err(|_| ApiError::CredentialStorage)?;
        }
        s.token = Some(token);
        s.generation += 1;
        Ok(())
    }

    async fn send(&self, request: RequestBuilder) -> Result<Response, ApiError> {
        let retry = request
            .try_clone()
            .ok_or_else(|| ApiError::Protocol("request is not replayable".into()))?;
        let (access, generation) = {
            let mut s = self.session.lock().await;
            if s.token
                .as_ref()
                .is_some_and(|t| needs_refresh(t, unix_now()))
            {
                // A token without a refresh token is sent as-is; its 401 is
                // terminal, as before.
                if s.token.as_ref().is_some_and(|t| t.refresh_token.is_some()) {
                    self.refresh(&mut s).await?;
                }
            }
            (
                s.token.as_ref().map(|t| t.access_token.clone()),
                s.generation,
            )
        };
        let response = if let Some(t) = access {
            request.bearer_auth(t).send().await?
        } else {
            request.send().await?
        };
        if response.status() != StatusCode::UNAUTHORIZED {
            return Ok(response);
        }
        let access = {
            let mut s = self.session.lock().await;
            if s.generation == generation {
                self.refresh(&mut s).await?;
            }
            s.token
                .as_ref()
                .map(|t| t.access_token.clone())
                .ok_or(ApiError::Unauthorized)?
        };
        // A second 401 is terminal. Never recursively refresh/replay a write.
        Ok(retry.bearer_auth(access).send().await?)
    }
    async fn json_limited<T: DeserializeOwned>(mut response: Response) -> Result<T, ApiError> {
        const LIMIT: usize = 36 * 1024 * 1024;
        if response.content_length().is_some_and(|n| n > LIMIT as u64) {
            return Err(ApiError::Protocol("response exceeds 36 MiB limit".into()));
        }
        let mut bytes = Vec::new();
        while let Some(chunk) = response.chunk().await? {
            if bytes.len().saturating_add(chunk.len()) > LIMIT {
                return Err(ApiError::Protocol("response exceeds 36 MiB limit".into()));
            }
            bytes.extend_from_slice(&chunk);
        }
        serde_json::from_slice(&bytes)
            .map_err(|_| ApiError::Protocol("invalid JSON response".into()))
    }
    async fn decode<T: DeserializeOwned>(response: Response) -> Result<T, ApiError> {
        match response.status() {
            StatusCode::UNAUTHORIZED => Err(ApiError::Unauthorized),
            StatusCode::GONE => Err(ApiError::Gone),
            s if s.is_success() => Self::json_limited(response).await,
            s => Err(ApiError::Status(s)),
        }
    }
    async fn decode_write(response: Response) -> Result<Document, ApiError> {
        if response.status() == StatusCode::CONFLICT {
            return Err(ApiError::Conflict(Box::new(
                Self::json_limited(response).await?,
            )));
        }
        Self::decode(response).await
    }
    pub async fn device_state(&self, id: &str) -> Result<DeviceState, ApiError> {
        Self::decode(
            self.send(self.request(Method::GET, &format!("api/devices/{id}"))?)
                .await?,
        )
        .await
    }
    pub async fn acknowledge(&self, id: &str, ack: &DeviceAck) -> Result<DeviceState, ApiError> {
        let response = self
            .send(
                self.request(Method::POST, &format!("api/devices/{id}/ack"))?
                    .json(ack),
            )
            .await?;
        if response.status() == StatusCode::FORBIDDEN {
            return Err(ApiError::Unauthorized);
        }
        Self::decode(response).await
    }
    pub async fn changes(&self, cursor: u64, limit: u32) -> Result<ChangeBatch, ApiError> {
        Self::decode(
            self.send(
                self.request(Method::GET, "api/sync/changes")?
                    .query(&[("cursor", cursor), ("limit", limit as u64)]),
            )
            .await?,
        )
        .await
    }
    pub async fn snapshot(&self) -> Result<Snapshot, ApiError> {
        Self::decode(
            self.send(self.request(Method::GET, "api/sync/snapshot")?)
                .await?,
        )
        .await
    }
    pub async fn file(&self, id: &str) -> Result<Document, ApiError> {
        Self::decode(
            self.send(self.request(Method::GET, &format!("api/files/{id}"))?)
                .await?,
        )
        .await
    }
    pub async fn revision(&self, id: &str, revision: u64) -> Result<Document, ApiError> {
        Self::decode(
            self.send(self.request(Method::GET, &format!("api/files/{id}/revisions/{revision}"))?)
                .await?,
        )
        .await
    }
    pub async fn put(
        &self,
        id: &str,
        base: u64,
        version: u64,
        body: &WriteRequest,
    ) -> Result<Document, ApiError> {
        Self::decode_write(
            self.send(
                self.request(Method::PUT, &format!("api/files/{id}"))?
                    .header("If-Match", format!("\"{base}\""))
                    .header("X-VJ-Version", version)
                    .json(body),
            )
            .await?,
        )
        .await
    }
    pub async fn delete(&self, id: &str, base: u64, version: u64) -> Result<Document, ApiError> {
        Self::decode_write(
            self.send(
                self.request(Method::DELETE, &format!("api/files/{id}"))?
                    .header("If-Match", format!("\"{base}\""))
                    .header("X-VJ-Version", version),
            )
            .await?,
        )
        .await
    }
    /// Add and remove an attachment's stored tags. Returns its metadata
    /// with the tags as the server keeps them.
    pub async fn tag_file(
        &self,
        id: &str,
        add: &[String],
        remove: &[String],
    ) -> Result<FileMeta, ApiError> {
        #[derive(Serialize)]
        struct Body<'a> {
            add: &'a [String],
            remove: &'a [String],
        }
        Self::decode(
            self.send(
                self.request(Method::PATCH, &format!("api/files/{id}/tags"))?
                    .json(&Body { add, remove }),
            )
            .await?,
        )
        .await
    }
    /// Notes close in meaning to this note, closest first
    /// (`GET api/files/{id}/related`): the server has the embeddings.
    pub async fn related(&self, id: &str) -> Result<Related, ApiError> {
        Self::decode(
            self.send(self.request(Method::GET, &format!("api/files/{id}/related"))?)
                .await?,
        )
        .await
    }
    /// Who a list of yours is shared with.
    pub async fn file_shares(&self, id: &str) -> Result<FileShares, ApiError> {
        Self::decode(
            self.send(self.request(Method::GET, &format!("api/files/{id}/shares"))?)
                .await?,
        )
        .await
    }
    /// Share a list, or change the access someone has.
    pub async fn share_file(
        &self,
        id: &str,
        username: &str,
        role: &str,
    ) -> Result<FileShares, ApiError> {
        Self::decode(
            self.send(
                self.request(Method::POST, &format!("api/files/{id}/shares"))?
                    .json(&serde_json::json!({"username": username, "role": role})),
            )
            .await?,
        )
        .await
    }
    /// Take someone's access to a list away.
    pub async fn unshare_file(&self, id: &str, username: &str) -> Result<FileShares, ApiError> {
        Self::decode(
            self.send(self.request(Method::DELETE, &format!("api/files/{id}/shares/{username}"))?)
                .await?,
        )
        .await
    }
    /// The home screen's pins (vj_model::pins), in order.
    pub async fn home_pins(&self) -> Result<HomePins, ApiError> {
        Self::decode(self.send(self.request(Method::GET, "api/pins")?).await?).await
    }
    /// Replace the home screen's pins; returns what the server kept.
    pub async fn set_home_pins(&self, pins: &HomePins) -> Result<HomePins, ApiError> {
        Self::decode(
            self.send(self.request(Method::PUT, "api/pins")?.json(pins))
                .await?,
        )
        .await
    }
    /// Every collection visible to the caller (owned and shared with them).
    pub async fn collections(&self) -> Result<CollectionList, ApiError> {
        Self::decode(
            self.send(self.request(Method::GET, "api/collections")?)
                .await?,
        )
        .await
    }
    /// Create a collection owned by the caller.
    pub async fn create_collection(&self, body: &CreateCollection) -> Result<Collection, ApiError> {
        Self::decode(
            self.send(self.request(Method::POST, "api/collections")?.json(body))
                .await?,
        )
        .await
    }
    /// Update a collection owned by the caller.
    pub async fn update_collection(
        &self,
        id: &str,
        body: &UpdateCollection,
    ) -> Result<Collection, ApiError> {
        Self::decode(
            self.send(
                self.request(Method::PATCH, &format!("api/collections/{id}"))?
                    .json(body),
            )
            .await?,
        )
        .await
    }
    /// Delete a collection owned by the caller (files and tags stay).
    pub async fn delete_collection(&self, id: &str) -> Result<(), ApiError> {
        let r = self
            .send(self.request(Method::DELETE, &format!("api/collections/{id}"))?)
            .await?;
        if r.status().is_success() {
            Ok(())
        } else if r.status() == StatusCode::UNAUTHORIZED {
            Err(ApiError::Unauthorized)
        } else {
            Err(ApiError::Status(r.status()))
        }
    }
    /// Share a collection with someone by username.
    pub async fn share_collection(
        &self,
        id: &str,
        username: &str,
        role: &str,
    ) -> Result<Collection, ApiError> {
        #[derive(Serialize)]
        struct Body<'a> {
            username: &'a str,
            role: &'a str,
        }
        Self::decode(
            self.send(
                self.request(Method::POST, &format!("api/collections/{id}/shares"))?
                    .json(&Body { username, role }),
            )
            .await?,
        )
        .await
    }
    /// Remove someone's access to a collection.
    pub async fn unshare_collection(
        &self,
        id: &str,
        username: &str,
    ) -> Result<Collection, ApiError> {
        Self::decode(
            self.send(self.request(
                Method::DELETE,
                &format!("api/collections/{id}/shares/{username}"),
            )?)
            .await?,
        )
        .await
    }
    pub async fn register_device(&self, name: &str) -> Result<Device, ApiError> {
        #[derive(Serialize)]
        struct Body<'a> {
            name: &'a str,
        }
        Self::decode(
            self.send(
                self.request(Method::POST, "api/devices")?
                    .json(&Body { name }),
            )
            .await?,
        )
        .await
    }
    pub async fn revoke_device(&self, id: &str) -> Result<(), ApiError> {
        let r = self
            .send(self.request(Method::DELETE, &format!("api/devices/{id}"))?)
            .await?;
        if r.status().is_success() {
            Ok(())
        } else if r.status() == StatusCode::UNAUTHORIZED {
            Err(ApiError::Unauthorized)
        } else {
            Err(ApiError::Status(r.status()))
        }
    }
    pub async fn device_code(&self) -> Result<DeviceCode, ApiError> {
        Self::decode(
            self.http
                .post(self.base.join("o/device-authorization/").unwrap())
                .form(&[
                    ("client_id", "vj-cli"),
                    ("scope", "vjournal"),
                    ("resource", self.base.join("api/sync").unwrap().as_str()),
                ])
                .send()
                .await?,
        )
        .await
    }
    pub async fn poll_token(&self, code: &str) -> Result<Token, ApiError> {
        let issued_at = unix_now();
        let response = self
            .http
            .post(self.base.join("o/token/").unwrap())
            .form(&[
                ("grant_type", "urn:ietf:params:oauth:grant-type:device_code"),
                ("device_code", code),
                ("client_id", "vj-cli"),
                ("resource", self.base.join("api/sync").unwrap().as_str()),
            ])
            .send()
            .await?;
        if response.status() == StatusCode::BAD_REQUEST {
            let body: serde_json::Value = Self::json_limited(response).await?;
            return Err(match body.get("error").and_then(|e| e.as_str()) {
                Some("authorization_pending") => ApiError::AuthorizationPending,
                Some("slow_down") => ApiError::SlowDown,
                _ => ApiError::Unauthorized,
            });
        }
        let mut token: Token = Self::decode(response).await?;
        if token.expires_in > 0 {
            token.expires_at = Some(issued_at.saturating_add(token.expires_in));
        }
        Ok(token)
    }
    /// One valid nudge, then disconnect. The daemon reconnects after a pull; polling is the safety net.
    pub async fn next_nudge(&self, cursor: u64) -> Result<u64, ApiError> {
        let r = self
            .send(
                self.stream_http
                    .get(self.base.join("api/sync/stream").unwrap())
                    .header("Last-Event-ID", cursor),
            )
            .await?;
        if !r.status().is_success() {
            return Err(if r.status() == StatusCode::UNAUTHORIZED {
                ApiError::Unauthorized
            } else {
                ApiError::Status(r.status())
            });
        }
        let mut events = r.bytes_stream().eventsource();
        while let Some(event) = events.next().await {
            let event = event.map_err(|_| ApiError::Protocol("invalid SSE event".into()))?;
            if event.event == "change" {
                if let Ok(seq) = event.data.parse() {
                    return Ok(seq);
                }
            }
        }
        Err(ApiError::StreamClosed)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_plaintext_remote() {
        assert!(Client::new("http://example.com", None).is_err());
        assert!(Client::new("http://127.0.0.1:1234", None).is_ok());
    }
    #[test]
    fn no_url_credentials() {
        assert!(Client::new("https://user:secret@example.com", None).is_err());
        assert!(Client::new("https://example.com?token=x", None).is_err());
    }

    fn token(expires_in: u64, expires_at: Option<u64>) -> Token {
        Token {
            access_token: "access".into(),
            refresh_token: Some("refresh".into()),
            expires_in,
            expires_at,
        }
    }

    #[test]
    fn refreshes_a_tenth_of_an_hour_long_token_before_it_expires() {
        let token = token(3600, Some(1_000_000));
        assert!(!needs_refresh(&token, 999_639));
        assert!(needs_refresh(&token, 999_640));
        assert!(needs_refresh(&token, 1_000_001));
    }

    #[test]
    fn a_short_token_keeps_at_least_half_its_life() {
        assert_eq!(refresh_skew(1), 0);
        assert_eq!(refresh_skew(2), 1);
        assert_eq!(refresh_skew(60), 30);
        assert_eq!(refresh_skew(600), 60);
        assert_eq!(refresh_skew(3600), 360);
        assert!(!needs_refresh(&token(1, Some(1000)), 999));
        assert!(needs_refresh(&token(1, Some(1000)), 1000));
        assert!(!needs_refresh(&token(60, Some(1000)), 969));
        assert!(needs_refresh(&token(60, Some(1000)), 970));
    }

    #[test]
    fn tokens_without_a_known_expiry_only_refresh_after_a_401() {
        assert!(!needs_refresh(&token(3600, None), u64::MAX));
        assert!(!needs_refresh(&token(0, Some(1)), u64::MAX));
    }
}
#[cfg(test)]
mod response_tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    async fn respond(raw: &'static str) -> (Client, tokio::task::JoinHandle<()>) {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let task = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut request = [0u8; 4096];
            let _ = socket.read(&mut request).await;
            let _ = socket.write_all(raw.as_bytes()).await;
        });
        (Client::new(&url, None).unwrap(), task)
    }
    #[tokio::test]
    async fn oversized_content_length_rejected_without_reading_body() {
        let (c, t) =
            respond("HTTP/1.1 200 OK\r\nContent-Length: 50000000\r\nConnection: close\r\n\r\n")
                .await;
        assert!(matches!(c.snapshot().await, Err(ApiError::Protocol(_))));
        t.await.unwrap();
    }
    #[tokio::test]
    async fn malformed_json_does_not_echo_response_body() {
        let (c, t) = respond(
            "HTTP/1.1 200 OK\r\nContent-Length: 15\r\nConnection: close\r\n\r\nprivate-fixture",
        )
        .await;
        let error = c.snapshot().await.unwrap_err();
        assert!(!error.to_string().contains("private-fixture"));
        t.await.unwrap();
    }
    #[tokio::test]
    async fn redirects_are_not_followed() {
        let (c,t)=respond("HTTP/1.1 302 Found\r\nContent-Length: 0\r\nLocation: http://127.0.0.1:1/redirected\r\nConnection: close\r\n\r\n").await;
        assert!(matches!(
            c.snapshot().await,
            Err(ApiError::Status(StatusCode::FOUND))
        ));
        t.await.unwrap();
    }
    #[tokio::test]
    async fn oauth_pending_and_slow_down_are_typed() {
        let pending="HTTP/1.1 400 Bad Request\r\nContent-Length: 33\r\nConnection: close\r\n\r\n{\"error\":\"authorization_pending\"}";
        let (c, t) = respond(pending).await;
        assert!(matches!(
            c.poll_token("fixture").await,
            Err(ApiError::AuthorizationPending)
        ));
        t.await.unwrap();
        let (c,t)=respond("HTTP/1.1 400 Bad Request\r\nContent-Length: 21\r\nConnection: close\r\n\r\n{\"error\":\"slow_down\"}").await;
        assert!(matches!(
            c.poll_token("fixture").await,
            Err(ApiError::SlowDown)
        ));
        t.await.unwrap();
    }

    async fn read_http_request(socket: &mut tokio::net::TcpStream) -> String {
        let mut buf = Vec::new();
        let mut chunk = [0u8; 4096];
        let mut expected_total = None;
        loop {
            let n = socket.read(&mut chunk).await.unwrap();
            if n == 0 {
                break;
            }
            buf.extend_from_slice(&chunk[..n]);
            if expected_total.is_none() {
                if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                    let headers = String::from_utf8_lossy(&buf[..pos]);
                    let content_len = headers
                        .lines()
                        .find_map(|line| {
                            let (k, v) = line.split_once(':')?;
                            k.eq_ignore_ascii_case("content-length")
                                .then(|| v.trim().parse::<usize>().ok())
                                .flatten()
                        })
                        .unwrap_or(0);
                    expected_total = Some(pos + 4 + content_len);
                }
            }
            if expected_total.is_some_and(|total| buf.len() >= total) {
                break;
            }
        }
        String::from_utf8_lossy(&buf).into_owned()
    }

    async fn respond_many(
        responses: Vec<String>,
    ) -> (String, tokio::task::JoinHandle<Vec<String>>) {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let task = tokio::spawn(async move {
            let mut seen = Vec::with_capacity(responses.len());
            for raw in responses {
                let (mut socket, _) = listener.accept().await.unwrap();
                seen.push(read_http_request(&mut socket).await);
                let _ = socket.write_all(raw.as_bytes()).await;
            }
            seen
        });
        (url, task)
    }

    fn http_response(status: &str, body: &str) -> String {
        format!(
            "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        )
    }

    #[tokio::test]
    async fn transient_refresh_status_is_not_unauthorized_and_keeps_session() {
        let (url, task) = respond_many(vec![
            http_response("503 Service Unavailable", ""),
            http_response(
                "200 OK",
                r#"{"access_token":"fresh","refresh_token":"refresh-2","expires_in":3600}"#,
            ),
            http_response("200 OK", r#"{"cursor":0,"files":[]}"#),
        ])
        .await;
        let saved = Arc::new(std::sync::Mutex::new(Vec::new()));
        let sink_saved = saved.clone();
        let c = Client::new(&url, None).unwrap().with_session(
            Token {
                access_token: "old".into(),
                refresh_token: Some("refresh-1".into()),
                expires_in: 3600,
                expires_at: Some(0),
            },
            Arc::new(move |t| {
                sink_saved.lock().unwrap().push(t.clone());
                Ok(())
            }),
        );
        assert!(matches!(
            c.snapshot().await,
            Err(ApiError::Status(StatusCode::SERVICE_UNAVAILABLE))
        ));
        assert!(saved.lock().unwrap().is_empty());

        let snapshot = c.snapshot().await.unwrap();
        assert_eq!(snapshot.cursor, 0);
        let requests = task.await.unwrap();
        let persisted = saved.lock().unwrap();
        assert_eq!(persisted.len(), 1);
        assert_eq!(persisted[0].access_token, "fresh");
        assert_eq!(persisted[0].refresh_token.as_deref(), Some("refresh-2"));

        assert!(requests[0].starts_with("POST /o/token/ "));
        assert!(requests[0].contains("refresh_token=refresh-1"));
        assert!(requests[1].starts_with("POST /o/token/ "));
        assert!(requests[1].contains("refresh_token=refresh-1"));
        assert!(requests[2].starts_with("GET /api/sync/snapshot "));
        assert!(requests[2].contains("authorization: Bearer fresh"));
    }

    #[tokio::test]
    async fn unauthorized_after_proactive_refresh_retries_once() {
        let (url, task) = respond_many(vec![
            http_response(
                "200 OK",
                r#"{"access_token":"access-2","refresh_token":"refresh-2","expires_in":3600}"#,
            ),
            http_response("401 Unauthorized", ""),
            http_response(
                "200 OK",
                r#"{"access_token":"access-3","refresh_token":"refresh-3","expires_in":3600}"#,
            ),
            http_response("200 OK", r#"{"cursor":0,"files":[]}"#),
        ])
        .await;
        let saved = Arc::new(std::sync::Mutex::new(Vec::new()));
        let sink_saved = saved.clone();
        let c = Client::new(&url, None).unwrap().with_session(
            Token {
                access_token: "access-1".into(),
                refresh_token: Some("refresh-1".into()),
                expires_in: 3600,
                expires_at: Some(0),
            },
            Arc::new(move |t| {
                sink_saved.lock().unwrap().push(t.clone());
                Ok(())
            }),
        );

        let snapshot = c.snapshot().await.unwrap();
        assert_eq!(snapshot.cursor, 0);
        let requests = task.await.unwrap();
        let persisted = saved.lock().unwrap();
        assert_eq!(persisted.len(), 2);
        assert_eq!(persisted[0].access_token, "access-2");
        assert_eq!(persisted[1].access_token, "access-3");

        assert!(requests[0].starts_with("POST /o/token/ "));
        assert!(requests[0].contains("refresh_token=refresh-1"));
        assert!(requests[1].starts_with("GET /api/sync/snapshot "));
        assert!(requests[1].contains("authorization: Bearer access-2"));
        assert!(requests[2].starts_with("POST /o/token/ "));
        assert!(requests[2].contains("refresh_token=refresh-2"));
        assert!(requests[3].starts_with("GET /api/sync/snapshot "));
        assert!(requests[3].contains("authorization: Bearer access-3"));
    }

    #[tokio::test]
    async fn second_401_after_proactive_refresh_is_terminal() {
        let (url, task) = respond_many(vec![
            http_response(
                "200 OK",
                r#"{"access_token":"access-2","refresh_token":"refresh-2","expires_in":3600}"#,
            ),
            http_response("401 Unauthorized", ""),
            http_response(
                "200 OK",
                r#"{"access_token":"access-3","refresh_token":"refresh-3","expires_in":3600}"#,
            ),
            http_response("401 Unauthorized", ""),
        ])
        .await;
        let c = Client::new(&url, None).unwrap().with_session(
            Token {
                access_token: "access-1".into(),
                refresh_token: Some("refresh-1".into()),
                expires_in: 3600,
                expires_at: Some(0),
            },
            Arc::new(|_| Ok(())),
        );
        assert!(matches!(c.snapshot().await, Err(ApiError::Unauthorized)));
        assert_eq!(task.await.unwrap().len(), 4);
    }
}
