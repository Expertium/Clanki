// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::sync::sync_collection_response::ChangesRequired;
use anki_proto::sync::sync_status_response::Required;
use anki_proto::sync::MediaSyncStatusResponse;
use anki_proto::sync::SyncStatusResponse;
use futures::future::AbortHandle;
use futures::future::AbortRegistration;
use futures::future::Abortable;
use reqwest::Url;

use super::Backend;
use crate::prelude::*;
use crate::services::BackendCollectionService;
use crate::sync::collection::normal::ClientSyncState;
use crate::sync::collection::normal::SyncActionRequired;
use crate::sync::collection::normal::SyncOutput;
use crate::sync::collection::progress::sync_abort;
use crate::sync::collection::status::online_sync_status_check;
use crate::sync::http_client::HttpSyncClient;
use crate::sync::login::sync_login;
use crate::sync::login::SyncAuth;

#[derive(Default)]
pub(super) struct SyncState {
    remote_sync_status: RemoteSyncStatus,
    media_sync_abort: Option<AbortHandle>,
}

#[derive(Default, Debug)]
pub(super) struct RemoteSyncStatus {
    pub last_check: TimestampSecs,
    pub last_response: Required,
}

impl RemoteSyncStatus {
    pub(super) fn update(&mut self, required: Required) {
        self.last_check = TimestampSecs::now();
        self.last_response = required
    }
}

impl From<SyncOutput> for anki_proto::sync::SyncCollectionResponse {
    fn from(o: SyncOutput) -> Self {
        anki_proto::sync::SyncCollectionResponse {
            host_number: o.host_number,
            server_message: o.server_message,
            new_endpoint: o.new_endpoint,
            required: match o.required {
                SyncActionRequired::NoChanges => ChangesRequired::NoChanges as i32,
                SyncActionRequired::FullSyncRequired {
                    upload_ok,
                    download_ok,
                } => {
                    if !upload_ok {
                        ChangesRequired::FullDownload as i32
                    } else if !download_ok {
                        ChangesRequired::FullUpload as i32
                    } else {
                        ChangesRequired::FullSync as i32
                    }
                }
                SyncActionRequired::NormalSyncRequired => ChangesRequired::NormalSync as i32,
            },
            server_media_usn: o.server_media_usn.0,
            remote_collection_changed: o.remote_collection_changed,
            remote_review_ids: o.remote_review_ids.into_iter().map(|id| id.0).collect(),
            remote_non_review_collection_changed: o.remote_non_review_collection_changed,
            algorithm_changed_to: o
                .algorithm_changed
                .map(|change| change.algorithm.stored_name().to_string())
                .unwrap_or_default(),
            algorithm_changed_by_fsrs_off: o
                .algorithm_changed
                .is_some_and(|change| change.fsrs_turned_off),
            collection_modified_before: o.collection_modified_before.0,
            collection_modified_after: o.collection_modified_after.0,
        }
    }
}

impl TryFrom<anki_proto::sync::SyncAuth> for SyncAuth {
    type Error = AnkiError;

    fn try_from(value: anki_proto::sync::SyncAuth) -> std::result::Result<Self, Self::Error> {
        Ok(SyncAuth {
            hkey: value.hkey,
            endpoint: value
                .endpoint
                .map(|v| {
                    Url::try_from(v.as_str())
                        // Without the next line, incomplete URLs like computer.local without the http://
                        // are detected but URLs like computer.local:8000 are not.
                        // By calling join() now, these URLs are detected too and later code that
                        // uses and unwraps the result of join() doesn't panic
                        .and_then(|x| x.join("./"))
                        .or_invalid("Invalid sync server specified. Please check the preferences.")
                })
                .transpose()?,
            io_timeout_secs: value.io_timeout_secs,
        })
    }
}

impl crate::services::BackendSyncService for Backend {
    fn sync_media(&self, input: anki_proto::sync::SyncAuth) -> Result<()> {
        let auth = input.try_into()?;
        self.sync_media_in_background(auth, None)
    }

    fn media_sync_status(&self) -> Result<MediaSyncStatusResponse> {
        self.get_media_sync_status()
    }

    fn abort_sync(&self) -> Result<()> {
        if let Some(handle) = self.sync_abort.lock().unwrap().take() {
            handle.abort();
        }
        Ok(())
    }

    /// Abort the media sync. Does not wait for completion.
    fn abort_media_sync(&self) -> Result<()> {
        let guard = self.state.lock().unwrap();
        if let Some(handle) = &guard.sync.media_sync_abort {
            handle.abort();
        }
        Ok(())
    }

    fn sync_login(
        &self,
        input: anki_proto::sync::SyncLoginRequest,
    ) -> Result<anki_proto::sync::SyncAuth> {
        self.sync_login_inner(input)
    }

    fn sync_status(
        &self,
        input: anki_proto::sync::SyncAuth,
    ) -> Result<anki_proto::sync::SyncStatusResponse> {
        self.sync_status_inner(input)
    }

    fn sync_collection(
        &self,
        input: anki_proto::sync::SyncCollectionRequest,
    ) -> Result<anki_proto::sync::SyncCollectionResponse> {
        self.sync_collection_inner(input)
    }

    fn full_upload_or_download(
        &self,
        input: anki_proto::sync::FullUploadOrDownloadRequest,
    ) -> Result<()> {
        self.full_sync_inner(
            input.auth.or_invalid("missing auth")?,
            input.server_usn.map(Usn),
            input.upload,
        )?;
        Ok(())
    }

    fn set_custom_certificate(
        &self,
        _input: anki_proto::generic::String,
    ) -> Result<anki_proto::generic::Bool> {
        #[cfg(feature = "rustls")]
        return Ok(self.set_custom_certificate_inner(_input.val).is_ok().into());
        #[cfg(not(feature = "rustls"))]
        return Ok(false.into());
    }
}

impl Backend {
    /// Return a handle for regular (non-media) syncing.
    #[allow(clippy::type_complexity)]
    fn sync_abort_handle(
        &self,
    ) -> Result<(
        scopeguard::ScopeGuard<Backend, impl FnOnce(Backend)>,
        AbortRegistration,
    )> {
        let (abort_handle, abort_reg) = AbortHandle::new_pair();
        // Register the new abort_handle.
        self.sync_abort.lock().unwrap().replace(abort_handle);
        // Clear the abort handle after the caller is done and drops the guard.
        let guard = scopeguard::guard(self.clone(), |backend| {
            backend.sync_abort.lock().unwrap().take();
        });
        Ok((guard, abort_reg))
    }

    pub(super) fn sync_media_in_background(
        &self,
        auth: SyncAuth,
        server_usn: Option<Usn>,
    ) -> Result<()> {
        let mut task = self.media_sync_task.lock().unwrap();
        if let Some(handle) = &*task {
            if !handle.is_finished() {
                // already running
                return Ok(());
            }
            // clean up
            task.take();
        }
        let (abort_handle, abort_reg) = AbortHandle::new_pair();
        self.state.lock().unwrap().sync.media_sync_abort = Some(abort_handle);
        let backend = self.clone();
        *task = Some(std::thread::spawn(move || {
            backend.sync_media_blocking(auth, server_usn, abort_reg)
        }));
        Ok(())
    }

    /// True if active. Will throw if terminated with error.
    fn get_media_sync_status(&self) -> Result<MediaSyncStatusResponse> {
        let mut task = self.media_sync_task.lock().unwrap();
        let active = if let Some(handle) = &*task {
            if !handle.is_finished() {
                true
            } else {
                match task.take().unwrap().join() {
                    Ok(inner_result) => inner_result?,
                    Err(panic) => invalid_input!("{:?}", panic),
                };
                false
            }
        } else {
            false
        };
        let progress = self.latest_progress()?;
        let progress = progress.value.and_then(|value| match value {
            anki_proto::collection::progress::Value::MediaSync(progress) => Some(progress),
            _ => None,
        });
        Ok(MediaSyncStatusResponse { active, progress })
    }

    pub(super) fn sync_media_blocking(
        &self,
        auth: SyncAuth,
        server_usn: Option<Usn>,
        abort_reg: AbortRegistration,
    ) -> Result<()> {
        let _clear_abort_handle = scopeguard::guard(self.clone(), |backend| {
            backend.state.lock().unwrap().sync.media_sync_abort.take();
        });

        // start the sync
        let (mgr, progress) = {
            let mut col = self.col.lock().unwrap();
            let col = col.as_mut().ok_or(AnkiError::CollectionNotOpen)?;
            (col.media()?, col.new_progress_handler())
        };
        let rt = self.runtime_handle();
        let sync_fut = mgr.sync_media(progress, auth, self.web_client().clone(), server_usn);
        let abortable_sync = Abortable::new(sync_fut, abort_reg);
        let result = rt.block_on(abortable_sync);

        // return result
        match result {
            Ok(sync_result) => sync_result,
            Err(_) => {
                // aborted sync
                Err(AnkiError::Interrupted)
            }
        }
    }

    /// Abort the media sync. Won't return until aborted.
    pub(super) fn abort_media_sync_and_wait(&self) {
        let guard = self.state.lock().unwrap();
        if let Some(handle) = &guard.sync.media_sync_abort {
            handle.abort();
            self.progress_state.lock().unwrap().want_abort = true;
        }
        drop(guard);

        // block until it aborts

        while self.state.lock().unwrap().sync.media_sync_abort.is_some() {
            std::thread::sleep(std::time::Duration::from_millis(100));
            self.progress_state.lock().unwrap().want_abort = true;
        }
    }

    pub(super) fn sync_login_inner(
        &self,
        input: anki_proto::sync::SyncLoginRequest,
    ) -> Result<anki_proto::sync::SyncAuth> {
        let (_guard, abort_reg) = self.sync_abort_handle()?;

        let rt = self.runtime_handle();
        let sync_fut = sync_login(
            input.username,
            input.password,
            input.endpoint.clone(),
            self.web_client(),
        );
        let abortable_sync = Abortable::new(sync_fut, abort_reg);
        let ret = match rt.block_on(abortable_sync) {
            Ok(sync_result) => sync_result,
            Err(_) => Err(AnkiError::Interrupted),
        };
        ret.map(|a| anki_proto::sync::SyncAuth {
            hkey: a.hkey,
            endpoint: input.endpoint,
            io_timeout_secs: None,
        })
    }

    pub(super) fn sync_status_inner(
        &self,
        input: anki_proto::sync::SyncAuth,
    ) -> Result<anki_proto::sync::SyncStatusResponse> {
        // any local changes mean we can skip the network round-trip
        let req = self.with_col(|col| col.sync_status_offline())?;
        if req != Required::NoChanges {
            return Ok(status_response_from_required(req));
        }

        // return cached server response if only a short time has elapsed
        {
            let guard = self.state.lock().unwrap();
            if guard.sync.remote_sync_status.last_check.elapsed_secs() < 300 {
                return Ok(status_response_from_required(
                    guard.sync.remote_sync_status.last_response,
                ));
            }
        }

        // fetch and cache result
        let auth = input.try_into()?;
        let rt = self.runtime_handle();
        let time_at_check_begin = TimestampSecs::now();
        let local = self.with_col(|col| col.sync_meta())?;
        let mut client = HttpSyncClient::new(auth, self.web_client());
        let state = rt.block_on(online_sync_status_check(local, &mut client))?;
        {
            let mut guard = self.state.lock().unwrap();
            // On startup, the sync status check will block on network access,
            // and then automatic syncing begins, taking hold of the
            // mutex. By the time we reach here, our network status
            // may be out of date, so we discard it if stale.
            if guard.sync.remote_sync_status.last_check < time_at_check_begin {
                guard.sync.remote_sync_status.last_check = time_at_check_begin;
                guard.sync.remote_sync_status.last_response = state.required.into();
            }
        }

        Ok(state.into())
    }

    pub(super) fn sync_collection_inner(
        &self,
        input: anki_proto::sync::SyncCollectionRequest,
    ) -> Result<anki_proto::sync::SyncCollectionResponse> {
        let auth: SyncAuth = input.auth.or_invalid("missing auth")?.try_into()?;
        let (_guard, abort_reg) = self.sync_abort_handle()?;

        let rt = self.runtime_handle();
        let client = self.web_client();
        let auth2 = auth.clone();

        let ret = self.with_col(|col| {
            let sync_fut = col.normal_sync(auth.clone(), client.clone());
            let abortable_sync = Abortable::new(sync_fut, abort_reg);

            match rt.block_on(abortable_sync) {
                Ok(sync_result) => sync_result,
                Err(_) => {
                    // if the user aborted, we'll need to clean up the
                    // transaction
                    col.storage.rollback_trx()?;
                    // and tell AnkiWeb to clean up
                    let _handle = std::thread::spawn(move || {
                        let _ = rt.block_on(sync_abort(auth, client));
                    });

                    Err(AnkiError::Interrupted)
                }
            }
        });

        let output: SyncOutput = ret?;

        if input.sync_media
            && !matches!(output.required, SyncActionRequired::FullSyncRequired { .. })
        {
            self.sync_media_in_background(auth2, Some(output.server_media_usn))?;
        }

        self.state
            .lock()
            .unwrap()
            .sync
            .remote_sync_status
            .update(output.required.into());
        Ok(output.into())
    }

    pub(super) fn full_sync_inner(
        &self,
        input: anki_proto::sync::SyncAuth,
        server_usn: Option<Usn>,
        upload: bool,
    ) -> Result<()> {
        let auth: SyncAuth = input.try_into()?;
        let auth2 = auth.clone();
        self.abort_media_sync_and_wait();

        let rt = self.runtime_handle();

        let mut col = self.col.lock().unwrap();
        let col_inner = col.take().ok_or(AnkiError::CollectionNotOpen)?;

        let (_guard, abort_reg) = self.sync_abort_handle()?;

        let mut builder = col_inner.as_builder();

        let result = if upload {
            let sync_fut = col_inner.full_upload(auth, self.web_client().clone());
            let abortable_sync = Abortable::new(sync_fut, abort_reg);
            rt.block_on(abortable_sync)
        } else {
            let sync_fut = col_inner.full_download(auth, self.web_client().clone());
            let abortable_sync = Abortable::new(sync_fut, abort_reg);
            rt.block_on(abortable_sync)
        };

        // ensure re-opened regardless of outcome
        col.replace(builder.build()?);

        let result = match result {
            Ok(sync_result) => {
                if sync_result.is_ok() {
                    self.state
                        .lock()
                        .unwrap()
                        .sync
                        .remote_sync_status
                        .update(Required::NoChanges);
                }
                sync_result
            }
            Err(_) => Err(AnkiError::Interrupted),
        };

        if result.is_ok() && server_usn.is_some() {
            self.sync_media_in_background(auth2, server_usn)?;
        }

        result
    }
}

fn status_response_from_required(required: Required) -> SyncStatusResponse {
    SyncStatusResponse {
        required: required.into(),
        new_endpoint: None,
    }
}

impl From<ClientSyncState> for SyncStatusResponse {
    fn from(r: ClientSyncState) -> Self {
        SyncStatusResponse {
            required: Required::from(r.required).into(),
            new_endpoint: r.new_endpoint,
        }
    }
}

impl From<SyncActionRequired> for Required {
    fn from(r: SyncActionRequired) -> Self {
        match r {
            SyncActionRequired::NoChanges => Required::NoChanges,
            SyncActionRequired::FullSyncRequired { .. } => Required::FullSync,
            SyncActionRequired::NormalSyncRequired => Required::NormalSync,
        }
    }
}

#[cfg(test)]
#[allow(unused_must_use)]
mod tests {
    use anki_i18n::I18n;

    use super::*;
    use crate::services::BackendSyncService;
    use crate::sync::collection::normal::AlgorithmChangedBySync;

    fn sync_output(
        required: SyncActionRequired,
        algorithm_changed: Option<AlgorithmChangedBySync>,
    ) -> SyncOutput {
        SyncOutput {
            required,
            server_message: "message".into(),
            host_number: 7,
            new_endpoint: Some("https://example.com/sync/".into()),
            server_media_usn: Usn(3),
            remote_collection_changed: true,
            remote_review_ids: vec![RevlogId(42)],
            remote_non_review_collection_changed: true,
            algorithm_changed,
            collection_modified_before: TimestampMillis(10),
            collection_modified_after: TimestampMillis(20),
        }
    }

    #[test]
    fn sync_conversions_and_local_wrappers() -> Result<()> {
        let cases = [
            (SyncActionRequired::NoChanges, ChangesRequired::NoChanges),
            (
                SyncActionRequired::FullSyncRequired {
                    upload_ok: false,
                    download_ok: true,
                },
                ChangesRequired::FullDownload,
            ),
            (
                SyncActionRequired::FullSyncRequired {
                    upload_ok: true,
                    download_ok: false,
                },
                ChangesRequired::FullUpload,
            ),
            (
                SyncActionRequired::FullSyncRequired {
                    upload_ok: true,
                    download_ok: true,
                },
                ChangesRequired::FullSync,
            ),
            (
                SyncActionRequired::NormalSyncRequired,
                ChangesRequired::NormalSync,
            ),
        ];
        for (required, expected) in cases {
            let payload: anki_proto::sync::SyncCollectionResponse =
                sync_output(required, None).into();
            assert_eq!(payload.required, expected as i32);
            assert_eq!(payload.host_number, 7);
            assert_eq!(payload.remote_review_ids, vec![42]);
            assert_eq!(payload.collection_modified_after, 20);
            let status = status_response_from_required(required.into());
            assert_eq!(status.required, Required::from(required) as i32);
        }
        let fsrs_off: anki_proto::sync::SyncCollectionResponse = sync_output(
            SyncActionRequired::NoChanges,
            Some(AlgorithmChangedBySync {
                algorithm: crate::deckconfig::algorithm::SchedulingAlgorithm::Fsrs7,
                fsrs_turned_off: true,
            }),
        )
        .into();
        assert_eq!(fsrs_off.algorithm_changed_to, "fsrs7");
        assert!(fsrs_off.algorithm_changed_by_fsrs_off);
        let sync_auth = SyncAuth::try_from(anki_proto::sync::SyncAuth {
            hkey: "key".into(),
            endpoint: Some("https://example.com/sync/".into()),
            io_timeout_secs: Some(5),
        })?;
        assert!(sync_auth.endpoint.is_some());
        assert!(SyncAuth::try_from(anki_proto::sync::SyncAuth {
            hkey: "key".into(),
            endpoint: Some("not a url".into()),
            io_timeout_secs: Some(5),
        })
        .is_err());
        let no_endpoint = SyncAuth::try_from(anki_proto::sync::SyncAuth {
            hkey: "key".into(),
            endpoint: None,
            io_timeout_secs: Some(5),
        })?;
        assert!(no_endpoint.endpoint.is_none());

        let backend = Backend::new(I18n::template_only(), false);
        BackendSyncService::abort_sync(&backend)?;
        BackendSyncService::abort_media_sync(&backend)?;
        let status = BackendSyncService::media_sync_status(&backend)?;
        assert!(!status.active);
        BackendSyncService::set_custom_certificate(
            &backend,
            anki_proto::generic::String { val: String::new() },
        )?;
        let _ = BackendSyncService::sync_status(&backend, anki_proto::sync::SyncAuth::default());
        let missing_auth = BackendSyncService::sync_collection(
            &backend,
            anki_proto::sync::SyncCollectionRequest::default(),
        );
        assert!(missing_auth.is_err());
        let missing_upload_auth = BackendSyncService::full_upload_or_download(
            &backend,
            anki_proto::sync::FullUploadOrDownloadRequest::default(),
        );
        assert!(missing_upload_auth.is_err());
        let invalid_media_auth = BackendSyncService::sync_media(
            &backend,
            anki_proto::sync::SyncAuth {
                hkey: "key".into(),
                endpoint: Some("not a url".into()),
                io_timeout_secs: Some(1),
            },
        );
        assert!(invalid_media_auth.is_err());
        Ok(())
    }
}
