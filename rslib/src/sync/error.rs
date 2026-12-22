// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::error::Error;
use std::fmt::Display;
use std::fmt::Formatter;

use axum::http::StatusCode;
use axum::response::IntoResponse;
use axum::response::Redirect;
use axum::response::Response;

pub type HttpResult<T, E = HttpError> = Result<T, E>;

#[derive(Debug)]
pub struct HttpError {
    pub code: StatusCode,
    pub context: String,
    pub source: Option<Box<dyn Error + Send + Sync>>,
}

impl Display for HttpError {
    fn fmt(&self, f: &mut Formatter<'_>) -> std::fmt::Result {
        write!(f, "{} (code={})", self.context, self.code.as_u16())
    }
}

impl Error for HttpError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match &self.source {
            None => None,
            Some(err) => Some(err.as_ref()),
        }
    }
}

impl HttpError {
    pub fn new_without_source(code: StatusCode, context: impl Into<String>) -> Self {
        Self {
            code,
            context: context.into(),
            source: None,
        }
    }

    /// Compatibility with ensure!() macro
    pub fn fail<T>(self) -> Result<T, Self> {
        Err(self)
    }
}

impl IntoResponse for HttpError {
    fn into_response(self) -> Response {
        let HttpError {
            code,
            context,
            source,
        } = self;
        if code.is_server_error() && code != StatusCode::NOT_IMPLEMENTED {
            tracing::error!(context, ?source, httpstatus = code.as_u16(),);
        } else {
            tracing::info!(context, ?source, httpstatus = code.as_u16(),);
        }
        if code == StatusCode::PERMANENT_REDIRECT {
            Redirect::permanent(&context).into_response()
        } else {
            (code, code.as_str().to_string()).into_response()
        }
    }
}

pub trait OrHttpErr: Sized {
    type Value;

    fn or_http_err(
        self,
        code: StatusCode,
        context: impl Into<String>,
    ) -> Result<Self::Value, HttpError>;

    fn or_bad_request(self, context: impl Into<String>) -> Result<Self::Value, HttpError> {
        self.or_http_err(StatusCode::BAD_REQUEST, context)
    }

    fn or_internal_err(self, context: impl Into<String>) -> Result<Self::Value, HttpError> {
        self.or_http_err(StatusCode::INTERNAL_SERVER_ERROR, context)
    }

    fn or_forbidden(self, context: impl Into<String>) -> Result<Self::Value, HttpError> {
        self.or_http_err(StatusCode::FORBIDDEN, context)
    }

    fn or_conflict(self, context: impl Into<String>) -> Result<Self::Value, HttpError> {
        self.or_http_err(StatusCode::CONFLICT, context)
    }

    fn or_not_found(self, context: impl Into<String>) -> Result<Self::Value, HttpError> {
        self.or_http_err(StatusCode::NOT_FOUND, context)
    }

    fn or_permanent_redirect(self, context: impl Into<String>) -> Result<Self::Value, HttpError> {
        self.or_http_err(StatusCode::PERMANENT_REDIRECT, context)
    }
}

impl<T, E> OrHttpErr for Result<T, E>
where
    E: Into<Box<dyn Error + Send + Sync + 'static>>,
{
    type Value = T;

    fn or_http_err(
        self,
        code: StatusCode,
        context: impl Into<String>,
    ) -> Result<Self::Value, HttpError> {
        self.map_err(|err| HttpError {
            code,
            context: context.into(),
            source: Some(err.into()),
        })
    }
}

impl<T> OrHttpErr for Option<T> {
    type Value = T;

    fn or_http_err(
        self,
        code: StatusCode,
        context: impl Into<String>,
    ) -> Result<Self::Value, HttpError> {
        self.ok_or_else(|| HttpError::new_without_source(code, context))
    }
}

#[cfg(test)]
mod tests {
    use std::error::Error as _;

    use super::*;

    #[test]
    fn http_error_helpers_and_responses_cover_all_branches() {
        let source = Err::<(), _>(std::io::Error::other("boom"));
        let err = source.or_internal_err("failed").unwrap_err();
        assert_eq!(err.code, StatusCode::INTERNAL_SERVER_ERROR);
        assert!(err.source().is_some());
        assert!(err.to_string().contains("failed"));
        assert!(err.fail::<()>().is_err());

        assert_eq!(
            Err::<(), _>(std::io::Error::other("bad"))
                .or_bad_request("bad")
                .unwrap_err()
                .code,
            StatusCode::BAD_REQUEST
        );
        assert_eq!(
            Err::<(), _>(std::io::Error::other("bad"))
                .or_forbidden("bad")
                .unwrap_err()
                .code,
            StatusCode::FORBIDDEN
        );
        assert_eq!(
            Err::<(), _>(std::io::Error::other("bad"))
                .or_conflict("bad")
                .unwrap_err()
                .code,
            StatusCode::CONFLICT
        );
        assert_eq!(
            Err::<(), _>(std::io::Error::other("bad"))
                .or_not_found("bad")
                .unwrap_err()
                .code,
            StatusCode::NOT_FOUND
        );
        let redirect = None::<()>.or_permanent_redirect("/moved").unwrap_err();
        assert_eq!(redirect.code, StatusCode::PERMANENT_REDIRECT);
        assert!(redirect.source().is_none());
        let response = redirect.into_response();
        assert_eq!(response.status(), StatusCode::PERMANENT_REDIRECT);

        let client_err = HttpError::new_without_source(StatusCode::BAD_REQUEST, "bad");
        assert_eq!(client_err.into_response().status(), StatusCode::BAD_REQUEST);
        let not_impl = HttpError::new_without_source(StatusCode::NOT_IMPLEMENTED, "nope");
        assert_eq!(
            not_impl.into_response().status(),
            StatusCode::NOT_IMPLEMENTED
        );
        let server_err = HttpError::new_without_source(StatusCode::BAD_GATEWAY, "gw");
        assert_eq!(server_err.into_response().status(), StatusCode::BAD_GATEWAY);
    }
}
