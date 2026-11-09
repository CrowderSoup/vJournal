use anyhow::{bail, Context, Result};
use serde::{Deserialize, Serialize};
use std::{fs, io::Write, path::Path};
use vj_model::{Device, Token};
#[derive(Clone, Serialize, Deserialize)]
pub struct Config {
    pub server: String,
    pub device: Device,
    pub storage: String,
}
pub fn read_config(state: &Path) -> Result<Option<Config>> {
    let path = state.join("config.json");
    no_symlink(&path)?;
    match fs::read(&path) {
        Ok(data) => Ok(Some(serde_json::from_slice(&data)?)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.into()),
    }
}
fn no_symlink(path: &Path) -> Result<()> {
    if path
        .symlink_metadata()
        .is_ok_and(|m| m.file_type().is_symlink())
    {
        bail!("refusing credential/config symlink");
    }
    Ok(())
}
#[cfg(any(target_os = "linux", target_os = "macos", target_os = "windows"))]
fn entry(config: &Config) -> Result<keyring::Entry> {
    Ok(keyring::Entry::new(
        "vjournal-vj",
        &format!("{}:{}", config.server, config.device.id),
    )?)
}
/// No OS keyring here (Android): only the explicit private-file mode works,
/// which on Android lives in the app's sandboxed storage.
#[cfg(not(any(target_os = "linux", target_os = "macos", target_os = "windows")))]
fn entry(_config: &Config) -> Result<NoKeyring> {
    bail!("no OS keyring on this platform")
}
#[cfg(not(any(target_os = "linux", target_os = "macos", target_os = "windows")))]
struct NoKeyring;
#[cfg(not(any(target_os = "linux", target_os = "macos", target_os = "windows")))]
impl NoKeyring {
    fn set_password(&self, _: &str) -> Result<()> {
        unreachable!()
    }
    fn get_password(&self) -> Result<String> {
        unreachable!()
    }
}
/// File storage is opt-in, never a silent downgrade. No secret values appear in errors.
pub fn save(state: &Path, mut config: Config, token: &Token, allow_file: bool) -> Result<Config> {
    let serialized = serde_json::to_string(token)?;
    let stored =
        entry(&config).and_then(|e| e.set_password(&serialized).map_err(anyhow::Error::from));
    if stored.is_ok() {
        config.storage = "keyring".into();
    } else if allow_file {
        config.storage = "file".into();
        private_write(&state.join("credentials.json"), serialized.as_bytes())?;
    } else {
        bail!("OS keyring unavailable. Re-run with --allow-file-storage to explicitly permit a private local credential file");
    }
    private_write(
        &state.join("config.json"),
        &serde_json::to_vec_pretty(&config)?,
    )?;
    Ok(config)
}
pub fn token(state: &Path, config: &Config) -> Result<Token> {
    let value = match config.storage.as_str() {
        "keyring" => entry(config)?
            .get_password()
            .map_err(|_| anyhow::anyhow!("cannot read OS keyring; run vj login again"))?,
        "file" => {
            let p = state.join("credentials.json");
            no_symlink(&p)?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                if fs::metadata(&p)?.permissions().mode() & 0o077 != 0 {
                    bail!("credential file must have mode 0600");
                }
            }
            fs::read_to_string(p).context("cannot read credential file")?
        }
        _ => bail!("unknown credential storage mode"),
    };
    serde_json::from_str(&value)
        .map_err(|_| anyhow::anyhow!("invalid saved credential; log in again"))
}
/// Refresh never downgrades the previously selected storage backend.
pub fn update_token(state: &Path, config: &Config, token: &Token) -> Result<()> {
    let serialized = serde_json::to_string(token)?;
    match config.storage.as_str() {
        "keyring" => entry(config)?
            .set_password(&serialized)
            .map_err(|_| anyhow::anyhow!("cannot persist refreshed credentials"))?,
        "file" => private_write(&state.join("credentials.json"), serialized.as_bytes())?,
        _ => bail!("unknown credential storage mode"),
    }
    Ok(())
}
fn private_write(path: &Path, bytes: &[u8]) -> Result<()> {
    no_symlink(path)?;
    let mut f = tempfile::NamedTempFile::new_in(path.parent().context("missing parent")?)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        f.as_file()
            .set_permissions(fs::Permissions::from_mode(0o600))?;
    }
    f.write_all(bytes)?;
    f.as_file().sync_all()?;
    f.persist(path)
        .map_err(|_| anyhow::anyhow!("could not save credentials/config"))?;
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn private_file_permissions() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("config");
        private_write(&p, b"fixture").unwrap();
        assert_eq!(fs::read(&p).unwrap(), b"fixture");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(p).unwrap().permissions().mode() & 0o777, 0o600);
        }
    }
    #[cfg(unix)]
    #[test]
    fn refuses_credential_symlink() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("config");
        std::os::unix::fs::symlink("/tmp/vj-auth-target", &p).unwrap();
        assert!(private_write(&p, b"fixture").is_err());
    }
}
