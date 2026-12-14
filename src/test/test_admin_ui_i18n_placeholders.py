"""Guards the admin-ui i18n placeholders (Extensions pairing strings and beyond).

The admin-ui formatter (`admin-ui/lib/i18n/i18n-store.ts::interpolate`) only
replaces ``{{name}}``. A string written with ``{name}`` is shown to the user
verbatim, which is what happened in Access -> Extensions. These tests keep
that from regressing and keep placeholders consistent across languages.
"""

import json
import re
from pathlib import Path

import pytest

LOCALES_DIR = (
    Path(__file__).resolve().parents[2] / "admin-ui" / "lib" / "i18n" / "locales"
)
LANGS = ["it", "en", "es", "fr", "de"]
# Same pattern as the runtime formatter in i18n-store.ts.
DOUBLE = re.compile(r"\{\{(\w+)\}\}")
SINGLE = re.compile(r"(?<!\{)\{\w+\}(?!\})")


def _flatten(node, prefix=""):
    """Flatten a nested locale dict into {dotted.key: string}."""
    out = {}
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(_flatten(value, path + "."))
        else:
            out[path] = value
    return out


def _load(lang):
    return _flatten(
        json.loads((LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8"))
    )


def _interpolate(template, vars_):
    """Python twin of the admin-ui `interpolate` function."""
    return DOUBLE.sub(lambda m: str(vars_.get(m.group(1), m.group(0))), template)


@pytest.mark.parametrize("lang", LANGS)
def test_extensions_strings_use_runtime_placeholder_format(lang):
    """Scenario: every admin_extensions string only uses {{x}}, never {x}."""
    bad = {
        k: v
        for k, v in _load(lang).items()
        if k.startswith("admin_extensions.") and SINGLE.search(v)
    }
    assert not bad, f"single-brace placeholders (not interpolated at runtime): {bad}"


@pytest.mark.parametrize("lang", LANGS)
def test_extensions_pairing_strings_fully_interpolated(lang):
    """Scenario: with the values the page passes, no `{...}` is left on screen."""
    s = _load(lang)
    cases = {
        "admin_extensions.pending_code": {"when": "6 dic 2026", "used": 1, "max": 5},
        "admin_extensions.reveal.code.title": {"name": "Apps"},
        "admin_extensions.reveal.key.title": {"name": "Apps"},
        "admin_extensions.reveal.expires": {"when": "6 dic 2026"},
        "admin_extensions.confirm.rotate.title": {"name": "Apps"},
        "admin_extensions.confirm.revoke.title": {"name": "Apps"},
        "admin_extensions.confirm.delete.title": {"name": "Apps"},
    }
    for key, vars_ in cases.items():
        rendered = _interpolate(s[key], vars_)
        assert "{" not in rendered and "}" not in rendered, (
            f"{lang}:{key} -> {rendered!r}"
        )


def test_admin_extensions_placeholders_match_across_languages():
    """Scenario: each admin_extensions key has the same {{placeholders}} in all languages."""
    base = {k: v for k, v in _load("it").items() if k.startswith("admin_extensions.")}
    for lang in LANGS[1:]:
        other = _load(lang)
        for key, value in base.items():
            assert set(DOUBLE.findall(value)) == set(DOUBLE.findall(other[key])), (
                f"{lang}:{key}"
            )


# --- extension scopes -------------------------------------------------------------

SHARED_TSX = (
    Path(__file__).resolve().parents[2]
    / "admin-ui"
    / "components"
    / "service-accounts"
    / "shared.tsx"
)


def _extension_scopes():
    """Scopes the Extensions form offers: DEFAULT_SCOPES plus the ones listed in EXTENSION_SCOPES."""
    text = SHARED_TSX.read_text(encoding="utf-8")
    default = re.search(r"DEFAULT_SCOPES = \[(.*?)\]", text, re.S).group(1)
    extra = re.search(r"EXTENSION_SCOPES = \[(.*?)\]", text, re.S).group(1)
    return re.findall(r'"([a-z:_]+)"', default) + re.findall(r'"([a-z:_]+)"', extra)


def test_extension_form_offers_every_user_scope():
    """An admin must be able to grant any scope the backend accepts (extensions:read was missing)."""
    from src.api.auth.scopes import ALLOWED_USER_SCOPES

    assert set(_extension_scopes()) == set(ALLOWED_USER_SCOPES)


@pytest.mark.parametrize("lang", LANGS)
def test_every_extension_scope_has_a_label(lang):
    strings = _load(lang)
    missing = [
        s
        for s in _extension_scopes()
        if not any(
            key.endswith("scopes." + re.sub(r"[^a-z0-9]+", "_", s, flags=re.I))
            for key in strings
        )
    ]
    assert not missing, f"{lang}: scopes without a label: {missing}"
