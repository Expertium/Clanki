// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::sync::MutexGuard;

use anki_proto::generic;
use tracing::error;

use super::Backend;
use crate::collection::CollectionBuilder;
use crate::prelude::*;
use crate::progress::progress_to_proto;
use crate::services::BackendCollectionService;
use crate::storage::SchemaVersion;

impl BackendCollectionService for Backend {
    fn open_collection(&self, input: anki_proto::collection::OpenCollectionRequest) -> Result<()> {
        let mut guard = self.lock_closed_collection()?;

        let mut builder = CollectionBuilder::new(input.collection_path);
        builder
            .set_media_paths(input.media_folder_path, input.media_db_path)
            .set_server(self.server)
            .set_tr(self.tr.clone())
            .set_shared_progress_state(self.progress_state.clone());

        *guard = Some(builder.build()?);

        Ok(())
    }

    fn close_collection(
        &self,
        input: anki_proto::collection::CloseCollectionRequest,
    ) -> Result<()> {
        let desired_version = input.downgrade_to_schema11.then_some(SchemaVersion::V11);

        self.abort_media_sync_and_wait();
        let mut guard = self.lock_open_collection()?;
        let col_inner = guard.take().unwrap();

        if let Err(e) = col_inner.close(desired_version) {
            error!(" failed: {:?}", e);
        }

        Ok(())
    }

    fn create_backup(
        &self,
        input: anki_proto::collection::CreateBackupRequest,
    ) -> Result<generic::Bool> {
        // lock collection
        let mut col_lock = self.lock_open_collection()?;
        let col = col_lock.as_mut().unwrap();
        // await any previous backup first
        let mut task_lock = self.backup_task.lock().unwrap();
        if let Some(task) = task_lock.take() {
            task.join().unwrap()?;
        }
        // start the new backup
        let Some(task) = col.maybe_backup(input.backup_folder, input.force)? else {
            return Ok(false.into());
        };
        if input.wait_for_completion {
            drop(col_lock);
            task.join().unwrap()?;
        } else {
            *task_lock = Some(task);
        }
        Ok(true.into())
    }

    fn await_backup_completion(&self) -> Result<()> {
        self.await_backup_completion()?;
        Ok(())
    }

    fn latest_progress(&self) -> Result<anki_proto::collection::Progress> {
        let progress = self.progress_state.lock().unwrap().last_progress.clone();
        Ok(progress_to_proto(progress, &self.tr))
    }

    fn set_wants_abort(&self) -> Result<()> {
        self.progress_state.lock().unwrap().want_abort = true;
        Ok(())
    }
}

impl Backend {
    pub(super) fn lock_open_collection(&self) -> Result<MutexGuard<'_, Option<Collection>>> {
        let guard = self.col.lock().unwrap();
        guard
            .is_some()
            .then_some(guard)
            .ok_or(AnkiError::CollectionNotOpen)
    }

    pub(super) fn lock_closed_collection(&self) -> Result<MutexGuard<'_, Option<Collection>>> {
        let guard = self.col.lock().unwrap();
        guard
            .is_none()
            .then_some(guard)
            .ok_or(AnkiError::CollectionAlreadyOpen)
    }

    fn await_backup_completion(&self) -> Result<()> {
        if let Some(task) = self.backup_task.lock().unwrap().take() {
            task.join().unwrap()?;
        }
        Ok(())
    }
}

#[cfg(test)]
#[allow(unused_must_use)]
mod tests {
    use anki_i18n::I18n;

    use super::*;
    use crate::services::BackendCollectionService;

    #[test]
    fn backend_collection_service_wrappers() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let col_path = dir.path().join("collection.anki2");
        let media_folder = dir.path().join("media");
        let media_db = dir.path().join("media.db2");
        let backup_folder = dir.path().join("backups");
        std::fs::create_dir_all(&backup_folder)?;

        let backend = Backend::new(I18n::template_only(), false);
        BackendCollectionService::open_collection(
            &backend,
            anki_proto::collection::OpenCollectionRequest {
                collection_path: col_path.to_string_lossy().into_owned(),
                media_folder_path: media_folder.to_string_lossy().into_owned(),
                media_db_path: media_db.to_string_lossy().into_owned(),
            },
        )?;
        BackendCollectionService::latest_progress(&backend)?;
        BackendCollectionService::set_wants_abort(&backend)?;
        let first = BackendCollectionService::create_backup(
            &backend,
            anki_proto::collection::CreateBackupRequest {
                backup_folder: backup_folder.to_string_lossy().into_owned(),
                force: true,
                wait_for_completion: true,
            },
        )?;
        assert!(first.val);
        {
            let mut col_lock = backend.lock_open_collection()?;
            col_lock.as_mut().unwrap().set_modified()?;
        }
        let second = BackendCollectionService::create_backup(
            &backend,
            anki_proto::collection::CreateBackupRequest {
                backup_folder: backup_folder.to_string_lossy().into_owned(),
                force: true,
                wait_for_completion: false,
            },
        )?;
        assert!(second.val);
        BackendCollectionService::await_backup_completion(&backend)?;
        BackendCollectionService::close_collection(
            &backend,
            anki_proto::collection::CloseCollectionRequest {
                downgrade_to_schema11: false,
            },
        )?;
        Ok(())
    }
}
