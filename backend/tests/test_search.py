"""Ranking of the search: what names the query comes first, whatever the length of the others, their space or folder."""

import pytest
from fastapi.testclient import TestClient

from app import db, search

AUTH = {"Authorization": "Bearer test-token"}
QUERY_VECTOR = [1.0, 0.0]


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


def _vec(similarity: float) -> list[float]:
    """A unit vector at this cosine from the query's."""
    return [similarity, (1 - similarity**2) ** 0.5] + [0.0] * 1022


@pytest.fixture(autouse=True)
def query_vector(clean_db, monkeypatch):
    monkeypatch.setattr(search.embeddings, "embed_query", lambda text: QUERY_VECTOR + [0.0] * 1022)


def _item(title, card="", chunks=(), *, similarity=0.3, space="main", **fields):
    """A ready item: its card (chunk -1) and its passages, all at the same distance from the query."""
    cols = {"title": title, "kind": "article", "space": space, "status": "ready", **fields}
    names = ", ".join(cols)
    iid = str(db.fetchone(f"insert into items ({names}) values ({', '.join(['%s'] * len(cols))}) returning id",
                          tuple(cols.values()))["id"])
    for i, text in enumerate([f"{title}\n{card}", *chunks], start=-1):
        db.execute("insert into chunks (item_id, chunk_index, content, embedding) values (%s, %s, %s, %s::vector)",
                   (iid, i, text, db.vec(_vec(similarity))))
    return iid


def _titles(query, **kw):
    return [i["title"] for i in search.search_items(query, **kw)]


def test_a_long_item_does_not_win_by_its_number_of_passages():
    _item("Agents persistants", chunks=[f"Passage {n} sur les agents." for n in range(30)], similarity=0.42)
    _item("Mon coffre de notes", card="Le coffre est tenu dans Zettelbox.", similarity=0.40)
    assert _titles("Zettelbox")[0] == "Mon coffre de notes"


def test_news_that_match_nothing_stay_behind_what_was_saved():
    for n in range(6):
        _item(f"Story {n}", chunks=[f"Passage {i}." for i in range(20)], similarity=0.2, space="hn")
    for n in range(4):
        _item(f"Marchetti, conseil {n}", similarity=0.35 + n / 100)
    found = search.search_items("Marchetti", limit=8)
    assert [f["space"] for f in found[:4]] == ["main"] * 4


def test_a_name_in_the_title_beats_the_same_name_in_passing():
    _item("Un long article", chunks=["Au détour d'une phrase, Zettelbox."], similarity=0.45)
    _item("Zettelbox, le guide", similarity=0.35)
    _item("Autre chose", similarity=0.1)
    assert _titles("zettelbox") == ["Zettelbox, le guide", "Un long article", "Autre chose"]


@pytest.mark.parametrize("query", ["march", "Marchetti", "marchettis"])
def test_words_being_typed_and_plurals_match(query):
    for n in range(5):
        _item(f"Autre sujet {n}", similarity=0.45)
    _item("Les conseils de Marchetti", similarity=0.2)
    assert _titles(query)[0] == "Les conseils de Marchetti"


def test_the_rare_word_counts_more_than_the_common_one():
    for n in range(8):
        _item(f"Un modèle llm {n}", similarity=0.4)
    _item("Zettelbox tient mes notes", similarity=0.3)
    _item("Autre chose", similarity=0.1)
    assert _titles("llm zettelbox")[0] == "Zettelbox tient mes notes"


def test_without_a_common_word_the_meaning_ranks():
    _item("Cooking pasta", similarity=0.2)
    _item("Measuring a system", similarity=0.6)
    assert _titles("comment évaluer") == ["Measuring a system", "Cooking pasta"]
    assert _titles("le la") == ["Measuring a system", "Cooking pasta"]      # stop words only


@pytest.mark.parametrize("query", ["it's", "a & b | c:*", "'", "\\", "R&D (x) !y", "self-improvement", "x.com/abc"])
def test_punctuation_never_breaks_a_search(query):
    _item("Self-improvement in R&D")
    assert _titles(query) == ["Self-improvement in R&D"]


def test_excerpts_show_where_the_words_are():
    _item("Long", chunks=["Rien ici.", "Rien là.", "Rien non plus.", "Encore rien.", "Zettelbox est ici."])
    assert search.search_items("zettelbox", chunks_per_item=1)[0]["excerpts"] == ["Zettelbox est ici."]


def test_a_search_in_a_folder_or_a_category_looks_at_all_of_it(client):
    folder = str(db.fetchone("insert into folders (name) values ('Rangé') returning id")["id"])
    for n in range(12):
        _item(f"Zettelbox {n}", similarity=0.5)
        _item(f"Zettelbox perso {n}", similarity=0.5, space="perso", category="lecon")
    _item("Notes sur zettelbox", similarity=0.1, folder_id=folder)
    _item("Objectif zettelbox", similarity=0.1, space="perso", category="objectif")
    for params, title in (({"folder": folder}, "Notes sur zettelbox"),
                          ({"space": "perso", "category": "objectif"}, "Objectif zettelbox")):
        r = client.get("/api/items", params={"q": "zettelbox", "limit": 5, **params}, headers=AUTH).json()
        assert [i["title"] for i in r["items"]] == [title]


def test_archived_and_unfinished_items_stay_out():
    _item("Zettelbox archivé", archived=True)
    _item("Zettelbox en cours", status="processing")
    assert _titles("zettelbox") == []
