"""One suite for all three stores, and the ways in which Turso can fail."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from helix.store import KEEP_SECONDS, Rule, SqliteStore, StopGapStore, Store, StoreDown, Usage
from helix.turso import TursoStore
from tests.fake_turso import TOKEN, FakeTurso

NOW = 1_800_000_000.5


@pytest.fixture
def turso() -> Iterator[FakeTurso]:
    server = FakeTurso()
    yield server
    server.stop()


#: Makes another store on the same data, as a second server process would.
type Opener = Callable[[], Store]


@pytest.fixture(params=["sqlite", "turso", "stop-gap"])
def opener(request: pytest.FixtureRequest, tmp_path: Path, turso: FakeTurso) -> Opener:
    if request.param == "sqlite":
        return lambda: SqliteStore(str(tmp_path / "counters.db"))
    if request.param == "turso":
        return lambda: TursoStore(turso.url, TOKEN)
    only = StopGapStore()  # its data lives in one process
    return lambda: only


@pytest.fixture
def store(opener: Opener) -> Store:
    return opener()


def test_counts_up_to_the_limit_and_no_further(store: Store) -> None:
    rules = [Rule("a", 2, 60)]
    assert store.take(rules, NOW) == (True, [Usage(1, NOW)])
    assert store.take(rules, NOW + 1) == (True, [Usage(2, NOW)])
    assert store.take(rules, NOW + 2) == (False, [Usage(2, NOW)])
    assert store.take([Rule("b", 2, 60)], NOW + 2).granted


def test_any_stretch_of_time_counts_not_the_clock(store: Store) -> None:
    rules = [Rule("a", 2, 60)]
    store.take(rules, NOW)
    store.take(rules, NOW + 50)
    assert not store.take(rules, NOW + 59.9).granted
    assert store.take(rules, NOW + 60).granted  # the first one is now 60 seconds old
    assert not store.take(rules, NOW + 61).granted


def test_a_refusal_counts_under_no_rule(store: Store) -> None:
    store.take([Rule("full", 1, 60)], NOW)
    both = [Rule("free", 5, 60), Rule("full", 1, 60)]
    assert store.take(both, NOW).usage == [Usage(0, None), Usage(1, NOW)]
    assert store.take([Rule("free", 5, 60)], NOW).usage == [Usage(1, NOW)]


def test_two_rules_for_one_key_count_a_use_once(store: Store) -> None:
    rules = [Rule("a", 10, 600), Rule("a", 2, 86400)]
    assert store.take(rules, NOW).usage == [Usage(1, NOW), Usage(1, NOW)]
    assert store.take(rules, NOW + 700).usage == [Usage(1, NOW + 700), Usage(2, NOW)]
    assert not store.take(rules, NOW + 701).granted


def test_only_the_own_place_is_given_back(store: Store) -> None:
    rule = [Rule("place", 2, 180)]
    store.take(rule, NOW, "one")
    store.take(rule, NOW, "two")
    store.finish(["place"], "nobody", NOW, 60, None)
    assert not store.take(rule, NOW, "three").granted
    store.finish(["place"], "one", NOW, 60, None)
    assert store.take(rule, NOW, "three").granted
    assert not store.take(rule, NOW, "four").granted


def test_a_result_is_remembered_for_as_long_as_asked(store: Store) -> None:
    result = {"summary": "é <b> ' \" \u2028", "status": None, "tries": 1, "timings": {"a": 1.5}}
    store.finish(["place"], "-", NOW - 5, 60, ("x", {"old": True}))
    store.finish(["place"], "-", NOW, 60, ("x", result))
    assert store.look("h", "x", NOW - 60)[1] == result
    assert store.look("h", "x", NOW)[1] is None
    assert store.look("h", "y", NOW - 60)[1] is None


def test_blocked_hosts(opener: Opener) -> None:
    store, other = opener(), opener()
    assert store.set_blocked("shop.example", True, NOW) == "shop.example"
    assert store.set_blocked("shop.example", True, NOW) == "shop.example"
    other.sweep(NOW + 10 * KEEP_SECONDS, keep=60)  # kept until the owner asks for it back
    for host in ("shop.example", "www.shop.example", "a.b.shop.example"):
        assert other.blocked_by(host) == "shop.example"
        assert other.look(host, None, NOW) == ("shop.example", None)
    for host in ("example", "myshop.example", "shop.example.org", "shop-example", "%.example"):
        assert other.blocked_by(host) is None
    # A name below cannot lift what was asked for above it.
    assert store.set_blocked("www.shop.example", False, NOW) == "shop.example"
    assert store.set_blocked("shop.example", False, NOW) is None
    assert other.blocked_by("www.shop.example") is None


def test_old_rows_are_deleted(store: Store) -> None:
    rule = [Rule("a", 9, KEEP_SECONDS * 2)]
    store.take(rule, NOW)
    store.take(rule, NOW + 10)
    store.finish(["place"], "-", NOW, 60, ("x", {}))
    store.sweep(NOW + KEEP_SECONDS, keep=60)
    assert store.take(rule, NOW + KEEP_SECONDS).usage[0].used == 2
    assert store.look("h", "x", 0)[1] is None


def test_no_limit_is_passed_by_asking_at_once(opener: Opener) -> None:
    """Forty requests on four server processes, all at the same moment."""
    stores = [opener() for _ in range(4)]
    start = threading.Barrier(40)

    def ask(number: int) -> bool:
        start.wait()
        rules = [Rule("everyone", 7, 86400), Rule(f"own-{number % 20}", 1, 60)]
        return stores[number % 4].take(rules, NOW).granted

    with ThreadPoolExecutor(40) as pool:
        granted = sum(pool.map(ask, range(40)))
    assert granted == 7
    assert stores[0].take([Rule("everyone", 7, 86400)], NOW).usage[0].used == 7


_ADD = "INSERT INTO counter (key, at, holder) VALUES (?, ?, NULL)"
_COUNT = "SELECT count(*) FROM counter WHERE key = ?"


def test_a_transaction_returns_the_rows_of_every_statement(store: Store) -> None:
    rows = store.transact(
        (_ADD, ("a", NOW)), (_ADD + " RETURNING key, at", ("a", 5)), (_COUNT, ("a",))
    )
    assert rows == [[], [("a", 5.0)], [(2,)]]


@pytest.mark.parametrize("bad", ["INSERT INTO nothing VALUES (1)", "INSERT INTO blocked_host"
    " (host, at) VALUES ('a', NULL)"])  # fmt: skip
def test_a_transaction_is_done_whole_or_not_at_all(opener: Opener, bad: str) -> None:
    store = opener()
    with pytest.raises(StoreDown):
        store.transact((_ADD, ("a", NOW)), (bad, ()), (_ADD, ("a", NOW)))
    assert opener().ask((_COUNT, ("a",))) == [[(0,)]]
    store.transact((_ADD, ("a", NOW)))  # nothing is left open
    assert opener().ask((_COUNT, ("a",))) == [[(1,)]]


def test_transactions_do_not_mix(opener: Opener) -> None:
    """Each reads a number and writes the next one. Twenty at once must reach twenty."""
    stores = [opener() for _ in range(4)]
    start = threading.Barrier(20)
    step = "INSERT INTO counter (key, at) SELECT 'n', coalesce(max(at), 0) + 1 FROM counter"

    def add(number: int) -> float:
        start.wait()
        rows = stores[number % 4].transact((step, ()), ("SELECT max(at) FROM counter", ()))
        return float(rows[1][0][0] or 0)

    with ThreadPoolExecutor(20) as pool:
        assert sorted(pool.map(add, range(20))) == list(range(1, 21))


def test_turso_gets_a_transaction_as_one_request(turso: FakeTurso) -> None:
    store = TursoStore(turso.url, TOKEN)
    store.ask()
    before = turso.requests
    store.transact((_ADD, ("a", NOW)), (_ADD, ("a", NOW)))
    assert turso.requests == before + 1
    for refused in ("BEGIN", "COMMIT", "INSERT"):
        turso.refuse = refused
        with pytest.raises(StoreDown, match="SQL_PLANTED"):
            store.transact((_ADD, ("a", NOW)), (_ADD, ("a", NOW)))
    turso.refuse = ""
    assert store.ask((_COUNT, ("a",))) == [[(2,)]]
    assert turso.left_open == 0


@pytest.mark.parametrize(
    "result",
    [None, {}, {"step_results": [], "step_errors": []},
     {"step_results": [None] * 4, "step_errors": [None] * 4}],
)  # fmt: skip
def test_turso_answers_nonsense_to_a_transaction(turso: FakeTurso, result: object) -> None:
    store = TursoStore(turso.url, TOKEN)
    store.ask()
    batch = {"type": "ok", "response": {"type": "batch", "result": result}}
    turso.raw = json.dumps({"results": [batch, {"type": "ok"}]}).encode()
    with pytest.raises(StoreDown):
        store.transact((_ADD, ("a", NOW)))


def test_data_outlives_a_process(tmp_path: Path) -> None:
    path = str(tmp_path / "counters.db")
    first = SqliteStore(path)
    first.take([Rule("a", 1, 60)], NOW)
    first.close()
    assert not SqliteStore(path).take([Rule("a", 1, 60)], NOW).granted


def test_an_unusable_file_is_store_down(tmp_path: Path) -> None:
    with pytest.raises(StoreDown):
        SqliteStore(str(tmp_path / "no" / "such" / "folder.db")).sweep(NOW, 60)
    (tmp_path / "broken.db").write_bytes(b"this is not a database" * 100)
    with pytest.raises(StoreDown):
        SqliteStore(str(tmp_path / "broken.db")).sweep(NOW, 60)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"<html>gateway</html>",
        b"[]",
        b"null",
        b'{"results": []}',
        b'{"results": null}',
        b'{"results": [{"type": "ok"}, {"type": "ok"}]}',
        b"x" * (1024 * 1024 + 1),
    ],
)
def test_turso_answers_nonsense(turso: FakeTurso, raw: bytes) -> None:
    turso.raw = raw
    with pytest.raises(StoreDown):
        TursoStore(turso.url, TOKEN).take([Rule("a", 1, 60)], NOW)


@pytest.mark.parametrize("status", [302, 400, 401, 403, 404, 429, 500, 503])
def test_turso_answers_with_an_error_status(turso: FakeTurso, status: int) -> None:
    turso.status = status
    with pytest.raises(StoreDown, match=str(status)):
        TursoStore(turso.url, TOKEN).take([Rule("a", 1, 60)], NOW)
    assert turso.requests == 1  # nothing is tried twice


def test_turso_refuses_a_statement(turso: FakeTurso) -> None:
    """Over the monthly allowance it blocks statements one by one, inside a good answer."""
    store = TursoStore(turso.url, TOKEN)
    store.take([Rule("a", 9, 60)], NOW)
    turso.database.execute("PRAGMA query_only = 1")
    with pytest.raises(StoreDown, match="SQLITE_UNKNOWN"):
        store.take([Rule("a", 9, 60)], NOW)
    turso.database.execute("PRAGMA query_only = 0")
    assert store.take([Rule("a", 9, 60)], NOW).usage[0].used == 2


def test_turso_is_slow_or_gone(turso: FakeTurso) -> None:
    turso.pause = 0.5
    with pytest.raises(StoreDown, match="Timeout"):
        TursoStore(turso.url, TOKEN, timeout=0.1).sweep(NOW, 60)
    with pytest.raises(StoreDown, match="Refused"):
        TursoStore("http://127.0.0.1:1", TOKEN).sweep(NOW, 60)


def test_a_fault_never_quotes_the_token(turso: FakeTurso) -> None:
    for token in ("wrong-secret", "wrong-secret\r\nX: y"):
        with pytest.raises(StoreDown) as caught:
            TursoStore(turso.url, token).sweep(NOW, 60)
        assert "wrong-secret" not in str(caught.value)
        assert caught.value.__suppress_context__ or caught.value.__cause__ is None
