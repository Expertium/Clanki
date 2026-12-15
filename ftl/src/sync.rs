// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::path::Path;
use std::process::Command;

use anki_process::CommandExt;
use anyhow::bail;
use anyhow::Context;
use anyhow::Result;
use camino::Utf8Path;

#[derive(Debug)]
struct Module {
    template_folder: &'static Utf8Path,
    translation_repo: &'static Utf8Path,
}

/// Our ftl submodules are checked out over unauthenticated https; a separate
/// remote is used to push via authenticated ssh.
const GIT_REMOTE: &str = "ssh";

pub fn sync() -> Result<()> {
    let modules = [
        Module {
            template_folder: "ftl/core".into(),
            translation_repo: "ftl/core-repo/core".into(),
        },
        Module {
            template_folder: "ftl/qt".into(),
            translation_repo: "ftl/qt-repo/desktop".into(),
        },
    ];

    check_clean()?;
    for module in modules {
        fetch_new_translations(&module)?;
        push_new_templates(&module)?;
    }
    commit(".", "Update translations").context("failure expected if no translations changed")?;
    Ok(())
}

fn check_clean() -> Result<()> {
    let output = Command::new("git")
        .arg("diff")
        .output()
        .context("git diff")?;
    if !output.status.success() {
        bail!("git diff");
    }
    if !output.stdout.is_empty() {
        bail!("please commit any outstanding changes first");
    }
    Ok(())
}

fn git(folder: impl AsRef<Path>, args: &[&str]) -> Result<()> {
    Command::new("git")
        .current_dir(folder)
        .args(args)
        .ensure_success()?;
    Ok(())
}

fn fetch_new_translations(module: &Module) -> Result<()> {
    git(module.translation_repo, &["checkout", "main"])?;
    git(module.translation_repo, &["pull", "origin", "main"])
}

fn push_new_templates(module: &Module) -> Result<()> {
    Command::new("rsync")
        .args(["-ai", "--delete", "--no-perms", "--no-times", "-c"])
        .args([
            format!("{}/", module.template_folder),
            format!("{}/", module.translation_repo.join("templates")),
        ])
        .ensure_success()?;
    let changes_pending = !Command::new("git")
        .current_dir(module.translation_repo)
        .args(["diff", "--exit-code"])
        .status()
        .context("git")?
        .success();
    if changes_pending {
        commit(module.translation_repo, "Update templates")?;
        push(module.translation_repo)?;
    }
    Ok(())
}

fn push(repo: &Utf8Path) -> Result<()> {
    git(repo, &["push", GIT_REMOTE, "main"])?;
    // ensure origin matches ssh remote
    git(repo, &["fetch"])
}

fn commit(folder: impl AsRef<Path>, message: &str) -> Result<()> {
    git(folder, &["commit", "-a", "-m", message])
}
