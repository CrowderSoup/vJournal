//! Images in notes. The editor shows `![[photo.png]]` from this computer's
//! copy of the vault, loaded from `vjfile://localhost/?vault=…&path=…`
//! (`http://vjfile.localhost/…` where the webview needs http). The daemon
//! says where the file is, downloading it first when only its metadata is
//! here; the webview never reads the disk or learns a file path.

use std::path::PathBuf;
use tauri::{
    http::{header, Request, Response, StatusCode},
    Runtime, UriSchemeContext, UriSchemeResponder, Url,
};
use vj_ipc::{Call, Client};

pub const SCHEME: &str = "vjfile";

/// Only images: the editor draws nothing else, and nothing else should
/// load from here.
pub fn content_type(path: &str) -> Option<&'static str> {
    let ext = path.rsplit_once('.')?.1.to_ascii_lowercase();
    Some(match ext.as_str() {
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        "webp" => "image/webp",
        "avif" => "image/avif",
        "bmp" => "image/bmp",
        "svg" => "image/svg+xml",
        "heic" => "image/heic",
        _ => return None,
    })
}

/// The vault and the file a request names.
pub fn parse(uri: &str) -> Option<(PathBuf, String)> {
    let url = Url::parse(uri).ok()?;
    let mut vault = None;
    let mut path = None;
    for (key, value) in url.query_pairs() {
        match &*key {
            "vault" => vault = Some(PathBuf::from(value.into_owned())),
            "path" => path = Some(value.into_owned()),
            _ => {}
        }
    }
    let vault = vault.filter(|v| v.is_absolute())?;
    Some((vault, path.filter(|p| !p.is_empty())?))
}

fn reply(status: StatusCode) -> Response<Vec<u8>> {
    Response::builder()
        .status(status)
        .body(Vec::new())
        .expect("a bodyless response")
}

async fn serve(uri: String) -> Response<Vec<u8>> {
    let Some((vault, path)) = parse(&uri) else {
        return reply(StatusCode::BAD_REQUEST);
    };
    let Some(kind) = content_type(&path) else {
        return reply(StatusCode::FORBIDDEN);
    };
    let Ok(client) = Client::open(vault.join(".vj")) else {
        return reply(StatusCode::SERVICE_UNAVAILABLE);
    };
    let found = match client.request(Call::AttachmentPath { path }).await {
        Ok(value) => serde_json::from_value::<PathBuf>(value).ok(),
        Err(_) => None,
    };
    let Some(found) = found else {
        return reply(StatusCode::NOT_FOUND);
    };
    // The daemon resolved it inside the vault; still, never serve
    // anything outside it.
    let inside = match (std::fs::canonicalize(&found), std::fs::canonicalize(&vault)) {
        (Ok(found), Ok(vault)) => found.starts_with(vault),
        _ => false,
    };
    if !inside {
        return reply(StatusCode::FORBIDDEN);
    }
    let Ok(bytes) = tokio::fs::read(&found).await else {
        return reply(StatusCode::NOT_FOUND);
    };
    Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, kind)
        .header(header::X_CONTENT_TYPE_OPTIONS, "nosniff")
        .header(header::CACHE_CONTROL, "no-cache")
        // An SVG opened on its own runs no script.
        .header(
            header::CONTENT_SECURITY_POLICY,
            "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        )
        .body(bytes)
        .unwrap_or_else(|_| reply(StatusCode::INTERNAL_SERVER_ERROR))
}

pub fn handle<R: Runtime>(
    context: UriSchemeContext<'_, R>,
    request: Request<Vec<u8>>,
    responder: UriSchemeResponder,
) {
    if context.webview_label() != "main" {
        responder.respond(reply(StatusCode::FORBIDDEN));
        return;
    }
    let uri = request.uri().to_string();
    tauri::async_runtime::spawn(async move {
        responder.respond(serve(uri).await);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_images_are_served() {
        assert_eq!(content_type("Trips/beach.PNG"), Some("image/png"));
        assert_eq!(content_type("a.jpeg"), Some("image/jpeg"));
        assert_eq!(content_type("report.pdf"), None);
        assert_eq!(content_type("page.html"), None);
        assert_eq!(content_type("README"), None);
    }

    #[test]
    fn a_request_names_an_absolute_vault_and_a_path() {
        let (vault, path) =
            parse("vjfile://localhost/?vault=%2Fhome%2Fa%2FNotes&path=Trips%2Fmy%20beach.png")
                .unwrap();
        assert_eq!(vault, PathBuf::from("/home/a/Notes"));
        assert_eq!(path, "Trips/my beach.png");
        let (_, path) = parse("http://vjfile.localhost/?vault=%2Fv&path=a.png").unwrap();
        assert_eq!(path, "a.png");
        assert!(parse("vjfile://localhost/?vault=relative&path=a.png").is_none());
        assert!(parse("vjfile://localhost/?vault=%2Fv").is_none());
        assert!(parse("vjfile://localhost/?vault=%2Fv&path=").is_none());
    }
}
