"""The site in a real browser: the built app (web/dist) served by the API on a test database, driven by Playwright.

Run after `npm run build` in web/:  pytest -q tests/test_site.py
Skipped when Playwright or the build is missing (the backend CI job); the `site` CI job runs it on every push and PR.
Any JavaScript error or failed request on a page fails the test.
"""

import re
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("playwright.sync_api")
DIST = Path(__file__).resolve().parents[2] / "web" / "dist"
if not (DIST / "index.html").exists():
    pytest.skip("web/dist is missing: run `npm run build` in web/ first", allow_module_level=True)

from playwright.sync_api import Page, expect, sync_playwright  # noqa: E402

from app import extractors  # noqa: E402
from app.extractors.base import Extracted  # noqa: E402

from .conftest import drain  # noqa: E402
from .test_e2e import AUTH  # noqa: E402

PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1320, "height": 900}


@pytest.fixture(scope="module")
def server(database):
    import uvicorn

    from app import main

    previous, main.STATIC_DIR = main.STATIC_DIR, DIST
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started, "the test server did not start"
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(10)
    main.STATIC_DIR = previous


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def site(browser, server, clean_db, fake_llm, monkeypatch):
    """Opens pages as a signed-in user; fails the test on any page error, console error or failed request."""
    from app import folders

    from app.extractors import hackernews

    folders.seed()          # as the app does when it starts
    monkeypatch.setattr(hackernews, "get_json", lambda url, params=None: {})     # Hacker News: nothing, ever reached
    monkeypatch.setattr(extractors, "extract_url", lambda url: Extracted(
        kind="article", title="Mesurer un agent sur de vraies tâches", source_url=url, author="Jane Doe",
        content="Un benchmark d'agents doit utiliser de vraies tâches et mesurer le coût. " * 30))
    contexts, browsers, problems = [], [], []

    def open_page(path: str = "/", viewport: dict = PHONE, lang: str = "fr", signed_in: bool = True,
                  expected_status: int | None = None, touch: bool = False, expected_errors: tuple = (),
                  setup=None) -> Page:
        """`expected_status`: an HTTP error the test causes on purpose (the browser logs it as a console error).
        `touch`: a touch screen, as on an iPhone (see _swipe).
        `expected_errors`: console errors the test causes on purpose (a page made to crash), by a piece of their text.
        `setup`: called with the browser context before the page opens (cookies, routes)."""
        # a touch screen gets a Chromium of its own: after an earlier test's swipe from the left edge, Chromium
        # sometimes takes the first touchmove of the next one, in another context, for a scroll of its own
        # (pointercancel, then no more touch events), and the swipe never reaches the page
        owner = browser
        if touch:
            owner = browser.browser_type.launch()
            browsers.append(owner)
        ctx = owner.new_context(viewport=viewport, base_url=server, locale="fr-FR", timezone_id="Europe/Paris",
                                has_touch=touch)
        # first visit only: switching the language in the app (which reloads it) must stick
        init = f"if (!localStorage.getItem('kb_lang')) localStorage.setItem('kb_lang', '{lang}');"
        if signed_in:
            init += "if (!localStorage.getItem('kb_token')) localStorage.setItem('kb_token', 'test-token');"
        ctx.add_init_script(init)
        contexts.append(ctx)
        if setup:
            setup(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda e: problems.append(f"{page.url}: {e}"))
        page.on("console", lambda m: problems.append(f"{page.url}: {m.text}") if m.type == "error" and not (
            expected_status and f"status of {expected_status}" in m.text) and not any(
            e in m.text for e in expected_errors) else None)
        page.on("response", lambda r: problems.append(f"{r.status} {r.url}") if r.status >= 500 else None)
        page.goto(path)
        return page

    yield open_page
    for ctx in contexts:
        ctx.close()
    for b in browsers:
        b.close()
    assert not problems, "\n".join(problems)


def _api(server_page: Page, method: str, path: str, **body):
    """Calls the API from the page, as the app does."""
    return server_page.evaluate(
        """async ([method, path, body, token]) => {
             const r = await fetch(path, {method, headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"},
                                         body: method === "GET" ? undefined : JSON.stringify(body)});
             return {status: r.status, body: await r.json()};
           }""", [method, path, body, AUTH["Authorization"].removeprefix("Bearer ")])


def _seed(client_page: Page) -> dict:
    """An article, a principle and a journal note, processed."""
    article = _api(client_page, "POST", "/api/ingest", url="https://blog.ex.com/agents", note="pour mon benchmark")
    principle = _api(client_page, "POST", "/api/notes", content="Je tiens mes promesses.", category="principe")
    journal = _api(client_page, "POST", "/api/notes", content="Bonne journée de travail.", category="journal")
    drain()
    return {"article": article["body"]["id"], "principle": principle["body"]["id"], "journal": journal["body"]["id"]}


def _settled(page: Page):
    """Waits for the page to stop moving (a page change sliding, cards gliding to their new place): as on an iPhone,
    a finger lands on what it sees."""
    page.wait_for_function("""() => !document.documentElement.matches(':active-view-transition')
      && document.getAnimations().every(a => a.playState !== 'running' || a.effect?.getTiming().iterations === Infinity)""")


def _swipe(page: Page, target, dx: float, steps: int = 14):
    """A finger dragged horizontally across `target` (real touch events, so the page sees pointerType "touch"), once
    the lists have caught up with the last change (they may reorder) and stopped moving."""
    page.wait_for_load_state("networkidle")
    _settled(page)
    target.wait_for(state="visible")                    # bounding_box() is None until the row is laid out
    box = target.bounding_box()
    x = box["x"] + (box["width"] - 24 if dx < 0 else 24)
    y = box["y"] + min(50, box["height"] / 2)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for i in range(1, steps + 1):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x + dx * i / steps, "y": y + i * 0.3}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


def test_sign_in(site):
    page = site("/", signed_in=False, expected_status=401)
    expect(page.get_by_role("heading", name="Ta knowledge base")).to_be_visible()
    page.get_by_label("Jeton d'accès").fill("mauvais")
    page.get_by_role("button", name="Se connecter").click()
    expect(page.get_by_text("Ce jeton ne correspond pas")).to_be_visible()
    page.get_by_label("Jeton d'accès").fill("test-token")
    page.get_by_role("button", name="Se connecter").click()
    expect(page.get_by_placeholder("Chercher un sujet, une personne…")).to_be_visible()
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()


@pytest.mark.parametrize("viewport", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_every_page_opens(site, viewport):
    page = site("/", viewport=viewport)
    ids = _seed(page)
    checks = [
        ("/", page.get_by_role("heading", name="Mesurer un agent sur de vraies tâches")),
        ("/perso", page.get_by_role("heading", name="Perso", exact=True)),
        ("/journal", page.get_by_role("heading", name="Journal", exact=True)),
        ("/digest", page.get_by_role("button", name="Générer maintenant").or_(page.get_by_text("Pas encore de digest"))),
        ("/digest/interets", page.get_by_role("heading", name="Ce qui t'intéresse")),
        ("/ask", page.get_by_role("heading", name="Demande à ta KB")),
        ("/add", page.get_by_role("heading", name="Qu'est-ce que tu gardes ?")),
        ("/folders", page.get_by_role("heading", name="Dossiers", exact=True)),
        ("/wiki", page.get_by_role("heading", name="Wiki", exact=True)),
        ("/hn", page.get_by_role("heading", name="HN", exact=True)),
        ("/todo", page.get_by_text("Tester l'outil mentionné").first),
        ("/settings", page.get_by_role("heading", name="Réglages")),
        (f"/item/{ids['article']}", page.get_by_role("heading", name="Mesurer un agent sur de vraies tâches")),
        (f"/item/{ids['principle']}", page.get_by_text("Je tiens mes promesses.").first),
        ("/note/new", page.get_by_role("button", name="Enregistrer")),
    ]
    for path, visible in checks:
        page.goto(path)
        expect(visible.first).to_be_visible()


def test_item_page_shows_the_whole_summary(site):
    page = site("/")
    ids = _seed(page)
    page.goto(f"/item/{ids['article']}")
    summary = page.locator(".item-summary")
    expect(summary).to_contain_text("Résumé de article")
    assert summary.evaluate("el => getComputedStyle(el).webkitLineClamp") in ("none", "")


def test_journal_write_edit_delete(site):
    page = site("/journal")
    today = page.locator(".cal-day[aria-current='date']")
    expect(today).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_text("Rien d'écrit ce jour-là.")).to_be_visible()
    expect(page.get_by_text("Aucune note ce mois-ci")).to_be_visible()

    page.get_by_label("Écrire pour ce jour").fill("Course le matin.\nPuis une longue journée au calme.")
    page.get_by_role("button", name="Ajouter au journal").click()
    entry = page.locator(".entry")
    expect(entry).to_have_count(1)
    expect(entry).to_contain_text("Puis une longue journée au calme.")
    expect(today.locator(".mark")).to_be_visible()
    expect(page.get_by_text("1 note ce mois-ci")).to_be_visible()

    page.reload()
    expect(page.locator(".entry")).to_have_count(1)

    # the note itself is what you touch to change it
    page.locator(".entry-open").click()
    page.get_by_label("Modifier la note").fill("Course le matin, puis bibliothèque.")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page.locator(".entry-text")).to_have_text("Course le matin, puis bibliothèque.")
    # Escape leaves it as it was
    page.locator(".entry-open").click()
    page.get_by_label("Modifier la note").fill("Pas gardé.")
    page.keyboard.press("Escape")
    expect(page.locator(".entry-text")).to_have_text("Course le matin, puis bibliothèque.")

    page.get_by_label("Ajouter une note à ce jour").fill("Le soir : appel avec ma sœur.")
    page.keyboard.press("Control+Enter")
    expect(page.locator(".entry")).to_have_count(2)
    expect(page.get_by_text("2 notes ce mois-ci")).to_be_visible()

    page.once("dialog", lambda d: d.accept())
    page.locator(".entry-open").first.click()
    page.locator(".entry-edit").get_by_role("button", name="Supprimer").click()
    expect(page.locator(".entry")).to_have_count(1)
    expect(page.locator(".entry-text")).to_have_text("Le soir : appel avec ma sœur.")


def test_a_title_for_a_journal_note(site):
    """A journal note takes a title wherever it is written: the journal, the « + » and the box on top of Perso."""
    page = site("/journal")
    page.get_by_label("Titre de la note").fill("La rentrée")
    page.get_by_label("Écrire pour ce jour").fill("Premier jour, un peu de trac.")
    page.get_by_role("button", name="Ajouter au journal").click()
    expect(page.locator(".entry-title")).to_have_text("La rentrée")
    expect(page.locator(".entry-text")).to_have_text("Premier jour, un peu de trac.")
    expect(page.locator("#journal-new-title")).to_have_value("")

    # changed, then taken off
    for title in ("Le grand jour", ""):
        page.locator(".entry-open").click()
        page.locator(".entry-edit").get_by_label("Titre de la note").fill(title)
        page.get_by_role("button", name="Enregistrer").click()
        expect(page.locator(".entry-open")).to_be_visible()
        expect(page.locator(".entry-title")).to_have_text([title] if title else [])

    page.goto("/add?space=journal")
    page.get_by_placeholder("Un titre pour cette note").fill("Au calme")
    page.get_by_label("Ta journée, tes pensées").fill("Une matinée de lecture.")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    page.locator(".toast").get_by_role("link", name="Voir le jour").click()
    expect(page.locator(".entry-title")).to_have_text("Au calme")

    page.goto("/perso")
    box = page.locator(".journal-today")
    box.get_by_role("button", name="Écrire", exact=True).click()
    box.get_by_label("Titre de la note").fill("En passant")
    box.get_by_label("Écrire dans le journal d'aujourd'hui").fill("Une pensée du soir.")
    box.get_by_role("button", name="Ajouter au journal").click()
    expect(box.locator(".jt-last")).to_have_text("En passant")


def test_move_a_journal_note_to_another_day(site):
    """A journal note goes to another day from the calendar (its day changes where its text does) or from « Modifier la
    note »: it joins that day's other notes, in the order they were written, and the page follows it there."""
    today = datetime.now(ZoneInfo("Europe/Paris")).date()       # the browser's day, not the test runner's (UTC)
    yesterday = (today - timedelta(days=1)).isoformat()
    earlier = (today - timedelta(days=4)).isoformat()
    page = site("/journal")
    first = _api(page, "POST", "/api/notes", content="Hier soir : dîner avec Léa.", category="journal",
                 entry_date=yesterday)["body"]["id"]
    _api(page, "POST", "/api/notes", content="Écrit ce matin, mais c'était hier.", category="journal")
    page.reload()
    page.locator(".entry-open").click()
    page.get_by_label("Jour", exact=True).fill(yesterday)
    page.get_by_role("button", name="Enregistrer").click()
    expect(page).to_have_url(re.compile(rf"/journal/{yesterday}$"))
    expect(page.locator(".entry-text")).to_have_text(["Hier soir : dîner avec Léa.", "Écrit ce matin, mais c'était hier."])
    expect(page.locator(".entry.landed")).to_contain_text("Écrit ce matin")
    assert _api(page, "GET", f"/api/journal/{today.isoformat()}")["body"]["entries"] == []

    # « Modifier la note » shows the day too
    page.goto(f"/note/{first}/edit")
    expect(page.get_by_label("Jour du journal")).to_have_value(yesterday)
    page.get_by_label("Jour du journal").fill(earlier)
    page.get_by_role("button", name="Enregistrer").click()
    expect(page).to_have_url(re.compile(rf"/item/{first}$"))
    assert [e["id"] for e in _api(page, "GET", f"/api/journal/{earlier}")["body"]["entries"]] == [first]

    # a new note written as « Journal » in the editor goes on the day picked there
    page.goto("/note/new?category=journal")
    page.get_by_label("Jour du journal").fill(earlier)
    page.get_by_label("Texte").fill("Ajouté après coup.")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page).to_have_url(re.compile(r"/item/"))
    texts = [e["text"] for e in _api(page, "GET", f"/api/journal/{earlier}")["body"]["entries"]]
    assert texts == ["Hier soir : dîner avec Léa.", "Ajouté après coup."]


def test_journal_other_days(site):
    page = site("/journal")
    today = datetime.now(ZoneInfo("Europe/Paris")).date()       # the browser's day, not the test runner's (UTC)
    last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=14)
    page.get_by_role("button", name="Mois précédent").click()
    page.locator(f".cal-day[data-day='{last_month.isoformat()}']").click()
    expect(page).to_have_url(f"{page.url.split('/journal')[0]}/journal/{last_month.isoformat()}")
    page.get_by_label("Écrire pour ce jour").fill("Un souvenir de ce jour-là.")
    page.get_by_role("button", name="Ajouter au journal").click()
    expect(page.locator(".entry")).to_have_count(1)
    expect(page.locator(f".cal-day[data-day='{last_month.isoformat()}'] .mark")).to_be_visible()

    day = _api(page, "GET", f"/api/journal/{last_month.isoformat()}")["body"]
    assert [e["text"] for e in day["entries"]] == ["Un souvenir de ce jour-là."]

    page.get_by_role("button", name="Revenir à aujourd'hui").click()
    expect(page.locator(".cal-day[aria-current='date']")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".entry")).to_have_count(0)

    # a deep link opens its month
    page.goto(f"/journal/{last_month.isoformat()}")
    expect(page.locator(".entry-text")).to_have_text("Un souvenir de ce jour-là.")
    # a day that doesn't exist shows today rather than a rolled-over date
    page.goto("/journal/2026-02-30")
    expect(page.locator(".cal-day[aria-current='date']")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".cal-day[aria-pressed='true']")).to_have_count(1)
    # and the note is a Perso card with its day
    page.goto("/perso")
    expect(page.locator(".fiche .when").first).to_contain_text(str(last_month.year))


def test_add_into_the_journal(site):
    """The « + » has a Journal choice: the text goes, word for word, on the day chosen (today by default)."""
    page = site("/add?space=journal")
    expect(page.get_by_role("button", name="Journal", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_text("Pourquoi tu gardes ça ?")).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^Aujourd'hui · "))).to_be_visible()
    page.get_by_label("Ta journée, tes pensées").fill("Matinée au calme.\nPuis un déjeuner avec Léa.")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    toast = page.locator(".toast")
    expect(toast).to_contain_text("Ajouté à ton journal ✓")
    toast.get_by_role("link", name="Voir le jour").click()
    expect(page).to_have_url(re.compile(r"/journal$"))
    expect(page.locator(".entry-text")).to_have_text("Matinée au calme.\nPuis un déjeuner avec Léa.")

    # another day, chosen in the « + »; Veille and Perso bring back the folder and the « why »
    today = datetime.now(ZoneInfo("Europe/Paris")).date()       # the browser's day, not the test runner's (UTC)
    before = (today - timedelta(days=3)).isoformat()
    page.goto("/add")
    expect(page.get_by_text("Pourquoi tu gardes ça ?")).to_be_visible()
    page.get_by_role("button", name="Journal", exact=True).click()
    expect(page.get_by_text("Pourquoi tu gardes ça ?")).to_have_count(0)
    page.get_by_label("Jour du journal").fill(before)
    expect(page.get_by_role("button", name="aujourd'hui", exact=True)).to_be_visible()
    page.get_by_label("Ta journée, tes pensées").fill("Un souvenir de ce jour-là.")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    page.locator(".toast").get_by_role("link", name="Voir le jour").click()
    expect(page).to_have_url(re.compile(rf"/journal/{before}$"))
    expect(page.locator(".entry-text")).to_have_text("Un souvenir de ce jour-là.")
    day = _api(page, "GET", f"/api/journal/{before}")["body"]
    assert [e["text"] for e in day["entries"]] == ["Un souvenir de ce jour-là."]


def test_perso_shows_today_in_the_journal(site):
    page = site("/perso")
    box = page.locator(".journal-today")
    expect(box.get_by_role("heading", name="Journal")).to_be_visible()
    expect(box).to_contain_text("Rien d'écrit aujourd'hui.")
    box.get_by_role("button", name="Écrire", exact=True).click()
    box.get_by_label("Écrire dans le journal d'aujourd'hui").fill("Une pensée en passant.")
    box.get_by_role("button", name="Ajouter au journal").click()
    expect(box).to_contain_text("Ajouté. 1 note aujourd'hui.")
    expect(box.locator(".jt-last")).to_have_text("Une pensée en passant.")
    page.reload()
    expect(page.locator(".journal-today")).to_contain_text("1 note aujourd'hui.")
    page.locator(".journal-today").get_by_role("link", name="Voir le calendrier").click()
    expect(page).to_have_url(re.compile(r"/journal$"))
    expect(page.locator(".entry-text")).to_have_text("Une pensée en passant.")


def test_on_this_day_in_the_journal(site):
    page = site("/journal")
    today = datetime.now(ZoneInfo("Europe/Paris")).date()       # the browser's day, not the test runner's (UTC)
    year_ago = today.replace(year=today.year - 1) if not (today.month == 2 and today.day == 29) else today.replace(year=today.year - 1, day=28)
    _api(page, "POST", "/api/notes", content="Il y a un an : le premier jour du projet.", category="journal",
         entry_date=year_ago.isoformat())
    page.reload()
    echo = page.locator(".echoes .echo")
    expect(echo).to_have_count(1)
    expect(echo).to_contain_text("Il y a 1 an")
    expect(echo).to_contain_text("le premier jour du projet.")
    echo.click()
    expect(page).to_have_url(re.compile(rf"/journal/{year_ago.isoformat()}$"))
    expect(page.locator(".entry-text")).to_have_text("Il y a un an : le premier jour du projet.")

    page.goto("/perso")
    teaser = page.locator(".journal-today .jt-echo")
    expect(teaser).to_contain_text("Ce jour-là · il y a 1 an")
    expect(teaser).to_contain_text("le premier jour du projet.")


def test_phone_head_and_tab_bar(site):
    """On a phone, Veille's head carries the folders, the To do badge and the settings cog; the + in the tab bar opens
    Add."""
    page = site("/")
    _seed(page)
    page.reload()
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    expect(page.locator(".page-head .badge")).to_have_text(re.compile(r"^[1-9]\d*$"))   # one open action per seeded item
    page.locator(".page-head").get_by_role("link", name=re.compile("À faire")).click()
    expect(page.get_by_role("heading", name="À faire", exact=True)).to_be_visible()
    page.goto("/")
    page.locator(".page-head").get_by_role("link", name="Réglages").click()
    expect(page.get_by_role("heading", name="Réglages")).to_be_visible()
    page.go_back()
    page.locator(".page-head").get_by_role("link", name="Dossiers").click()
    expect(page.get_by_role("heading", name="Dossiers", exact=True)).to_be_visible()
    expect(page.locator(".tabbar a[aria-current='page']")).to_have_text("Veille")     # folders belong to Veille
    page.locator(".tabbar").get_by_role("link", name="Ajouter").click()
    expect(page.get_by_role("heading", name="Qu'est-ce que tu gardes ?")).to_be_visible()
    # the "Tout" chip is the default filter and clears a type filter
    page.goto("/?kind=article")
    expect(page.locator(".chip[aria-pressed='true']")).to_have_text("Articles")
    page.get_by_role("button", name="Tout", exact=True).click()
    expect(page).not_to_have_url(re.compile(r"kind="))


def test_journal_from_the_menus(site):
    page = site("/perso")
    page.get_by_role("link", name="Journal").click()
    expect(page.get_by_role("heading", name="Journal", exact=True)).to_be_visible()
    expect(page.locator(".tabbar a[aria-current='page']")).to_have_text("Perso")       # the journal belongs to Perso
    desk = site("/", viewport=DESKTOP)
    desk.locator(".rail").get_by_role("link", name="Journal").click()
    expect(desk.get_by_role("heading", name="Journal", exact=True)).to_be_visible()


def test_english(site):
    page = site("/")
    _seed(page)
    # the language lives in Settings: a row on a phone, a section on a computer
    page.get_by_role("link", name="Réglages").click()
    page.get_by_role("group", name="Langue").get_by_role("button", name="EN").click()
    page.goto("/")
    expect(page.locator(".tabbar").get_by_role("link", name="Feed")).to_be_visible()
    expect(page.get_by_placeholder("Search for a topic, a person…")).to_be_visible()
    expect(page.locator(".fiche .summary").first).to_contain_text("Summary of the article")   # the English card
    page.goto("/journal")
    expect(page.locator(".cal-wd").first).to_have_text("M")
    expect(page.get_by_role("button", name="Add to the journal")).to_be_visible()
    desk = site("/settings", viewport=DESKTOP, lang="en")
    desk.locator("#langue").get_by_role("button", name="Français").click()
    desk.goto("/")
    expect(desk.get_by_placeholder("Chercher un sujet, une idée, une personne…")).to_be_visible()


def test_add_a_link(site):
    page = site("/add")
    page.get_by_label("Lien, idée ou citation").fill("https://blog.ex.com/agents")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text("Ajouté à ta KB ✓")
    drain()
    page.goto("/")
    expect(page.get_by_role("heading", name="Mesurer un agent sur de vraies tâches")).to_be_visible()


def test_add_with_a_title(site, tmp_path):
    """A title given in the « + » (above the text) is the card's, for a link and for a note; none in the journal, nor
    for several files."""
    page = site("/add")
    title_box = page.get_by_label("Titre").bounding_box()
    assert title_box["y"] + title_box["height"] <= page.get_by_label("Lien, idée ou citation").bounding_box()["y"]
    page.get_by_label("Lien, idée ou citation").fill("https://blog.ex.com/agents")
    page.get_by_label("Titre").fill("Ma lecture sur les benchmarks")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text("Ajouté à ta KB ✓")
    expect(page.get_by_label("Titre")).to_have_value("")
    page.get_by_label("Lien, idée ou citation").fill("Un agent qui relit mes notes chaque dimanche.")
    page.get_by_label("Titre").fill("Idée du dimanche")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text("Ajouté à ta KB ✓")
    drain()
    page.goto("/")
    expect(page.get_by_role("heading", name="Ma lecture sur les benchmarks")).to_be_visible()
    expect(page.get_by_role("heading", name="Idée du dimanche")).to_be_visible()
    expect(page.get_by_role("heading", name="Mesurer un agent sur de vraies tâches")).to_have_count(0)

    page.goto("/add")
    expect(page.get_by_label("Titre")).to_be_visible()
    page.get_by_role("group", name="Espace").get_by_role("button", name="Journal").click()
    expect(page.get_by_label("Titre")).to_be_visible()
    page.get_by_role("group", name="Espace").get_by_role("button", name="Veille").click()
    files = [tmp_path / "un.txt", tmp_path / "deux.txt"]
    for f in files:
        f.write_text("Des notes de lecture.")
    page.locator("input[type=file]").set_input_files([str(f) for f in files])
    expect(page.get_by_label("Titre")).to_have_count(0)
    page.locator(".files div", has_text="deux.txt").get_by_role("button", name="Retirer").click()
    expect(page.get_by_label("Titre")).to_be_visible()      # one file: its title


def test_edit_a_card_after_adding_it(site):
    """« Modifier » on any card: a link's title and « Pourquoi », then its whole card (summary, key points, « Utile
    pour », tags, folder), kept after « Retraiter »; a written note's « Pourquoi »; what is written in English is the
    card's in French too."""
    from app import db, pipeline

    page = site("/")
    ids = _seed(page)
    article = ids["article"]
    page.goto(f"/item/{article}")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Mesurer un agent sur de vraies tâches")
    page.get_by_role("button", name="Plus d'actions").click()          # on a phone, in ••• too
    expect(page.get_by_role("menuitem", name="Modifier")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator(".item-actions").get_by_role("link", name="Modifier").click()
    expect(page.get_by_role("heading", name="Modifier", exact=True)).to_be_visible()
    title, why = page.get_by_label("Titre"), page.get_by_label("Pourquoi tu gardes ça ?")
    expect(title).to_have_value("Mesurer un agent sur de vraies tâches")
    expect(why).to_have_value("pour mon benchmark")

    # an empty title: said, and nothing saved
    title.fill("  ")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page.locator(".error-box")).to_contain_text("Donne-lui un titre")
    # « Annuler » changes nothing
    title.fill("Autre chose")
    page.get_by_role("button", name="Annuler").click()
    expect(heading).to_have_text("Mesurer un agent sur de vraies tâches")
    row = db.fetchone("select title, user_note from items where id = %s", (article,))
    assert row["title"] == "Mesurer un agent sur de vraies tâches" and row["user_note"] == "pour mon benchmark"

    page.locator(".item-actions").get_by_role("link", name="Modifier").click()
    page.get_by_label("Titre").fill("Benchmarks d'agents : la méthode")
    page.get_by_label("Pourquoi tu gardes ça ?").fill("pour le benchmark de mars")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page).to_have_url(re.compile(rf"/item/{article}$"))
    expect(heading).to_have_text("Benchmarks d'agents : la méthode")
    expect(page.locator(".why-box textarea")).to_have_value("pour le benchmark de mars")
    page.goto("/")
    expect(page.get_by_role("heading", name="Benchmarks d'agents : la méthode")).to_be_visible()
    # the search finds it by its new title once its card is indexed again
    _wait_for(lambda: "la méthode" in (db.fetchone(
        "select content from chunks where item_id = %s and chunk_index = -1", (article,)) or {}).get("content", ""), page)
    page.locator(".search input").fill("méthode")
    expect(page.locator(".fiche:not(.sk-card)", has_text="Benchmarks d'agents : la méthode")).to_be_visible()
    # « Retraiter » keeps it
    _api(page, "POST", f"/api/items/{article}/reprocess")
    drain()
    page.goto(f"/item/{article}")
    expect(page.get_by_role("heading", level=1)).to_have_text("Benchmarks d'agents : la méthode")

    # the whole card: summary, key points, « Utile pour », tags, folder; kept after « Retraiter »
    page.locator(".item-actions").get_by_role("link", name="Modifier").click()
    expect(page.get_by_role("textbox", name="Résumé", exact=True)).to_have_value(re.compile(r"^Résumé de article"))
    expect(page.get_by_label("Points clés")).to_have_value("Point A\nPoint B")
    expect(page.get_by_label("Utile pour")).to_have_value("Utile pour tester la KB")
    page.get_by_role("textbox", name="Résumé", exact=True).fill("Ma méthode pour mesurer un agent : de vraies tâches, et leur coût.")
    page.get_by_label("Points clés").fill("- Des tâches réelles\n\n- Le coût par tâche")
    page.get_by_label("Utile pour").fill("Le benchmark de mars")
    page.get_by_label("Tags").fill("agents, benchmark-maison")
    page.get_by_label("Dossier").select_option(label="ML")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page).to_have_url(re.compile(rf"/item/{article}$"))
    expect(page.locator(".item-summary").first).to_have_text("Ma méthode pour mesurer un agent : de vraies tâches, et leur coût.")
    expect(page.locator("ul.points li")).to_have_text(["Des tâches réelles", "Le coût par tâche"])
    expect(page.locator(".use-for")).to_have_text(["Le benchmark de mars"])
    expect(page.locator(".pill", has_text="#benchmark-maison")).to_be_visible()
    row = db.fetchone("""select summary, key_points, use_cases, tags, f.name as folder from items i
                         left join folders f on f.id = i.folder_id where i.id = %s""", (article,))
    assert row["key_points"] == ["Des tâches réelles", "Le coût par tâche"] and row["folder"] == "ML"
    assert row["tags"][:2] == ["agents", "benchmark-maison"]
    _api(page, "POST", f"/api/items/{article}/reprocess")
    drain()
    page.goto(f"/item/{article}")
    expect(page.locator(".item-summary").first).to_have_text("Ma méthode pour mesurer un agent : de vraies tâches, et leur coût.")
    expect(page.locator("ul.points li")).to_have_text(["Des tâches réelles", "Le coût par tâche"])
    expect(page.locator(".use-for")).to_have_text(["Le benchmark de mars"])

    # a written note: « Modifier la note », its « Pourquoi » now changes too
    page.goto(f"/item/{ids['principle']}")
    page.get_by_role("link", name="Modifier la note").click()
    page.get_by_label("Pourquoi tu gardes ça ?").fill("ce que je veux être")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page.locator(".why-box")).to_have_text("ce que je veux être")

    # a file's card in English: the title written there is the card's in both languages
    file = pipeline.ingest(file=(b"Des notes de lecture sur les agents.", "notes.txt", "text/plain"))["id"]
    drain()
    en = site(f"/item/{file}", lang="en")
    expect(en.get_by_role("heading", level=1)).to_contain_text("Generated title")
    en.locator(".item-actions").get_by_role("link", name="Edit").click()
    en.get_by_label("Title").fill("My reading notes")
    en.get_by_role("textbox", name="Summary", exact=True).fill("What I took from it.")
    en.get_by_role("button", name="Save").click()
    expect(en.get_by_role("heading", level=1)).to_have_text("My reading notes")
    expect(en.locator(".item-summary").first).to_have_text("What I took from it.")
    en.goto("/")
    expect(en.get_by_role("heading", name="My reading notes")).to_be_visible()
    page.goto(f"/item/{file}")
    expect(page.get_by_role("heading", level=1)).to_have_text("My reading notes")
    expect(page.locator(".item-summary").first).to_have_text("What I took from it.")


def test_add_a_blocked_article_with_its_text(site, monkeypatch):
    """A site that refuses the server (Medium): pasting the link then the article's text in Ajouter still saves it."""
    from app import db
    from app.extractors import ExtractionError

    def blocked(url):
        raise ExtractionError("medium.com refuse l'accès aux serveurs (403).")

    monkeypatch.setattr(extractors, "extract_url", blocked)
    page = site("/add")
    article = "Cinq astuces pour écrire de meilleures instructions à Claude, une par paragraphe. " * 40
    page.get_by_label("Lien, idée ou citation").fill(f"https://medium.com/ex-publication/cinq-astuces-1a2b3c4d5e6f\n\n{article}")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text("Ajouté à ta KB ✓")
    drain()
    row = db.fetchone("select status, kind, source_url, content from items")
    assert row["status"] == "ready" and row["kind"] == "article"
    assert row["source_url"].startswith("https://medium.com/ex-publication/cinq-astuces") and "meilleures instructions" in row["content"]


def test_upload_a_file(site, tmp_path):
    page = site("/add")
    pdf = tmp_path / "notes.txt"
    pdf.write_text("Des notes de lecture sur les agents.")
    page.locator("input[type=file]").set_input_files(str(pdf))
    expect(page.get_by_text("notes.txt")).to_be_visible()
    page.get_by_role("button", name="Ajouter", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text("Ajouté à ta KB ✓")


def test_app_shell_files(site):
    page = site("/")
    for path in ("/sw.js", "/manifest.webmanifest", "/robots.txt"):
        assert page.request.get(path).ok, path
    assert page.request.get("/api/health").json()["ok"] is True


def _wait_for(condition, page: Page, seconds: float = 10):
    """For effects the page triggers in the background (an undo, a deletion): poll instead of guessing a delay."""
    for _ in range(int(seconds * 10)):
        if condition():
            return
        page.wait_for_timeout(100)
    assert condition()


def _exists(item_id: str) -> bool:
    from app import db

    return db.fetchone("select 1 from items where id = %s", (item_id,)) is not None


def test_swipe_to_pin_archive_and_delete(site):
    page = site("/", touch=True)
    ids = _seed(page)
    second = _api(page, "POST", "/api/ingest", url="https://blog.ex.com/evals")["body"]["id"]
    drain()
    page.reload()
    cards = page.locator(".swipe")
    expect(cards).to_have_count(2)
    card = cards.filter(has=page.locator(f"a[href='/item/{ids['article']}']"))
    toast = page.get_by_role("status")

    # a plain tap still opens the card
    card.locator(".fiche").tap()
    expect(page).to_have_url(f"{page.url.split('/item')[0]}/item/{ids['article']}")
    page.go_back()
    expect(cards).to_have_count(2)

    # long swipe right: pinned, with an undo
    _swipe(page, card, 280)
    expect(toast).to_contain_text("Épinglé")
    expect(card.locator(".fiche-head .pin")).to_be_visible()
    assert _api(page, "GET", f"/api/items/{ids['article']}")["body"]["pinned"] is True
    toast.get_by_role("button", name="Annuler").click()
    expect(card.locator(".fiche-head .pin")).to_have_count(0)
    _wait_for(lambda: _api(page, "GET", f"/api/items/{ids['article']}")["body"]["pinned"] is False, page)

    # short swipe left: the actions stay open; tapping the card closes them instead of opening it
    _swipe(page, card, -110)
    expect(card.get_by_role("button", name="Archiver")).to_be_visible()
    expect(card.get_by_role("button", name="Supprimer")).to_be_visible()
    card.locator(".fiche h3").tap()
    expect(card.get_by_role("button", name="Archiver")).to_be_hidden()
    expect(page).not_to_have_url(re.compile(r"/item/"))

    # long swipe left: archived, and found in the Archives
    _swipe(page, card, -300)
    expect(toast).to_contain_text("Archivé")
    expect(cards).to_have_count(1)
    assert _api(page, "GET", f"/api/items/{ids['article']}")["body"]["archived"] is True
    page.get_by_role("button", name="Archives").click()
    expect(page.get_by_role("heading", name="Archives")).to_be_visible()
    expect(cards).to_have_count(1)
    _swipe(page, cards.first, -110)
    cards.first.get_by_role("button", name="Ressortir").tap()
    expect(toast).to_contain_text("Sorti des archives")
    expect(page.get_by_text("Rien dans les archives.")).to_be_visible()
    page.get_by_role("button", name="Veille").click()
    expect(cards).to_have_count(2)

    # delete: undo puts it back and nothing is deleted
    other = cards.filter(has=page.locator(f"a[href='/item/{second}']"))
    _swipe(page, other, -110)
    other.get_by_role("button", name="Supprimer").tap()
    expect(toast).to_contain_text("Supprimé")
    expect(cards).to_have_count(1)
    toast.get_by_role("button", name="Annuler").click()
    expect(cards).to_have_count(2)
    page.wait_for_timeout(5500)
    assert _exists(second)

    # delete again and leave the page: the deletion happens right away
    _swipe(page, other, -110)
    other.get_by_role("button", name="Supprimer").tap()
    expect(cards).to_have_count(1)
    page.locator(".tabbar").get_by_role("link", name="Perso").click()
    expect(page.get_by_role("heading", name="Perso", exact=True)).to_be_visible()
    _wait_for(lambda: not _exists(second), page)


def test_a_card_whose_lists_were_saved_as_text(site):
    """Seen in production: a tweet whose key points were stored as one "<item>…</item>" text. Its page crashed and left
    the whole app blank, even after going back. It now opens like any other."""
    from app import db

    broken = "\n<item>Les questions comptent plus que le volume.</item>\n<item>Trois débats d'experts.</item>\n</item>\n</invoke>"
    row = db.fetchone(
        """insert into items (kind, title, status, summary, key_points, use_cases, translations)
           values ('tweet', 'Apprendre un domaine en 48 h', 'ready', 'Un étudiant prépare un examen.', %s, %s, %s)
           returning id""",
        (db.jsonb(broken), db.jsonb("- Utile pour réviser\n- Utile avant un examen"),
         db.jsonb({"en": {"title": "Learn a field in 48 h", "key_points": "<item>Questions matter.</item>"}})))
    page = site("/", touch=True)
    page.locator(f"a[href='/item/{row['id']}']").click()
    expect(page.get_by_role("heading", name="Apprendre un domaine en 48 h")).to_be_visible()
    points = page.locator("section", has=page.get_by_role("heading", name="Points clés")).locator("li")
    expect(points).to_have_text(["Les questions comptent plus que le volume.", "Trois débats d'experts."])
    expect(page.locator("section", has=page.get_by_role("heading", name="Utile pour")).locator(".use-for")).to_have_count(2)
    page.go_back()
    expect(page.locator(f"a[href='/item/{row['id']}']")).to_be_visible()


def test_a_page_that_crashes_shows_a_way_back(site):
    """Whatever breaks a page, the app around it stays up: a message, a way back, and the next page works."""
    page = site("/", touch=True, expected_errors=("React error #31", "Page crash"))
    ids = _seed(page)
    page.reload()

    def odd(route):
        body = route.fetch().json()
        route.fulfill(json={**body, "title": {"fr": "un titre rangé comme un objet"}})

    page.route(f"**/api/items/{ids['article']}", odd)
    page.locator(f"a[href='/item/{ids['article']}']").click()
    expect(page.get_by_role("heading", name="Cette page n'a pas pu s'afficher")).to_be_visible()
    expect(page.get_by_role("navigation").last).to_be_visible()             # the tab bar is still there
    page.get_by_role("button", name="Revenir en arrière").click()
    expect(page.locator(f"a[href='/item/{ids['principle']}']")).to_have_count(0)  # Veille: the article only
    expect(page.locator(f"a[href='/item/{ids['article']}']")).to_be_visible()
    page.unroute(f"**/api/items/{ids['article']}")
    page.locator(f"a[href='/item/{ids['article']}']").click()
    expect(page.get_by_role("heading", name="Mesurer un agent sur de vraies tâches")).to_be_visible()
    page.get_by_role("button", name="Plus d'actions").click()               # on a phone, the item's actions are in •••
    expect(page.get_by_role("menuitem", name="Archiver")).to_be_visible()


def test_mouse_clicks_still_open_cards(site):
    page = site("/", viewport=DESKTOP)
    ids = _seed(page)
    page.reload()
    page.locator(f"a[href='/item/{ids['article']}']").click()
    expect(page.get_by_role("button", name="Archiver")).to_be_visible()


_OVERFLOW = """() => {
  // elements reaching past the screen's right edge that no scrolling strip (chips, cards to rediscover) clips
  const vw = document.documentElement.clientWidth, out = [];
  const clipped = (el) => {
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      if (getComputedStyle(p).overflowX !== "visible") return true;
    }
    return false;
  };
  for (const el of document.querySelectorAll("body *")) {
    const r = el.getBoundingClientRect();
    if (r.width && r.right > vw + 1 && !clipped(el) && getComputedStyle(el).position !== "fixed")
      out.push(`${el.tagName.toLowerCase()}.${String(el.className).slice(0, 30)}: ${(el.textContent || "").trim().slice(0, 40)}`);
  }
  return out;
}"""


def test_no_page_slides_sideways_on_a_phone(site):
    """Long names, links and errors stay inside the screen, and fields are big enough that iPhone doesn't zoom."""
    from app import db

    page = site("/", touch=True)
    _seed(page)
    long_url = "https://a-very-long-blog-name.example.com/feeds/all-posts-and-comments.atom?format=full&lang=fr"
    db.execute("""insert into watch (kind, name, feed_url, origin, last_error) values
                  ('feed', %s, %s, 'manual', %s)""", (long_url, long_url, f"HTTPError 404 for {long_url}"))
    db.execute("""insert into watch (kind, name, x_handle, origin, note) values
                  ('person', 'Quelqu''un au nom vraiment très long pour un téléphone', 'averyveryverylonghandle', 'manual',
                   'Écrit sur https://averyveryverylonghandle.substack.com/p/une-adresse-sans-espaces-qui-ne-finit-pas')""")
    entry = {"key": "hn:1", "section": "essentiel", "title": "Un titre", "summary": "Un résumé.", "why": "", "kind": "article",
             "url": long_url, "source": "Hacker News", "author": "averyveryverylongauthornamewithoutanyspaceatall_and_more",
             "person": None, "published_at": None, "in_kb": False, "links": {}}
    db.execute("""insert into digests (kind, period_start, period_end, status, headline, data)
                  values ('daily', current_date, current_date, 'ready', 'Une journée.', %s)""",
               (db.jsonb({"entries": [entry]}),))
    for path in ["/", "/perso", "/folders", "/journal", "/digest", "/digest/interets", "/ask", "/add", "/todo", "/settings",
                 "/settings/couts", "/settings/connecteur", "/papers"]:
        page.goto(path)
        page.wait_for_load_state("networkidle")
        assert page.evaluate(_OVERFLOW) == [], path
    for path, field in [("/", ".search input"), ("/digest/interets", ".add-row .field"), ("/add", "select"),
                        ("/ask", ".model-pick select")]:
        page.goto(path)
        size = page.locator(field).first.evaluate("el => parseFloat(getComputedStyle(el).fontSize)")
        assert size >= 16, (path, size)
    assert page.evaluate("getComputedStyle(document.documentElement).overscrollBehaviorY") == "none"


def test_link_x_account_and_its_follows(site, monkeypatch):
    from app.digest import following

    from .test_following import FakeX

    fake = FakeX()
    monkeypatch.setattr(following, "_get", fake)
    page = site("/digest/interets")
    page.get_by_label("Ton compte X").fill("solal_test")
    page.get_by_role("button", name="Relier").click()
    expect(page.get_by_text("Relié à @solal_test")).to_be_visible()
    expect(page.locator(".watch-row")).to_have_count(0)

    fake.follow("karpathy", "Andrej Karpathy")
    page.get_by_role("button", name="Vérifier maintenant").click()
    expect(page.locator(".watch-row", has_text="Andrej Karpathy")).to_contain_text("suivi sur X")
    expect(page.get_by_text("Ajouté la dernière fois : Andrej Karpathy")).to_be_visible()

    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name=re.compile("Importer ceux d'avant")).click()
    expect(page.locator(".watch-row")).to_have_count(13)
    page.get_by_role("button", name="Délier").click()
    expect(page.get_by_label("Ton compte X")).to_be_visible()


def test_settings_menu_and_costs(site, billing_apis, monkeypatch):
    from app import costs
    from app.config import get_settings

    costs.record("anthropic", 0.42, model="claude-haiku-5-5")
    costs.record("x", 0.05)
    billing_apis.answers[costs.X_CREDITS_URL] = {"data": {"total_balance": 4.2, "free_balance": 0}}
    # on a computer, a strip of sections takes you straight to one
    desk = site("/settings", viewport=DESKTOP)
    nav = desk.get_by_role("navigation", name="Sections des réglages")
    nav.get_by_role("link", name="Connecteur Claude").click()
    heading = desk.get_by_role("heading", name="Connecteur Claude")
    desk.wait_for_function("() => { const h = [...document.querySelectorAll('h2')].find(e => e.textContent === 'Connecteur Claude');"
                           " const r = h.getBoundingClientRect(); return r.top > 0 && r.top < 260; }")
    expect(heading).to_be_in_viewport()
    expect(nav.get_by_role("link", name="Connecteur Claude")).to_have_attribute("aria-current", "true")
    expect(desk.locator("#couts .cost-totals")).to_contain_text("Ce mois-ci")

    # on a phone, grouped rows, each opening its section
    page = site("/settings", touch=True)
    rows = page.get_by_role("navigation", name="Sections des réglages")
    expect(rows.get_by_role("link", name=re.compile("^Coûts"))).to_contain_text("5,47 $US ce mois-ci")   # with the Railway plan
    rows.get_by_role("link", name=re.compile("^Coûts")).click()
    expect(page).to_have_url(re.compile(r"/settings/couts$"))
    expect(page.get_by_role("heading", name="Coûts", exact=True)).to_be_visible()

    # costs in US dollars, by service, each marked synced or estimated
    section = page.locator("#couts")
    expect(section.locator(".cost-totals")).to_contain_text("Ce mois-ci")
    claude = section.locator(".cost-row[data-service='anthropic']")
    expect(claude).to_contain_text("0,42 $US")
    expect(claude.locator(".cost-tag")).to_have_text("estimé")
    expect(claude).to_contain_text("Seulement ce que la KB consomme")
    expect(section.locator(".cost-row[data-service='railway']")).to_contain_text("forfait 5,00 $US / mois")
    expect(section).to_contain_text("ANTHROPIC_ADMIN_KEY")

    # X: the balance comes from X itself, nothing to note by hand
    x = section.locator(".cost-row[data-service='x']")
    expect(x).to_contain_text("Reste 4,20 $US")
    expect(x).to_contain_text("solde du compte, synchronisé")
    x.get_by_role("button", name="Modifier X API").click()
    expect(x.get_by_label("Limite de dépenses mensuelle")).to_be_visible()
    expect(x.get_by_label("Solde affiché sur ton compte")).to_have_count(0)

    # Claude: a balance and the monthly limit noted from the Console
    claude.get_by_role("button", name="Modifier Claude (Anthropic)").click()
    claude.get_by_label("Solde affiché sur ton compte").fill("12,5")
    claude.get_by_label("Limite de dépenses mensuelle").fill("20")
    claude.get_by_role("button", name="Enregistrer").click()
    expect(claude).to_contain_text("Reste ≈ 12,50 $US")
    expect(claude).to_contain_text("Reste ce mois ≈ 19,58 $US sur 20,00 $US de limite")
    costs.record("anthropic", 0.5)
    page.reload()
    expect(page.locator(".cost-row[data-service='anthropic']")).to_contain_text("Reste ≈ 12,00 $US")

    # with an Admin key, Claude's figures are the Console's own
    monkeypatch.setattr(get_settings(), "anthropic_admin_key", "sk-ant-admin01-test")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    billing_apis.answers[costs.ANTHROPIC_COST_URL] = {
        "data": [{"starting_at": today, "results": [{"amount": "157", "currency": "USD"}]}], "has_more": False}
    costs._cache.clear()
    page.reload()
    claude = page.locator(".cost-row[data-service='anthropic']")
    expect(claude.locator(".cost-tag")).to_have_text("synchronisé")
    expect(claude.locator(".cost-nums b")).to_have_text("1,57 $US")
    expect(claude).to_contain_text("Dont la KB : 0,92 $US ce mois-ci")
    expect(claude).to_contain_text("Reste ce mois 18,43 $US sur 20,00 $US de limite")
    expect(page.locator("#couts")).not_to_contain_text("ANTHROPIC_ADMIN_KEY")


def test_thinking_can_be_turned_off_in_settings(site):
    from app import llm

    desk = site("/settings", viewport=DESKTOP)
    desk.get_by_role("navigation", name="Sections des réglages").get_by_role("link", name="Réflexion").click()
    expect(desk.get_by_label("Laisser Claude réfléchir avant de répondre")).to_be_checked()
    page = site("/settings")                             # on a phone, a switch in the first group
    box = page.get_by_label("Laisser Claude réfléchir avant de répondre")
    expect(box).to_be_checked()                          # on by default
    box.uncheck()
    _wait_for(lambda: llm.thinking_enabled() is False, page)
    page.reload()
    box = page.get_by_label("Laisser Claude réfléchir avant de répondre")
    expect(box).not_to_be_checked()
    box.check()
    _wait_for(llm.thinking_enabled, page)


def test_generate_button_on_the_digest(site):
    from app import db

    # today as the page sees it (Paris), not the database's UTC date: they differ between 22:00 and midnight UTC
    today = datetime.now(ZoneInfo("Europe/Paris")).date()
    db.execute("""insert into digests (kind, period_start, period_end, status, headline, data)
                  values ('daily', %s, %s, 'ready', 'Une journée.', '{"entries": []}')""", (today, today))
    page = site("/digest")
    button = page.get_by_role("button", name="Générer maintenant")
    expect(button).to_be_visible()
    asked = []
    page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    button.click()
    expect(page.get_by_role("heading", name="Digest du", exact=False)).to_be_visible()
    assert asked and "existe déjà" in asked[0]
    assert db.fetchone("select status from digests")["status"] == "ready"      # dismissed: nothing rewritten


def test_folders(site):
    """The Dossiers page: the default folders, a new one, an item filed by hand from its page, and the folder's own feed."""
    page = site("/")
    ids = _seed(page)
    page.locator(".page-head").get_by_role("link", name="Dossiers").click()
    cards = page.locator(".folder-card")
    expect(cards.locator(".t")).to_have_text(["ML", "Claude", "Entretien", "Perso", "Sans dossier"])

    page.get_by_role("button", name="Nouveau dossier").click()
    page.get_by_label("Nom du dossier").fill("Lectures")
    page.get_by_label("Ce qui va dedans").fill("Romans et essais")
    page.get_by_role("button", name="Créer le dossier").click()
    expect(cards.filter(has_text="Lectures")).to_contain_text("Romans et essais")

    # filed by hand from the item's page
    page.goto(f"/item/{ids['article']}")
    page.get_by_label("Dossier").select_option(label="Lectures")
    _wait_for(lambda: _api(page, "GET", f"/api/items/{ids['article']}")["body"]["folder_id"] is not None, page)
    item = _api(page, "GET", f"/api/items/{ids['article']}")["body"]
    assert item["metadata"]["manual_folder"] is True

    # the folder's feed, then rename and delete it
    page.goto("/folders")
    lectures = cards.filter(has_text="Lectures")
    expect(lectures.locator(".n")).to_have_text("1")
    lectures.click()
    expect(page.get_by_role("heading", name="Lectures", exact=True)).to_be_visible()
    expect(page.locator(".fiche")).to_have_count(1)
    expect(page.get_by_role("heading", name="Mesurer un agent sur de vraies tâches")).to_be_visible()
    page.get_by_role("button", name="Modifier le dossier").click()
    page.get_by_label("Nom du dossier").fill("Lectures du soir")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page.get_by_role("heading", name="Lectures du soir", exact=True)).to_be_visible()
    page.get_by_role("button", name="Modifier le dossier").click()
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Supprimer le dossier").click()
    expect(page.get_by_role("heading", name="Dossiers", exact=True)).to_be_visible()
    expect(cards.filter(has_text="Lectures")).to_have_count(0)
    assert _api(page, "GET", f"/api/items/{ids['article']}")["body"]["folder_id"] is None

    # the items in no folder, and Dossiers in the sidebar on a computer
    page.locator(".folder-card.unfiled").click()
    expect(page.get_by_role("heading", name="Sans dossier", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Mesurer un agent sur de vraies tâches")).to_be_visible()
    desk = site("/", viewport=DESKTOP)
    desk.locator(".rail").get_by_role("link", name="Dossiers").click()
    expect(desk.get_by_role("heading", name="Dossiers", exact=True)).to_be_visible()


def test_add_into_a_folder(site):
    page = site("/add")
    page.get_by_label("Lien, idée ou citation").fill("https://blog.ex.com/agents")
    page.get_by_label("Dossier").select_option(label="Entretien")
    page.get_by_role("button", name="Ajouter", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text("Ajouté à ta KB ✓")
    drain()
    folders = {f["name"]: f["id"] for f in _api(page, "GET", "/api/folders")["body"]["folders"]}
    items = _api(page, "GET", f"/api/items?folder={folders['Entretien']}")["body"]["items"]
    assert [i["title"] for i in items] == ["Mesurer un agent sur de vraies tâches"]


def test_feed_type_filters_group_kinds(site):
    """« Vidéos » shows YouTube videos and uploaded videos, « Papiers & PDF » papers and PDFs."""
    from app import db

    for kind, title in [("youtube", "Une vidéo YouTube"), ("video", "Une vidéo envoyée"), ("pdf", "Un PDF"),
                        ("paper", "Un papier"), ("tweet", "Un tweet")]:
        db.execute("insert into items (kind, title, status) values (%s, %s, 'ready')", (kind, title))
    page = site("/", viewport=DESKTOP)
    page.get_by_role("button", name="Vidéos").click()
    expect(page.locator(".fiche h3")).to_have_text(["Une vidéo envoyée", "Une vidéo YouTube"], ignore_case=False)
    page.get_by_role("button", name="Papiers & PDF").click()
    expect(page.locator(".fiche h3")).to_have_count(2)
    expect(page.locator(".feed-main")).not_to_contain_text("Un tweet")


_COUNT_TRANSITIONS = """() => {
  window.__transitions = 0;
  const start = document.startViewTransition.bind(document);
  document.startViewTransition = (cb) => { window.__transitions++; return start(cb); };
}"""
_WATCH_SKELETONS = """() => {
  window.__skeleton = false;
  new MutationObserver(() => { if (document.querySelector('.sk-card, .sk-page')) window.__skeleton = true; })
    .observe(document.body, { childList: true, subtree: true });
}"""


def test_pages_come_back_from_memory_and_slide(site):
    """Like an app, not a website: a page you come back to is there at once (from memory, where you left it), pages
    slide in and out, and reloading starts afresh."""
    from app import db

    for i in range(14):
        db.execute("insert into items (kind, title, summary, status) values ('article', %s, 'Un résumé.', 'ready')",
                   (f"Lecture {i:02d}",))
    page = site("/", touch=True)
    expect(page.locator(".fiche")).to_have_count(14)
    page.evaluate(_COUNT_TRANSITIONS)

    # open a card: the page slides in, its title shown at once from the card the feed already had
    page.evaluate("window.scrollTo(0, 900)")
    scrolled = page.evaluate("window.scrollY")
    assert scrolled > 600
    page.locator(".fiche", has_text="Lecture 05").click()
    expect(page.locator(".item-title")).to_have_text("Lecture 05")
    assert page.evaluate("document.documentElement.dataset.nav") == "push"
    assert page.evaluate("window.scrollY") == 0

    # back: no skeleton, no wait, the feed where it was
    _settled(page)
    page.evaluate(_WATCH_SKELETONS)
    page.go_back()
    expect(page.locator(".fiche", has_text="Lecture 05")).to_be_visible()
    assert page.evaluate("document.documentElement.dataset.nav") == "back"
    page.wait_for_function(f"() => Math.abs(window.scrollY - {scrolled}) < 4")
    assert page.evaluate("window.__skeleton") is False
    assert page.evaluate("window.__transitions") == 2

    # another tab: a cross-fade, its lens slides under Perso; the tab you're on brings its page back to the top
    _settled(page)
    page.locator(".tabbar").get_by_role("link", name="Perso").click()
    expect(page.get_by_role("heading", name="Perso", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.dataset.nav") == "tab"
    assert page.locator(".tabbar").evaluate("el => el.style.getPropertyValue('--i')") == "1"
    _settled(page)
    page.locator(".tabbar").get_by_role("link", name="Veille").click()
    page.wait_for_function(f"() => Math.abs(window.scrollY - {scrolled}) < 4")      # Veille's own place, kept
    _settled(page)
    page.locator(".tabbar").get_by_role("link", name="Veille").click()
    page.wait_for_function("() => window.scrollY === 0")

    # a change shows at once and the lists catch up: pinned from its page, first in the feed when back
    page.locator(".fiche", has_text="Lecture 09").click()
    expect(page.locator(".item-title")).to_have_text("Lecture 09")
    page.get_by_role("button", name="Plus d'actions").click()
    page.get_by_role("menuitem", name="Épingler").click()
    expect(page.locator(".item-meta .pin")).to_be_visible()
    _settled(page)
    page.go_back()
    expect(page.locator(".fiche h3").first).to_have_text("Lecture 09")

    # reloading empties the memory: everything is asked for again
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/items?" in r.url else None)
    page.reload()
    expect(page.locator(".fiche")).to_have_count(14)
    assert asked

    # back while the page is still sliding in: the animation is cut short, nothing breaks
    page.locator(".fiche").first.click()
    page.wait_for_url(re.compile(r"/item/"))
    page.go_back()
    expect(page.locator(".fiche")).to_have_count(14)
    _settled(page)


def test_installed_app_gestures(site):
    """In the app installed on an iPhone (no browser bar): pulling the page down from its top refreshes it in place
    (nothing reloads or blanks), and a finger from the left edge of the screen takes a page back."""
    page = site("/", touch=True)
    _seed(page)
    page.context.add_init_script("Object.defineProperty(navigator, 'standalone', { get: () => true });")
    page.reload()
    expect(page.locator(".fiche")).to_have_count(1)
    cdp = page.context.new_cdp_session(page)

    def drag(x0, y0, dx, dy, steps=14):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y0}]})
        for i in range(1, steps + 1):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove",
                                                  "touchPoints": [{"x": x0 + dx * i / steps, "y": y0 + dy * i / steps}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    # a short pull springs back; a long one asks for the page again, the spinner turning until it is back
    page.evaluate("window.__stayed = true")
    drag(200, 300, 0, 60)
    page.wait_for_timeout(500)
    assert page.evaluate("window.__stayed") is True
    assert page.locator(".main").evaluate("el => el.style.transform") == ""
    with page.expect_request(lambda r: "/api/items?" in r.url):
        drag(200, 300, 0, 260)
    page.wait_for_function("() => document.querySelector('.main').style.transform === ''")
    expect(page.locator(".fiche")).to_have_count(1)
    assert page.evaluate("window.__stayed") is True          # the same page: nothing reloaded

    # from the left edge, a finger drags the item page away, back to the feed
    page.locator(".fiche").first.click()
    expect(page.locator(".item-title")).to_be_visible()
    _settled(page)
    drag(6, 420, 260, 4)
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    assert page.locator(".main").evaluate("el => el.style.transform") == ""
    # the same drag starting away from the edge is a card's swipe, not a way back
    page.locator(".fiche").first.click()
    expect(page.locator(".item-title")).to_be_visible()
    _settled(page)
    drag(120, 420, 200, 4)
    page.wait_for_timeout(500)
    expect(page.locator(".item-title")).to_be_visible()


def test_edge_swipe_shows_the_page_below(site):
    """In the installed app, the page a finger drags away from the left edge uncovers the page it goes back to (a still
    copy of it, where it was scrolled), as on an iPhone; the copy goes once the real page is back."""
    from app import db

    for i in range(10):
        db.execute("insert into items (kind, title, summary, status) values ('article', %s, 'Un résumé.', 'ready')",
                   (f"Lecture {i:02d}",))
    page = site("/", touch=True)
    page.context.add_init_script("Object.defineProperty(navigator, 'standalone', { get: () => true });")
    page.reload()
    expect(page.locator(".fiche")).to_have_count(10)
    page.evaluate("window.scrollTo(0, 500)")
    page.locator(".fiche", has_text="Lecture 03").click()
    expect(page.locator(".item-title")).to_have_text("Lecture 03")
    _settled(page)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 6, "y": 420}]})
    for i in range(1, 8):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 6 + i * 15, "y": 420}]})
    under = page.locator(".swipe-under")
    expect(under).to_be_visible()
    expect(under.locator(".main-copy .fiche", has_text="Lecture 03")).to_have_count(1)
    assert page.get_by_role("heading", name="Veille", exact=True).count() == 0    # the copy is never read out
    cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 300, "y": 420}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    expect(under).to_be_hidden()
    assert under.evaluate("el => el.children.length") == 0
    page.wait_for_function("() => Math.abs(window.scrollY - 500) < 4")


def test_tabs_dont_stack_and_bring_their_first_screen_back(site):
    """Tabs are switched at once and don't pile up in the history (a swipe back on a tab's first screen goes nowhere);
    the tab you're in, tapped from a page opened in it, goes back to its first screen."""
    page = site("/", touch=True)
    _seed(page)
    page.reload()
    expect(page.locator(".fiche")).to_have_count(1)
    start = page.evaluate("history.state.idx")
    page.locator(".tabbar").get_by_role("link", name="Perso").click()
    expect(page.get_by_role("heading", name="Perso", exact=True)).to_be_visible()
    page.locator(".tabbar").get_by_role("link", name="Veille").click()
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    assert page.evaluate("history.state.idx") == start
    page.locator(".fiche").first.click()
    expect(page.locator(".item-title")).to_be_visible()
    _settled(page)
    page.locator(".tabbar").get_by_role("link", name="Veille").click()
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    assert page.evaluate("history.state.idx") == start
    assert page.evaluate("document.documentElement.dataset.nav") == "back"


def test_swipe_back_after_a_link_and_twice_in_a_row(site):
    """A page reached by a link can be swiped back even when it is a tab's first screen (Ask from an item); two swipes in
    quick succession never leave the screen empty; the + opens Add over the page, which « Annuler » comes back to."""
    page = site("/", touch=True)
    _seed(page)
    page.context.add_init_script("Object.defineProperty(navigator, 'standalone', { get: () => true });")
    page.reload()
    expect(page.locator(".fiche")).to_have_count(1)
    cdp = page.context.new_cdp_session(page)

    def swipe(steps=4):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 6, "y": 420}]})
        for i in range(1, steps + 1):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 6 + 280 * i / steps, "y": 420}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    page.locator(".fiche").first.click()
    expect(page.locator(".item-title")).to_be_visible()
    _settled(page)
    page.get_by_role("link", name="Poser une question").click()
    page.wait_for_url(re.compile(r"/ask\?about="))
    _settled(page)
    swipe()
    expect(page.locator(".item-title")).to_be_visible()
    _settled(page)
    swipe()
    swipe()                                              # a second swipe right away, while the first is landing
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    page.wait_for_function("() => document.querySelector('.main').style.transform === ''")
    _settled(page)
    page.locator(".tabbar").get_by_role("link", name="Perso").click()
    expect(page.get_by_role("heading", name="Perso", exact=True)).to_be_visible()
    page.locator(".tabbar").get_by_role("link", name="Ajouter").click()
    expect(page.get_by_role("heading", name="Qu'est-ce que tu gardes ?")).to_be_visible()
    page.get_by_role("button", name="Annuler").click()
    expect(page.get_by_role("heading", name="Perso", exact=True)).to_be_visible()


def test_swipe_back_from_a_journal_day(site):
    """Days picked in the journal's calendar don't pile up in the history: from any of them, a finger from the left edge
    takes the journal back to Perso, which shows under the page the whole way (not an empty page, then another day)."""
    page = site("/perso", touch=True)
    page.context.add_init_script("Object.defineProperty(navigator, 'standalone', { get: () => true });")
    page.reload()
    page.locator(".journal-today").get_by_role("link", name="Voir le calendrier").click()
    expect(page).to_have_url(re.compile(r"/journal$"))
    _settled(page)
    start = page.evaluate("history.state.idx")
    expect(page.locator(".cal-day[aria-current='date']")).to_be_visible()
    first, second = page.locator(".cal-day:not(.empty)").evaluate_all("els => els.slice(0, 2).map(e => e.dataset.day)")
    for day in (first, second):
        page.locator(f".cal-day[data-day='{day}']").click()
        expect(page.locator(f".cal-day[data-day='{day}']")).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("history.state.idx") == start
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 6, "y": 420}]})
    under = page.locator(".swipe-under")
    expect(under).to_be_hidden()                         # copied already, unseen until the finger moves
    for i in range(1, 8):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 6 + i * 15, "y": 420}]})
    expect(under).to_be_visible()
    expect(under.locator(".main-copy .journal-today")).to_have_count(1)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 300, "y": 420}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    expect(page.get_by_role("heading", name="Perso", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile(r"/perso$"))
    expect(under).to_be_hidden()
    page.wait_for_function("() => document.querySelector('.main').style.transform === ''")


def test_a_new_conversation_while_an_answer_streams(site, monkeypatch):
    """« Nouvelle conversation » while an answer is still being written starts afresh, without breaking the page."""
    import time

    from app import llm

    def slow(*, system, messages, model=None, max_tokens=4000):
        yield "Le début "
        time.sleep(1.5)
        yield "et la fin."

    monkeypatch.setattr(llm, "stream_text", slow)
    page = site("/ask")
    page.locator("#ask-input").fill("Une question")
    page.locator("#ask-input").press("Enter")
    expect(page.locator(".answer")).to_contain_text("Le début")
    page.get_by_role("button", name="Nouvelle conversation").click()
    expect(page.locator(".answer")).to_have_count(0)
    page.wait_for_timeout(2000)                         # the stopped answer's last words never come back
    expect(page.locator(".answer")).to_have_count(0)
    expect(page.locator("#ask-input")).to_be_visible()


def test_pull_to_refresh_retries_what_failed(site):
    """In the installed app, a page that couldn't load is asked for again by a pull, as an iPhone app retries."""
    page = site("/", touch=True, expected_errors=("ERR_FAILED", "Failed to fetch"))
    _seed(page)
    page.context.add_init_script("Object.defineProperty(navigator, 'standalone', { get: () => true });")
    page.route(re.compile(r".*/api/items\?.*"), lambda route: route.abort())
    page.reload()
    expect(page.locator(".error-box")).to_be_visible()
    page.unroute(re.compile(r".*/api/items\?.*"))
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 200, "y": 300}]})
    for i in range(1, 15):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 200, "y": 300 + 260 * i / 14}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    expect(page.locator(".fiche")).to_have_count(1)


def test_title_folds_into_a_bar_on_a_phone(site):
    """On a phone, once a page's title has scrolled away, a glass bar at the top shows it small with the page's way
    back; a tap on the title goes back to the top, and the way back works from there."""
    from app import db

    db.execute("insert into items (kind, title, summary, content, status) values ('article', 'Un long article', 'Un résumé.', %s, 'ready')",
               ("Un paragraphe. " * 400,))
    page = site("/")
    expect(page.locator(".fiche")).to_have_count(1)
    expect(page.locator(".title-bar.shown")).to_have_count(0)
    page.locator(".fiche").first.click()
    expect(page.locator(".item-title")).to_have_text("Un long article")
    _settled(page)
    page.evaluate("window.scrollTo(0, 700)")
    bar = page.locator(".title-bar.shown")
    expect(bar.locator(".compact-title")).to_have_text("Un long article")
    bar.locator(".compact-title").click()
    page.wait_for_function("() => window.scrollY === 0")
    expect(page.locator(".title-bar.shown")).to_have_count(0)
    page.evaluate("window.scrollTo(0, 700)")
    page.locator(".title-bar .compact-back").click()
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    desk = site("/", viewport=DESKTOP)
    desk.evaluate("window.scrollTo(0, 700)")
    expect(desk.locator(".title-bar")).to_be_hidden()


def test_keys_and_taps_answer_at_once(site):
    """⌘K opens the feed's search from any page on a computer; a tap made while a page is still sliding in is not
    lost."""
    page = site("/wiki", viewport=DESKTOP)
    expect(page.get_by_role("heading", name="Wiki", exact=True)).to_be_visible()
    page.keyboard.press("ControlOrMeta+k")
    expect(page.locator(".main .search input")).to_be_focused()
    # …but never while something is being typed elsewhere: the draft stays where it is
    page.goto("/ask")
    page.locator("#ask-input").fill("Une question en cours")
    page.keyboard.press("ControlOrMeta+k")
    page.wait_for_timeout(300)
    expect(page).to_have_url(re.compile(r"/ask"))
    expect(page.locator("#ask-input")).to_have_value("Une question en cours")
    phone = site("/", touch=True)
    _seed(phone)
    phone.reload()
    expect(phone.locator(".fiche")).to_have_count(1)
    phone.locator(".fiche").first.click()
    phone.wait_for_url(re.compile(r"/item/"))
    phone.locator(".tabbar").get_by_role("link", name="Perso").click()        # right away, the page still sliding
    expect(phone.get_by_role("heading", name="Perso", exact=True)).to_be_visible()


def test_a_card_menu_on_long_press_and_right_click(site):
    """A long press on a card (iPhone) or a right click (Mac) opens its actions in a menu, without opening the card."""
    page = site("/", touch=True)
    ids = _seed(page)
    page.reload()
    card = page.locator(".fiche:not(.sk-card)").first                     # a card, not one of the loading placeholders
    expect(card).to_be_visible()
    _settled(page)
    box = card.bounding_box()
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": box["x"] + 60, "y": box["y"] + 40}]})
    page.wait_for_timeout(700)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(page.locator(".item-title")).to_have_count(0)                  # the card didn't open
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    # a tap outside closes it, and opens nothing under the finger (nor the menu again a moment later)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": box["x"] + 60, "y": box["y"] + 40}]})
    page.wait_for_timeout(700)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    expect(menu).to_be_visible()
    page.touchscreen.tap(30, 30)                       # outside the menu: over the page's head
    expect(menu).to_have_count(0)
    page.wait_for_timeout(800)
    expect(menu).to_have_count(0)
    expect(page.locator(".item-title")).to_have_count(0)
    # iOS sends no click once a long press lifts: the first tap on an item still runs it
    page.evaluate("""() => window.addEventListener("touchend", () => {
      const swallow = (e) => { e.stopImmediatePropagation(); e.preventDefault(); };
      window.addEventListener("click", swallow, { capture: true, once: true });
      setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 300);
    }, { capture: true, once: true })""")
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": box["x"] + 60, "y": box["y"] + 40}]})
    page.wait_for_timeout(700)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    expect(menu).to_be_visible()
    page.wait_for_timeout(350)
    page.get_by_role("menuitem", name="Épingler").tap()
    _wait_for(lambda: _api(page, "GET", f"/api/items/{ids['article']}")["body"].get("pinned") is True, page)
    expect(menu).to_have_count(0)

    desk = site("/", viewport=DESKTOP)
    desk.locator(".fiche:not(.sk-card)").first.click(button="right")
    expect(desk.get_by_role("menuitem").first).to_be_focused()          # the keyboard starts on its first item
    desk.get_by_role("menuitem", name="Désépingler").click()
    _wait_for(lambda: _api(desk, "GET", f"/api/items/{ids['article']}")["body"].get("pinned") is False, desk)
    expect(desk.get_by_role("menu")).to_have_count(0)


def test_ticked_actions_stay_in_place_and_a_deleted_item_goes(site):
    """An action ticked on À faire stays under "Fait" (and can be unticked) while the badges update; an item deleted
    from its own page leaves the feed without the page asking for it again."""
    page = site("/", touch=True)
    ids = _seed(page)
    page.reload()
    badge = page.locator(".page-head .badge")
    expect(badge).to_have_text(re.compile(r"^[1-9]\d*$"))
    open_actions = int(badge.inner_text())
    page.locator(".page-head").get_by_role("link", name=re.compile("À faire")).click()
    expect(page.locator(".todo-item")).to_have_count(open_actions)
    page.locator(".todo-item input").first.click()        # one tap (the list moves under it: no retrying check())
    done = page.locator(".todo-group", has=page.get_by_role("heading", name="Fait", exact=True))
    expect(done.locator(".todo-item")).to_have_count(1)
    page.wait_for_load_state("networkidle")
    expect(done.locator(".todo-item")).to_have_count(1)          # still there once the list is refreshed
    done.get_by_role("checkbox").click()
    expect(done).to_have_count(0)
    expect(page.locator(".todo-item:not(.done)")).to_have_count(open_actions)
    page.locator(".todo-item input").first.click()
    expect(done.locator(".todo-item")).to_have_count(1)
    page.wait_for_load_state("networkidle")
    page.locator(".page").get_by_role("link", name="Veille").click()
    expect(badge).to_have_text(str(open_actions - 1))

    page.goto(f"/item/{ids['article']}")
    expect(page.locator(".item-title")).to_have_text("Mesurer un agent sur de vraies tâches")
    page.get_by_role("button", name="Plus d'actions").click()
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("menuitem", name="Supprimer").click()
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    expect(page.locator(f"a[href='/item/{ids['article']}']")).to_have_count(0)
    assert not _exists(ids["article"])


def test_shared_sign_in(site, server, monkeypatch):
    """With SSO_URL set, a device without the token opens the app with the sign-in service's session cookie, is sent
    to the sign-in page (and back) without it, and signing out ends the shared session."""
    from app import sso
    from app.config import get_settings

    from .test_sso import FakeService

    service = FakeService()
    service.domain = "localhost"        # the cookie then stays on the test server's host, as it does on the domain
    monkeypatch.setattr(get_settings(), "sso_url", "https://auth.example.com")
    monkeypatch.setattr(get_settings(), "sso_email", "owner@example.com")
    monkeypatch.setattr(sso, "_http_get", service.get)
    sso.reset_cache()
    host = server.split("//")[1].split(":")[0]

    def signin_page(ctx):
        ctx.route("https://auth.example.com/**", lambda route: route.fulfill(
            status=200, content_type="text/html", body="<!doctype html><title>Connexion</title><h1>Connexion</h1>"))

    def signed_in(ctx):
        signin_page(ctx)
        ctx.add_cookies([{"name": sso.COOKIE, "value": service.token(), "domain": host, "path": "/",
                          "secure": True, "httpOnly": True, "sameSite": "Strict"}])

    # No token, no session: off to the sign-in page, with the way back.
    page = site("/perso", signed_in=False, setup=signin_page, expected_status=401)
    page.wait_for_url("https://auth.example.com/**")
    assert page.url.startswith("https://auth.example.com/?next=")
    assert server.replace(":", "%3A").replace("/", "%2F") + "%2Fperso" in page.url

    # The session cookie opens the app; the token never lands on the device.
    # (after signing out, a refresh still in flight may meet a 401 before the page leaves: expected)
    page = site("/", signed_in=False, setup=signed_in, expected_status=401)
    expect(page.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    assert page.evaluate("localStorage.getItem('kb_token')") is None
    assert page.evaluate("localStorage.getItem('kb_sso_ok')") == "1"

    # Opened with the shared sign-in before, the next launch shows the app at once, without waiting for /api/health.
    def seen_before(ctx):
        signed_in(ctx)
        ctx.add_init_script("localStorage.setItem('kb_sso_ok', '1');")
        ctx.route("**/api/health", lambda route: route.abort())
    fast = site("/", signed_in=False, setup=seen_before, expected_errors=("ERR_FAILED",))
    expect(fast.get_by_role("heading", name="Veille", exact=True)).to_be_visible()
    page.goto("/settings/raccourcis")
    expect(page.get_by_text("cet appareil n'en a pas besoin")).to_be_visible()
    expect(page.get_by_role("button", name="Copier le jeton")).to_have_count(0)

    # Signing out ends the shared session on this device and goes to the sign-in page.
    page.goto("/settings/appareil")
    page.get_by_role("button", name="Se déconnecter").click()
    page.wait_for_url("https://auth.example.com/**")
    assert not [c for c in page.context.cookies() if c["name"] == sso.COOKIE and c["value"]]

def _seed_wiki(page: Page) -> dict:
    """The seeded items, integrated into the wiki (its queue worked here: no worker runs in the tests)."""
    from app import wiki

    ids = _seed(page)
    wiki.drain()
    return ids


def test_wiki_pages_links_and_log(site):
    """The wiki: pages by section, a page with its links to the other pages and its numbered sources, the pages that
    link to it, and the log of what Claude did."""
    page = site("/")
    ids = _seed_wiki(page)
    page.reload()
    page.locator(".page-head").get_by_role("link", name="Wiki").click()
    expect(page.get_by_role("heading", name="Wiki", exact=True)).to_be_visible()
    expect(page.locator(".tabbar a[aria-current='page']")).to_have_text("Veille")     # the wiki belongs to Veille
    research = page.locator(".wiki-section", has=page.get_by_role("heading", name="Recherche"))
    expect(research.locator(".wiki-card .t")).to_have_text(["Agents IA", "Andrej Karpathy", "Évaluation des agents"])
    personal = page.locator(".wiki-section", has=page.get_by_role("heading", name="Personnel"))
    expect(personal.locator(".wiki-card .t")).to_have_text(["Journal de bord", "Mes principes"])

    # a section, then a page
    page.get_by_role("button", name="Personnel").click()
    expect(page.locator(".wiki-card")).to_have_count(2)
    page.get_by_role("button", name="Tout").click()
    page.get_by_label("Filtrer les pages").fill("évaluation")
    expect(page.locator(".wiki-card")).to_have_count(1)
    page.get_by_label("Filtrer les pages").fill("")
    page.locator(".wiki-card", has_text="Agents IA").click()
    expect(page.get_by_role("heading", name="Agents IA", exact=True)).to_be_visible()
    body = page.locator(".wiki-body")
    expect(body).to_contain_text("Mesurer un agent sur de vraies tâches")
    expect(page.locator(".item-aside .source")).to_have_count(1)
    expect(body.locator(".src-ref")).to_have_text("1")

    # a [[link]] opens the other page in the app, which lists who links to it
    body.locator("a.wikilink", has_text="Évaluation des agents").click()
    expect(page.get_by_role("heading", name="Évaluation des agents", exact=True)).to_be_visible()
    expect(page.locator(".item-aside .related .t")).to_have_text(["Agents IA"])
    page.locator(".item-aside .related", has_text="Agents IA").click()
    expect(page.get_by_role("heading", name="Agents IA", exact=True)).to_be_visible()
    # a source number opens the item
    page.locator(".wiki-body .src-ref").first.click()
    expect(page.locator(".item-title")).to_have_text("Mesurer un agent sur de vraies tâches")
    assert f"/item/{ids['article']}" in page.url

    # Obsidian: the vault, this page's note, and its search with what was typed in the filter, under the vault name
    # set on this device
    page.goto("/wiki")
    expect(page.get_by_role("link", name="Ouvrir dans Obsidian")).to_have_attribute(
        "href", "obsidian://open?vault=KB-Wiki&file=index")
    page.get_by_label("Filtrer les pages").fill("coût agents")
    expect(page.get_by_role("link", name="Chercher « coût agents » dans Obsidian")).to_have_attribute(
        "href", "obsidian://search?vault=KB-Wiki&query=co%C3%BBt%20agents")
    page.get_by_label("Filtrer les pages").fill("")
    page.goto("/settings/wiki")
    page.get_by_label("Nom du coffre sur cet appareil").fill("Mon coffre")
    page.get_by_label("Nom du coffre sur cet appareil").blur()
    page.goto("/wiki/agents-ia")
    expect(page.get_by_role("link", name="Ouvrir dans Obsidian")).to_have_attribute(
        "href", "obsidian://open?vault=Mon%20coffre&file=Wiki%2FRecherche%2FAgents%20IA")

    # the log, then a review now (worked here), whose ideas show on the wiki's home
    page.goto("/wiki")
    page.get_by_role("button", name="Journal").click()
    expect(page.locator(".wiki-log li").first).to_contain_text("Intégré")
    page.get_by_role("button", name="Pages").click()
    page.get_by_role("button", name="Relire maintenant").click()
    expect(page.get_by_role("status")).to_contain_text("Relecture lancée")
    from app import wiki
    wiki.drain()
    page.reload()
    expect(page.locator(".wiki-ideas")).to_contain_text("Creuser l'évaluation des agents")
    expect(page.locator(".wiki-status")).to_contain_text("Relu")


def test_wiki_on_a_computer_and_its_settings(site):
    page = site("/", viewport=DESKTOP)
    _seed_wiki(page)
    page.reload()
    page.locator(".rail").get_by_role("link", name="Wiki").click()
    expect(page.get_by_role("heading", name="Wiki", exact=True)).to_be_visible()
    expect(page.locator(".rail .nav.active")).to_have_text("Wiki")
    page.locator(".wiki-card", has_text="Mes principes").click()
    expect(page.locator(".rail .nav.active")).to_have_text("Wiki")
    expect(page.locator(".item-meta")).to_contain_text("Personnel")

    # Réglages > Wiki et Obsidian: not synced yet, the conventions saved for Claude
    page.goto("/settings/wiki")
    card = page.locator("#wiki")
    expect(card).to_contain_text("Synchro Obsidian pas encore activée")
    expect(card.locator("code")).to_have_text(["WIKI_GIT_REPO", "WIKI_GIT_TOKEN"])
    card.get_by_label("Tes conventions pour Claude").fill("Une page par livre.")
    card.get_by_role("button", name="Enregistrer les conventions").click()
    expect(card).to_contain_text("Enregistré")
    assert _api(page, "GET", "/api/wiki/schema")["body"]["text"] == "Une page par livre."


def test_ask_the_wiki_and_keep_the_answer(site):
    """A question answered from the wiki's pages (the default), a source that opens its page, the answer kept as a new
    page; and the items search (RAG) one switch away."""
    from app import wiki

    page = site("/ask", viewport=DESKTOP)
    _seed_wiki(page)
    page.reload()
    switch = page.get_by_role("group", name="Répondre à partir de")
    expect(switch.get_by_role("button", name="Wiki")).to_have_attribute("aria-pressed", "true")
    page.get_by_label("Ta question").fill("Que sais-je des agents IA ?")
    page.get_by_role("button", name="Envoyer").click()
    expect(page.locator(".answer")).to_contain_text("Réponse sourcée")
    expect(page.locator(".answered-by")).to_contain_text("d'après ton wiki")
    source = page.locator(".sources .source").first
    expect(source).to_contain_text("Page du wiki · Recherche")
    expect(source.locator(".st")).to_have_text("Agents IA")

    page.get_by_role("button", name="Garder dans le wiki").click()
    expect(page.locator(".keep-row")).to_contain_text("Je range la réponse dans le wiki")
    for _ in range(40):          # the answer reaches the wiki's queue, worked here
        if wiki.drain():
            break
        page.wait_for_timeout(100)
    kept = page.locator(".keep-row a")
    expect(kept).to_have_text("Réponse Que sais-je des agents IA", timeout=15_000)
    kept.click()
    expect(page.get_by_role("heading", name="Réponse Que sais-je des agents IA", exact=True)).to_be_visible()
    expect(page.locator(".item-meta")).to_contain_text("Réponse gardée")
    expect(page.locator(".wiki-body a.wikilink")).to_have_text(["Agents IA"])

    # the items, one switch away; the choice is remembered
    page.goto("/ask")             # a new load: a new conversation
    page.get_by_role("group", name="Répondre à partir de").get_by_role("button", name="Éléments").click()
    page.get_by_label("Ta question").fill("agents")
    page.get_by_role("button", name="Envoyer").click()
    expect(page.locator(".answered-by")).to_contain_text("d'après tes éléments")
    expect(page.locator(".sources .source .st").first).to_have_text("Mesurer un agent sur de vraies tâches")
    page.reload()
    expect(page.get_by_role("group", name="Répondre à partir de").get_by_role("button", name="Éléments")) \
        .to_have_attribute("aria-pressed", "true")


def _hn_story(story_id: str, title: str, *, days_ago: int = 0, points: int = 120, comments: int = 40) -> str:
    """A story of the HN space, as the daily run makes it (the article, then its discussion), processed."""
    from app import db, pipeline

    url = f"https://news{story_id}.example.com/post"
    res = pipeline.ingest(url=url, space="hn", hn={
        "id": story_id, "title": title, "points": points, "comments": comments, "author": "pg",
        "discussion_url": f"https://news.ycombinator.com/item?id={story_id}", "posted_at": "2026-11-12T05:00:00+00:00"})
    drain()
    if days_ago:
        db.execute("update items set created_at = now() - make_interval(days => %s) where id = %s", (days_ago, res["id"]))
    return res["id"]


def test_hn_page_and_keep_in_veille(site, monkeypatch):
    titles = {"https://news1.example.com/post": "Un compilateur en un week-end",
              "https://news2.example.com/post": "Le retour des bases de données embarquées"}
    monkeypatch.setattr(extractors, "extract_url", lambda url: Extracted(
        kind="article", title=titles[url], source_url=url, content="Un article de fond sur le sujet. " * 30))
    page = site("/hn", viewport=DESKTOP)
    today = _hn_story("1", titles["https://news1.example.com/post"])
    yesterday = _hn_story("2", titles["https://news2.example.com/post"], days_ago=1, points=88, comments=12)
    page.reload()
    expect(page.get_by_role("heading", name="HN", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Aujourd'hui")).to_be_visible()
    expect(page.get_by_role("heading", name="Hier")).to_be_visible()
    expect(page.get_by_text("▲ 120 · 40 commentaires")).to_be_visible()
    expect(page.get_by_text("À redécouvrir")).to_have_count(0)

    # « Garder dans la Veille »: the card leaves HN for Veille, filed and in the wiki
    card = page.locator(".fiche", has_text=titles["https://news1.example.com/post"])
    _settled(page)
    card.click(button="right")
    page.get_by_role("menuitem", name="Garder dans la Veille").click()
    expect(page.get_by_text("Gardé dans la Veille")).to_be_visible()
    expect(card).to_have_count(0)
    _wait_for(lambda: _api(page, "GET", f"/api/items/{today}")["body"]["space"] == "main", page)
    page.goto("/")
    expect(page.locator(".fiche", has_text=titles["https://news1.example.com/post"])).to_be_visible()

    # an HN card's page: its score, the discussion on HN, and the same button
    page.goto(f"/item/{yesterday}")
    expect(page.get_by_text("Hacker News · 88 points · 12 commentaires")).to_be_visible()
    expect(page.get_by_role("link", name="Discussion HN ↗")).to_have_attribute(
        "href", "https://news.ycombinator.com/item?id=2")
    expect(page.get_by_role("button", name="Garder dans la Veille")).to_be_visible()

    # « Récupérer maintenant »: nothing new from HN here
    page.goto("/hn")
    page.get_by_role("button", name="Récupérer maintenant").click()
    expect(page.get_by_text("Rien de nouveau")).to_be_visible()

    # on a phone, Veille's head leads to it
    phone = site("/")
    phone.get_by_role("link", name="HN", exact=True).click()
    expect(phone.get_by_role("heading", name="HN", exact=True)).to_be_visible()


def test_ask_chooses_its_sources(site, monkeypatch):
    """« Demander »: the user's saves, HN or both (« Les deux » by default, remembered on the device)."""
    hn_title = "Les agents de code en production, vus par HN"
    monkeypatch.setattr(extractors, "extract_url", lambda url: Extracted(
        kind="article", title=hn_title if "news" in url else "Mesurer un agent sur de vraies tâches", source_url=url,
        content="Les agents de code en production : retours d'expérience et benchmark. " * 30))
    page = site("/ask", viewport=DESKTOP)
    _seed(page)
    _hn_story("7", hn_title)
    page.reload()
    where = page.get_by_role("group", name="Chercher dans")
    expect(where.get_by_role("button", name="Les deux")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("group", name="Répondre à partir de")).to_be_visible()

    where.get_by_role("button", name="HN", exact=True).click()
    expect(page.get_by_role("group", name="Répondre à partir de")).to_have_count(0)
    page.locator("#ask-input").fill("Que dit-on des agents de code ?")
    with page.expect_request(lambda r: r.url.endswith("/api/chat")) as sent:
        page.keyboard.press("Enter")
    assert sent.value.post_data_json["scope"] == "hn" and "source" not in sent.value.post_data_json
    expect(page.locator(".answer")).to_contain_text("Réponse sourcée")
    titles = page.locator(".source .st")
    expect(titles.first).to_be_visible()
    assert set(titles.all_inner_texts()) == {hn_title}
    expect(page.get_by_text("d'après HN")).to_be_visible()

    page.reload()
    expect(page.get_by_role("group", name="Chercher dans").get_by_role("button", name="HN", exact=True)) \
        .to_have_attribute("aria-pressed", "true")
    page.get_by_role("group", name="Mode").get_by_role("button", name="Conseil").click()
    expect(page.get_by_role("group", name="Chercher dans")).to_have_count(0)
    page.get_by_role("group", name="Mode").get_by_role("button", name="Nouveau projet").click()
    expect(page.get_by_role("group", name="Chercher dans")).to_be_visible()
    expect(page.get_by_role("group", name="Répondre à partir de")).to_have_count(0)


def test_search_in_another_space(site, monkeypatch):
    """The feed's search looks where « Dans » says: the page's space by default, then everywhere, HN, a folder…"""
    hn_title = "Un benchmark d'agents qui fait débat sur HN"
    monkeypatch.setattr(extractors, "extract_url", lambda url: Extracted(
        kind="article", title=hn_title if "news" in url else "Mesurer un agent sur de vraies tâches", source_url=url,
        content="Un benchmark d'agents doit utiliser de vraies tâches et mesurer le coût. " * 30))
    page = site("/", viewport=DESKTOP)
    _seed(page)
    _hn_story("9", hn_title)
    page.reload()
    page.locator(".main .search input").fill("benchmark")
    cards = page.locator(".fiche:not(.sk-card)")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("Mesurer un agent sur de vraies tâches")

    page.get_by_role("button", name="Dans : Veille").click()
    page.get_by_role("menuitem", name="HN", exact=True).click()
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text(hn_title)
    expect(cards.first.locator(".space-pill")).to_have_text("HN")
    expect(page).to_have_url(re.compile(r"in=hn"))

    page.get_by_role("button", name="Dans : HN").click()
    page.get_by_role("menuitem", name="Tout", exact=True).click()
    expect(page).to_have_url(re.compile(r"in=all"))
    expect(page.locator(".fiche", has_text=hn_title).locator(".space-pill")).to_have_text("HN")
    expect(page.locator(".fiche", has_text="Mesurer un agent")).to_be_visible()
    expect(page.locator(".fiche", has_text="Mesurer un agent").locator(".space-pill")).to_have_count(0)
    expect(page.locator(".fiche", has_text="Je tiens mes promesses").locator(".space-pill")).to_have_text("Perso")

    page.locator(".main .search input").blur()
    page.keyboard.press("ControlOrMeta+k")
    expect(page.locator(".main .search input")).to_be_focused()


def test_hn_page_pins_the_side_column_and_questions(site, monkeypatch):
    """The HN page: pinned stories under their own heading, no empty side column, no archiving a story; its item
    page lights HN in the sidebar; a question about a story searches HN even when the device asks the saves only."""
    from app import db

    titles = {"https://news1.example.com/post": "Un compilateur en un week-end",
              "https://news2.example.com/post": "Le retour des bases de données embarquées"}
    monkeypatch.setattr(extractors, "extract_url", lambda url: Extracted(
        kind="article", title=titles[url], source_url=url, content="Un article de fond sur le sujet. " * 30))
    page = site("/hn", viewport=DESKTOP, setup=lambda ctx: ctx.add_init_script(
        "if (!localStorage.getItem('kb_ask_scope')) localStorage.setItem('kb_ask_scope', 'mine');"))
    today = _hn_story("1", titles["https://news1.example.com/post"])
    old = _hn_story("2", titles["https://news2.example.com/post"], days_ago=3)
    db.execute("update items set pinned = true where id = %s", (old,))
    page.reload()
    heads = page.locator(".day-head")
    expect(heads).to_have_count(2)
    assert heads.all_inner_texts() == ["Épinglées", "Aujourd'hui"]
    expect(page.locator(".feed-aside")).to_have_count(0)

    _settled(page)
    page.locator(".fiche", has_text=titles["https://news1.example.com/post"]).click()
    expect(page.locator(".item-title")).to_have_text(titles["https://news1.example.com/post"])
    expect(page.locator(".item-meta")).to_contain_text("récupéré le")            # the morning's run brought it
    expect(page.locator(".item-meta")).not_to_contain_text("sauvé le")
    expect(page.locator(".rail").get_by_role("link", name="HN", exact=True)).to_have_class(re.compile(r"\bactive\b"))
    expect(page.locator(".rail").get_by_role("link", name="Veille", exact=True)).not_to_have_class(re.compile(r"\bactive\b"))
    tools = page.locator(".item-tools")                  # on a computer, the actions sit under the side column
    expect(tools.get_by_role("button", name="Retraiter")).to_be_visible()
    expect(tools.get_by_role("button", name="Archiver")).to_have_count(0)

    page.goto(f"/ask?about={today}")
    where = page.get_by_role("group", name="Chercher dans")
    expect(where.get_by_role("button", name="Les deux")).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("localStorage.getItem('kb_ask_scope')") == "mine"       # the device's choice stays


def test_a_settings_link_keeps_its_section_while_the_page_fills_in(site, billing_apis):
    """A section picked in the strip stays at the top when what is above it arrives while the page scrolls there (the
    costs table, a little slow): the scroll used to end where the heading had been, the costs pushing it down."""
    import time as _time

    from app import costs

    costs.record("anthropic", 0.42, model="claude-haiku-5-5")

    def slow_costs(route):
        _time.sleep(0.3)
        route.continue_()

    desk = site("/settings", viewport=DESKTOP, setup=lambda ctx: ctx.route("**/api/costs", slow_costs))
    desk.get_by_role("navigation", name="Sections des réglages").get_by_role("link", name="Connecteur Claude").click()
    expect(desk.locator("#couts .cost-totals")).to_contain_text("Ce mois-ci", timeout=10_000)
    desk.wait_for_timeout(700)
    top = desk.locator("h2", has_text="Connecteur Claude").first.evaluate("h => h.getBoundingClientRect().top")
    assert 0 <= top < 260, top


# ---------------------------------------------------------------------------
# Research papers
# ---------------------------------------------------------------------------

def _papers(page, monkeypatch, kind="paper", compared=True) -> str:
    """A paper read and compared with two projects of Notion. Returns its id."""
    from app import contexts, db, papers

    monkeypatch.setattr(contexts, "due", lambda now=None: False)
    for i, (what, title, text) in enumerate([
            ("project", "Quiz botanique", "Un benchmark qui demande à des modèles le nom d'une plante à partir de sa description."),
            ("idea", "Baromètre des cafés", "Un benchmark des prix vendu chaque mois aux cafés.")] if compared else []):
        contexts._save({"page_id": f"p{i}", "kind": what, "title": title, "url": f"https://www.notion.so/p{i}", "label": None,
                        "content": text, "thin": False, "fingerprint": str(i)})
    monkeypatch.setattr(extractors, "extract_url", lambda url: Extracted(
        kind=kind, title="Pourquoi les modèles inventent", source_url=url, author="Jane Doe",
        published_at=datetime(2025, 9, 4, tzinfo=timezone.utc),
        content="[p. 1]\nUn benchmark note 12 modèles.\n\n[p. 3]\nLa précision passe de 61.4 % à 87.9 %.",
        metadata={"pages": 4}))
    item_id = _api(page, "POST", "/api/ingest", url="https://arxiv.org/abs/2509.04664")["body"]["id"]
    drain()
    papers.drain()
    db.execute("update papers set card = jsonb_set(card, '{results,1,to_check}', 'true')")
    return item_id


def test_papers_tab_and_reading_card(site, monkeypatch):
    page = site("/")
    _papers(page, monkeypatch)
    page.reload()
    page.get_by_role("link", name="Papiers", exact=True).filter(visible=True).click()
    expect(page.get_by_role("heading", name="Papiers", exact=True)).to_be_visible()
    row = page.locator(".paper-row")
    expect(row).to_contain_text("Idée de Pourquoi les modèles inventent")
    expect(row).to_contain_text("2 croisements")
    row.click()
    expect(page.locator(".item-title")).to_have_text("Pourquoi les modèles inventent")
    expect(page.locator(".item-summary")).to_contain_text("Elle est simple.")
    heads = page.locator(".paper-card h2")
    expect(heads).to_have_text(["Le problème", "La méthode", "Les résultats", "Les limites", "À connaître", "À lire toi-même"])
    expect(page.get_by_text("Pages non lues : 2, 4.")).to_be_visible()
    results = page.locator(".paper-card .sec", has=page.get_by_role("heading", name="Les résultats")).locator("li")
    expect(results.nth(0)).to_contain_text("p. 1")
    expect(results.nth(0)).not_to_contain_text("à vérifier")
    expect(results.nth(1)).to_contain_text("à vérifier dans le PDF")
    expect(page.get_by_role("heading", name="Points clés")).to_have_count(0)       # the card takes their place


def test_papers_in_english(site, monkeypatch):
    page = site("/", viewport=DESKTOP, lang="en")
    item_id = _papers(page, monkeypatch)
    page.goto(f"/item/{item_id}")
    expect(page.locator(".item-summary")).to_have_text("The idea, in English.")
    expect(page.locator(".paper-card")).to_contain_text("Step 1.")
    page.locator(".rail").get_by_role("link", name="Papers").click()
    expect(page.locator(".paper-row")).to_contain_text("The idea, in English.")


def test_judge_the_crossings(site, monkeypatch):
    from app import db

    page = site("/")
    item_id = _papers(page, monkeypatch)
    page.goto(f"/item/{item_id}")
    links = page.locator(".crossing")
    expect(links).to_have_count(2)
    geo = links.filter(has_text="Quiz botanique")
    expect(geo.get_by_role("link", name="Quiz botanique")).to_have_attribute("href", "https://www.notion.so/p0")
    geo.get_by_role("button", name="Utile", exact=True).click()
    expect(geo.get_by_role("button", name="Utile", exact=True)).to_have_attribute("aria-pressed", "true")
    links.filter(has_text="Baromètre des cafés").get_by_role("button", name="Pas utile").click()
    expect(links).to_have_count(1)
    page.get_by_role("button", name="Annuler").click()                    # a slip of the finger
    expect(links).to_have_count(2)
    links.filter(has_text="Baromètre des cafés").get_by_role("button", name="Pas utile").click()
    expect(page.get_by_text("« Baromètre des cafés » écarté.")).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert {r["verdict"] for r in db.fetchall("select verdict from crossings")} == {"useful", "useless"}
    page.reload()
    expect(links).to_have_count(1)
    page.goto("/papers")
    expect(page.locator(".stat-tiles")).to_contain_text("1 sur 2")


def test_a_pdf_is_a_paper(site, monkeypatch):
    from app import papers

    page = site("/")
    item_id = _papers(page, monkeypatch, kind="pdf", compared=False)
    page.goto(f"/item/{item_id}")
    expect(page.locator(".paper-card")).to_have_count(0)
    page.get_by_role("button", name="C'est un papier").click()
    expect(page.get_by_text("Lecture du papier en cours…")).to_be_visible()
    page.wait_for_load_state("networkidle")
    papers.drain()
    expect(page.locator(".paper-card h2").first).to_have_text("Le problème", timeout=15_000)     # the page keeps itself up to date
    expect(page.get_by_text("Tes projets et tes idées ne sont pas encore lus")).to_be_visible()
    page.get_by_role("button", name="Plus d'actions").click()
    page.get_by_role("menuitem", name="Ce n'est pas un papier").click()
    expect(page.locator(".paper-card")).to_have_count(0)
    expect(page.get_by_role("button", name="C'est un papier")).to_be_visible()


def test_papers_says_what_notion_refuses(site, monkeypatch):
    from app import contexts, db
    from app.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "notion_token", "ntn_test")
    monkeypatch.setattr(s, "notion_projects_db", "https://www.notion.so/11111111111111111111111111111111")
    db.execute("insert into kb_settings (key, value) values ('contexts', %s)", (db.jsonb({
        "project": {"ok": False, "error": "access", "detail": "404"}, "at": "2026-12-17T04:00:00+01:00", "day": "2026-12-17",
        "config": contexts._config()}),))
    page = site("/papers")
    expect(page.get_by_text("Notion refuse l'accès à ta base Projets.")).to_be_visible()
    expect(page.get_by_text("NOTION_IDEAS_DB (Idées)")).to_be_visible()
    expect(page.get_by_text("Partage un lien arXiv")).to_be_visible()
