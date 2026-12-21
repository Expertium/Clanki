# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Heavy modules load on first use, not while aqt starts."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

import anki.httpclient
import aqt.addons
import aqt.editor_legacy


def _env() -> dict[str, str]:
    """The child interpreter needs the same import paths as this one."""
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if isinstance(p, str) and p),
    }


def test_addons_module_keeps_the_http_client_name() -> None:
    assert aqt.addons.HttpClient is anki.httpclient.HttpClient
    assert "HttpClient" in dir(aqt.addons)


def test_editor_keeps_the_names_it_used_to_import() -> None:
    import bs4

    assert aqt.editor_legacy.bs4 is bs4
    assert aqt.editor_legacy.BeautifulSoup is bs4.BeautifulSoup
    assert aqt.editor_legacy.HttpClient is anki.httpclient.HttpClient
    assert aqt.editor_legacy.requests.__name__ == "requests"
    for name in ("bs4", "BeautifulSoup", "HttpClient", "requests"):
        assert name in dir(aqt.editor_legacy)


@pytest.mark.parametrize("module", ["aqt.addons", "aqt.editor_legacy"])
def test_unknown_names_still_raise(module: str) -> None:
    import importlib

    with pytest.raises(AttributeError):
        getattr(importlib.import_module(module), "no_such_name")


def test_starting_aqt_does_not_import_bs4() -> None:
    code = "import sys\nimport aqt\nimport aqt.main\nprint('bs4' in sys.modules)\n"
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert out.stdout.strip() == "False"


def test_starting_aqt_does_not_import_dialogs_or_forms() -> None:
    modules = (
        "aqt.addcards",
        "aqt.browser",
        "aqt.editcurrent",
        "aqt.filtered_deck",
        "aqt.forms.main",
        "aqt.forms.profiles",
        "aqt.preferences",
        "aqt.rwkv_scheduler",
        "aqt.stats",
    )
    code = (
        "import sys\n"
        "import aqt\n"
        "import aqt.main\n"
        f"print([name for name in {modules!r} if name in sys.modules])\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert out.stdout.strip() == "[]"


def test_aqt_keeps_its_lazy_dialog_module_attributes() -> None:
    code = (
        "import aqt\n"
        "print(aqt.addcards.__name__, aqt.browser.__name__, aqt.stats.__name__)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert out.stdout.strip() == "aqt.addcards aqt.browser aqt.stats"


def test_aqt_lazily_imports_any_submodule_on_attribute_access() -> None:
    code = (
        "import sys\n"
        "import aqt\n"
        "assert 'aqt.editor' not in sys.modules\n"
        "assert aqt.editor.__name__ == 'aqt.editor'\n"
        "class AddonLike:\n"
        "    def show(self, editor: aqt.editor.Editor) -> None:\n"
        "        pass\n"
        "assert AddonLike.show.__annotations__['editor'] is aqt.editor.Editor\n"
        "assert aqt.editor_legacy.__name__ == 'aqt.editor_legacy'\n"
        "assert aqt.forms.__name__ == 'aqt.forms'\n"
        "try:\n"
        "    aqt.no_such_module\n"
        "except AttributeError:\n"
        "    print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert out.stdout.strip() == "ok"


def test_aqt_submodule_import_errors_are_not_masked() -> None:
    code = (
        "import os, tempfile\n"
        "import aqt\n"
        "with tempfile.TemporaryDirectory() as tmp:\n"
        "    probe = os.path.join(tmp, 'missing_dependency_probe.py')\n"
        "    with open(probe, 'w', encoding='utf-8') as f:\n"
        "        f.write('import definitely_missing_dependency\\n')\n"
        "    aqt.__path__.insert(0, tmp)\n"
        "    try:\n"
        "        getattr(aqt, 'missing_dependency_probe')\n"
        "    except ModuleNotFoundError as err:\n"
        "        assert err.name == 'definitely_missing_dependency', err.name\n"
        "        print('ok')\n"
        "    else:\n"
        "        raise AssertionError('expected ModuleNotFoundError')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert out.stdout.strip() == "ok"


def test_reviewer_does_not_import_the_browser_package() -> None:
    code = (
        "import sys\n"
        "import aqt.reviewer, aqt.overview\n"
        "assert 'aqt.browser' not in sys.modules\n"
        "from aqt.card_info import ReviewerCardInfo\n"
        "from aqt.browser.card_info import ReviewerCardInfo as BrowserCardInfo\n"
        "assert ReviewerCardInfo is BrowserCardInfo\n"
        "print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert out.stdout.strip() == "ok"


def test_legacy_sidebar_and_previewer_imports_still_work() -> None:
    code = (
        "import aqt.sidebar, aqt.previewer\n"
        "from aqt.sidebar import SidebarItem\n"
        "from aqt.previewer import Previewer\n"
        "assert aqt.sidebar.SidebarItem is SidebarItem\n"
        "assert aqt.previewer.Previewer is Previewer\n"
        "print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert out.stdout.strip() == "ok"


def test_forms_package_exposes_every_form_module() -> None:
    import aqt.forms

    expected = {
        "about",
        "addcards",
        "addfield",
        "addmodel",
        "addonconf",
        "addons",
        "browser",
        "browserdisp",
        "browseropts",
        "changemodel",
        "clayout_top",
        "customstudy",
        "dconf",
        "debug",
        "editcurrent",
        "edithtml",
        "emptycards",
        "exporting",
        "fields",
        "filtered_deck",
        "finddupes",
        "findreplace",
        "forget",
        "getaddons",
        "main",
        "modelopts",
        "models",
        "preferences",
        "preview",
        "profiles",
        "progress",
        "reposition",
        "setgroup",
        "setlang",
        "stats",
        "studydeck",
        "synclog",
        "taglimit",
        "template",
        "widgets",
    }
    assert expected <= set(dir(aqt.forms))
    with pytest.raises(AttributeError):
        _ = aqt.forms.no_such_form
