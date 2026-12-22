// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::media::AddMediaFromUrlRequest;
use anki_proto::media::AddMediaFromUrlResponse;

use crate::backend::Backend;
use crate::editor::retrieve_url;
use crate::error;

impl crate::services::BackendMediaService for Backend {
    fn add_media_from_url(
        &self,
        input: AddMediaFromUrlRequest,
    ) -> error::Result<AddMediaFromUrlResponse> {
        let mut guard = self.col.lock().unwrap();
        let col = guard.as_mut().unwrap();
        let media = col.media()?;
        self.runtime_handle().block_on(async move {
            let response = match retrieve_url(&input.url).await {
                Ok((filename, data)) => {
                    media
                        .add_file(&filename, &data)
                        .map(|fname| fname.to_string())?;
                    AddMediaFromUrlResponse {
                        filename: Some(filename),
                        error: None,
                    }
                }
                Err(e) => AddMediaFromUrlResponse {
                    filename: None,
                    error: Some(e.message(col.tr())),
                },
            };
            Ok(response)
        })
    }
}

#[cfg(test)]
mod tests {
    use std::io::Read;
    use std::io::Write;
    use std::net::TcpListener;

    use anki_i18n::I18n;

    use super::*;
    use crate::services::BackendCollectionService;
    use crate::services::BackendMediaService;

    #[test]
    fn backend_media_add_from_url_handles_success_and_error() -> error::Result<()> {
        let dir = tempfile::tempdir()?;
        let backend = Backend::new(I18n::template_only(), false);
        let col_path = dir.path().join("collection.anki2");
        let media_folder = dir.path().join("media");
        let media_db = dir.path().join("media.db2");
        BackendCollectionService::open_collection(
            &backend,
            anki_proto::collection::OpenCollectionRequest {
                collection_path: col_path.to_string_lossy().into_owned(),
                media_folder_path: media_folder.to_string_lossy().into_owned(),
                media_db_path: media_db.to_string_lossy().into_owned(),
            },
        )?;

        let listener = TcpListener::bind("127.0.0.1:0")?;
        let addr = listener.local_addr()?;
        let server = std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 1024];
                let _ = stream.read(&mut buf);
                let body = b"hello";
                let _ = write!(
                    stream,
                    "HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                );
                let _ = stream.write_all(body);
            }
        });
        let response = BackendMediaService::add_media_from_url(
            &backend,
            AddMediaFromUrlRequest {
                url: format!("http://{addr}/remote-image"),
            },
        )?;
        assert_eq!(response.filename.as_deref(), Some("remote-image.png"));
        assert!(response.error.is_none());
        server.join().unwrap();

        let failed = BackendMediaService::add_media_from_url(
            &backend,
            AddMediaFromUrlRequest {
                url: "file:///definitely/missing-media-file.png".into(),
            },
        )?;
        assert!(failed.error.is_some());
        BackendCollectionService::close_collection(&backend, Default::default())?;
        Ok(())
    }
}
