"""Research papers: the reading card, the check of its figures, the crossings with the projects and ideas of Notion.
Claude and Notion are fakes, the Postgres database is real."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app import contexts, db, extractors, llm, notion, papers
from app.config import get_settings
from app.extractors.base import Extracted

from .conftest import drain
from .test_e2e import AUTH

PROJECTS = "https://www.notion.so/mon-espace/11111111111111111111111111111111?v=22222222222222222222222222222222"
IDEAS = "https://www.notion.so/33333333333333333333333333333333"
PAPER = ("Abstract : Un benchmark qui note l'abstention.\n\n"
         "[p. 1]\nOn évalue 12 modèles sur un benchmark.\n\n"
         "[p. 2]\nLa précision passe de 61.4 % à 87.9 %.\n\n"
         "[p. 3]\nLe coût baisse de 1,250 dollars.")


class FakeNotion:
    """The routes contexts.py reads: a database, its rows, their Markdown and their subpages."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.refused: dict[str, int] = {}       # a database or a page that answers this status
        self.rows = {"ds-projects": {}, "ds-ideas": {}}
        self.markdown: dict[str, str] = {}
        self.subpages: dict[str, list[tuple[str, str]]] = {}

    def project(self, page_id, title, summary, status="En cours"):
        self.rows["ds-projects"][page_id] = self._row(page_id, title, {"Résumé": summary}, {"Statut": status})

    def idea(self, page_id, title, text="", subpages=()):
        self.rows["ds-ideas"][page_id] = self._row(page_id, title, {}, {})
        self.markdown[page_id] = text
        self.subpages[page_id] = [(f"{page_id}-{i}", t) for i, (t, _) in enumerate(subpages)]
        for i, (_, body) in enumerate(subpages):
            self.markdown[f"{page_id}-{i}"] = body

    @staticmethod
    def _row(page_id, title, texts, selects):
        return {"object": "page", "id": page_id, "url": f"https://www.notion.so/{page_id}", "properties": {
            "Nom": {"type": "title", "title": [{"plain_text": title}]},
            **{k: {"type": "rich_text", "rich_text": [{"plain_text": v}]} for k, v in texts.items()},
            **{k: {"type": "select", "select": {"name": v}} for k, v in selects.items()},
            "Site": {"type": "url", "url": "https://example.com"}}}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1")
        self.calls.append((request.method, path))
        assert request.method == "GET" or path.endswith("/query"), "the KB only reads these databases"
        part = path.strip("/").split("/")
        if status := self.refused.get(part[1]):
            return httpx.Response(status, json={"code": "object_not_found", "message": "Could not find it"})
        if part[0] == "databases":
            source = {"1": "ds-projects", "3": "ds-ideas"}[part[1][0]]
            return httpx.Response(200, json={"id": part[1], "data_sources": [{"id": source}]})
        if part[0] == "data_sources":           # two per page, so the listing has to follow the cursor
            start = int(json.loads(request.content).get("start_cursor") or 0)
            rows = list(self.rows[part[1]].values())
            more = start + 2 < len(rows)
            return httpx.Response(200, json={"results": rows[start:start + 2], "has_more": more,
                                             "next_cursor": str(start + 2) if more else None})
        if part[0] == "blocks":
            return httpx.Response(200, json={"results": [{"type": "paragraph", "id": "x"}] + [
                {"type": "child_page", "id": i, "child_page": {"title": t}} for i, t in self.subpages.get(part[1], [])]})
        return httpx.Response(200, json={"markdown": self.markdown.get(part[1], "")})


@pytest.fixture
def fake(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "notion_token", "ntn_test")
    monkeypatch.setattr(s, "notion_projects_db", PROJECTS)
    monkeypatch.setattr(s, "notion_ideas_db", IDEAS)
    monkeypatch.setattr(s, "papers_hour", 0)
    out = FakeNotion()
    monkeypatch.setattr(notion, "_client", httpx.Client(base_url=notion.API, transport=httpx.MockTransport(out)))
    monkeypatch.setattr(notion, "_sleep", lambda seconds: None)
    monkeypatch.setattr(notion, "MIN_INTERVAL", 0)
    out.project("p-bench", "Quiz botanique", "Un benchmark qui demande à des modèles le nom d'une plante à partir de sa description.")
    out.project("p-shop", "Boutique", "Un site de vente de plantes pour les particuliers, avec un suivi des commandes par e-mail.")
    out.project("p-thin", "Thèse", "À confirmer.")
    out.idea("i-cafe", "Baromètre des cafés", "", [("Plan", "Vendre aux cafés un benchmark de leurs prix, refait chaque mois et publié.")])
    return out


@pytest.fixture
def client(clean_db, fake_llm, monkeypatch):
    def read(url):
        n = url.rsplit("/", 1)[-1]
        return Extracted(kind="paper" if "arxiv" in url else "pdf", title=f"Papier {n}", source_url=url, author="Jane Doe",
                         content=PAPER, metadata={"pages": 3, **({"arxiv_id": n} if "arxiv" in url else {})})

    monkeypatch.setattr(extractors, "extract_url", read)
    from app.main import app

    with TestClient(app) as c:
        yield c


def _add(client, url="https://arxiv.org/abs/2509.04664", **body) -> str:
    item_id = client.post("/api/ingest", json={"url": url, **body}, headers=AUTH).json()["id"]
    drain()
    return item_id


def _paper(client, item_id) -> dict:
    return client.get(f"/api/items/{item_id}", headers=AUTH).json()["paper"]


# ---------------------------------------------------------------------------
# The text
# ---------------------------------------------------------------------------

def test_a_long_paper_is_read_whole():
    content = "\n\n".join(f"[p. {n}]\nPage {n} " + "mot " * 1500 for n in range(1, 31))      # about 180,000 characters
    r = papers.prepare(content, total_pages=30, limit=400_000)
    assert list(r.pages) == list(range(1, 31)) and not r.unread
    assert "Page 15 " in r.text and "tronqué" not in r.text


def test_the_pages_left_out_are_known():
    content = "\n\n".join(f"[p. {n}]\n" + "x" * 1000 for n in range(1, 11))
    r = papers.prepare(content, total_pages=12, limit=4500)
    assert list(r.pages) == [1, 2, 3, 4]
    assert r.unread == [5, 6, 7, 8, 9, 10, 11, 12]          # 11 and 12 had no text at all (a scan cut short, a figure)
    assert papers.pages_label(r.unread) == "5 à 12" and papers.pages_label([1, 3, 4], "en") == "1, 3 to 4"


def test_without_its_pdf_only_the_abstract_is_read():
    r = papers.prepare("Abstract : Une idée.", total_pages=None, limit=1000, arxiv=True)
    assert r.abstract_only and r.text == "Abstract : Une idée."
    r = papers.prepare("y" * 50, total_pages=None, limit=20)
    assert r.cut and not r.abstract_only and len(r.text) == 20


# ---------------------------------------------------------------------------
# The figures
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, page, wrong", [
    ("La précision atteint 87,9 %.", "accuracy of 87.9% on the test set", False),      # decimal comma
    ("Le gain est de 88,9 %.", "accuracy of 87.9% on the test set", True),             # a figure nobody wrote
    ("Entraîné sur 1 250 000 phrases.", "trained on 1,250,000 sentences", False),
    ("Entraîné sur 4,5 millions de phrases.", "about 4.5M sentence pairs", False),
    ("Six couches, et 6 têtes.", "a stack of six identical layers", False),            # written in letters
    ("Mieux que GPT-4 et Qwen2.5 de 3 points.", "it gains 3 points", False),           # a model's name isn't a figure
    ("Un seuil de 0,05.", "at the level of .05", False),
    ("Environ 2,3 × 10^19 opérations.", "FLOPs 2.3 · 1019", False),                    # a power of ten flattened by the PDF
    ("Le coût passe de 28,4 à 41,8.", "BLEU 28.4", True),                              # one right, one missing
    ("Les scores 12 et 345.", "12 345 678", False),                                    # a table's columns
])
def test_figures_are_looked_for_on_their_page(text, page, wrong):
    assert papers.to_check(text, 4, {4: page}) is wrong


def test_a_result_whose_page_was_not_read_is_to_check():
    assert papers.to_check("Un gain de 3 points.", 9, {4: "3 points"})
    assert papers.to_check("Un gain de 3 points.", None, {4: "3 points"})


# ---------------------------------------------------------------------------
# The card
# ---------------------------------------------------------------------------

def test_an_arxiv_link_gets_its_card(client, fake_llm):
    item_id = _add(client, note="pour mon éval")
    assert _paper(client, item_id)["status"] == "pending"
    papers.drain()
    paper = _paper(client, item_id)
    card = paper["card"]
    assert paper["status"] == "ready" and paper["crossing_state"] == "off"
    assert fake_llm["read_paper"][0]["user_note"] == "pour mon éval"
    assert [(r["page"], r["to_check"]) for r in card["results"]] == [(1, False), (2, False), (3, False)]
    assert card["unread"] == [] and card["sections"][0]["page"] == 1
    en = paper["translations"]["en"]
    assert en["idea"] == "The idea, in English." and [r["page"] for r in en["results"]] == [1, 2, 3]


def test_an_invented_figure_is_flagged(client, monkeypatch):
    honest = llm.read_paper
    monkeypatch.setattr(llm, "read_paper", lambda **kw: {**honest(**kw), "results": [
        {"text": "La précision atteint 99,9 %.", "page": 2}, {"text": "La précision passe à 87,9 %.", "page": 2},
        {"text": "Un chiffre d'une page qui n'existe pas : 12.", "page": 44}, {"text": "Sans page : 12."}]})
    item_id = _add(client)
    papers.drain()
    paper = _paper(client, item_id)
    assert [r["to_check"] for r in paper["card"]["results"]] == [True, False, True, True]
    assert [r["to_check"] for r in paper["translations"]["en"]["results"]] == [True, False, True, True]


def test_a_translation_that_lost_an_item_is_dropped(client, monkeypatch):
    whole = llm.translate_paper
    monkeypatch.setattr(llm, "translate_paper", lambda card, lang: {**whole(card, lang), "results": ["Only one"]})
    item_id = _add(client)
    papers.drain()
    paper = _paper(client, item_id)
    assert paper["status"] == "ready" and paper["translations"] == {}


def test_a_pdf_becomes_a_paper_and_stays_one(client):
    item_id = _add(client, "https://example.com/rag.pdf")
    assert _paper(client, item_id) is None and client.get("/api/papers", headers=AUTH).json()["items"] == []
    assert client.post(f"/api/items/{item_id}/paper", json={}, headers=AUTH).status_code == 200
    papers.drain()
    assert _paper(client, item_id)["card"]
    client.post(f"/api/items/{item_id}/reprocess", headers=AUTH)
    drain()
    it = client.get(f"/api/items/{item_id}", headers=AUTH).json()
    assert it["kind"] == "paper" and it["paper"]["status"] == "pending" and it["paper"]["card"]    # shown meanwhile
    # and back
    client.post(f"/api/items/{item_id}/paper", json={"is_paper": False}, headers=AUTH)
    assert papers.drain() == 0
    client.post(f"/api/items/{item_id}/reprocess", headers=AUTH)
    drain()
    it = client.get(f"/api/items/{item_id}", headers=AUTH).json()
    assert it["kind"] == "pdf" and it["paper"] is None


def test_only_a_pdf_can_become_a_paper(client):
    note = client.post("/api/notes", json={"content": "Une note."}, headers=AUTH).json()["id"]
    drain()
    assert client.post(f"/api/items/{note}/paper", json={}, headers=AUTH).status_code == 400
    arxiv = _add(client)
    assert client.post(f"/api/items/{arxiv}/paper", json={"is_paper": False}, headers=AUTH).status_code == 400
    assert client.post("/api/items/00000000-0000-0000-0000-000000000000/paper", json={}, headers=AUTH).status_code == 404


def test_hacker_news_papers_stay_out_until_kept(client, monkeypatch):
    from app import pipeline

    monkeypatch.setattr(pipeline, "_background", lambda fn, *a: fn(*a))
    item_id = _add(client)
    db.execute("delete from papers")
    db.execute("update items set space = 'hn' where id = %s", (item_id,))
    papers.backfill()
    assert papers.drain() == 0 and _paper(client, item_id) is None
    assert client.get("/api/papers", headers=AUTH).json()["items"] == []
    client.patch(f"/api/items/{item_id}", json={"space": "main"}, headers=AUTH)
    papers.drain()
    assert _paper(client, item_id)["card"]
    assert [i["id"] for i in client.get("/api/papers", headers=AUTH).json()["items"]] == [item_id]


def test_a_failed_reading_is_tried_again_then_said(client, monkeypatch):
    good = llm.read_paper

    def refuse(**kw):
        raise RuntimeError("limite de dépense atteinte")

    monkeypatch.setattr(llm, "read_paper", refuse)
    item_id = _add(client)
    assert papers.drain() == 1                                  # not again at once
    assert _paper(client, item_id) == {**_paper(client, item_id), "status": "pending", "error": None}
    db.execute("update papers set next_attempt_at = now()")
    papers.drain()
    paper = _paper(client, item_id)
    assert paper["status"] == "error" and "limite de dépense" in paper["error"]
    monkeypatch.setattr(llm, "read_paper", good)
    client.post(f"/api/items/{item_id}/paper", json={}, headers=AUTH)       # « Réessayer »
    papers.drain()
    assert _paper(client, item_id)["status"] == "ready"


def test_a_paper_asked_again_while_it_is_read_is_read_again(client, monkeypatch):
    honest, seen = llm.read_paper, []

    def read(**kw):
        seen.append(1)
        if len(seen) == 1:
            papers.enqueue(item_id)          # « Retraiter » during the reading
        return honest(**kw)

    monkeypatch.setattr(llm, "read_paper", read)
    item_id = _add(client)
    papers.drain()
    assert len(seen) == 2 and _paper(client, item_id)["status"] == "ready"


# ---------------------------------------------------------------------------
# The crossings
# ---------------------------------------------------------------------------

def test_a_paper_is_compared_with_projects_and_ideas(client, fake, fake_llm):
    item_id = _add(client)
    papers.drain()
    paper = _paper(client, item_id)
    assert paper["crossing_state"] == "done"
    assert {(x["title"], x["kind"]) for x in paper["crossings"]} == {("Quiz botanique", "project"), ("Baromètre des cafés", "idea")}
    assert paper["crossings"][0]["url"].startswith("https://www.notion.so/")
    told = "\n".join(fake_llm["cross_paper"][0]["contexts"])
    assert "Plan\nVendre aux cafés" in told               # the idea's subpage
    assert "Thèse" not in told                                  # hardly more than a title
    assert len(fake_llm["cross_paper"]) == 1                    # one paper, four pages: one call, not one per page
    status = client.get("/api/papers", headers=AUTH).json()["contexts"]
    assert status["project"]["ok"] and status["project"]["count"] == 3
    assert [t["title"] for t in status["thin"]] == ["Thèse"]


def test_no_solid_link(client, fake, monkeypatch):
    monkeypatch.setattr(llm, "cross_paper", lambda **kw: [
        {"id": "inconnu", "result": "r", "change": "c"}, {"id": "x"}])          # nothing that can be used
    item_id = _add(client)
    papers.drain()
    paper = _paper(client, item_id)
    assert paper["crossing_state"] == "done" and paper["crossings"] == []


def test_at_most_five(client, fake):
    for i in range(9):
        fake.project(f"p{i}", f"Projet {i}", f"Un benchmark numéro {i} pour des équipes qui veulent mesurer leurs agents chaque mois.")
    item_id = _add(client)
    papers.drain()
    assert len(_paper(client, item_id)["crossings"]) == 5
    assert client.get("/api/papers", headers=AUTH).json()["items"][0]["crossings"] == 5


def test_a_changed_idea_is_compared_with_the_papers_read_before(client, fake, fake_llm):
    item_id = _add(client)
    papers.drain()
    fake.project("p-shop", "Boutique", "Un site de vente de plantes, avec un benchmark des fleuristes de la ville refait chaque mois.")
    assert papers.drain() == 0                                  # read once a night
    contexts.sync()
    n = len(fake_llm["cross_paper"])
    papers.drain()
    assert len(fake_llm["cross_paper"]) == n + 1
    assert "Boutique" in {x["title"] for x in _paper(client, item_id)["crossings"]}
    # a status that moves isn't a change
    fake.project("p-shop", "Boutique", "Un site de vente de plantes, avec un benchmark des fleuristes de la ville refait chaque mois.", "Terminé")
    contexts.sync()
    assert papers.drain() == 0


def test_a_file_signed_anew_every_night_is_not_a_change(client, fake):
    """Notion's links to uploaded files expire: the same page would be compared, and paid for, every night."""
    _add(client)
    for signature in ("aaa", "bbb"):
        fake.markdown["p-bench"] = f"Le protocole.\n![Schéma](https://files.notion.so/x.png?sig={signature})\n<file src=\"{signature}\"/>"
        contexts.sync()
        assert (papers.drain() > 0) is (signature == "aaa")
    assert db.fetchone("select content from contexts where page_id = 'p-bench'")["content"].endswith("Le protocole.\n![Schéma]()")


def test_a_link_alone_says_too_little(client, fake):
    fake.idea("i-link", "Une idée", "https://example.com/une-adresse-tres-longue/qui-fait-bien-plus-de-quatre-vingts-caracteres/a-elle-seule")
    contexts.sync()
    assert "Une idée" in {t["title"] for t in contexts.status()["thin"]}


def test_a_page_that_left_notion_takes_its_crossings(client, fake):
    item_id = _add(client)
    papers.drain()
    del fake.rows["ds-projects"]["p-bench"]
    contexts.sync()
    assert [x["title"] for x in _paper(client, item_id)["crossings"]] == ["Baromètre des cafés"]


def test_verdicts_are_final(client, fake):
    item_id = _add(client)
    papers.drain()
    by_title = {x["title"]: x for x in _paper(client, item_id)["crossings"]}
    judge = lambda x, v: client.put(f"/api/crossings/{x['id']}", json={"verdict": v}, headers=AUTH)  # noqa: E731
    assert judge(by_title["Quiz botanique"], "useless").status_code == 200
    assert judge(by_title["Baromètre des cafés"], "useful").status_code == 200
    assert judge({"id": 9999}, "useful").status_code == 404 and judge(by_title["Quiz botanique"], "bof").status_code == 422
    stats = client.get("/api/papers", headers=AUTH).json()
    assert (stats["judged"], stats["useful"]) == (2, 1) and stats["items"][0]["crossings"] == 1
    # « Retraiter », then the project itself changes: the useless link never comes back, the useful one stays
    client.post(f"/api/items/{item_id}/reprocess", headers=AUTH)
    drain()
    papers.drain()
    fake.project("p-bench", "Quiz botanique", "Un benchmark tout neuf : des modèles de langue reconnaissent des feuilles séchées.")
    contexts.sync()
    papers.drain()
    assert [(x["title"], x["verdict"]) for x in _paper(client, item_id)["crossings"]] == [("Baromètre des cafés", "useful")]


def test_notion_refuses_a_database(client, fake):
    fake.refused["11111111-1111-1111-1111-111111111111"] = 404
    item_id = _add(client)
    papers.drain()
    paper = _paper(client, item_id)
    assert paper["card"] and [x["title"] for x in paper["crossings"]] == ["Baromètre des cafés"]
    status = client.get("/api/papers", headers=AUTH).json()["contexts"]
    assert status["project"]["ok"] is False and status["project"]["error"] == "access" and status["idea"]["ok"]
    # tried again an hour later; what it gives is then compared
    now = datetime.now(ZoneInfo("Europe/Paris"))
    assert not contexts.due(now) and contexts.due(now + timedelta(minutes=61))
    fake.refused.clear()
    contexts.sync()
    papers.drain()
    assert {x["title"] for x in _paper(client, item_id)["crossings"]} == {"Quiz botanique", "Baromètre des cafés"}


def test_a_refused_database_keeps_what_was_read(client, fake):
    item_id = _add(client)
    papers.drain()
    fake.refused["11111111-1111-1111-1111-111111111111"] = 401
    contexts.sync()
    assert contexts.get_state()["project"]["error"] == "token"
    assert len(_paper(client, item_id)["crossings"]) == 2


def test_a_page_that_cannot_be_read_does_not_stop_the_others(client, fake):
    fake.refused["p-bench"] = 404
    contexts.sync()
    assert {r["title"] for r in db.fetchall("select title from contexts")} == {"Boutique", "Thèse", "Baromètre des cafés"}
    assert contexts.get_state()["project"]["ok"] is False


def test_read_every_night_and_at_once_when_set(client, fake, monkeypatch):
    monkeypatch.setattr(get_settings(), "papers_hour", 4)
    now = datetime.now(ZoneInfo("Europe/Paris"))
    assert contexts.due(now)                                    # just set
    contexts.sync()
    tomorrow = (now + timedelta(days=1)).replace(hour=3, minute=0)
    assert not contexts.due(now) and not contexts.due(tomorrow) and contexts.due(tomorrow.replace(hour=4))
    monkeypatch.setattr(get_settings(), "notion_projects_db", "")
    assert contexts.due(now)                                    # no longer set: hidden
    contexts.sync()
    assert {r["title"] for r in db.fetchall("select title from contexts where not gone")} == {"Baromètre des cafés"}


def test_a_failed_comparison_waits(client, fake, monkeypatch):
    good = llm.cross_paper

    def refuse(**kw):
        raise RuntimeError("API indisponible")

    monkeypatch.setattr(llm, "cross_paper", refuse)
    item_id = _add(client)
    papers.drain()                                              # ends: it doesn't call again in a loop
    assert _paper(client, item_id)["crossing_state"] == "waiting"
    assert "API indisponible" in client.get("/api/papers", headers=AUTH).json()["cross_error"]
    monkeypatch.setattr(llm, "cross_paper", good)
    monkeypatch.setattr(papers, "_cross_paused_until", 0.0)
    papers.drain()
    assert len(_paper(client, item_id)["crossings"]) == 2
    assert client.get("/api/papers", headers=AUTH).json()["cross_error"] is None


def test_the_links_with_other_items_stay(client, fake):
    first, second = _add(client), _add(client, "https://arxiv.org/abs/2001.08361")
    papers.drain()
    assert [l["id"] for l in client.get(f"/api/items/{second}", headers=AUTH).json()["links"]] == [first]


# ---------------------------------------------------------------------------
# Elsewhere: costs, connector, Notion copy, export
# ---------------------------------------------------------------------------

def test_cost_per_paper(client):
    from app import costs

    assert client.get("/api/papers", headers=AUTH).json()["cost_per_paper"] is None
    for purpose, cost in [("save_paper", 0.10), ("save_paper", 0.20), ("save_paper_translation", 0.02),
                          ("save_crossings", 0.04), ("save_card", 5.0)]:
        costs.record("anthropic", cost, purpose=purpose)
    assert client.get("/api/papers", headers=AUTH).json()["cost_per_paper"] == pytest.approx(0.18)


def test_the_connector(client, fake):
    import anyio

    from app import mcp_server

    item_id = _add(client)
    papers.drain()
    text = anyio.run(mcp_server.get_item, item_id)
    assert "## La méthode" in text and "(p. 2)" in text and "Quiz botanique" in text
    text = anyio.run(mcp_server.papers_for, "quiz botanique")
    assert "Projet : Quiz botanique" in text and "Papier 2509.04664" in text and "je ne sais pas" in text
    assert "Aucun papier ne change" in anyio.run(mcp_server.papers_for, "Boutique")
    assert "Papiers les plus proches" in anyio.run(mcp_server.papers_for, "noter l'abstention")


def test_the_notion_copy_and_the_export(client, fake):
    from app import export

    item_id = _add(client)
    papers.drain()
    it = db.fetchone("select *, id::text as id from items where id = %s", (item_id,))
    assert it["notion_synced_at"] is None
    fr, en = notion.page_markdown(it), notion.page_markdown(it, lang="en")
    assert "## Les résultats" in fr and "Aucun croisement" not in fr and "## Points clés" not in fr
    assert "## The method" in en and "Step 1." in en
    assert "## La méthode" in export._markdown(it, {item_id: "Papier"}, [], None, "fr")


def test_a_new_card_is_copied_to_notion_again(client):
    item_id = _add(client)
    db.execute("update items set notion_synced_at = now() where id = %s", (item_id,))
    papers.drain()
    assert db.fetchone("select notion_synced_at from items where id = %s", (item_id,))["notion_synced_at"] is None


# ---------------------------------------------------------------------------
# What Claude is asked
# ---------------------------------------------------------------------------

def test_the_side_to_pick_from_is_said(monkeypatch):
    """With one paper and one project, nothing else tells whose id to give."""
    asked = []
    monkeypatch.setattr(llm, "call_tool", lambda **kw: asked.append(kw) or {"links": [{"id": "a"}, "bruit"]})
    one = {"papers": [{"id": "p", "text": "Papier"}], "contexts": [{"id": "c", "text": "Projet"}]}
    assert llm.cross_paper(**one, pick="papers") == [{"id": "a"}]
    llm.cross_paper(**one, pick="contexts")
    assert "- id : celui du papier." in asked[0]["system"] and "- id : celui du projet" in asked[1]["system"]
    assert asked[0]["model"] == get_settings().paper_model
    assert '<papier id="p">\nPapier\n</papier>' in asked[0]["content"]


def test_the_whole_text_is_sent(monkeypatch):
    asked = []
    monkeypatch.setattr(llm, "call_tool", lambda **kw: asked.append(kw) or {})
    text = "x" * 200_000 + "LE MILIEU" + "y" * 100_000
    llm.read_paper(title="T", author=None, user_note=None, text=text)
    assert text in asked[0]["content"] and asked[0]["model"] == get_settings().paper_model
    card = {"idea": "i", "problem": "p", "method": ["m"], "limits": [], "concepts": [],
            "results": [{"text": "r 12", "page": 3, "to_check": False}], "sections": [{"title": "s", "why": "w", "page": 1}]}
    llm.translate_paper(card, "en")
    assert json.loads(asked[1]["content"])["results"] == ["r 12"]


def test_the_schemas_are_accepted_by_structured_outputs():
    for schema in (llm.PAPER_SCHEMA, llm.PAPER_TRANSLATION_SCHEMA, llm.CROSSING_SCHEMA):
        strict = llm.strict_schema(schema)
        assert strict["additionalProperties"] is False and set(strict["required"]) == set(strict["properties"])
