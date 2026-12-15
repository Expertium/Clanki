// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::str::Utf8Error;

use anki_i18n::I18n;
use rusqlite::types::FromSqlError;
use rusqlite::Error;
use snafu::Snafu;

use super::AnkiError;

#[derive(Debug, PartialEq, Eq, Snafu)]
#[snafu(display("{kind:?}: {info}"))]
pub struct DbError {
    pub info: String,
    pub kind: DbErrorKind,
}

#[derive(Debug, PartialEq, Eq)]
pub enum DbErrorKind {
    FileTooNew,
    FileTooOld,
    MissingEntity,
    Corrupt,
    Locked,
    Utf8,
    Other,
}

impl AnkiError {
    pub(crate) fn db_error(info: impl Into<String>, kind: DbErrorKind) -> Self {
        AnkiError::DbError {
            source: DbError {
                info: info.into(),
                kind,
            },
        }
    }
}

impl From<Error> for AnkiError {
    fn from(err: Error) -> Self {
        match &err {
            Error::SqliteFailure(error, Some(_))
                if error.code == rusqlite::ErrorCode::DatabaseBusy =>
            {
                AnkiError::db_error("", DbErrorKind::Locked)
            }
            Error::SqliteFailure(_, Some(reason)) if reason.contains("regex parse error") => {
                AnkiError::InvalidRegex {
                    info: reason.to_owned(),
                }
            }
            Error::FromSqlConversionFailure(_, _, err)
                if err.downcast_ref::<Utf8Error>().is_some() =>
            {
                AnkiError::db_error("", DbErrorKind::Utf8)
            }
            _ => AnkiError::db_error(format!("{err:?}"), DbErrorKind::Other),
        }
    }
}

impl From<FromSqlError> for AnkiError {
    fn from(err: FromSqlError) -> Self {
        match &err {
            FromSqlError::Other(err) if err.downcast_ref::<Utf8Error>().is_some() => {
                AnkiError::db_error("", DbErrorKind::Utf8)
            }
            _ => AnkiError::db_error(format!("{err:?}"), DbErrorKind::Other),
        }
    }
}

impl DbError {
    pub fn message(&self, _tr: &I18n) -> String {
        match self.kind {
            DbErrorKind::Corrupt => self.info.clone(),
            // fixme: i18n
            DbErrorKind::Locked => "Anki already open, or media currently syncing.".into(),
            _ => format!("{self:?}"),
        }
    }
}
