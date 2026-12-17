// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::fs::File;
use std::io::Write;
use std::path::Path;
use std::path::PathBuf;

use anki_io::atomic_rename;
use anki_io::create_dir_all;
use anki_io::new_tempfile_in_parent_of;
use anki_io::open_file;
use zip::ZipArchive;

use super::super::limits::too_large;
use super::super::limits::DecodeBudget;
use super::super::meta::MetaExt;
use crate::collection::CollectionBuilder;
use crate::import_export::package::media::extract_media_entries;
use crate::import_export::package::media::persist_staged_file;
use crate::import_export::package::media::MediaCopier;
use crate::import_export::package::media::SafeMediaEntry;
use crate::import_export::package::Meta;
use crate::import_export::ImportError;
use crate::import_export::ImportProgress;
use crate::media::MediaManager;
use crate::prelude::*;
use crate::progress::ThrottlingProgressHandler;

pub fn import_colpkg(
    colpkg_path: &str,
    target_col_path: &str,
    target_media_folder: &Path,
    media_db: &Path,
    mut progress: ThrottlingProgressHandler<ImportProgress>,
) -> Result<()> {
    let col_path = PathBuf::from(target_col_path);
    let mut tempfile = new_tempfile_in_parent_of(&col_path)?;

    let backup_file = open_file(colpkg_path)?;
    let mut budget = DecodeBudget::for_package_len(backup_file.metadata()?.len());
    let mut archive = ZipArchive::new(backup_file)?;
    let meta = Meta::from_archive(&mut archive)?;

    copy_collection(&mut archive, &mut tempfile, &meta, &mut budget)?;
    progress.set(ImportProgress::File)?;
    check_collection_and_mod_schema(tempfile.path())?;
    progress.set(ImportProgress::File)?;

    restore_media(
        &meta,
        &mut progress,
        &mut archive,
        target_media_folder,
        media_db,
        &mut budget,
    )?;

    atomic_rename(tempfile, &col_path, true)?;

    Ok(())
}

fn corrupt() -> AnkiError {
    AnkiError::ImportError {
        source: ImportError::Corrupt,
    }
}

fn check_collection_and_mod_schema(col_path: &Path) -> Result<()> {
    // Keep the sidecar databases in memory: the collection file here is a
    // temporary file, and leaving sidecars beside it would leak files on
    // failure.
    let mut col = CollectionBuilder::new(col_path)
        .set_in_memory_sidecars(true)
        .build()
        .map_err(|_| corrupt())?;
    col.set_schema_modified().map_err(|_| corrupt())?;
    col.set_modified().map_err(|_| corrupt())?;
    let integrity: String = col
        .storage
        .db
        .pragma_query_value(None, "integrity_check", |row| row.get(0))
        .map_err(|_| corrupt())?;
    (integrity == "ok").then_some(()).ok_or_else(corrupt)
}

/// Decodes all media that differs from what is on disk into temporary files
/// first, and only moves them into place once all of them were decoded within
/// the limits, so a rejected package leaves the media folder untouched.
fn restore_media(
    meta: &Meta,
    progress: &mut ThrottlingProgressHandler<ImportProgress>,
    archive: &mut ZipArchive<File>,
    media_folder: &Path,
    media_db: &Path,
    budget: &mut DecodeBudget,
) -> Result<()> {
    let mut media_entries = extract_media_entries(meta, archive)?;
    if media_entries.is_empty() {
        return Ok(());
    }
    let mut declared_total = 0u64;
    for entry in &mut media_entries {
        entry.file_path(media_folder)?;
        let declared = entry.declared_size(archive, meta)?;
        declared_total = declared_total.saturating_add(declared.unwrap_or_default());
    }
    budget.ensure_declared_fits(declared_total)?;

    create_dir_all(media_folder)?;
    let media_manager = MediaManager::new(media_folder, media_db)?;
    let mut media_comparer = MediaComparer::new(meta, progress, &media_manager)?;

    let mut pending = Vec::new();
    for mut entry in media_entries {
        if meta.is_legacy() {
            entry.size = entry.fetch_file(archive)?.size() as u32;
        }
        let target_path = entry.file_path(media_folder)?;
        if !media_comparer.entry_is_equal_to(&entry, &target_path)? {
            pending.push(entry);
        }
    }

    let mut incrementor = progress.incrementor(ImportProgress::Media);
    let mut copier = MediaCopier::new(false);
    let mut staged = Vec::with_capacity(pending.len());
    for entry in &mut pending {
        incrementor.increment()?;
        staged.push(entry.stage(archive, meta, media_folder, &mut copier, budget)?);
    }

    for (file, entry) in staged.into_iter().zip(&pending) {
        persist_staged_file(file, &entry.file_path(media_folder)?)?;
    }
    Ok(())
}

fn copy_collection(
    archive: &mut ZipArchive<File>,
    writer: &mut impl Write,
    meta: &Meta,
    budget: &mut DecodeBudget,
) -> Result<()> {
    let mut file = archive
        .by_name(meta.collection_filename())
        .map_err(|_| corrupt())?;
    // Legacy packages store the collection uncompressed, so the ZIP header's
    // size is its real size.
    let declared = meta.is_legacy().then(|| file.size());
    let written = meta
        .copy(&mut file, writer, budget.limit_for(declared))?
        .ok_or_else(too_large)?;
    budget.consume(written);
    Ok(())
}

type GetChecksumFn<'a> = dyn FnMut(&str) -> Result<Option<Sha1Hash>> + 'a;

struct MediaComparer<'a>(Option<Box<GetChecksumFn<'a>>>);

impl<'a> MediaComparer<'a> {
    fn new(
        meta: &Meta,
        progress: &mut ThrottlingProgressHandler<ImportProgress>,
        media_manager: &'a MediaManager,
    ) -> Result<Self> {
        Ok(Self(if meta.is_legacy() {
            None
        } else {
            let mut db_progress_fn = progress.media_db_fn(ImportProgress::MediaCheck)?;
            media_manager.register_changes(&mut db_progress_fn)?;
            Some(Box::new(media_manager.checksum_getter()))
        }))
    }

    fn entry_is_equal_to(&mut self, entry: &SafeMediaEntry, other_path: &Path) -> Result<bool> {
        if let Some(ref mut get_checksum) = self.0 {
            entry.has_checksum_equal_to(get_checksum)
        } else {
            Ok(entry.has_size_equal_to(other_path))
        }
    }
}
