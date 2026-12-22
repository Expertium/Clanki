// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::path::Path;

use super::Backend;
use crate::import_export::package::import_colpkg;
use crate::prelude::*;
use crate::services::BackendImportExportService;

impl BackendImportExportService for Backend {
    fn export_collection_package(
        &self,
        input: anki_proto::import_export::ExportCollectionPackageRequest,
    ) -> Result<()> {
        self.abort_media_sync_and_wait();

        let mut guard = self.lock_open_collection()?;

        let col_inner = guard.take().unwrap();
        col_inner.export_colpkg(input.out_path, input.include_media, input.legacy)
    }

    fn import_collection_package(
        &self,
        input: anki_proto::import_export::ImportCollectionPackageRequest,
    ) -> Result<()> {
        let _guard = self.lock_closed_collection()?;

        import_colpkg(
            &input.backup_path,
            &input.col_path,
            Path::new(&input.media_folder),
            Path::new(&input.media_db),
            self.new_progress_handler(),
        )
    }
}

#[cfg(test)]
#[allow(unused_must_use)]
mod tests {
    use anki_i18n::I18n;

    use super::*;
    use crate::services::BackendCollectionService;

    #[test]
    fn backend_colpkg_export_and_import_wrappers() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let col_path = dir.path().join("collection.anki2");
        let media_folder = dir.path().join("media");
        let media_db = dir.path().join("media.db2");
        std::fs::create_dir_all(&media_folder)?;
        let backend = Backend::new(I18n::template_only(), false);
        BackendCollectionService::open_collection(
            &backend,
            anki_proto::collection::OpenCollectionRequest {
                collection_path: col_path.to_string_lossy().into_owned(),
                media_folder_path: media_folder.to_string_lossy().into_owned(),
                media_db_path: media_db.to_string_lossy().into_owned(),
            },
        )?;
        let package_path = dir.path().join("export.colpkg");
        BackendImportExportService::export_collection_package(
            &backend,
            anki_proto::import_export::ExportCollectionPackageRequest {
                out_path: package_path.to_string_lossy().into_owned(),
                include_media: true,
                legacy: false,
            },
        )?;
        assert!(package_path.exists());
        let imported_col = dir.path().join("imported.anki2");
        let imported_media = dir.path().join("imported-media");
        let imported_media_db = dir.path().join("imported-media.db2");
        std::fs::create_dir_all(&imported_media)?;
        BackendImportExportService::import_collection_package(
            &backend,
            anki_proto::import_export::ImportCollectionPackageRequest {
                backup_path: package_path.to_string_lossy().into_owned(),
                col_path: imported_col.to_string_lossy().into_owned(),
                media_folder: imported_media.to_string_lossy().into_owned(),
                media_db: imported_media_db.to_string_lossy().into_owned(),
            },
        )?;
        assert!(imported_col.exists());
        Ok(())
    }
}
