// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use super::Backend;
use crate::ankihub::login::ankihub_login;
use crate::ankihub::login::ankihub_logout;
use crate::ankihub::login::LoginResponse;
use crate::prelude::*;

impl From<LoginResponse> for anki_proto::ankihub::LoginResponse {
    fn from(value: LoginResponse) -> Self {
        anki_proto::ankihub::LoginResponse {
            token: value.token.unwrap_or_default(),
        }
    }
}

impl crate::services::BackendAnkiHubService for Backend {
    fn ankihub_login(
        &self,
        input: anki_proto::ankihub::LoginRequest,
    ) -> Result<anki_proto::ankihub::LoginResponse> {
        let fut = ankihub_login(input.id, input.password, self.web_client());
        self.runtime_handle().block_on(fut).map(Into::into)
    }

    fn ankihub_logout(&self, input: anki_proto::ankihub::LogoutRequest) -> Result<()> {
        let fut = ankihub_logout(input.token, self.web_client());
        self.runtime_handle().block_on(fut)
    }
}

#[cfg(test)]
mod tests {
    use std::io::Read;
    use std::io::Write;
    use std::net::TcpListener;

    use anki_i18n::I18n;

    use super::*;
    use crate::services::BackendAnkiHubService;

    struct EnvVarGuard {
        key: &'static str,
        previous: Option<std::ffi::OsString>,
    }

    impl EnvVarGuard {
        fn set(key: &'static str, value: impl AsRef<std::ffi::OsStr>) -> Self {
            let previous = std::env::var_os(key);
            std::env::set_var(key, value);
            Self { key, previous }
        }
    }

    impl Drop for EnvVarGuard {
        fn drop(&mut self) {
            match &self.previous {
                Some(value) => std::env::set_var(self.key, value),
                None => std::env::remove_var(self.key),
            }
        }
    }

    #[test]
    fn backend_ankihub_login_and_logout_use_configured_endpoint() -> Result<()> {
        let listener = TcpListener::bind("127.0.0.1:0")?;
        let addr = listener.local_addr()?;
        let server = std::thread::spawn(move || {
            for _ in 0..2 {
                if let Ok((mut stream, _)) = listener.accept() {
                    let mut buf = [0u8; 4096];
                    let _ = stream.read(&mut buf);
                    let body = r#"{"token":"abc"}"#;
                    let _ = write!(
                        stream,
                        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                        body.len(),
                        body
                    );
                }
            }
        });
        let _env_lock = crate::tests::ENV_LOCK.lock().unwrap();
        let _env = EnvVarGuard::set("ANKIHUB_APP_URL", format!("http://{addr}/"));
        let backend = Backend::new(I18n::template_only(), false);
        let login = backend.ankihub_login(anki_proto::ankihub::LoginRequest {
            id: "user@example.com".into(),
            password: "pw".into(),
        })?;
        assert_eq!(login.token, "abc");
        backend.ankihub_logout(anki_proto::ankihub::LogoutRequest {
            token: "abc".into(),
        })?;
        server.join().unwrap();
        let empty: anki_proto::ankihub::LoginResponse = LoginResponse { token: None }.into();
        assert_eq!(empty.token, "");
        Ok(())
    }
}
