use std::collections::HashSet;
use std::path::Path;

// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use anki_proto::generic;
use anki_proto::media::AddMediaFileRequest;
use anki_proto::media::AddMediaFromPathRequest;
use anki_proto::media::CheckMediaResponse;
use anki_proto::media::TrashMediaFilesRequest;

use crate::collection::Collection;
use crate::error;
use crate::error::OrNotFound;
use crate::notes::service::to_i64s;
use crate::notetype::NotetypeId;
use crate::text::extract_media_refs;

impl crate::services::MediaService for Collection {
    fn check_media(&mut self) -> error::Result<CheckMediaResponse> {
        self.transact_no_undo(|col| {
            let mut checker = col.media_checker()?;
            let mut output = checker.check()?;

            let mut report = checker.summarize_output(&mut output);
            col.report_media_field_referencing_templates(&mut report)?;

            Ok(CheckMediaResponse {
                unused: output.unused,
                missing: output.missing,
                missing_media_notes: to_i64s(output.missing_media_notes),
                report,
                have_trash: output.trash_count > 0,
            })
        })
    }

    fn add_media_file(&mut self, input: AddMediaFileRequest) -> error::Result<generic::String> {
        Ok(self
            .media()?
            .add_file(&input.desired_name, &input.data)?
            .to_string()
            .into())
    }

    fn add_media_from_path(
        &mut self,
        input: AddMediaFromPathRequest,
    ) -> error::Result<generic::String> {
        let base_name = Path::new(&input.path)
            .file_name()
            .unwrap_or_default()
            .to_str()
            .unwrap_or_default();
        let data = std::fs::read(&input.path)?;
        Ok(self.media()?.add_file(base_name, &data)?.to_string().into())
    }

    fn trash_media_files(&mut self, input: TrashMediaFilesRequest) -> error::Result<()> {
        self.media()?.remove_files(&input.fnames)
    }

    fn empty_trash(&mut self) -> error::Result<()> {
        self.media_checker()?.empty_trash()
    }

    fn restore_trash(&mut self) -> error::Result<()> {
        self.media_checker()?.restore_trash()
    }

    fn extract_static_media_files(
        &mut self,
        ntid: anki_proto::notetypes::NotetypeId,
    ) -> error::Result<generic::StringList> {
        let ntid = NotetypeId::from(ntid);
        let notetype = self.storage.get_notetype(ntid)?.or_not_found(ntid)?;
        let mut files: HashSet<String> = HashSet::new();
        notetype.gather_media_names(&mut |name| {
            files.insert(name);
        });

        Ok(files.into_iter().collect::<Vec<_>>().into())
    }

    fn extract_media_files(
        &mut self,
        html: anki_proto::generic::String,
    ) -> error::Result<generic::StringList> {
        let files = extract_media_refs(&html.val)
            .iter()
            .map(|r| r.fname_decoded.to_string())
            .collect::<Vec<_>>();
        Ok(files.into())
    }

    fn get_absolute_media_path(
        &mut self,
        path: anki_proto::generic::String,
    ) -> error::Result<generic::String> {
        Ok(self
            .media()?
            .media_folder
            .join(path.val)
            .to_string_lossy()
            .to_string()
            .into())
    }
}

#[allow(unused_must_use)]
#[cfg(test)]
mod tests {
    use super::*;
    use crate::services::MediaService;

    #[test]
    fn service_media_wrappers() -> error::Result<()> {
        let dir = tempfile::tempdir()?;
        let mut builder = crate::collection::CollectionBuilder::default();
        let media_folder = dir.path().join("media");
        std::fs::create_dir_all(&media_folder)?;
        builder.set_media_paths(media_folder, dir.path().join("media.db"));
        let mut col = builder.build()?;
        let check = MediaService::check_media(&mut col)?;
        assert!(check.missing.is_empty());

        let added = MediaService::add_media_file(
            &mut col,
            AddMediaFileRequest {
                desired_name: "test.txt".into(),
                data: b"hello".to_vec(),
            },
        )?;
        assert_eq!(added.val, "test.txt");

        let source_dir = tempfile::tempdir()?;
        let source = source_dir.path().join("clanki-src-source.txt");
        std::fs::write(&source, b"from path")?;
        let from_path = MediaService::add_media_from_path(
            &mut col,
            AddMediaFromPathRequest {
                path: source.to_string_lossy().into_owned(),
            },
        )?;
        assert!(from_path.val.starts_with("clanki-src-"));

        let ntid = anki_proto::notetypes::NotetypeId {
            ntid: col.basic_notetype().id.0,
        };
        MediaService::extract_static_media_files(&mut col, ntid)?;
        let refs = MediaService::extract_media_files(
            &mut col,
            generic::String {
                val: "<img src=\"a.png\">".into(),
            },
        )?;
        assert_eq!(refs.vals, vec!["a.png"]);
        let abs = MediaService::get_absolute_media_path(
            &mut col,
            generic::String {
                val: "test.txt".into(),
            },
        )?;
        assert!(abs.val.ends_with("test.txt"));

        MediaService::trash_media_files(
            &mut col,
            TrashMediaFilesRequest {
                fnames: vec!["test.txt".into()],
            },
        )?;
        let check = MediaService::check_media(&mut col)?;
        assert!(check.have_trash);
        MediaService::restore_trash(&mut col)?;
        MediaService::trash_media_files(
            &mut col,
            TrashMediaFilesRequest {
                fnames: vec!["test.txt".into()],
            },
        )?;
        MediaService::empty_trash(&mut col)?;
        Ok(())
    }
}
