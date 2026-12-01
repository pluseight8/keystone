use std::net::{IpAddr, Ipv4Addr};

use keystone_node::{start_control_server, ControlServerHandle, KeystoneNode, NodeConfig};
use keystone_proto::identity::NodeIdentity;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

async fn exchange(control: &ControlServerHandle, request: &str) -> (u16, String) {
    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        let mut socket = TcpStream::connect(control.addr).await.unwrap();
        socket.write_all(request.as_bytes()).await.unwrap();
        let mut response = String::new();
        socket.read_to_string(&mut response).await.unwrap();
        let status = response.split_whitespace().nth(1).unwrap().parse().unwrap();
        (status, response)
    })
    .await
    .expect("local request timed out")
}

fn request(method: &str, path: &str, host: &str, headers: &str, body: &str) -> String {
    format!("{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {}\r\n{headers}\r\n{body}", body.len())
}

#[tokio::test]
async fn control_requires_local_origin_then_token_and_never_grants_cors() {
    let node = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("control fixture"),
    )
    .await
    .unwrap();
    let control = start_control_server(node.clone(), 0).await.unwrap();
    assert_eq!(control.addr.ip(), IpAddr::V4(Ipv4Addr::LOCALHOST));

    let host = control.addr.to_string();
    let root = request("GET", "/", &host, "Sec-Fetch-Site: none\r\n", "");
    let (status, response) = exchange(&control, &root).await;
    assert_eq!(status, 200);
    let response = response.to_ascii_lowercase();
    assert!(response.contains("cache-control: no-store"));
    assert!(response.contains("x-frame-options: deny"));
    assert!(response.contains("content-security-policy: default-src 'none'"));
    assert!(response.contains("frame-ancestors 'none'"));
    assert!(!response.contains("unsafe-inline"));

    let bearer = format!("Authorization: Bearer {}\r\n", control.bearer_token);
    for (authority, browser_headers) in [
        ("foreign.invalid", ""),
        ("127.0.0.1", ""),
        (&host, "Host: foreign.invalid\r\n"),
        (&host, "Origin: http://foreign.invalid\r\n"),
        (&host, "Origin: null\r\n"),
        (&host, "Origin: http://127.0.0.1:1\r\n"),
        (&host, "Sec-Fetch-Site: cross-site\r\n"),
        (&host, "Sec-Fetch-Site: same-site\r\n"),
    ] {
        let headers = format!("{bearer}{browser_headers}");
        let denied = request("GET", "/api/status", authority, &headers, "");
        let (status, response) = exchange(&control, &denied).await;
        assert_eq!(status, 403);
        assert!(!response
            .to_ascii_lowercase()
            .contains("access-control-allow"));
    }

    let path = "/api/profile";
    let profile = r#"{"preferred_profile":"Economy","low_latency_mode":true}"#;
    let no_token = request("POST", path, &host, "", "{");
    assert_eq!(exchange(&control, &no_token).await.0, 401);
    let duplicate_token = request("POST", path, &host, &format!("{bearer}{bearer}"), profile);
    assert_eq!(exchange(&control, &duplicate_token).await.0, 401);
    let foreign_origin = format!("{bearer}Origin: http://foreign.invalid\r\n");
    let denied = request("POST", path, &host, &foreign_origin, profile);
    assert_eq!(exchange(&control, &denied).await.0, 403);
    let preflight = request("OPTIONS", path, &host, "Origin: http://foreign.invalid\r\nAccess-Control-Request-Method: POST\r\nAccess-Control-Request-Headers: authorization\r\n", "");
    let (status, response) = exchange(&control, &preflight).await;
    assert_eq!(status, 403);
    assert!(!response
        .to_ascii_lowercase()
        .contains("access-control-allow"));
    assert!(!node.snapshot().await.low_latency_mode);

    let same_origin = format!("{bearer}Origin: http://{host}\r\nSec-Fetch-Site: same-origin\r\n");
    let large_body = "x".repeat(4097);
    let denied = request("POST", path, &host, &same_origin, &large_body);
    assert_eq!(exchange(&control, &denied).await.0, 413);
    let allowed = request("POST", path, &host, &same_origin, profile);
    assert_eq!(exchange(&control, &allowed).await.0, 204);
    assert!(node.snapshot().await.low_latency_mode);

    let allowed = request("GET", "/api/status", &host, &bearer, "");
    assert_eq!(exchange(&control, &allowed).await.0, 200);
    control.shutdown();
    node.shutdown().await;
}

#[tokio::test]
async fn incomplete_local_requests_share_a_fixed_connection_budget() {
    let node = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("control budget fixture"),
    )
    .await
    .unwrap();
    let control = start_control_server(node.clone(), 0).await.unwrap();
    let mut partial = Vec::new();
    for _ in 0..32 {
        let mut socket = TcpStream::connect(control.addr).await.unwrap();
        socket.write_all(b"GET / HTTP/1.1\r\n").await.unwrap();
        partial.push(socket);
    }
    let complete = request("GET", "/", &control.addr.to_string(), "", "");
    let mut waiting = TcpStream::connect(control.addr).await.unwrap();
    waiting.write_all(complete.as_bytes()).await.unwrap();
    let mut response = Vec::new();

    assert!(tokio::time::timeout(
        std::time::Duration::from_millis(100),
        waiting.read_to_end(&mut response)
    )
    .await
    .is_err());
    assert!(response.is_empty());
    drop(partial.pop());
    tokio::time::timeout(
        std::time::Duration::from_secs(3),
        waiting.read_to_end(&mut response),
    )
    .await
    .unwrap()
    .unwrap();
    assert!(response.starts_with(b"HTTP/1.1 200"));
    drop(partial);
    control.shutdown();
    node.shutdown().await;
}
