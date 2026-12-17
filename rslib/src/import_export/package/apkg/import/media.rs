// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::collections::HashMap;
use std::fs::File;
use std::io::Read;
use std::mem;

use anki_io::FileIoSnafu;
use anki_io::FileOp;
use sha1::Digest;
use sha1::Sha1;
use zip::ZipArchive;

use super::Context;
use crate::import_export::package::limits::has_more;
use crate::import_export::package::limits::too_large;
use crate::import_export::package::limits::DecodeBudget;
use crate::import_export::package::media::extract_media_entries;
use crate::import_export::package::media::persist_staged_file;
use crate::import_export::package::media::MediaCopier;
use crate::import_export::package::media::SafeMediaEntry;
use crate::import_export::package::meta::Meta;
use crate::import_export::ImportProgress;
use crate::media::files::add_hash_suffix_to_file_stem;
use crate::media::Checksums;
use crate::prelude::*;
use crate::progress::ThrottlingProgressHandler;

/// Map of source media files, that do not already exist in the target.
#[derive(Debug, Default)]
pub(super) struct MediaUseMap {
    /// original, normalized filename → (refererenced on import material,
    /// entry with possibly remapped filename)
    checked: HashMap<String, (bool, SafeMediaEntry)>,
    /// Static files (latex, underscored). Usage is not tracked, and if the name
    /// already exists in the target, it is skipped regardless of content
    /// equality.
    unchecked: Vec<SafeMediaEntry>,
}

impl Context<'_> {
    pub(super) fn prepare_media(&mut self) -> Result<MediaUseMap> {
        let media_entries = extract_media_entries(&self.meta, &mut self.archive)?;
        if media_entries.is_empty() {
            return Ok(MediaUseMap::default());
        }

        let db_progress_fn = self.progress.media_db_fn(ImportProgress::MediaCheck)?;
        let existing_sha1s = self
            .media_manager
            .all_checksums_after_checking(db_progress_fn)?;
        let mut hash_budget = self.budget.clone();

        prepare_media(
            media_entries,
            &mut self.archive,
            &self.meta,
            &existing_sha1s,
            &mut self.progress,
            &mut hash_budget,
        )
    }

    /// Decodes all used media into temporary files first, and only moves them
    /// into the media folder once all of them were decoded within the limits,
    /// so a rejected package leaves the media folder untouched.
    pub(super) fn copy_media(&mut self, media_map: &mut MediaUseMap) -> Result<()> {
        let media_folder = &self.target_col.media_folder;
        for entry in media_map.used_entries() {
            entry.file_path(media_folder)?;
        }
        let mut declared_total = 0u64;
        for entry in media_map.used_entries() {
            let declared = entry.declared_size(&mut self.archive, &self.meta)?;
            declared_total = declared_total.saturating_add(declared.unwrap_or_default());
        }
        self.budget.ensure_declared_fits(declared_total)?;

        let mut incrementor = self.progress.incrementor(ImportProgress::Media);
        let mut copier = MediaCopier::new(false);
        let mut staged = Vec::new();
        for entry in media_map.used_entries() {
            incrementor.increment()?;
            let file = entry.stage(
                &mut self.archive,
                &self.meta,
                media_folder,
                &mut copier,
                &mut self.budget,
            )?;
            staged.push((file, entry));
        }

        self.media_manager.transact(|_db| {
            for (file, entry) in staged {
                persist_staged_file(file, &entry.file_path(media_folder)?)?;
                self.media_manager
                    .add_entry(&entry.name, entry.sha1.unwrap())?;
            }
            Ok(())
        })
    }
}

fn prepare_media(
    media_entries: Vec<SafeMediaEntry>,
    archive: &mut ZipArchive<File>,
    meta: &Meta,
    existing_sha1s: &Checksums,
    progress: &mut ThrottlingProgressHandler<ImportProgress>,
    hash_budget: &mut DecodeBudget,
) -> Result<MediaUseMap> {
    let mut media_map = MediaUseMap::default();
    let mut incrementor = progress.incrementor(ImportProgress::MediaCheck);

    for mut entry in media_entries {
        incrementor.increment()?;

        if entry.name.starts_with('_') || entry.name.starts_with("latex-") {
            if !existing_sha1s.contains_key(&entry.name) {
                media_map.unchecked.push(entry);
            }
        } else if let Some(other_sha1) = existing_sha1s.get(&entry.name) {
            entry.ensure_sha1_set(archive, meta, hash_budget)?;
            if entry.sha1.unwrap() != *other_sha1 {
                let original_name = entry.uniquify_name();
                media_map.add_checked(original_name, entry);
            }
        } else {
            media_map.add_checked(entry.name.clone(), entry);
        }
    }
    Ok(media_map)
}

impl MediaUseMap {
    pub(super) fn add_checked(&mut self, filename: impl Into<String>, entry: SafeMediaEntry) {
        self.checked.insert(filename.into(), (false, entry));
    }

    pub(super) fn use_entry(&mut self, filename: &str) -> Option<&SafeMediaEntry> {
        let (used, entry) = self.checked.get_mut(filename)?;
        *used = true;
        Some(entry)
    }

    pub(super) fn used_entries(&mut self) -> impl Iterator<Item = &mut SafeMediaEntry> {
        self.checked
            .values_mut()
            .filter_map(|(used, entry)| used.then(|| entry))
            .chain(self.unchecked.iter_mut())
    }
}

impl SafeMediaEntry {
    fn ensure_sha1_set(
        &mut self,
        archive: &mut ZipArchive<File>,
        meta: &Meta,
        budget: &mut DecodeBudget,
    ) -> Result<()> {
        if self.sha1.is_none() {
            let declared = self.declared_size(archive, meta)?;
            let limit = budget.limit_for(declared);
            let mut reader = self.fetch_file(archive)?;
            let mut limited = (&mut reader).take(limit);
            let mut hasher = Sha1::new();
            let mut read_total = 0u64;
            let mut buffer = [0u8; 64 * 1024];
            loop {
                let read = limited.read(&mut buffer).context(FileIoSnafu {
                    path: &self.name,
                    op: FileOp::Read,
                })?;
                if read == 0 {
                    break;
                }
                hasher.update(&buffer[..read]);
                read_total += read as u64;
            }
            if read_total == limit && has_more(&mut reader)? {
                return Err(too_large());
            }
            budget.consume(read_total);
            self.sha1 = Some(hasher.finalize().into());
        }
        Ok(())
    }

    /// Requires sha1 to be set. Returns old file name.
    fn uniquify_name(&mut self) -> String {
        let new_name = add_hash_suffix_to_file_stem(&self.name, &self.sha1.expect("sha1 not set"));
        mem::replace(&mut self.name, new_name)
    }
}
