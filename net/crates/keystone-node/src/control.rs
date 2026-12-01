//! Local authenticated control plane (loopback only + CSPRNG Bearer token)
//! and embedded Section-12 status dashboard.

use std::io;
use std::net::SocketAddr;
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};

use anyhow::{anyhow, Result};
use axum::extract::{DefaultBodyLimit, Request, State};
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{Html, IntoResponse, Json, Response};
use axum::routing::{get, post};
use axum::serve::Listener;
use axum::Router;
use keystone_policy::{ResourceProfile, UnderlayState};
use ring::rand::{SecureRandom, SystemRandom};
use serde::Deserialize;
use subtle::ConstantTimeEq;
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

use crate::node::KeystoneNode;

const CONTROL_CONNECTION_LIMIT: usize = 32;

struct ControlListener {
    listener: TcpListener,
    slots: Arc<Semaphore>,
}

struct ControlSocket {
    stream: TcpStream,
    _slot: OwnedSemaphorePermit,
}

impl Listener for ControlListener {
    type Io = ControlSocket;
    type Addr = SocketAddr;

    async fn accept(&mut self) -> (Self::Io, Self::Addr) {
        let slot = self
            .slots
            .clone()
            .acquire_owned()
            .await
            .expect("open control listener");
        let (stream, addr) = Listener::accept(&mut self.listener).await;
        (
            ControlSocket {
                stream,
                _slot: slot,
            },
            addr,
        )
    }

    fn local_addr(&self) -> io::Result<SocketAddr> {
        self.listener.local_addr()
    }
}

impl AsyncRead for ControlSocket {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        Pin::new(&mut self.stream).poll_read(cx, buf)
    }
}

impl AsyncWrite for ControlSocket {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<io::Result<usize>> {
        Pin::new(&mut self.stream).poll_write(cx, buf)
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.stream).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.stream).poll_shutdown(cx)
    }
}

#[derive(Clone)]
struct ControlState {
    node: KeystoneNode,
    auth_token: Arc<String>,
    authority: Arc<str>,
    origin: Arc<str>,
}

pub struct ControlServerHandle {
    pub addr: SocketAddr,
    pub bearer_token: String,
    shutdown_tx: Option<tokio::sync::oneshot::Sender<()>>,
}

impl ControlServerHandle {
    pub fn shutdown(mut self) {
        if let Some(tx) = self.shutdown_tx.take() {
            let _ = tx.send(());
        }
    }
}

/// Bind an authenticated local control API & HTML dashboard strictly on loopback (`127.0.0.1`).
pub async fn start_control_server(
    node: KeystoneNode,
    bind_port: u16,
) -> Result<ControlServerHandle> {
    let mut token_bytes = [0u8; 32];
    SystemRandom::new()
        .fill(&mut token_bytes)
        .map_err(|_| anyhow!("CSPRNG failed"))?;
    let bearer_token = hex::encode(token_bytes);

    let listener = TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], bind_port))).await?;
    let addr = listener.local_addr()?;
    let listener = ControlListener {
        listener,
        slots: Arc::new(Semaphore::new(CONTROL_CONNECTION_LIMIT)),
    };
    let authority = if addr.port() == 80 {
        addr.ip().to_string()
    } else {
        addr.to_string()
    };
    let state = ControlState {
        node,
        auth_token: Arc::new(bearer_token.clone()),
        origin: format!("http://{authority}").into(),
        authority: authority.into(),
    };

    let api = Router::new()
        .route("/status", get(api_status))
        .route("/underlay", post(api_set_underlay))
        .route("/profile", post(api_set_profile))
        .route("/roles", post(api_set_roles))
        .layer(DefaultBodyLimit::max(4096))
        .route_layer(middleware::from_fn_with_state(state.clone(), require_token));

    let app = Router::new()
        .route("/", get(dashboard_html))
        .route("/dashboard.css", get(dashboard_css))
        .route("/dashboard.js", get(dashboard_js))
        .nest("/api", api)
        .with_state(state.clone())
        .layer(middleware::from_fn_with_state(state, browser_boundary));

    let (tx, rx) = tokio::sync::oneshot::channel();

    tokio::spawn(async move {
        let _ = axum::serve(listener, app)
            .with_graceful_shutdown(async {
                let _ = rx.await;
            })
            .await;
    });

    Ok(ControlServerHandle {
        addr,
        bearer_token,
        shutdown_tx: Some(tx),
    })
}

// Reject ambiguously repeated control headers before interpreting their value.
fn single_header<'a>(headers: &'a HeaderMap, name: &'static str) -> Result<Option<&'a str>, ()> {
    let all = headers.get_all(name);
    let mut values = all.iter();
    let value = values
        .next()
        .map(|value| value.to_str().map_err(|_| ()))
        .transpose()?;
    if values.next().is_some() {
        return Err(());
    }
    Ok(value)
}

async fn require_token(State(st): State<ControlState>, req: Request, next: Next) -> Response {
    let authenticated = single_header(req.headers(), header::AUTHORIZATION.as_str())
        .ok()
        .flatten()
        .and_then(|value| value.strip_prefix("Bearer "))
        .is_some_and(|token| token.as_bytes().ct_eq(st.auth_token.as_bytes()).into());
    if !authenticated {
        return StatusCode::UNAUTHORIZED.into_response();
    }
    next.run(req).await
}

async fn browser_boundary(State(st): State<ControlState>, req: Request, next: Next) -> Response {
    let headers = req.headers();
    let allowed_host = single_header(headers, "host") == Ok(Some(st.authority.as_ref()))
        && req
            .uri()
            .authority()
            .is_none_or(|authority| authority.as_str() == st.authority.as_ref());
    let allowed_origin = match single_header(headers, "origin") {
        Ok(None) => true, // A CLI, initial navigation and a same-origin GET may omit Origin.
        Ok(Some(origin)) => origin == st.origin.as_ref(),
        Err(()) => false,
    };
    let allowed_fetch = match single_header(headers, "sec-fetch-site") {
        Ok(None | Some("same-origin")) => true,
        Ok(Some("none")) => req.uri().path() == "/",
        _ => false,
    };
    let mut response = if allowed_host && allowed_origin && allowed_fetch {
        next.run(req).await
    } else {
        StatusCode::FORBIDDEN.into_response()
    };
    let headers = response.headers_mut();
    for (name, value) in [
        ("cache-control", "no-store"),
        ("referrer-policy", "no-referrer"),
        ("x-frame-options", "DENY"),
        ("cross-origin-resource-policy", "same-origin"),
        ("x-content-type-options", "nosniff"),
        ("content-security-policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ] {
        headers.insert(name, HeaderValue::from_static(value));
    }
    response
}

async fn api_status(
    State(st): State<ControlState>,
) -> Result<Json<crate::node::NodeSnapshot>, StatusCode> {
    Ok(Json(st.node.snapshot().await))
}

async fn api_set_underlay(
    State(st): State<ControlState>,
    Json(underlay): Json<UnderlayState>,
) -> Result<StatusCode, StatusCode> {
    st.node.set_underlay_state(underlay).await;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct ProfileReq {
    preferred_profile: ResourceProfile,
    low_latency_mode: bool,
}

async fn api_set_profile(
    State(st): State<ControlState>,
    Json(req): Json<ProfileReq>,
) -> Result<StatusCode, StatusCode> {
    st.node
        .update_policy(|p| {
            p.preferred_profile = req.preferred_profile;
            p.low_latency_mode = req.low_latency_mode;
        })
        .await;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct RolesReq {
    relay: bool,
    exit: bool,
}

async fn api_set_roles(
    State(st): State<ControlState>,
    Json(req): Json<RolesReq>,
) -> Result<StatusCode, StatusCode> {
    if (req.relay || req.exit) && !st.node.has_persistent_usage() {
        return Err(StatusCode::CONFLICT);
    }
    let mut configured = true;
    st.node
        .update_policy(|p| {
            if req.exit && p.exit_policy.is_none() {
                configured = false;
                return;
            }
            p.roles.participant = true;
            p.roles.relay = req.relay;
            p.roles.exit = req.exit;
        })
        .await;
    if !configured {
        return Err(StatusCode::UNPROCESSABLE_ENTITY);
    }
    Ok(StatusCode::NO_CONTENT)
}

async fn dashboard_html() -> impl IntoResponse {
    Html(DASHBOARD_HTML)
}

async fn dashboard_css() -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "text/css; charset=utf-8")],
        DASHBOARD_CSS,
    )
}

async fn dashboard_js() -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "text/javascript; charset=utf-8")],
        DASHBOARD_JS,
    )
}

const DASHBOARD_HTML: &str = include_str!("dashboard/index.html");
const DASHBOARD_CSS: &str = include_str!("dashboard/style.css");
const DASHBOARD_JS: &str = include_str!("dashboard/status.js");
