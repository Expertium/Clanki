// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::path::Path;
use std::sync::LazyLock;

use anki_io::metadata;
use anki_io::read_file;
use anki_proto::image_occlusion::get_image_occlusion_note_response::ImageOcclusionNote;
use anki_proto::image_occlusion::get_image_occlusion_note_response::Value;
use anki_proto::image_occlusion::AddImageOcclusionNoteRequest;
use anki_proto::image_occlusion::GetImageForOcclusionResponse;
use anki_proto::image_occlusion::GetImageOcclusionNoteResponse;
use anki_proto::image_occlusion::ImageOcclusionFieldIndexes;
use anki_proto::notetypes::ImageOcclusionField;
use regex::Regex;

use crate::cloze::parse_image_occlusions;
use crate::media::MediaManager;
use crate::prelude::*;

static IMG_SRC: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"<img\s+[^>]*src\s*=\s*"([^"]+)"#).unwrap());

impl Collection {
    pub fn get_image_for_occlusion(&mut self, path: &str) -> Result<GetImageForOcclusionResponse> {
        Ok(GetImageForOcclusionResponse {
            data: read_file(path)?,
            ..Default::default()
        })
    }

    pub fn add_image_occlusion_note(
        &mut self,
        req: AddImageOcclusionNoteRequest,
    ) -> Result<OpOutput<()>> {
        // image file
        let image_path = Path::new(&req.image_path);
        let image_bytes = read_file(image_path)?;
        let image_filename = filename_string(image_path)?;

        let mgr = MediaManager::new(&self.media_folder, &self.media_db)?;
        let actual_image_name_after_adding = mgr.add_file(&image_filename, &image_bytes)?;

        let image_tag = format!(r#"<img src="{}">"#, actual_image_name_after_adding);

        let current_deck = self.get_current_deck()?;
        let notetype_id: NotetypeId = req.notetype_id.into();
        self.transact(Op::ImageOcclusion, |col| {
            let nt = if notetype_id.0 == 0 {
                // when testing via .html page, use first available notetype
                col.add_image_occlusion_notetype_inner()?;
                col.get_first_io_notetype()?
                    .or_invalid("expected an i/o notetype to exist")?
            } else {
                col.get_io_notetype_by_id(notetype_id)?
            };

            let mut note = nt.new_note();
            let idxs = nt.get_io_field_indexes()?;
            note.set_field(idxs.occlusions as usize, req.occlusions)?;
            note.set_field(idxs.image as usize, image_tag)?;
            note.set_field(idxs.header as usize, req.header)?;
            note.set_field(idxs.back_extra as usize, req.back_extra)?;
            note.tags = req.tags;
            col.add_note_inner(&mut note, current_deck.id)?;

            Ok(())
        })
    }

    pub fn get_image_occlusion_note(
        &mut self,
        note_id: NoteId,
    ) -> Result<GetImageOcclusionNoteResponse> {
        let value = match self.get_image_occlusion_note_inner(note_id) {
            Ok(note) => Value::Note(note),
            Err(err) => Value::Error(format!("{err:?}")),
        };
        Ok(GetImageOcclusionNoteResponse { value: Some(value) })
    }

    pub fn get_image_occlusion_note_inner(
        &mut self,
        note_id: NoteId,
    ) -> Result<ImageOcclusionNote> {
        let note = self.storage.get_note(note_id)?.or_not_found(note_id)?;
        let mut cloze_note = ImageOcclusionNote::default();

        let fields = note.fields();

        let nt = self
            .get_notetype(note.notetype_id)?
            .or_not_found(note.notetype_id)?;
        let idxs = nt.get_io_field_indexes()?;

        cloze_note.occlusions = parse_image_occlusions(fields[idxs.occlusions as usize].as_str());
        cloze_note.occlude_inactive = cloze_note.occlusions.iter().any(|oc| {
            oc.shapes.iter().any(|sh| {
                sh.properties
                    .iter()
                    .find(|p| p.name == "oi")
                    .is_some_and(|p| p.value == "1")
            })
        });
        cloze_note.header.clone_from(&fields[idxs.header as usize]);
        cloze_note
            .back_extra
            .clone_from(&fields[idxs.back_extra as usize]);
        cloze_note.tags.clone_from(&note.tags);

        let image_file_name = &fields[idxs.image as usize];
        let src = Self::extract_img_src(image_file_name).unwrap_or_default();
        let final_path = self.media_folder.join(src);

        if self.is_image_file(&final_path)? {
            cloze_note.image_data = read_file(&final_path)?;
            cloze_note.image_file_name = filename_string(&final_path)?;
        }

        Ok(cloze_note)
    }

    pub fn update_image_occlusion_note(
        &mut self,
        note_id: NoteId,
        occlusions: &str,
        header: &str,
        back_extra: &str,
        tags: Vec<String>,
    ) -> Result<OpOutput<()>> {
        let mut note = self.storage.get_note(note_id)?.or_not_found(note_id)?;
        self.transact(Op::ImageOcclusion, |col| {
            let nt = col
                .get_notetype(note.notetype_id)?
                .or_not_found(note.notetype_id)?;
            let idxs = nt.get_io_field_indexes()?;
            note.set_field(idxs.occlusions as usize, occlusions)?;
            note.set_field(idxs.header as usize, header)?;
            note.set_field(idxs.back_extra as usize, back_extra)?;
            note.tags = tags;
            col.update_note_inner(&mut note)?;
            Ok(())
        })
    }

    fn extract_img_src(html: &str) -> Option<String> {
        if !html.contains("<img") {
            return None;
        }
        IMG_SRC.captures(html).map(|cap| cap[1].to_owned())
    }

    fn is_image_file(&self, path: &Path) -> Result<bool> {
        if !path.exists() {
            return Ok(false);
        }
        if !metadata(path)?.is_file() {
            return Ok(false);
        }
        let Some(ext) = path.extension().and_then(|ext| ext.to_str()) else {
            return Ok(false);
        };
        let supported_extensions = ["jpg", "jpeg", "png", "gif", "svg", "webp", "ico", "avif"];
        Ok(supported_extensions.contains(&ext.to_lowercase().as_str()))
    }
}

fn filename_string(path: &Path) -> Result<String> {
    let name = path.file_name().or_not_found("expected filename")?;
    Ok(name.to_str().unwrap().to_string())
}

impl Notetype {
    pub(crate) fn get_io_field_indexes(&self) -> Result<ImageOcclusionFieldIndexes> {
        get_field_indexes_by_tag(self).or_else(|_| {
            if self.fields.len() < 4 {
                return Err(AnkiError::DatabaseCheckRequired);
            }
            Ok(ImageOcclusionFieldIndexes {
                occlusions: 0,
                image: 1,
                header: 2,
                back_extra: 3,
            })
        })
    }
}

fn get_field_indexes_by_tag(nt: &Notetype) -> Result<ImageOcclusionFieldIndexes> {
    Ok(ImageOcclusionFieldIndexes {
        occlusions: get_field_index(nt, ImageOcclusionField::Occlusions)?,
        image: get_field_index(nt, ImageOcclusionField::Image)?,
        header: get_field_index(nt, ImageOcclusionField::Header)?,
        back_extra: get_field_index(nt, ImageOcclusionField::BackExtra)?,
    })
}

fn get_field_index(nt: &Notetype, field: ImageOcclusionField) -> Result<u32> {
    nt.fields
        .iter()
        .position(|f| f.config.tag == Some(field as u32))
        .map(|idx| idx as u32)
        .ok_or(AnkiError::DatabaseCheckRequired)
}

#[cfg(test)]
mod test {
    use super::*;
    use crate::notetype::NoteField;

    #[test]
    fn extract_img_src_reads_the_first_img_source() {
        assert_eq!(Collection::extract_img_src("no image here"), None);
        assert_eq!(
            Collection::extract_img_src(r#"<img width="10" src="a.png">"#),
            Some("a.png".to_owned())
        );
        assert_eq!(
            Collection::extract_img_src(r#"<p>text</p><img src="b.jpg"><img src="c.jpg">"#),
            Some("b.jpg".to_owned())
        );
    }

    #[test]
    fn image_occlusion_note_workflows_cover_add_get_update_and_errors() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let folder = dir.path().to_path_buf();
        let mut builder = crate::collection::CollectionBuilder::default();
        builder.set_media_paths(folder.clone(), folder.join("media.db"));
        let mut col = builder.build()?;

        let image_path = dir.path().join("sample.png");
        std::fs::write(&image_path, b"not-real-png")?;
        assert!(col.is_image_file(&image_path)?);
        assert!(!col.is_image_file(&dir.path().join("missing.png"))?);
        assert!(!col.is_image_file(dir.path())?);
        let no_ext = dir.path().join("noext");
        std::fs::write(&no_ext, b"x")?;
        assert!(!col.is_image_file(&no_ext)?);

        let fetched = col.get_image_for_occlusion(&image_path.to_string_lossy())?;
        assert_eq!(fetched.data, b"not-real-png");

        let occlusions = r#"{{c1::image-occlusion:rect:left=1:top=2:width=3:height=4:oi=1}}"#;
        col.add_image_occlusion_note(AddImageOcclusionNoteRequest {
            image_path: image_path.to_string_lossy().into_owned(),
            occlusions: occlusions.into(),
            header: "head".into(),
            back_extra: "back".into(),
            tags: vec!["tag".into()],
            notetype_id: 0,
        })?;
        let nid = col.get_first_card().note_id;
        let got = col.get_image_occlusion_note(nid)?;
        let Some(Value::Note(note)) = got.value else {
            panic!("expected note value");
        };
        assert_eq!(note.header, "head");
        assert_eq!(note.back_extra, "back");
        assert_eq!(note.tags, vec!["tag"]);
        assert_eq!(note.occlusions.len(), 1);
        assert!(note.occlude_inactive);
        assert_eq!(note.image_data, b"not-real-png");
        assert!(!note.image_file_name.is_empty());

        let missing = col.get_image_occlusion_note(NoteId(999999))?;
        assert!(matches!(missing.value, Some(Value::Error(_))));

        col.update_image_occlusion_note(nid, "", "new head", "new back", vec!["new".into()])?;
        let Some(Value::Note(updated)) = col.get_image_occlusion_note(nid)?.value else {
            panic!("expected note value");
        };
        assert_eq!(updated.header, "new head");
        assert_eq!(updated.back_extra, "new back");
        assert_eq!(updated.tags, vec!["new"]);
        assert!(updated.occlusions.is_empty());
        assert!(!updated.occlude_inactive);

        let field = |name: &str| NoteField {
            ord: None,
            name: name.into(),
            config: Default::default(),
        };
        let legacy = Notetype {
            fields: vec![field("a"), field("b"), field("c"), field("d")],
            ..Default::default()
        };
        let idxs = legacy.get_io_field_indexes()?;
        assert_eq!(idxs.occlusions, 0);
        assert_eq!(idxs.back_extra, 3);
        let short = Notetype {
            fields: vec![field("a"), field("b"), field("c")],
            ..Default::default()
        };
        assert!(short.get_io_field_indexes().is_err());
        Ok(())
    }
}
