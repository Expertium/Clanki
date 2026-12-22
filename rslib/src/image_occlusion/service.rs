// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use anki_proto::image_occlusion::AddImageOcclusionNoteRequest;
use anki_proto::image_occlusion::GetImageForOcclusionRequest;
use anki_proto::image_occlusion::GetImageForOcclusionResponse;
use anki_proto::image_occlusion::GetImageOcclusionFieldsRequest;
use anki_proto::image_occlusion::GetImageOcclusionFieldsResponse;
use anki_proto::image_occlusion::GetImageOcclusionNoteRequest;
use anki_proto::image_occlusion::GetImageOcclusionNoteResponse;
use anki_proto::image_occlusion::UpdateImageOcclusionNoteRequest;

use crate::collection::Collection;
use crate::error::Result;
use crate::prelude::*;

impl crate::services::ImageOcclusionService for Collection {
    fn get_image_for_occlusion(
        &mut self,
        input: GetImageForOcclusionRequest,
    ) -> Result<GetImageForOcclusionResponse> {
        self.get_image_for_occlusion(&input.path)
    }

    fn add_image_occlusion_note(
        &mut self,
        input: AddImageOcclusionNoteRequest,
    ) -> Result<anki_proto::collection::OpChanges> {
        self.add_image_occlusion_note(input).map(Into::into)
    }

    fn get_image_occlusion_note(
        &mut self,
        input: GetImageOcclusionNoteRequest,
    ) -> Result<GetImageOcclusionNoteResponse> {
        self.get_image_occlusion_note(input.note_id.into())
    }

    fn update_image_occlusion_note(
        &mut self,
        input: UpdateImageOcclusionNoteRequest,
    ) -> Result<anki_proto::collection::OpChanges> {
        self.update_image_occlusion_note(
            input.note_id.into(),
            &input.occlusions,
            &input.header,
            &input.back_extra,
            input.tags,
        )
        .map(Into::into)
    }

    fn add_image_occlusion_notetype(&mut self) -> Result<anki_proto::collection::OpChanges> {
        self.add_image_occlusion_notetype().map(Into::into)
    }

    fn get_image_occlusion_fields(
        &mut self,
        input: GetImageOcclusionFieldsRequest,
    ) -> Result<GetImageOcclusionFieldsResponse> {
        let ntid = NotetypeId::from(input.notetype_id);
        let nt = self.get_notetype(ntid)?.or_not_found(ntid)?;
        Ok(GetImageOcclusionFieldsResponse {
            fields: Some(nt.get_io_field_indexes()?),
        })
    }
}

#[cfg(test)]
#[allow(unused_must_use)]
mod tests {
    use anki_proto::image_occlusion::AddImageOcclusionNoteRequest;
    use anki_proto::image_occlusion::GetImageForOcclusionRequest;
    use anki_proto::image_occlusion::GetImageOcclusionFieldsRequest;
    use anki_proto::image_occlusion::GetImageOcclusionNoteRequest;
    use anki_proto::image_occlusion::UpdateImageOcclusionNoteRequest;

    use super::*;

    #[test]
    fn service_image_occlusion_wrappers() -> Result<()> {
        let mut col = Collection::new();
        let _ = crate::services::ImageOcclusionService::get_image_for_occlusion(
            &mut col,
            GetImageForOcclusionRequest {
                path: "missing.png".into(),
            },
        );
        let _ = crate::services::ImageOcclusionService::add_image_occlusion_note(
            &mut col,
            AddImageOcclusionNoteRequest {
                image_path: "missing.png".into(),
                occlusions: "".into(),
                header: "".into(),
                back_extra: "".into(),
                tags: vec![],
                notetype_id: 0,
            },
        );
        let _ = crate::services::ImageOcclusionService::get_image_occlusion_note(
            &mut col,
            GetImageOcclusionNoteRequest { note_id: 0 },
        );
        let _ = crate::services::ImageOcclusionService::update_image_occlusion_note(
            &mut col,
            UpdateImageOcclusionNoteRequest {
                note_id: 0,
                occlusions: "".into(),
                header: "".into(),
                back_extra: "".into(),
                tags: vec![],
            },
        );
        crate::services::ImageOcclusionService::add_image_occlusion_notetype(&mut col)?;
        let names = crate::services::NotetypesService::get_notetype_names(&mut col)?;
        let id = names
            .entries
            .iter()
            .find(|entry| entry.name.contains("Occlusion"))
            .unwrap()
            .id;
        let fields = crate::services::ImageOcclusionService::get_image_occlusion_fields(
            &mut col,
            GetImageOcclusionFieldsRequest { notetype_id: id },
        )?;
        assert!(fields.fields.is_some());
        Ok(())
    }
}
