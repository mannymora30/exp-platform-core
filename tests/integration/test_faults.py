"""Cut the database connection at chosen moments and check what survives."""

import socket
from collections.abc import Callable, Iterator
from contextlib import suppress
from threading import Thread
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_events import BUY, EXP, PATH, buy, item, start

from exp_platform.config import database
from exp_platform.db.keys import inventory, revoke
from exp_platform.main import create_app


class Proxy:
    """A TCP proxy that forwards to PostgreSQL until a rule says otherwise.

    ``cut`` drops the connection instead of delivering the message.
    ``swallow`` delivers it, waits for the answer, and drops the connection
    without passing the answer on. That is a commit nobody hears about.
    """

    def __init__(self, target: tuple[str, int]) -> None:
        self.target = target
        self.up = True
        self.trigger: tuple[bytes, str] | None = None
        self.fired = 0
        self.pairs: list[tuple[socket.socket, socket.socket]] = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                app, _ = self.listener.accept()
            except OSError:
                return
            if not self.up:
                app.close()
                continue
            server = socket.create_connection(self.target)
            self.pairs.append((app, server))
            muted: list[bool] = []
            Thread(target=self._send, args=(app, server, muted), daemon=True).start()
            Thread(target=self._reply, args=(app, server, muted), daemon=True).start()

    @staticmethod
    def _close(*sockets: socket.socket) -> None:
        for each in sockets:
            with suppress(OSError):
                each.shutdown(socket.SHUT_RDWR)
            each.close()

    def _send(
        self, app: socket.socket, server: socket.socket, muted: list[bool]
    ) -> None:
        try:
            while data := app.recv(65536):
                if self.trigger and self.trigger[0] in data:
                    action = self.trigger[1]
                    self.trigger = None
                    self.fired += 1
                    if action == "cut":
                        break
                    muted.append(True)
                server.sendall(data)
        except OSError:
            pass
        if not muted:
            self._close(app, server)

    def _reply(
        self, app: socket.socket, server: socket.socket, muted: list[bool]
    ) -> None:
        try:
            while data := server.recv(65536):
                if muted:
                    break
                app.sendall(data)
        except OSError:
            pass
        self._close(app, server)

    def stop(self) -> None:
        self.up = False
        for pair in self.pairs:
            self._close(*pair)
        self.pairs.clear()


@pytest.fixture
def proxy(db: Engine) -> Iterator[Proxy]:
    made = Proxy((db.url.host or "127.0.0.1", db.url.port or 5432))
    yield made
    made.stop()
    made.listener.close()


@pytest.fixture
def service(
    client: TestClient,
    db: Engine,
    ingest: dict[str, str],
    proxy: Proxy,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """The real application and its real settings, reaching PostgreSQL by proxy."""
    start(client)
    url = db.url.set(host="127.0.0.1", port=proxy.port)
    monkeypatch.setenv("EXP_DATABASE_URL", url.render_as_string(hide_password=False))
    engine = database()
    with TestClient(create_app(engine), headers=ingest) as api:
        yield api
    engine.dispose()


def stored(db: Engine, table: str = "exposures") -> set[str]:
    with db.connect() as conn:
        query = f"SELECT event_id::text FROM {table}"
        return set(conn.exec_driver_sql(query).scalars())


def unavailable(reply: Any) -> None:
    assert reply.status_code == 503
    assert reply.json()["type"] == "urn:exp-platform:storage-unavailable"


@pytest.mark.parametrize(("path", "make"), [(EXP, item), (BUY, buy)])
@pytest.mark.parametrize(
    ("moment", "action", "committed"),
    [
        (b"INSERT INTO", "cut", False),
        # With its final zero byte, or BEGIN ... READ COMMITTED would match.
        (b"COMMIT\0", "cut", False),
        (b"COMMIT\0", "swallow", True),
    ],
)
def test_a_retry_is_safe_wherever_the_connection_dies(
    service: TestClient,
    proxy: Proxy,
    db: Engine,
    path: str,
    make: Callable[[], dict[str, Any]],
    moment: bytes,
    action: str,
    committed: bool,
) -> None:
    table = "exposures" if path == EXP else "conversions"
    batch = {"items": [make() for _ in range(40)]}
    ids = {row["event_id"] for row in batch["items"]}
    proxy.trigger = (moment, action)
    # The caller cannot tell these three cases apart, and does not need to.
    unavailable(service.post(path, json=batch))
    assert proxy.fired == 1
    assert stored(db, table) == (ids if committed else set())
    reply = service.post(path, json=batch).json()
    assert reply["duplicate" if committed else "accepted"] == 40
    assert stored(db, table) == ids


def test_outage_and_recovery(
    service: TestClient, proxy: Proxy, db: Engine, admin: dict[str, str]
) -> None:
    body = {"items": [item()]}
    assign = {"unit_id": "visitor-11", "experiments": ["ranking-v1"]}
    assert service.post(EXP, json=body).json()["accepted"] == 1
    assert service.get("/metrics", headers=admin).status_code == 200
    proxy.stop()
    for _ in range(12):
        unavailable(service.post(EXP, json={"items": [item()]}))
        unavailable(service.post("/v1/assignments", json=assign))
    assert service.get("/healthz").status_code == 200
    assert service.get("/readyz").status_code == 503
    # The key that scraped before the outage still does. Nothing else gets in.
    seen = service.get("/metrics", headers=admin)
    assert 'route="/readyz",status="5xx"' in seen.text
    unavailable(service.get("/metrics"))
    assert len(stored(db)) == 1
    proxy.up = True
    # No restart and no waiting: more failures than slots, and none leaked.
    assert service.get("/readyz").status_code == 200
    assert service.post(EXP, json=body).json()["duplicate"] == 1
    assert service.post(EXP, json={"items": [item()]}).json()["accepted"] == 1
    assert service.post("/v1/assignments", json=assign).status_code == 200
    with db.begin() as conn:
        conn.exec_driver_sql("UPDATE api_keys SET revoked_at = clock_timestamp()")
    assert service.get("/metrics", headers=admin).status_code == 401
    proxy.stop()
    unavailable(service.get("/metrics", headers=admin))


def test_lock_timeout_releases_everything(service: TestClient, db: Engine) -> None:
    body = {"items": [item()]}
    with db.begin() as conn:
        conn.exec_driver_sql("LOCK TABLE exposures IN ACCESS EXCLUSIVE MODE")
        unavailable(service.post(EXP, json=body))
    assert stored(db) == set()
    assert service.post(EXP, json=body).json()["accepted"] == 1


def test_permanent_errors_end_and_do_not_block_the_next_batch(
    service: TestClient,
) -> None:
    for _ in range(10):
        bad = service.post(EXP, json={"items": [item(experiment="absent"), None]})
        assert [e["reason"] for e in bad.json()["errors"]] == [
            "unknown_experiment",
            "invalid_item",
        ]
        assert service.post(EXP, json={"items": []}).status_code == 422
    assert service.post(EXP, json={"items": [item()]}).json()["accepted"] == 1


def test_revoking_a_key_never_splits_a_batch(
    service: TestClient, client: TestClient, db: Engine
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from exp_platform.db.keys import issue

    batch = {"items": [item() for _ in range(40)]}
    key = next(k["id"] for k in inventory(db) if k["scope"] == "ingest")
    waiting = (
        "SELECT count(*) FROM pg_locks WHERE NOT granted"
        " AND relation = 'exposures'::regclass"
    )
    with ThreadPoolExecutor(1) as pool:
        with db.begin() as conn:
            conn.exec_driver_sql("LOCK TABLE exposures IN ACCESS EXCLUSIVE MODE")
            job = pool.submit(service.post, EXP, json=batch)
            while not conn.exec_driver_sql(waiting).scalar_one():
                assert not job.done()
            assert revoke(db, UUID(key))
        # Already authenticated, so it finishes whole.
        assert job.result().json()["accepted"] == 40
    assert service.post(EXP, json=batch).status_code == 401
    fresh = {"Authorization": "Bearer " + issue(db, "ingest")[1]}
    assert service.post(EXP, json=batch, headers=fresh).json()["duplicate"] == 40
    assert len(stored(db)) == 40
    assert client.get(PATH).status_code == 200
