//! Attaching a photo or a PDF in the app (vTodo #373): the bytes come from
//! the webview as the raw body of `add_attachment`, too big for the
//! daemon's bounded JSON frames. The shell checks them as the server does,
//! takes the location out (vj_model::exif), asks the daemon for a free name
//! and writes the file there, as if it were dropped into the vault; the
//! daemon's next sync uploads it. The webview gets back the name to embed,
//! never a path.

use std::{io::Write, path::PathBuf};
use tauri::{ipc::InvokeBody, ipc::Request, WebviewWindow};
use vj_ipc::Call;

use crate::{client, failure, Failure};

/// "%20" and friends, from encodeURIComponent.
pub fn decode(raw: &str) -> Option<String> {
    let bytes = raw.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            let hex = std::str::from_utf8(bytes.get(i + 1..i + 3)?).ok()?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out).ok()
}

fn header(request: &Request<'_>, name: &str) -> Result<String, Failure> {
    request
        .headers()
        .get(name)
        .and_then(|v| v.to_str().ok())
        .and_then(decode)
        .ok_or_else(|| failure(400, "missing file name or vault"))
}

#[tauri::command]
pub async fn add_attachment(
    window: WebviewWindow,
    request: Request<'_>,
) -> Result<String, Failure> {
    let InvokeBody::Raw(bytes) = request.body() else {
        return Err(failure(400, "expected the file's bytes"));
    };
    let name = header(&request, "x-name")?;
    let vault = header(&request, "x-vault")?;
    vj_model::exif::check_attachment(&name, bytes).map_err(|why| failure(422, &why))?;
    let data = vj_model::exif::strip_location(bytes)
        .map_err(|_| failure(422, "That image is damaged and can't be read."))?;
    let client = client(&window, &vault)?;
    let root = std::fs::canonicalize(&vault).map_err(|_| failure(422, "vault unavailable"))?;
    // Another attach can take the same name in between: ask again.
    for _ in 0..3 {
        let place = client
            .request(Call::NewAttachment { name: name.clone() })
            .await
            .map_err(|_| failure(503, "Sync engine unavailable; the file wasn't added."))?;
        let (Some(path), Some(file)) = (place["path"].as_str(), place["file"].as_str()) else {
            return Err(failure(503, "Sync engine gave no place for the file"));
        };
        let file = PathBuf::from(file);
        let parent = file
            .parent()
            .and_then(|p| std::fs::create_dir_all(p).ok().map(|_| p))
            .and_then(|p| std::fs::canonicalize(p).ok());
        if !parent.is_some_and(|p| p.starts_with(&root)) {
            return Err(failure(403, "not inside the vault"));
        }
        match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&file)
        {
            Ok(mut out) => {
                out.write_all(&data)
                    .and_then(|_| out.sync_all())
                    .map_err(|_| failure(507, "Couldn't write the file"))?;
                let _ = client.request(Call::SyncNow).await;
                return Ok(path.rsplit('/').next().unwrap_or(path).to_string());
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(_) => return Err(failure(507, "Couldn't write the file")),
        }
    }
    Err(failure(409, "Couldn't find a free name for the file"))
}

#[cfg(test)]
mod tests {
    use super::decode;

    #[test]
    fn names_come_percent_encoded() {
        assert_eq!(
            decode("My%20beach%20%C3%A9.jpg").as_deref(),
            Some("My beach é.jpg")
        );
        assert_eq!(decode("plain.png").as_deref(), Some("plain.png"));
        assert_eq!(decode("bad%zz"), None);
        assert_eq!(decode("cut%2"), None);
    }
}
