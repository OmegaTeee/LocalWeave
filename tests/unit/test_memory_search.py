"""Plain questions must work in session memory search."""

import pytest

from localweave.memory.storage import SessionStorage


@pytest.fixture
async def storage(tmp_path):
    store = SessionStorage(tmp_path / "memory.db")
    await store.initialize()
    mine = await store.create_session(client_id="mine")
    other = await store.create_session(client_id="other")
    for session, fact in (
        (mine, "The circuit breaker opens after 3 failures"),
        (mine, "Branch protection on main requires green CI"),
        (mine, "Where is the lunch menu"),
        (other, "The other client also has a circuit breaker"),
    ):
        await store.add_fact(session["id"], fact)
    return store


async def _facts(storage, query, **kwargs):
    kwargs.setdefault("client_id", "mine")
    return [r["content"] for r in await storage.search(query, **kwargs)]


@pytest.mark.parametrize(
    "query",
    [
        "how does the circuit breaker open?",
        "what's the circuit-breaker threshold",
        'circuit "breaker',
        "AND circuit",
        "where did we leave off on the circuit work",
    ],
)
async def test_questions_find_the_relevant_fact(storage, query):
    assert await _facts(storage, query) == [
        "The circuit breaker opens after 3 failures"
    ]


async def test_fallback_keeps_client_scope(storage):
    query = "how does the circuit breaker open?"
    assert len(await _facts(storage, query)) == 1
    assert len(await _facts(storage, query, cross_client=True)) == 2


async def test_all_words_match_is_preferred(storage):
    assert await _facts(storage, "circuit failures", cross_client=True) == [
        "The circuit breaker opens after 3 failures"
    ]


@pytest.mark.parametrize("query", ['"green failures"', "circuit AND protection"])
async def test_valid_expression_without_matches_stays_empty(storage, query):
    assert await _facts(storage, query) == []


async def test_expressions_still_work(storage):
    assert len(await _facts(storage, "circ* OR protection")) == 2


@pytest.mark.parametrize("query", ["", "  ", "???", "where is the?", "\x00", "'; --"])
async def test_nothing_searchable_returns_empty(storage, query):
    assert await _facts(storage, query) == []
