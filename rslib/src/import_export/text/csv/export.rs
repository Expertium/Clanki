// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::borrow::Cow;
use std::collections::HashMap;
use std::fs::File;
use std::io::Write;
use std::sync::Arc;
use std::sync::LazyLock;

use anki_proto::import_export::ExportNoteCsvRequest;
use itertools::Itertools;
use regex::Regex;

use super::metadata::Delimiter;
use crate::import_export::text::csv::metadata::DelimeterExt;
use crate::import_export::ExportProgress;
use crate::notetype::RenderCardOutput;
use crate::prelude::*;
use crate::search::SearchNode;
use crate::search::SortMode;
use crate::template::RenderedNode;
use crate::text::html_to_text_line;
use crate::text::CowMapping;

const DELIMITER: Delimiter = Delimiter::Tab;

impl Collection {
    pub fn export_card_csv(
        &mut self,
        path: &str,
        search: impl TryIntoSearch,
        with_html: bool,
    ) -> Result<usize> {
        let mut progress = self.new_progress_handler::<ExportProgress>();
        let mut incrementor = progress.incrementor(ExportProgress::Cards);

        let mut writer = file_writer_with_header(path, with_html)?;
        let mut cards = self.search_cards(search, SortMode::NoOrder)?;
        cards.sort_unstable();
        for &card in &cards {
            incrementor.increment()?;
            writer
                .write_record(self.card_record(card, with_html)?)
                .or_invalid("invalid csv")?;
        }
        writer.flush()?;

        Ok(cards.len())
    }

    pub fn export_note_csv(&mut self, mut request: ExportNoteCsvRequest) -> Result<usize> {
        let mut progress = self.new_progress_handler::<ExportProgress>();
        let mut incrementor = progress.incrementor(ExportProgress::Notes);

        let guard = self.search_notes_into_table(Into::<SearchNode>::into(&mut request))?;
        let ctx = NoteContext::new(&request, guard.col)?;
        let mut writer = note_file_writer_with_header(&request.out_path, &ctx)?;
        guard.col.storage.for_each_note_in_search(|note| {
            incrementor.increment()?;
            writer
                .write_record(ctx.record(&note))
                .or_invalid("invalid csv")?;
            Ok(())
        })?;
        writer.flush()?;

        Ok(incrementor.count())
    }

    fn card_record(&mut self, card: CardId, with_html: bool) -> Result<[String; 2]> {
        let RenderCardOutput { qnodes, anodes, .. } =
            self.render_existing_card(card, false, false)?;
        Ok([
            rendered_nodes_to_record_field(&qnodes, with_html, false),
            rendered_nodes_to_record_field(&anodes, with_html, true),
        ])
    }
}

fn file_writer_with_header(path: &str, with_html: bool) -> Result<csv::Writer<File>> {
    let mut file = File::create(path)?;
    write_file_header(&mut file, with_html)?;
    Ok(new_csv_writer(file))
}

fn note_file_writer_with_header(path: &str, ctx: &NoteContext) -> Result<csv::Writer<File>> {
    let mut file = File::create(path)?;
    write_file_header(&mut file, ctx.with_html)?;
    for (name, column) in [
        ("guid", ctx.guid_column()),
        ("notetype", ctx.notetype_column()),
        ("deck", ctx.deck_column()),
        ("tags", ctx.tags_column()),
    ] {
        if let Some(index) = column {
            writeln!(file, "#{name} column:{index}")?;
        }
    }
    Ok(new_csv_writer(file))
}

fn write_file_header(writer: &mut impl Write, with_html: bool) -> Result<()> {
    write!(
        writer,
        "#separator:{}\n#html:{with_html}\n",
        DELIMITER.name()
    )?;
    Ok(())
}

fn new_csv_writer(file: File) -> csv::Writer<File> {
    csv::WriterBuilder::new()
        .delimiter(DELIMITER.byte())
        .comment(Some(b'#'))
        .from_writer(file)
}

fn rendered_nodes_to_record_field(
    nodes: &[RenderedNode],
    with_html: bool,
    answer_side: bool,
) -> String {
    let rendered = rendered_nodes_to_str(nodes);
    let text = strip_redundant_sections(&rendered);
    let text = if answer_side {
        text.map_cow(strip_answer_side_question)
    } else {
        text
    };
    finish_record_text(text, with_html).into()
}

fn rendered_nodes_to_str(nodes: &[RenderedNode]) -> String {
    nodes
        .iter()
        .map(|node| match node {
            RenderedNode::Text { text } => text,
            RenderedNode::Replacement { current_text, .. } => current_text,
        })
        .join("")
}

fn field_to_record_field(field: &str, with_html: bool) -> Cow<'_, str> {
    finish_record_text(strip_redundant_sections(field), with_html)
}

fn finish_record_text(text: Cow<'_, str>, with_html: bool) -> Cow<'_, str> {
    if with_html {
        text
    } else {
        text.map_cow(|t| html_to_text_line(t, false))
    }
}

fn strip_redundant_sections(text: &str) -> Cow<'_, str> {
    static RE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"(?isx)
            <style>.*?</style>          # style elements
            |
            \[\[type:[^]]+\]\]          # type replacements
            ",
        )
        .unwrap()
    });
    RE.replace_all(text.as_ref(), "")
}

fn strip_answer_side_question(text: &str) -> Cow<'_, str> {
    static RE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?is)^.*<hr id=answer>\n*").unwrap());
    RE.replace_all(text.as_ref(), "")
}

struct NoteContext {
    with_html: bool,
    with_tags: bool,
    with_deck: bool,
    with_notetype: bool,
    with_guid: bool,
    notetypes: HashMap<NotetypeId, Arc<Notetype>>,
    deck_ids: HashMap<NoteId, DeckId>,
    deck_names: HashMap<DeckId, String>,
    field_columns: usize,
}

impl NoteContext {
    /// Caller must have searched notes into table.
    fn new(request: &ExportNoteCsvRequest, col: &mut Collection) -> Result<Self> {
        let notetypes = col.get_all_notetypes_of_search_notes()?;
        let field_columns = notetypes
            .values()
            .map(|nt| nt.fields.len())
            .max()
            .unwrap_or_default();
        let deck_ids = col.storage.all_decks_of_search_notes()?;
        let deck_names = HashMap::from_iter(col.storage.get_all_deck_names()?);

        Ok(Self {
            with_html: request.with_html,
            with_tags: request.with_tags,
            with_deck: request.with_deck,
            with_notetype: request.with_notetype,
            with_guid: request.with_guid,
            notetypes,
            field_columns,
            deck_ids,
            deck_names,
        })
    }

    fn metadata_column(&self, enabled: bool, prior: &[bool]) -> Option<usize> {
        enabled.then(|| 1 + prior.iter().filter(|&&enabled| enabled).count())
    }

    fn guid_column(&self) -> Option<usize> {
        self.metadata_column(self.with_guid, &[])
    }

    fn notetype_column(&self) -> Option<usize> {
        self.metadata_column(self.with_notetype, &[self.with_guid])
    }

    fn deck_column(&self) -> Option<usize> {
        self.metadata_column(self.with_deck, &[self.with_guid, self.with_notetype])
    }

    fn tags_column(&self) -> Option<usize> {
        self.metadata_column(
            self.with_tags,
            &[self.with_guid, self.with_notetype, self.with_deck],
        )
        .map(|index| index + self.field_columns)
    }

    fn record<'c, 's: 'c, 'n: 'c>(&'s self, note: &'n Note) -> impl Iterator<Item = Cow<'c, [u8]>> {
        self.with_guid
            .then(|| Cow::from(note.guid.as_bytes()))
            .into_iter()
            .chain(self.notetype_name(note))
            .chain(self.deck_name(note))
            .chain(self.note_fields(note))
            .chain(self.tags(note))
    }

    fn notetype_name(&self, note: &Note) -> Option<Cow<'_, [u8]>> {
        self.with_notetype.then(|| {
            self.notetypes
                .get(&note.notetype_id)
                .map_or(Cow::Borrowed(b"".as_slice()), |nt| {
                    Cow::Borrowed(nt.name.as_bytes())
                })
        })
    }

    fn deck_name(&self, note: &Note) -> Option<Cow<'_, [u8]>> {
        self.with_deck.then(|| {
            self.deck_ids
                .get(&note.id)
                .and_then(|did| self.deck_names.get(did))
                .map_or(Cow::Borrowed(b"".as_slice()), |name| {
                    Cow::Borrowed(name.as_bytes())
                })
        })
    }

    fn tags(&self, note: &Note) -> Option<Cow<'_, [u8]>> {
        self.with_tags
            .then(|| Cow::Owned(note.tags.join(" ").into_bytes()))
    }

    fn note_fields<'n>(&self, note: &'n Note) -> impl Iterator<Item = Cow<'n, [u8]>> {
        let with_html = self.with_html;
        note.fields()
            .iter()
            .map(move |f| field_to_record_field(f, with_html))
            .pad_using(self.field_columns, |_| Cow::Borrowed(""))
            .map(|text| match text {
                Cow::Borrowed(s) => Cow::Borrowed(s.as_bytes()),
                Cow::Owned(s) => Cow::Owned(s.into_bytes()),
            })
    }
}

impl From<&mut ExportNoteCsvRequest> for SearchNode {
    fn from(req: &mut ExportNoteCsvRequest) -> Self {
        SearchNode::from(req.limit.take().unwrap_or_default())
    }
}

#[cfg(test)]
mod tests {
    use anki_proto::import_export::export_limit::Limit;
    use anki_proto::import_export::ExportLimit;
    use anki_proto::import_export::ExportNoteCsvRequest;
    use tempfile::tempdir;

    use super::*;
    use crate::search::TryIntoSearch;
    use crate::tests::DeckAdder;
    use crate::tests::NoteAdder;

    fn export_cards(
        col: &mut Collection,
        search: impl TryIntoSearch,
        with_html: bool,
    ) -> (usize, String) {
        let dir = tempdir().unwrap();
        let path = dir.path().join("cards.csv");
        let count = col
            .export_card_csv(path.to_str().unwrap(), search, with_html)
            .unwrap();
        let content = std::fs::read_to_string(&path).unwrap();
        (count, content)
    }

    fn note_csv_request(out_path: &str) -> ExportNoteCsvRequest {
        ExportNoteCsvRequest {
            out_path: out_path.into(),
            with_html: true,
            with_tags: true,
            with_deck: true,
            with_notetype: true,
            with_guid: true,
            limit: None,
        }
    }

    fn no_metadata_note_csv_request(out_path: &str) -> ExportNoteCsvRequest {
        ExportNoteCsvRequest {
            with_tags: false,
            with_deck: false,
            with_notetype: false,
            with_guid: false,
            ..note_csv_request(out_path)
        }
    }

    fn export_notes(
        col: &mut Collection,
        request: impl FnOnce(&str) -> ExportNoteCsvRequest,
    ) -> (usize, String) {
        let dir = tempdir().unwrap();
        let path = dir.path().join("notes.csv");
        let count = col
            .export_note_csv(request(path.to_str().unwrap()))
            .unwrap();
        let content = std::fs::read_to_string(&path).unwrap();
        (count, content)
    }

    fn first_record(content: &str) -> csv::StringRecord {
        let mut reader = csv::ReaderBuilder::new()
            .delimiter(b'\t')
            .comment(Some(b'#'))
            .has_headers(false)
            .from_reader(content.as_bytes());
        reader.records().next().unwrap().unwrap()
    }

    #[test]
    fn export_card_csv_writes_separator_and_html_header() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        let (_, content) = export_cards(&mut col, SearchNode::WholeCollection, true);
        assert!(
            content.starts_with("#separator:tab\n#html:true\n"),
            "got: {content}"
        );
    }

    #[test]
    fn export_card_csv_html_false_writes_html_false_in_header() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        let (_, content) = export_cards(&mut col, SearchNode::WholeCollection, false);
        assert!(
            content.starts_with("#separator:tab\n#html:false\n"),
            "got: {content}"
        );
    }

    #[test]
    fn export_card_csv_empty_collection_still_writes_header() {
        let mut col = Collection::new();
        let (count, content) = export_cards(&mut col, SearchNode::WholeCollection, true);
        assert_eq!(count, 0);
        assert!(
            content.starts_with("#separator:tab\n#html:true\n"),
            "got: {content}"
        );
    }

    #[test]
    fn export_card_csv_returns_card_count() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        let (count, _) = export_cards(&mut col, SearchNode::WholeCollection, true);
        assert_eq!(count, 1);
    }

    #[test]
    fn export_card_csv_returns_count_for_multiple_notes() {
        let mut col = Collection::new();
        for _ in 0..3 {
            NoteAdder::basic(&mut col).add(&mut col);
        }
        let (count, _) = export_cards(&mut col, SearchNode::WholeCollection, true);
        assert_eq!(count, 3);
    }

    #[test]
    fn export_card_csv_filters_by_deck() {
        let mut col = Collection::new();
        let target_deck = DeckAdder::new("target").add(&mut col);
        let other_deck = DeckAdder::new("other").add(&mut col);
        for _ in 0..2 {
            NoteAdder::basic(&mut col)
                .deck(target_deck.id)
                .add(&mut col);
        }
        NoteAdder::basic(&mut col).deck(other_deck.id).add(&mut col);
        let (count, _) = export_cards(
            &mut col,
            SearchNode::DeckIdWithChildren(target_deck.id),
            true,
        );
        assert_eq!(count, 2);
    }

    #[test]
    fn export_card_csv_front_and_back_in_correct_columns() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col)
            .fields(&["front text", "back text"])
            .add(&mut col);
        let (_, content) = export_cards(&mut col, SearchNode::WholeCollection, false);
        let record = first_record(&content);
        assert_eq!(&record[0], "front text");
        assert_eq!(&record[1], "back text");
    }

    #[test]
    fn export_card_csv_preserves_html_when_with_html_true() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col)
            .fields(&["<b>bold front</b>", "back text"])
            .add(&mut col);
        let (_, content) = export_cards(&mut col, SearchNode::WholeCollection, true);
        assert!(content.contains("<b>bold front</b>"), "got: {content}");
    }

    #[test]
    fn export_card_csv_strips_html_from_fields_when_with_html_false() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col)
            .fields(&["<b>bold front</b>", "back text"])
            .add(&mut col);
        let (_, content) = export_cards(&mut col, SearchNode::WholeCollection, false);
        assert!(content.contains("bold front"), "got: {content}");
        assert!(!content.contains("<b>"), "got: {content}");
    }

    #[test]
    fn export_note_csv_returns_note_count() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        let (count, _) = export_notes(&mut col, note_csv_request);
        assert_eq!(count, 1);
    }

    #[test]
    fn export_note_csv_returns_count_for_multiple_notes() {
        let mut col = Collection::new();
        for _ in 0..3 {
            NoteAdder::basic(&mut col).add(&mut col);
        }
        let (count, _) = export_notes(&mut col, note_csv_request);
        assert_eq!(count, 3);
    }

    #[test]
    fn export_note_csv_filters_by_deck() {
        let mut col = Collection::new();
        let target_deck = DeckAdder::new("target").add(&mut col);
        let other_deck = DeckAdder::new("other").add(&mut col);
        for _ in 0..2 {
            NoteAdder::basic(&mut col)
                .deck(target_deck.id)
                .add(&mut col);
        }
        NoteAdder::basic(&mut col).deck(other_deck.id).add(&mut col);
        let (count, _) = export_notes(&mut col, |path| ExportNoteCsvRequest {
            limit: Some(ExportLimit {
                limit: Some(Limit::DeckId(target_deck.id.0)),
            }),
            ..no_metadata_note_csv_request(path)
        });
        assert_eq!(count, 2);
    }

    #[test]
    fn export_note_csv_column_indices_match_actual_column_positions() {
        // basic note has 2 fields; with all metadata enabled:
        //   col 1: guid, col 2: notetype, col 3: deck, col 6: tags
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        let (_, content) = export_notes(&mut col, note_csv_request);
        for header in [
            "#guid column:1\n",
            "#notetype column:2\n",
            "#deck column:3\n",
            "#tags column:6\n",
        ] {
            assert!(content.contains(header), "missing {header:?}");
        }
    }

    #[test]
    fn export_note_csv_omits_column_headers_when_metadata_disabled() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        let (_, content) = export_notes(&mut col, no_metadata_note_csv_request);
        for header in [
            "#guid column:",
            "#notetype column:",
            "#deck column:",
            "#tags column:",
        ] {
            assert!(!content.contains(header), "unexpected {header:?}");
        }
    }

    #[test]
    fn export_note_csv_fields_and_guid_in_correct_columns() {
        // with all metadata: guid(0) | notetype(1) | deck(2) | front(3) | back(4) |
        // tags(5)
        let mut col = Collection::new();
        let note = NoteAdder::basic(&mut col)
            .fields(&["hello", "world"])
            .add(&mut col);
        let (_, content) = export_notes(&mut col, note_csv_request);
        let record = first_record(&content);
        assert_eq!(&record[0], &note.guid);
        assert_eq!(&record[3], "hello");
        assert_eq!(&record[4], "world");
    }

    #[test]
    fn export_note_csv_omits_guid_value_when_with_guid_false() {
        let mut col = Collection::new();
        let note = NoteAdder::basic(&mut col)
            .fields(&["hello", "world"])
            .add(&mut col);
        let (_, content) = export_notes(&mut col, no_metadata_note_csv_request);
        assert!(!content.contains(&note.guid), "got: {content}");
        assert!(content.contains("hello"), "got: {content}");
        assert!(content.contains("world"), "got: {content}");
    }

    #[test]
    fn export_note_csv_preserves_html_in_fields_when_with_html_true() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col)
            .fields(&["<i>italic</i>", "plain back"])
            .add(&mut col);
        let (_, content) = export_notes(&mut col, note_csv_request);
        assert!(content.contains("<i>italic</i>"), "got: {content}");
    }

    #[test]
    fn export_note_csv_with_html_false_strips_html_tags() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col)
            .fields(&["<b>bold text</b>", "world"])
            .add(&mut col);
        let (_, content) = export_notes(&mut col, |path| ExportNoteCsvRequest {
            with_html: false,
            ..no_metadata_note_csv_request(path)
        });
        assert!(content.contains("bold text"), "got: {content}");
        assert!(!content.contains("<b>"), "got: {content}");
    }
}
