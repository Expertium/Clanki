// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

#![cfg(test)]

use std::borrow::Cow;
use std::env;
use std::iter;
use std::sync::LazyLock;
use std::time::Duration;

use anki::links::help_page_link_suffix;
use anki::links::help_page_to_link;
use anki::links::HelpPage;
use futures::StreamExt;
use itertools::Itertools;
use linkcheck::validation::check_web;
use linkcheck::validation::Context;
use linkcheck::validation::Reason;
use linkcheck::BasicContext;
use regex::Regex;
use reqwest::Url;
use strum::IntoEnumIterator;

const WEB_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Clone)]
enum CheckableUrl {
    HelpPage(HelpPage),
    String(&'static str),
}

impl CheckableUrl {
    fn url(&self) -> Cow<'_, str> {
        match *self {
            Self::HelpPage(page) => help_page_to_link(page).into(),
            Self::String(s) => s.into(),
        }
    }

    fn anchor(&self) -> Cow<'_, str> {
        match *self {
            Self::HelpPage(page) => help_page_link_suffix(page).into(),
            Self::String(s) => s.split('#').next_back().unwrap_or_default().into(),
        }
    }
}

fn ts_help_pages() -> impl Iterator<Item = &'static str> {
    static QUOTED_URL: LazyLock<Regex> = LazyLock::new(|| Regex::new("\"(http.+)\"").unwrap());

    QUOTED_URL
        .captures_iter(include_str!("../../../ts/lib/tslib/help-page.ts"))
        .map(|caps| caps.get(1).unwrap().as_str())
}

#[tokio::test]
async fn check_links() {
    if env::var("ONLINE_TESTS").is_err() {
        println!("test disabled; ONLINE_TESTS not set");
        return;
    }
    let ctx = BasicContext::default();
    let results: Vec<_> = futures::stream::iter(
        HelpPage::iter()
            .map(CheckableUrl::HelpPage)
            .chain(ts_help_pages().map(CheckableUrl::String)),
    )
    .map(|page| check_url(page, &ctx))
    .buffer_unordered(ctx.concurrency())
    .collect()
    .await;
    let invalid: Vec<_> = results.into_iter().filter_map(Result::err).collect();
    if !invalid.is_empty() {
        let message = iter::once("invalid links found:")
            .chain(invalid.iter().map(String::as_str))
            .join("\n  - ");
        panic!("{message}");
    }
}

async fn check_url(page: CheckableUrl, ctx: &BasicContext) -> Result<(), String> {
    let link = page.url();
    match Url::parse(&link) {
        Ok(url) if url.as_str() == link => {
            let timeout = tokio::time::timeout(WEB_TIMEOUT, check_web(&url, ctx));
            match timeout.await {
                Err(_) => Err(format!("Timed out: {link}")),
                Ok(Ok(())) => Ok(()),
                Ok(Err(Reason::Dom)) => Err(format!(
                    "'#{}' not found on '{}{}'",
                    url.fragment().unwrap(),
                    url.domain().unwrap(),
                    url.path(),
                )),
                Ok(Err(Reason::Web(err))) => Err(err.to_string()),
                _ => unreachable!(),
            }
        }
        Ok(_) => Err(format!("'{}' is not a valid URL part", page.anchor())),
        Err(err) => Err(err.to_string()),
    }
}
