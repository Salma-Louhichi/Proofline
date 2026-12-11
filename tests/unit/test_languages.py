"""The public pages in four languages: how one is chosen, and that no text is missing."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from fakes import FakeSandbox, ScriptedLLM, make_engine_for
from proofline import usage
from proofline.api.app import create_app
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.storage.repo import Repository, make_engine
from proofline.web import i18n
from proofline.web.i18n.country import country_of
from proofline.web.routes import templates
from proofline.wiring import App

TUNIS, PARIS, BERLIN, CAIRO, GOOGLE = (
    "196.203.1.1", "90.60.1.1", "91.10.1.1", "41.33.1.1", "8.8.8.8")  # fmt: skip
TRANSLATED = ["fr", "de", "ar"]
FROM_CODE = [
    *(plan.pitch for plan in usage.PLANS.values()),
    "Start free",
    "Talk to us",
    "Give your name, a work email and your company.",
    "Too many requests from here; try again in an hour.",
    "You are signed out.",
    "That token does not match the API token of this deployment.",
]


@pytest.fixture
async def client(tmp_path: Path, repo_root: Path) -> AsyncIterator[httpx.AsyncClient]:
    repo = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repo.create_schema()
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    settings = Settings(_env_file=None, api_token=SecretStr("token"), llm_model="fake")
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox())
    app = create_app(App(settings, repo, registry, engine))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proofline") as c,
    ):
        yield c
    await repo.engine.dispose()


def visitor(address: str, languages: str = "") -> dict[str, str]:
    return {"X-Forwarded-For": address, "Accept-Language": languages}


def html_tag(page: httpx.Response) -> str:
    found = re.search(r"<html[^>]*>", page.text)
    assert found
    return found[0]


# -- the country of an address ---------------------------------------------------


@pytest.mark.parametrize(
    ("address", "country"),
    [
        (TUNIS, "TN"), (PARIS, "FR"), (BERLIN, "DE"), (CAIRO, "EG"),
        (f"{PARIS}:4433", "FR"), (f"::ffff:{PARIS}", "FR"), ("2003:c0::1", "DE"),
        (GOOGLE, None), ("127.0.0.1", None), ("10.0.0.4", None), ("", None), ("nonsense", None),
    ],
)  # fmt: skip
def test_the_country_comes_from_the_table_shipped_with_proofline(
    address: str, country: str | None
) -> None:
    assert country_of(address) == country


# -- choosing --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "lang", "said"),
    [(TUNIS, "fr", "🇹🇳 Tunisie"), (BERLIN, "de", "🇩🇪 Deutschland"), (CAIRO, "ar", "🇪🇬 مصر")],
)
async def test_a_first_visit_is_in_the_language_of_the_country_and_says_so_once(
    client: httpx.AsyncClient, address: str, lang: str, said: str
) -> None:
    first = await client.get("/", headers=visitor(address, "en-US,en"))
    assert f'lang="{lang}"' in html_tag(first)
    assert said in first.text
    assert first.headers["content-language"] == lang
    again = await client.get("/pricing", headers=visitor(address, "en-US,en"))
    assert f'lang="{lang}"' in html_tag(again)
    assert 'class="detected"' not in again.text


async def test_arabic_is_written_from_right_to_left(client: httpx.AsyncClient) -> None:
    assert 'dir="rtl"' in html_tag(await client.get("/?lang=ar"))
    assert 'dir="ltr"' in html_tag(await client.get("/?lang=de"))


async def test_the_visitors_own_choice_wins_over_the_country(client: httpx.AsyncClient) -> None:
    await client.get("/?lang=en", headers=visitor(TUNIS))
    page = await client.get("/security", headers=visitor(TUNIS, "fr"))
    assert 'lang="en"' in html_tag(page)


@pytest.mark.parametrize(
    ("header", "lang"),
    [("fr-CH,fr;q=0.9,en;q=0.8", "fr"), ("en;q=0.5,de-CH;q=0.9", "de"), ("ja,zh", "en"),
     ("fr;q=0,en", "en"), ("fr;q=x", "en"), ("", "en")],
)  # fmt: skip
async def test_elsewhere_the_browsers_languages_decide(
    client: httpx.AsyncClient, header: str, lang: str
) -> None:
    page = await client.get("/", headers=visitor(GOOGLE, header))
    assert f'lang="{lang}"' in html_tag(page)
    assert "set-cookie" not in page.headers


async def test_an_address_the_visitor_made_up_is_not_believed(client: httpx.AsyncClient) -> None:
    page = await client.get("/", headers=visitor(f"{PARIS}, {BERLIN}"))
    assert 'lang="de"' in html_tag(page)


async def test_country_in_the_address_shows_what_a_visitor_there_sees(
    client: httpx.AsyncClient,
) -> None:
    await client.get("/?lang=en")
    assert "🇸🇳 Sénégal" in (await client.get("/?country=sn")).text
    assert 'lang="en"' in html_tag(await client.get("/?country=US"))
    ignored = await client.get('/?country="><script>&lang=xx')
    assert 'lang="en"' in html_tag(ignored)


async def test_the_links_keep_the_rest_of_the_address(client: httpx.AsyncClient) -> None:
    page = await client.get("/demo?plan=team&country=FR")
    assert 'href="/demo?plan=team&amp;lang=de"' in page.text
    assert 'hreflang="ar" href="http://proofline/demo?plan=team&amp;lang=ar"' in page.text


async def test_pages_without_a_translation_stay_english(client: httpx.AsyncClient) -> None:
    for path in ("/guide", "/legal/dpa"):
        page = await client.get(path, headers=visitor(PARIS, "fr"))
        assert 'lang="en" dir="ltr"' in html_tag(page)
        assert 'class="languages"' not in page.text


async def test_messages_from_the_code_are_translated_and_escaped(
    client: httpx.AsyncClient,
) -> None:
    await client.get("/?lang=fr")
    form = {"name": "A", "email": "wrong", "company": "B"}
    refused = await client.post("/demo", data=form, headers={"Origin": "http://proofline"})
    assert "Indiquez votre nom" in refused.text
    form = {"name": "<b>Sam</b>", "email": "sam@example.com", "company": "B"}
    sent = await client.post("/demo", data=form, headers={"Origin": "http://proofline"})
    assert "Merci, &lt;b&gt;Sam&lt;/b&gt;" in sent.text


async def test_large_numbers_are_written_the_local_way(client: httpx.AsyncClient) -> None:
    assert "1,500 runs" in (await client.get("/pricing?lang=en")).text
    assert "1.500 Läufe" in (await client.get("/pricing?lang=de")).text
    assert "1\u202f500 exécutions" in (await client.get("/pricing?lang=fr")).text


# -- the translations --------------------------------------------------------------


def texts() -> set[str]:
    found = set(FROM_CODE)
    env = templates.env
    assert env.loader
    for name in env.list_templates():
        source = env.loader.get_source(env, name)[0]
        for _, _, text in env.extract_translations(source):  # type: ignore[attr-defined]
            found.update([text] if isinstance(text, str) else [t for t in text if t])
    return found


@pytest.mark.parametrize("lang", TRANSLATED)
def test_every_text_is_translated_and_no_translation_is_left_over(lang: str) -> None:
    assert set(i18n.catalog(lang)) == texts()


@pytest.mark.parametrize("lang", TRANSLATED)
def test_translations_keep_the_links_and_the_values(lang: str) -> None:
    for text, translated in i18n.catalog(lang).items():
        for part in (r"%\(\w+\)s", r'href="[^"]*"', r"<code>[^<]*</code>"):
            kept = sorted(re.findall(part, translated))
            assert kept == sorted(re.findall(part, text)), text
        assert "%" not in re.sub(r"%\(\w+\)s", "", translated)


@pytest.mark.parametrize("lang", TRANSLATED)
@pytest.mark.parametrize("path", sorted(i18n.PAGES))
async def test_every_page_renders_in_every_language(
    client: httpx.AsyncClient, path: str, lang: str
) -> None:
    page = await client.get(f"{path}?lang={lang}")
    assert page.status_code == 200
    assert f'lang="{lang}"' in html_tag(page)
    assert "%(" not in page.text
