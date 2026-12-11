"""The public pages in the visitor's language: English, French, German or Arabic.

The language is decided on the server, so a page arrives in it at once. In order:

1. ``?lang=fr``: the visitor chose one; kept in a cookie for a year.
2. ``?country=TN``: shows what a visitor from there would see (for testing).
3. the cookie of an earlier visit.
4. the country of the visitor's address, from a table shipped with Proofline
   (``country.py``): no outside service is asked and the address is not stored.
5. the browser's own languages (``Accept-Language``), then English.

Templates mark text with Jinja's ``{% trans %}``; the English text is the key of
the translation in ``<lang>.json``. The app behind the sign-in is English.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from jinja2 import Environment, pass_context
from starlette.requests import Request
from starlette.responses import Response

from proofline.web.auth import app_of
from proofline.web.i18n.country import country_of

if TYPE_CHECKING:
    from jinja2.runtime import Context

ENGLISH = "en"
LANGUAGES = {"en": "English", "fr": "Français", "de": "Deutsch", "ar": "العربية"}
RIGHT_TO_LEFT = {"ar"}
COOKIE = "lang"
COOKIE_MAX_AGE = 365 * 24 * 3600
LOGIN = "/review/login"
PAGES = {"/", "/pricing", "/security", "/documentation", "/demo", LOGIN}

# Countries whose visitors see another language than English, with the country's
# name in that language. The Maghreb reads French at work.
COUNTRIES: dict[str, dict[str, str]] = {
    "de": {"DE": "Deutschland", "AT": "Österreich", "LI": "Liechtenstein"},
    "fr": {
        "FR": "France", "BE": "Belgique", "LU": "Luxembourg", "MC": "Monaco",
        "SN": "Sénégal", "CI": "Côte d'Ivoire", "ML": "Mali", "BF": "Burkina Faso",
        "NE": "Niger", "TD": "Tchad", "CF": "République centrafricaine", "CM": "Cameroun",
        "GA": "Gabon", "CG": "Congo", "CD": "République démocratique du Congo",
        "MG": "Madagascar", "RW": "Rwanda", "BI": "Burundi", "DJ": "Djibouti",
        "MA": "Maroc", "TN": "Tunisie", "DZ": "Algérie",
    },
    "ar": {
        "SA": "السعودية", "EG": "مصر", "LY": "ليبيا", "IQ": "العراق", "JO": "الأردن",
        "KW": "الكويت", "OM": "عُمان", "QA": "قطر", "YE": "اليمن", "BH": "البحرين",
        "LB": "لبنان", "SY": "سوريا", "SD": "السودان",
    },
}  # fmt: skip
COUNTRY_LANGUAGE = {code: lang for lang, names in COUNTRIES.items() for code in names}


class Choice(NamedTuple):
    lang: str
    country: str | None = None  # set when the country decided: the page says so
    save: bool = False


def _known(value: str | None) -> str | None:
    value = (value or "").strip().lower()
    return value if value in LANGUAGES else None


def preferred(header: str) -> str:
    """The first language of an Accept-Language header that Proofline speaks."""
    wanted: list[tuple[float, str]] = []
    for part in header[:500].split(","):
        tag, _, weight = part.strip().partition(";q=")
        try:
            quality = float(weight) if weight else 1.0
        except ValueError:
            continue
        lang = _known(tag.partition("-")[0])
        if lang and quality > 0:
            wanted.append((-quality, lang))
    return min(wanted, key=lambda w: w[0])[1] if wanted else ENGLISH


def client_address(request: Request) -> str:
    """The visitor's address. The proxy in front appends it last to X-Forwarded-For;
    anything before it was sent by the visitor. It only ever picks a language."""
    forwarded = request.headers.get("x-forwarded-for", "").rpartition(",")[2].strip()
    return forwarded or (request.client.host if request.client else "")


def _decide(request: Request) -> Choice:
    if request.url.path not in PAGES and not request.url.path.startswith("/auth/"):
        return Choice(ENGLISH)
    if chosen := _known(request.query_params.get("lang")):
        return Choice(chosen, save=True)
    pretended = request.query_params.get("country", "").strip().upper()
    if len(pretended) == 2 and pretended.isascii() and pretended.isalpha():
        lang = COUNTRY_LANGUAGE.get(pretended, ENGLISH)
        return Choice(lang, pretended if lang != ENGLISH else None, save=True)
    if kept := _known(request.cookies.get(COOKIE)):
        return Choice(kept)
    country = country_of(client_address(request))
    if country and (lang := COUNTRY_LANGUAGE.get(country, ENGLISH)) != ENGLISH:
        return Choice(lang, country, save=True)
    return Choice(preferred(request.headers.get("accept-language", "")))


def choice(request: Request) -> Choice:
    """Decided once per request."""
    found: Choice | None = getattr(request.state, "language", None)
    if found is None:
        found = request.state.language = _decide(request)
    return found


def finish(request: Request, response: Response, *, secure: bool) -> None:
    """Keep the choice for the next visit, and tell caches what the page depends on."""
    found: Choice | None = getattr(request.state, "language", None)
    if found is None or request.url.path not in PAGES:
        return
    response.headers["Content-Language"] = found.lang
    response.headers.append("Vary", "Cookie, Accept-Language")
    response.headers.setdefault("Cache-Control", "private, no-cache")
    if found.save and response.status_code < 400:
        response.set_cookie(
            COOKIE, found.lang, max_age=COOKIE_MAX_AGE, samesite="lax", httponly=True, secure=secure
        )


def flag(country: str) -> str:
    """The flag as an emoji: the page may load no picture from another site."""
    return "".join(chr(0x1F1E6 + ord(letter) - ord("A")) for letter in country)


@cache
def catalog(lang: str) -> dict[str, str]:
    if lang == ENGLISH:
        return {}
    text = (Path(__file__).parent / f"{lang}.json").read_text(encoding="utf-8")
    found: dict[str, str] = json.loads(text)
    return found


def _translate(lang: str, text: str) -> str:
    return catalog(lang).get(text, text)


@pass_context
def _gettext(context: Context, text: str) -> str:
    return _translate(context.get("lang", ENGLISH), text)


@pass_context
def _ngettext(context: Context, one: str, many: str, n: int) -> str:
    return _translate(context.get("lang", ENGLISH), one if n == 1 else many)


@pass_context
def say(context: Context, text: str | None) -> str:
    """A text that comes from the code (a plan's pitch, an error), escaped as usual."""
    return _translate(context.get("lang", ENGLISH), text or "")


@pass_context
def thousands(context: Context, value: int) -> str:
    """1,500 in English and Arabic; German and French read a comma as a decimal point."""
    mark = {"de": ".", "fr": "\u202f"}.get(context.get("lang", ENGLISH), ",")
    return f"{value:,}".replace(",", mark)


def install(env: Environment) -> None:
    env.add_extension("jinja2.ext.i18n")
    env.install_gettext_callables(_gettext, _ngettext, newstyle=True)  # type: ignore[attr-defined]
    env.globals.update(say=say, thousands=thousands)


def _links(request: Request) -> dict[str, str]:
    """This page in every language. A sign-in in progress is not restarted."""
    path = request.url.path if request.url.path in PAGES else LOGIN
    if path != request.url.path:
        return {lang: f"{path}?lang={lang}" for lang in LANGUAGES}
    url = request.url.remove_query_params(["country", "lang"])
    links = {}
    for lang in LANGUAGES:
        links[lang] = f"{path}?{url.include_query_params(lang=lang).query}"
    return links


def context(request: Request) -> dict[str, Any]:
    """What every template gets: the language, its direction and the way to change it."""
    found = choice(request)
    translated = request.url.path in PAGES or request.url.path.startswith("/auth/")
    names = COUNTRIES.get(found.lang, {})
    return {
        "lang": found.lang,
        "dir": "rtl" if found.lang in RIGHT_TO_LEFT else "ltr",
        "language_links": _links(request) if translated else {},
        "languages": LANGUAGES,
        "site_url": (app_of(request).settings.public_url or str(request.base_url)).rstrip("/"),
        "detected": f"{flag(found.country)} {names[found.country]}" if found.country else None,
    }
