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

const DASHBOARD_HTML: &str = r#"<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Keystone Network — Node Status</title>
<link rel="stylesheet" href="/dashboard.css"/>
<script src="/dashboard.js" defer></script>
</head>
<body>
  <h1>Keystone Network Control</h1>
  <div class="sub">Local authenticated status surface. Supply the node's loopback Bearer token to inspect live state.</div>
  <div class="credentials">
    <input id="tok" type="password" placeholder="Bearer token" autocomplete="off"/>
    <button type="button" id="refresh">Connect &amp; Refresh</button>
  </div>
  <div id="out" class="grid" aria-live="polite"></div>
  <form id="settings" hidden>
    <p><label>Resource profile <select id="profile"><option>Economy</option><option>Normal</option><option>MaxAssist</option></select></label>
    <label><input id="latency" type="checkbox"/> Low latency</label>
    <button type="button" id="save-profile">Apply profile</button></p>
    <p><label><input id="relay" type="checkbox"/> Relay encrypted traffic</label>
    <label><input id="exit" type="checkbox"/> Operate an internet exit</label>
    <button type="button" id="save-roles">Apply roles</button></p>
  </form>
  <div class="card history">
    <div class="label">Route Switch History &amp; Conflicts</div>
    <pre id="hist">Not connected</pre>
  </div>

</body>
</html>
"#;

const DASHBOARD_CSS: &str = r#"
  :root { --bg:#0e1116; --card:#161b22; --fg:#e6edf3; --muted:#8b949e; --ok:#3fb950; --warn:#d29922; --err:#f85149; --accent:#58a6ff; }
  body { margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--fg); padding:24px; max-width:980px; margin:0 auto; }
  h1 { margin:0 0 8px; font-size:1.5rem; }
  .sub { color:var(--muted); margin-bottom:20px; font-size:.9rem; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:16px; }
  .card { background:var(--card); border:1px solid #30363d; border-radius:10px; padding:16px; }
  .label { color:var(--muted); font-size:.8rem; text-transform:uppercase; letter-spacing:.04em; }
  .val { font-size:1.05rem; margin-top:4px; font-weight:600; word-break:break-word; }
  .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:.8rem; font-weight:600; }
  .ok { background:rgba(63,185,80,.15); color:var(--ok); }
  .warn { background:rgba(210,153,34,.15); color:var(--warn); }
  .err { background:rgba(248,81,73,.15); color:var(--err); }
  input, button { background:#21262d; color:var(--fg); border:1px solid #30363d; border-radius:6px; padding:8px 10px; }
  button { cursor:pointer; background:var(--accent); color:#0e1116; font-weight:600; border:none; }
  pre { background:#0b0e13; padding:10px; border-radius:8px; overflow:auto; font-size:.82rem; }
  .credentials { margin-bottom:16px; display:flex; gap:8px; flex-wrap:wrap; }
  #tok { min-width:min(320px, 100%); }
  .history { margin-top:16px; }
"#;

const DASHBOARD_JS: &str = r#"
const byId = id => document.getElementById(id);
async function request(path, body) {
  const options = {headers: {Authorization: 'Bearer ' + byId('tok').value.trim()}};
  if (body) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch('/api/' + path, options);
  if (!response.ok) throw Error(response.status === 422 ? 'Set an exit policy before enabling the exit role.' : response.status === 409 ? 'Start with a persistent usage directory before enabling assistance.' : 'HTTP ' + response.status);
  return response;
}
function card(label, value, detail) {
  const group = document.createElement('section');
  group.className = 'card';
  for (const [cls, text] of [['label', label], ['val', value], ['sub', detail]]) {
    const row = document.createElement('div');
    row.className = cls;
    row.textContent = text;
    group.append(row);
  }
  return group;
}
async function loadStatus(message) {
  try {
    const s = await (await request('status')).json();
    const r = s.active_exit_rtt;
    const scope = {
      linux_application: 'Protected application launch · ' + (s.protection_scope.command || ''),
      linux_system: 'System IP · Linux guard',
      android_system: 'System IP · Android VPN'
    }[s.protection_scope.kind] || s.protection_mode;
    const exit = s.exit_connectivity;
    const last = exit.external.last_success_unix_ms;
    const changeNames = {
      relay_changed:'Relay changed',
      exit_session_reestablished:'New session with the same exit',
      exit_changed:'Selected exit changed'
    };
    const externalDetail = [exit.external.reason, last === null ? '' : 'Last success ' + new Date(last).toLocaleString()]
      .filter(Boolean).join(' · ');
    const whenChange = exit.last_change ? changeNames[exit.last_change.kind] + ' · ' : '';
    const dial = s.accounting.daily_service;
    const total = a => a.rx_bytes + a.tx_bytes;
    byId('out').replaceChildren(
      card('Keystone network', exit.network_reachable ? 'Authenticated neighbor connected' : 'No authenticated neighbor',
        [scope, exit.protection_blocked ? 'Protected traffic blocked · reconnecting' : (s.connection_state.reason || s.connection_state.detail)].filter(Boolean).join(' · ')),
      card('Selected exit', exit.selected_exit ? exit.selected_exit.slice(0, 12) + (exit.identity_verified ? ' · verified and reachable' : ' · path unavailable') : 'No exit selected',
        whenChange + (r ? 'Exit RTT p50 ' + r.p50_ms.toFixed(1) + ' ms · p95 ' + r.p95_ms.toFixed(1) + ' ms' : 'Awaiting an authenticated sample')),
      card('External reachability', exit.external.state === 'observed' ? 'Successful application reply observed' : 'Not confirmed', externalDetail),
      card('Resource profile', s.active_profile, s.underlay.link_type + ' · metered ' + s.underlay.metered),
      card('Network assistance', s.assist_allowed ? 'Relay permitted' : 'Paused: ' + s.assist_pause_reason, 'Exit permitted: ' + s.exit_allowed),
      card('Daily KNP bytes', total(s.accounting.daily_own_app) + ' own · ' + total(s.accounting.daily_transit) + ' transit', (total(s.accounting.daily_overhead) - total(s.accounting.daily_path_maintenance)) + ' other control/overhead · ' + total(s.accounting.daily_path_maintenance) + ' path checks' + (dial ? ' · ' + dial.dial_groups_started + ' dials · ' + dial.inbound_refused_before_handshake + ' early refusals' : ''))
    );
    byId('profile').value = s.preferred_profile;
    byId('latency').checked = s.low_latency_mode;
    byId('relay').checked = s.roles.relay;
    byId('exit').checked = s.roles.exit;
    byId('settings').hidden = false;
    byId('hist').textContent = message || JSON.stringify({conflicts:s.setting_conflicts, history:s.route_history}, null, 2);
  } catch (e) {
    byId('out').replaceChildren();
    byId('settings').hidden = true;
    byId('hist').textContent = String(e);
  }
}
async function apply(path, body) {
  try { await request(path, body); await loadStatus(); }
  catch (e) { await loadStatus(String(e)); }
}
byId('save-profile').onclick = () => apply('profile', {preferred_profile:byId('profile').value, low_latency_mode:byId('latency').checked});
byId('save-roles').onclick = () => apply('roles', {relay:byId('relay').checked, exit:byId('exit').checked});
byId('refresh').onclick = () => loadStatus();
"#;
