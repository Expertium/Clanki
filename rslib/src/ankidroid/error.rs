// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use crate::error::DbErrorKind as DB;
use crate::error::FilteredDeckError;
use crate::error::InvalidInputError;
use crate::error::NetworkError;
use crate::error::NetworkErrorKind as Net;
use crate::error::NotFoundError;
use crate::error::SearchErrorKind;
use crate::error::SyncErrorKind as Sync;
use crate::prelude::AnkiError;

pub(crate) fn debug_produce_error(s: &str) -> AnkiError {
    let info = "error_value".to_string();
    match s {
        "TemplateError" => AnkiError::TemplateError { info },
        "DbErrorFileTooNew" => AnkiError::db_error(info, DB::FileTooNew),
        "DbErrorFileTooOld" => AnkiError::db_error(info, DB::FileTooOld),
        "DbErrorMissingEntity" => AnkiError::db_error(info, DB::MissingEntity),
        "DbErrorCorrupt" => AnkiError::db_error(info, DB::Corrupt),
        "DbErrorLocked" => AnkiError::db_error(info, DB::Locked),
        "DbErrorOther" => AnkiError::db_error(info, DB::Other),
        "NetworkError" => AnkiError::NetworkError {
            source: NetworkError {
                info,
                kind: Net::Offline,
            },
        },
        "SyncErrorConflict" => AnkiError::sync_error(info, Sync::Conflict),
        "SyncErrorServerError" => AnkiError::sync_error(info, Sync::ServerError),
        "SyncErrorClientTooOld" => AnkiError::sync_error(info, Sync::ClientTooOld),
        "SyncErrorAuthFailed" => AnkiError::sync_error(info, Sync::AuthFailed),
        "SyncErrorServerMessage" => AnkiError::sync_error(info, Sync::ServerMessage),
        "SyncErrorClockIncorrect" => AnkiError::sync_error(info, Sync::ClockIncorrect),
        "SyncErrorOther" => AnkiError::sync_error(info, Sync::Other),
        "SyncErrorResyncRequired" => AnkiError::sync_error(info, Sync::ResyncRequired),
        "SyncErrorDatabaseCheckRequired" => {
            AnkiError::sync_error(info, Sync::DatabaseCheckRequired)
        }
        "JSONError" => AnkiError::JsonError { info },
        "ProtoError" => AnkiError::ProtoError { info },
        "Interrupted" => AnkiError::Interrupted,
        "CollectionNotOpen" => AnkiError::CollectionNotOpen,
        "CollectionAlreadyOpen" => AnkiError::CollectionAlreadyOpen,
        "NotFound" => AnkiError::NotFound {
            source: NotFoundError {
                type_name: "".to_string(),
                identifier: "".to_string(),
                backtrace: None,
            },
        },
        "Existing" => AnkiError::Existing,
        "FilteredDeckError" => AnkiError::FilteredDeckError {
            source: FilteredDeckError::FilteredDeckRequired,
        },
        "SearchError" => AnkiError::SearchError {
            source: SearchErrorKind::EmptyGroup,
        },
        _ => AnkiError::InvalidInput {
            source: InvalidInputError {
                message: info,
                source: None,
                backtrace: None,
            },
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn debug_produce_error_covers_all_variants() {
        for name in [
            "TemplateError",
            "DbErrorFileTooNew",
            "DbErrorFileTooOld",
            "DbErrorMissingEntity",
            "DbErrorCorrupt",
            "DbErrorLocked",
            "DbErrorOther",
            "NetworkError",
            "SyncErrorConflict",
            "SyncErrorServerError",
            "SyncErrorClientTooOld",
            "SyncErrorAuthFailed",
            "SyncErrorServerMessage",
            "SyncErrorClockIncorrect",
            "SyncErrorOther",
            "SyncErrorResyncRequired",
            "SyncErrorDatabaseCheckRequired",
            "JSONError",
            "ProtoError",
            "Interrupted",
            "CollectionNotOpen",
            "CollectionAlreadyOpen",
            "NotFound",
            "Existing",
            "FilteredDeckError",
            "SearchError",
        ] {
            let err = debug_produce_error(name);
            assert!(!format!("{:?}", err).is_empty());
        }
        assert!(!format!("{:?}", debug_produce_error("unknown")).is_empty());
    }
}
