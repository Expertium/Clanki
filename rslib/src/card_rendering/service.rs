// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::collections::HashMap;

use anki_proto::card_rendering::ExtractClozeForTypingRequest;
use anki_proto::generic;

use crate::card::CardId;
use crate::card_rendering::extract_av_tags;
use crate::card_rendering::strip_av_tags;
use crate::cloze::extract_cloze_for_typing;
use crate::collection::Collection;
use crate::error::OrInvalid;
use crate::error::Result;
use crate::latex::extract_latex;
use crate::latex::extract_latex_expanding_clozes;
use crate::markdown::render_markdown;
use crate::notes::NoteId;
use crate::notetype::CardTemplateSchema11;
use crate::notetype::NotetypeId;
use crate::notetype::RenderCardOutput;
use crate::template::RenderedNode;
use crate::text::decode_iri_paths;
use crate::text::encode_iri_paths;
use crate::text::html_to_text_line;
use crate::text::sanitize_html_no_images;
use crate::text::strip_html;
use crate::text::strip_html_preserving_media_filenames;
use crate::typeanswer::compare_answer;

/// While the majority of these methods do not actually require a collection,
/// they are unlikely to be executed without one, so we only bother implementing
/// them for the collection.
impl crate::services::CardRenderingService for Collection {
    fn extract_av_tags(
        &mut self,
        input: anki_proto::card_rendering::ExtractAvTagsRequest,
    ) -> Result<anki_proto::card_rendering::ExtractAvTagsResponse> {
        let out = extract_av_tags(input.text, input.question_side, &self.tr);
        Ok(anki_proto::card_rendering::ExtractAvTagsResponse {
            text: out.0,
            av_tags: out.1,
        })
    }

    fn extract_latex(
        &mut self,
        input: anki_proto::card_rendering::ExtractLatexRequest,
    ) -> Result<anki_proto::card_rendering::ExtractLatexResponse> {
        let func = if input.expand_clozes {
            extract_latex_expanding_clozes
        } else {
            extract_latex
        };
        let (text, extracted) = func(&input.text, input.svg);

        Ok(anki_proto::card_rendering::ExtractLatexResponse {
            text: text.into_owned(),
            latex: extracted
                .into_iter()
                .map(|e| anki_proto::card_rendering::ExtractedLatex {
                    filename: e.fname,
                    latex_body: e.latex,
                })
                .collect(),
        })
    }

    fn extract_latex_from_notes(
        &mut self,
        input: anki_proto::card_rendering::ExtractLatexFromNotesRequest,
    ) -> Result<anki_proto::card_rendering::ExtractLatexFromNotesResponse> {
        let limit = input.limit.max(1) as usize;
        let mut rows = {
            let mut stmt = self.storage.db.prepare(
                "select id, mid, flds from notes where id > ? and flds like '%[%' order by id limit ?",
            )?;
            let mut rows = stmt.query(rusqlite::params![input.after_id, limit as i64 + 1])?;
            let mut rows_out = Vec::with_capacity(limit + 1);
            while let Some(row) = rows.next()? {
                rows_out.push((
                    row.get::<_, NoteId>(0)?,
                    row.get::<_, NotetypeId>(1)?,
                    row.get::<_, String>(2)?,
                ));
            }
            rows_out
        };
        let has_more = rows.len() > limit;
        rows.truncate(limit);
        let mut svg_by_notetype: HashMap<NotetypeId, bool> = HashMap::new();
        let mut notes = Vec::with_capacity(limit);
        for (note_id, notetype_id, flds) in rows {
            let svg = if let Some(svg) = svg_by_notetype.get(&notetype_id) {
                *svg
            } else {
                let svg = self
                    .get_notetype(notetype_id)?
                    .is_some_and(|nt| nt.config.latex_svg);
                svg_by_notetype.insert(notetype_id, svg);
                svg
            };
            let (_text, extracted) = extract_latex_expanding_clozes(&flds, svg);
            notes.push(anki_proto::card_rendering::NoteLatex {
                note_id: note_id.0,
                notetype_id: notetype_id.0,
                latex: extracted
                    .into_iter()
                    .map(|e| anki_proto::card_rendering::ExtractedLatex {
                        filename: e.fname,
                        latex_body: e.latex,
                    })
                    .collect(),
            });
        }
        Ok(anki_proto::card_rendering::ExtractLatexFromNotesResponse { notes, has_more })
    }

    fn get_empty_cards(&mut self) -> Result<anki_proto::card_rendering::EmptyCardsReport> {
        let mut empty = self.empty_cards()?;
        let report = self.empty_cards_report(&mut empty)?;

        let mut outnotes = vec![];
        for (_ntid, notes) in empty {
            outnotes.extend(notes.into_iter().map(|e| {
                anki_proto::card_rendering::empty_cards_report::NoteWithEmptyCards {
                    note_id: e.nid.0,
                    will_delete_note: e.empty.len() == e.current_count,
                    card_ids: e.empty.into_iter().map(|(_ord, id)| id.0).collect(),
                }
            }))
        }
        Ok(anki_proto::card_rendering::EmptyCardsReport {
            report,
            notes: outnotes,
        })
    }

    fn render_existing_card(
        &mut self,
        input: anki_proto::card_rendering::RenderExistingCardRequest,
    ) -> Result<anki_proto::card_rendering::RenderCardResponse> {
        self.render_existing_card(CardId(input.card_id), input.browser, input.partial_render)
            .map(Into::into)
    }

    fn render_uncommitted_card(
        &mut self,
        input: anki_proto::card_rendering::RenderUncommittedCardRequest,
    ) -> Result<anki_proto::card_rendering::RenderCardResponse> {
        let template = input.template.or_invalid("missing template")?.into();
        let mut note = input.note.or_invalid("missing note")?.into();
        let ord = input.card_ord as u16;
        let fill_empty = input.fill_empty;

        self.render_uncommitted_card(&mut note, &template, ord, fill_empty, input.partial_render)
            .map(Into::into)
    }

    fn render_uncommitted_card_legacy(
        &mut self,
        input: anki_proto::card_rendering::RenderUncommittedCardLegacyRequest,
    ) -> Result<anki_proto::card_rendering::RenderCardResponse> {
        let schema11: CardTemplateSchema11 = serde_json::from_slice(&input.template)?;
        let template = schema11.into();
        let mut note = input.note.or_invalid("missing note")?.into();
        let ord = input.card_ord as u16;
        let fill_empty = input.fill_empty;

        self.render_uncommitted_card(&mut note, &template, ord, fill_empty, input.partial_render)
            .map(Into::into)
    }

    fn strip_av_tags(&mut self, input: generic::String) -> Result<generic::String> {
        Ok(strip_av_tags(input.val).into())
    }

    fn render_markdown(
        &mut self,
        input: anki_proto::card_rendering::RenderMarkdownRequest,
    ) -> Result<generic::String> {
        let mut text = render_markdown(&input.markdown);
        if input.sanitize {
            // currently no images
            text = sanitize_html_no_images(&text);
        }
        Ok(text.into())
    }

    fn encode_iri_paths(&mut self, input: generic::String) -> Result<generic::String> {
        Ok(encode_iri_paths(&input.val).to_string().into())
    }

    fn decode_iri_paths(&mut self, input: generic::String) -> Result<generic::String> {
        Ok(decode_iri_paths(&input.val).to_string().into())
    }

    fn strip_html(
        &mut self,
        input: anki_proto::card_rendering::StripHtmlRequest,
    ) -> Result<generic::String> {
        strip_html_proto(input)
    }

    fn html_to_text_line(
        &mut self,
        input: anki_proto::card_rendering::HtmlToTextLineRequest,
    ) -> Result<generic::String> {
        Ok(
            html_to_text_line(&input.text, input.preserve_media_filenames)
                .to_string()
                .into(),
        )
    }

    fn compare_answer(
        &mut self,
        input: anki_proto::card_rendering::CompareAnswerRequest,
    ) -> Result<generic::String> {
        Ok(compare_answer(&input.expected, &input.provided, input.combining).into())
    }

    fn extract_cloze_for_typing(
        &mut self,
        input: ExtractClozeForTypingRequest,
    ) -> Result<generic::String> {
        Ok(extract_cloze_for_typing(&input.text, input.ordinal as u16)
            .to_string()
            .into())
    }
}

fn rendered_nodes_to_proto(
    nodes: Vec<RenderedNode>,
) -> Vec<anki_proto::card_rendering::RenderedTemplateNode> {
    nodes
        .into_iter()
        .map(|n| anki_proto::card_rendering::RenderedTemplateNode {
            value: Some(rendered_node_to_proto(n)),
        })
        .collect()
}

fn rendered_node_to_proto(
    node: RenderedNode,
) -> anki_proto::card_rendering::rendered_template_node::Value {
    match node {
        RenderedNode::Text { text } => {
            anki_proto::card_rendering::rendered_template_node::Value::Text(text)
        }
        RenderedNode::Replacement {
            field_name,
            current_text,
            filters,
        } => anki_proto::card_rendering::rendered_template_node::Value::Replacement(
            anki_proto::card_rendering::RenderedTemplateReplacement {
                field_name,
                current_text,
                filters,
            },
        ),
    }
}

impl From<RenderCardOutput> for anki_proto::card_rendering::RenderCardResponse {
    fn from(o: RenderCardOutput) -> Self {
        anki_proto::card_rendering::RenderCardResponse {
            question_nodes: rendered_nodes_to_proto(o.qnodes),
            answer_nodes: rendered_nodes_to_proto(o.anodes),
            css: o.css,
            latex_svg: o.latex_svg,
            is_empty: o.is_empty,
        }
    }
}

pub(crate) fn strip_html_proto(
    input: anki_proto::card_rendering::StripHtmlRequest,
) -> Result<generic::String> {
    Ok(match input.mode() {
        anki_proto::card_rendering::strip_html_request::Mode::Normal => strip_html(&input.text),
        anki_proto::card_rendering::strip_html_request::Mode::PreserveMediaFilenames => {
            strip_html_preserving_media_filenames(&input.text)
        }
    }
    .to_string()
    .into())
}

#[allow(unused_must_use)]
#[cfg(test)]
mod tests {
    use anki_proto::card_rendering::strip_html_request::Mode;
    use anki_proto::card_rendering::*;
    use anki_proto::generic;

    use super::*;
    use crate::services::CardRenderingService;
    use crate::tests::NoteAdder;

    #[test]
    fn service_rendering_wrappers() -> Result<()> {
        let mut col = Collection::new();
        let note = NoteAdder::basic(&mut col)
            .fields(&["front $x$ [sound:a.mp3]", "back {{c1::x}}"])
            .add(&mut col);
        let card = col.get_first_card();

        let av = CardRenderingService::extract_av_tags(
            &mut col,
            ExtractAvTagsRequest {
                text: "front [sound:a.mp3]".into(),
                question_side: true,
            },
        )?;
        assert_eq!(av.av_tags.len(), 1);

        CardRenderingService::extract_latex(
            &mut col,
            ExtractLatexRequest {
                text: "front $x$".into(),
                svg: false,
                expand_clozes: false,
            },
        )?;
        CardRenderingService::extract_latex(
            &mut col,
            ExtractLatexRequest {
                text: "front {{c1::$x$}}".into(),
                svg: true,
                expand_clozes: true,
            },
        )?;
        CardRenderingService::extract_latex_from_notes(
            &mut col,
            ExtractLatexFromNotesRequest {
                after_id: 0,
                limit: 10,
            },
        )?;
        CardRenderingService::extract_latex_from_notes(
            &mut col,
            ExtractLatexFromNotesRequest {
                after_id: note.id.0,
                limit: 0,
            },
        )?;

        let db = &col.storage.db;
        db.execute("update notes set flds=? where id=?", ("\x1f", note.id))?;
        let empty = CardRenderingService::get_empty_cards(&mut col)?;
        assert!(!empty.notes.is_empty());

        let response = CardRenderingService::render_existing_card(
            &mut col,
            RenderExistingCardRequest {
                card_id: card.id.0,
                browser: false,
                partial_render: false,
            },
        )?;
        assert!(response.is_empty);
        CardRenderingService::render_existing_card(
            &mut col,
            RenderExistingCardRequest {
                card_id: card.id.0,
                browser: true,
                partial_render: true,
            },
        )?;

        let template = col.basic_notetype().templates[0].clone();
        let template_proto: anki_proto::notetypes::notetype::Template = template.clone().into();
        let note_proto: anki_proto::notes::Note = note.clone().into();
        CardRenderingService::render_uncommitted_card(
            &mut col,
            RenderUncommittedCardRequest {
                note: Some(note_proto.clone()),
                card_ord: 0,
                template: Some(template_proto),
                fill_empty: false,
                partial_render: false,
            },
        )?;

        let schema11: CardTemplateSchema11 = template.into();
        CardRenderingService::render_uncommitted_card_legacy(
            &mut col,
            RenderUncommittedCardLegacyRequest {
                note: Some(note_proto),
                card_ord: 0,
                template: serde_json::to_vec(&schema11)?,
                fill_empty: true,
                partial_render: true,
            },
        )?;

        CardRenderingService::strip_av_tags(
            &mut col,
            generic::String {
                val: "[sound:a.mp3]hi".into(),
            },
        )?;
        CardRenderingService::render_markdown(
            &mut col,
            RenderMarkdownRequest {
                markdown: "**hi**".into(),
                sanitize: false,
            },
        )?;
        CardRenderingService::render_markdown(
            &mut col,
            RenderMarkdownRequest {
                markdown: "<b>hi</b>".into(),
                sanitize: true,
            },
        )?;
        CardRenderingService::encode_iri_paths(&mut col, generic::String { val: "a b".into() })?;
        CardRenderingService::decode_iri_paths(
            &mut col,
            generic::String {
                val: "a%20b".into(),
            },
        )?;
        CardRenderingService::strip_html(
            &mut col,
            StripHtmlRequest {
                text: "<b>hi</b>".into(),
                mode: Mode::Normal as i32,
            },
        )?;
        CardRenderingService::strip_html(
            &mut col,
            StripHtmlRequest {
                text: "<img src=\"a.png\">".into(),
                mode: Mode::PreserveMediaFilenames as i32,
            },
        )?;
        CardRenderingService::html_to_text_line(
            &mut col,
            HtmlToTextLineRequest {
                text: "<b>hi</b>".into(),
                preserve_media_filenames: true,
            },
        )?;
        CardRenderingService::html_to_text_line(
            &mut col,
            HtmlToTextLineRequest {
                text: "<b>hi</b>".into(),
                preserve_media_filenames: false,
            },
        )?;
        CardRenderingService::compare_answer(
            &mut col,
            CompareAnswerRequest {
                expected: "a".into(),
                provided: "a".into(),
                combining: true,
            },
        )?;
        CardRenderingService::compare_answer(
            &mut col,
            CompareAnswerRequest {
                expected: "a".into(),
                provided: "b".into(),
                combining: false,
            },
        )?;
        CardRenderingService::extract_cloze_for_typing(
            &mut col,
            ExtractClozeForTypingRequest {
                text: "{{c1::x}}".into(),
                ordinal: 0,
            },
        )?;
        Ok(())
    }
}
