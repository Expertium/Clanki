// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use super::LearningQueueEntry;
use super::MainQueueEntry;
use super::MainQueueEntryKind;
use crate::card::CardQueue;
use crate::prelude::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum QueueEntry {
    IntradayLearning(LearningQueueEntry),
    Main(MainQueueEntry),
}

impl QueueEntry {
    pub fn card_id(&self) -> CardId {
        match self {
            QueueEntry::IntradayLearning(e) => e.id,
            QueueEntry::Main(e) => e.id,
        }
    }

    pub fn mtime(&self) -> TimestampSecs {
        match self {
            QueueEntry::IntradayLearning(e) => e.mtime,
            QueueEntry::Main(e) => e.mtime,
        }
    }

    pub fn kind(&self) -> QueueEntryKind {
        match self {
            QueueEntry::IntradayLearning(_e) => QueueEntryKind::Learning,
            QueueEntry::Main(e) => match e.kind {
                MainQueueEntryKind::New => QueueEntryKind::New,
                MainQueueEntryKind::Review => QueueEntryKind::Review,
                MainQueueEntryKind::InterdayLearning => QueueEntryKind::Learning,
            },
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum QueueEntryKind {
    New,
    Learning,
    Review,
}

impl From<&Card> for QueueEntry {
    fn from(card: &Card) -> Self {
        let kind = match card.queue {
            CardQueue::Learn | CardQueue::PreviewRepeat => {
                return QueueEntry::IntradayLearning(LearningQueueEntry {
                    due: TimestampSecs(card.due as i64),
                    id: card.id,
                    mtime: card.mtime,
                    reps: card.reps,
                });
            }
            CardQueue::New => MainQueueEntryKind::New,
            CardQueue::Review | CardQueue::DayLearn => MainQueueEntryKind::Review,
            CardQueue::Suspended | CardQueue::SchedBuried | CardQueue::UserBuried => {
                unreachable!()
            }
        };
        QueueEntry::Main(MainQueueEntry {
            id: card.id,
            mtime: card.mtime,
            kind,
        })
    }
}

impl From<LearningQueueEntry> for QueueEntry {
    fn from(e: LearningQueueEntry) -> Self {
        Self::IntradayLearning(e)
    }
}

impl From<MainQueueEntry> for QueueEntry {
    fn from(e: MainQueueEntry) -> Self {
        Self::Main(e)
    }
}

impl From<&LearningQueueEntry> for QueueEntry {
    fn from(e: &LearningQueueEntry) -> Self {
        Self::IntradayLearning(*e)
    }
}

impl From<&MainQueueEntry> for QueueEntry {
    fn from(e: &MainQueueEntry) -> Self {
        Self::Main(*e)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::card::Card;

    fn card_with_queue(queue: CardQueue) -> Card {
        Card {
            id: CardId(1),
            due: if matches!(queue, CardQueue::Learn | CardQueue::PreviewRepeat) {
                100
            } else {
                -1
            },
            queue,
            mtime: TimestampSecs(50),
            reps: 2,
            ..Default::default()
        }
    }

    #[test]
    fn queue_entry_conversions_and_kinds_cover() {
        let learning = QueueEntry::from(&card_with_queue(CardQueue::Learn));
        assert_eq!(learning.kind(), QueueEntryKind::Learning);
        assert_eq!(learning.card_id(), CardId(1));
        assert_eq!(learning.mtime(), TimestampSecs(50));
        let preview = QueueEntry::from(&card_with_queue(CardQueue::PreviewRepeat));
        assert_eq!(preview.kind(), QueueEntryKind::Learning);
        for (queue, kind) in [
            (CardQueue::New, QueueEntryKind::New),
            (CardQueue::Review, QueueEntryKind::Review),
            (CardQueue::DayLearn, QueueEntryKind::Review),
        ] {
            let entry = QueueEntry::from(&card_with_queue(queue));
            assert_eq!(entry.kind(), kind);
        }
        let learning_entry = LearningQueueEntry {
            due: TimestampSecs(1),
            id: CardId(2),
            mtime: TimestampSecs(3),
            reps: 0,
        };
        let converted: QueueEntry = learning_entry.into();
        assert_eq!(converted.card_id(), CardId(2));
        let borrowed: QueueEntry = (&learning_entry).into();
        assert_eq!(borrowed.mtime(), TimestampSecs(3));
        let main = MainQueueEntry {
            id: CardId(4),
            mtime: TimestampSecs(5),
            kind: MainQueueEntryKind::New,
        };
        let converted: QueueEntry = main.into();
        assert_eq!(converted.kind(), QueueEntryKind::New);
        let borrowed: QueueEntry = (&main).into();
        assert_eq!(borrowed.card_id(), CardId(4));
    }
}
