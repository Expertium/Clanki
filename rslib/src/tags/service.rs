// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use std::collections::HashMap;

use anki_proto::generic;
use unicase::UniCase;

use crate::collection::Collection;
use crate::error;
use crate::notes::service::to_note_ids;
use crate::notes::NoteId;
use crate::tags::split_tags;

impl crate::services::TagsService for Collection {
    fn clear_unused_tags(&mut self) -> error::Result<anki_proto::collection::OpChangesWithCount> {
        self.clear_unused_tags().map(Into::into)
    }

    fn all_tags(&mut self) -> error::Result<generic::StringList> {
        Ok(generic::StringList {
            vals: self
                .storage
                .all_tags()?
                .into_iter()
                .map(|t| t.name)
                .collect(),
        })
    }

    fn remove_tags(
        &mut self,
        tags: generic::String,
    ) -> error::Result<anki_proto::collection::OpChangesWithCount> {
        self.remove_tags(tags.val.as_str()).map(Into::into)
    }

    fn set_tag_collapsed(
        &mut self,
        input: anki_proto::tags::SetTagCollapsedRequest,
    ) -> error::Result<anki_proto::collection::OpChanges> {
        self.set_tag_collapsed(&input.name, input.collapsed)
            .map(Into::into)
    }

    fn tag_tree(&mut self) -> error::Result<anki_proto::tags::TagTreeNode> {
        self.tag_tree()
    }

    fn reparent_tags(
        &mut self,
        input: anki_proto::tags::ReparentTagsRequest,
    ) -> error::Result<anki_proto::collection::OpChangesWithCount> {
        let source_tags = input.tags;
        let target_tag = (!input.new_parent.is_empty()).then_some(input.new_parent);
        self.reparent_tags(&source_tags, target_tag).map(Into::into)
    }

    fn rename_tags(
        &mut self,
        input: anki_proto::tags::RenameTagsRequest,
    ) -> error::Result<anki_proto::collection::OpChangesWithCount> {
        self.rename_tag(&input.current_prefix, &input.new_prefix)
            .map(Into::into)
    }

    fn add_note_tags(
        &mut self,
        input: anki_proto::tags::NoteIdsAndTagsRequest,
    ) -> error::Result<anki_proto::collection::OpChangesWithCount> {
        self.add_tags_to_notes(&to_note_ids(input.note_ids), &input.tags)
            .map(Into::into)
    }

    fn remove_note_tags(
        &mut self,
        input: anki_proto::tags::NoteIdsAndTagsRequest,
    ) -> error::Result<anki_proto::collection::OpChangesWithCount> {
        self.remove_tags_from_notes(&to_note_ids(input.note_ids), &input.tags)
            .map(Into::into)
    }

    fn find_note_ids_with_tag(
        &mut self,
        input: anki_proto::tags::FindNoteIdsWithTagRequest,
    ) -> error::Result<anki_proto::tags::FindNoteIdsWithTagResponse> {
        let target = UniCase::new(input.tag.as_str());
        let matches = |tags: &str| split_tags(tags).any(|tag| UniCase::new(tag) == target);
        let note_ids = if input.all_notes {
            self.storage
                .get_note_tags_by_predicate(matches)?
                .into_iter()
                .map(|note| note.id.0)
                .collect()
        } else {
            let ids = to_note_ids(input.note_ids);
            let unique_ids: Vec<NoteId> = ids
                .iter()
                .copied()
                .collect::<std::collections::HashSet<_>>()
                .into_iter()
                .collect();
            let tags_by_id: HashMap<NoteId, String> = self
                .storage
                .get_note_tags_by_id_list(&unique_ids)?
                .into_iter()
                .map(|note| (note.id, note.tags))
                .collect();
            ids.into_iter()
                .filter(|id| tags_by_id.get(id).is_some_and(|tags| matches(tags)))
                .map(|id| id.0)
                .collect()
        };
        Ok(anki_proto::tags::FindNoteIdsWithTagResponse { note_ids })
    }

    fn find_and_replace_tag(
        &mut self,
        input: anki_proto::tags::FindAndReplaceTagRequest,
    ) -> error::Result<anki_proto::collection::OpChangesWithCount> {
        let note_ids = if input.note_ids.is_empty() {
            self.search_notes_unordered("")?
        } else {
            to_note_ids(input.note_ids)
        };
        self.find_and_replace_tag(
            &note_ids,
            &input.search,
            &input.replacement,
            input.regex,
            input.match_case,
        )
        .map(Into::into)
    }

    fn complete_tag(
        &mut self,
        input: anki_proto::tags::CompleteTagRequest,
    ) -> error::Result<anki_proto::tags::CompleteTagResponse> {
        let tags = Collection::complete_tag(self, &input.input, input.match_limit as usize)?;
        Ok(anki_proto::tags::CompleteTagResponse { tags })
    }
}

#[allow(unused_must_use)]
#[cfg(test)]
mod tests {
    use super::*;
    use crate::services::TagsService;
    use crate::tests::NoteAdder;

    #[test]
    fn service_tags_wrappers() -> error::Result<()> {
        let mut col = Collection::new();
        let note = NoteAdder::basic(&mut col).fields(&["a", "b"]).add(&mut col);
        let nid = note.id.0;

        assert!(TagsService::all_tags(&mut col)?.vals.is_empty());
        TagsService::add_note_tags(
            &mut col,
            anki_proto::tags::NoteIdsAndTagsRequest {
                note_ids: vec![nid],
                tags: "parent::child extra".into(),
            },
        )?;
        let tags = TagsService::all_tags(&mut col)?;
        assert!(!tags.vals.is_empty());
        TagsService::set_tag_collapsed(
            &mut col,
            anki_proto::tags::SetTagCollapsedRequest {
                name: "parent".into(),
                collapsed: true,
            },
        )?;
        TagsService::set_tag_collapsed(
            &mut col,
            anki_proto::tags::SetTagCollapsedRequest {
                name: "parent".into(),
                collapsed: false,
            },
        )?;
        let tree = TagsService::tag_tree(&mut col)?;
        assert!(!tree.children.is_empty());

        let all = TagsService::find_note_ids_with_tag(
            &mut col,
            anki_proto::tags::FindNoteIdsWithTagRequest {
                tag: "parent::child".into(),
                all_notes: true,
                note_ids: vec![],
            },
        )?;
        assert_eq!(all.note_ids, vec![nid]);
        let by_id = TagsService::find_note_ids_with_tag(
            &mut col,
            anki_proto::tags::FindNoteIdsWithTagRequest {
                tag: "parent::child".into(),
                all_notes: false,
                note_ids: vec![nid, nid + 1],
            },
        )?;
        assert_eq!(by_id.note_ids, vec![nid]);

        TagsService::find_and_replace_tag(
            &mut col,
            anki_proto::tags::FindAndReplaceTagRequest {
                note_ids: vec![],
                search: "child".into(),
                replacement: "kid".into(),
                regex: false,
                match_case: true,
            },
        )?;
        TagsService::find_and_replace_tag(
            &mut col,
            anki_proto::tags::FindAndReplaceTagRequest {
                note_ids: vec![nid],
                search: "kid".into(),
                replacement: "child".into(),
                regex: false,
                match_case: false,
            },
        )?;
        TagsService::rename_tags(
            &mut col,
            anki_proto::tags::RenameTagsRequest {
                current_prefix: "parent".into(),
                new_prefix: "group".into(),
            },
        )?;
        TagsService::reparent_tags(
            &mut col,
            anki_proto::tags::ReparentTagsRequest {
                tags: vec!["group::child".into()],
                new_parent: "".into(),
            },
        )?;
        TagsService::reparent_tags(
            &mut col,
            anki_proto::tags::ReparentTagsRequest {
                tags: vec!["extra".into()],
                new_parent: "group".into(),
            },
        )?;
        TagsService::remove_note_tags(
            &mut col,
            anki_proto::tags::NoteIdsAndTagsRequest {
                note_ids: vec![nid],
                tags: "group".into(),
            },
        )?;
        TagsService::remove_tags(
            &mut col,
            generic::String {
                val: "unused".into(),
            },
        )?;
        TagsService::clear_unused_tags(&mut col)?;
        let completed = TagsService::complete_tag(
            &mut col,
            anki_proto::tags::CompleteTagRequest {
                input: "gr".into(),
                match_limit: 10,
            },
        )?;
        assert!(completed.tags.len() <= 10);
        Ok(())
    }
}
