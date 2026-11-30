import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ["HARPIA_API_KEY"] = "test-api-key"

import database  # noqa: E402
import main  # noqa: E402
import models  # noqa: E402

SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


main.app.dependency_overrides[database.get_db] = override_get_db
client = TestClient(main.app)
AUTH = {"X-API-Key": "test-api-key"}


@pytest.fixture(autouse=True)
def clean_database():
    database.Base.metadata.drop_all(bind=engine)
    database.Base.metadata.create_all(bind=engine)
    main.worker_commands.consume_all()
    main.worker_context_requests.clear()
    yield


def heartbeat_payload(**overrides):
    payload = {
        "status": "connected",
        "version": "0.2.0",
        "instance_id": "worker-instance-1",
        "analyzed_messages": 0,
        "watchlist_size": 0,
        "monitored_groups_count": 0,
    }
    payload.update(overrides)
    return payload


def alert_payload(**overrides):
    payload = {
        "target_value": "ceo@empresa.com",
        "target_type": "email",
        "telegram_group_id": "123456",
        "telegram_group_name": "Grupo Teste",
        "telegram_message_id": "42",
        "message_text": "Vazamento do ceo@empresa.com em grupo",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    payload.update(overrides)
    return payload


def test_health_is_public_and_reports_only_real_dependencies():
    response = client.get("/system/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "DEGRADED"
    assert data["components"]["database"]["status"] == "UP"
    assert "redis" not in data["components"]
    assert "opensearch" not in data["components"]


def test_alembic_migration_upgrades_existing_retention_table(monkeypatch):
    migration_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(database, "engine", migration_engine)
    with migration_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE retention_settings ("
            "id INTEGER PRIMARY KEY, retention_days INTEGER NOT NULL, "
            "updated_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO retention_settings (id, retention_days, updated_at) "
            "VALUES (1, 45, '2026-01-01T00:00:00')"
        )
        connection.exec_driver_sql(
            "CREATE TABLE monitored_groups ("
            "id INTEGER PRIMARY KEY, telegram_chat_id VARCHAR, name VARCHAR)"
        )
        connection.exec_driver_sql(
            "INSERT INTO monitored_groups (id, telegram_chat_id, name) "
            "VALUES (1, NULL, '@legacy')"
        )
        connection.exec_driver_sql(
            "CREATE TABLE watchlist (id INTEGER PRIMARY KEY, target_type VARCHAR, "
            "value VARCHAR, is_active BOOLEAN, added_at DATETIME)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE alerts (id VARCHAR PRIMARY KEY, received_at DATETIME)"
        )

    main.run_database_migrations()

    with migration_engine.connect() as connection:
        columns = {
            column["name"]
            for column in inspect(connection).get_columns("retention_settings")
        }
        assert "enabled" in columns
        assert connection.exec_driver_sql(
            "SELECT retention_days, enabled FROM retention_settings WHERE id = 1"
        ).one() == (45, 1)
        assert connection.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar_one() == "0002_indexes_source_identity"
        group_columns = {
            column["name"] for column in inspect(connection).get_columns("monitored_groups")
        }
        assert "resolved_chat_id" in group_columns
        assert "source_token" in group_columns
        for table, expected in (
            ("watchlist", "uq_watchlist_value_lower"),
            ("monitored_groups", "uq_monitored_groups_normalized_name"),
            ("alerts", "ix_alerts_received_at"),
        ):
            indexes = connection.exec_driver_sql(f"PRAGMA index_list({table})").all()
            assert expected in [row[1] for row in indexes]
    migration_engine.dispose()


def test_migration_does_not_log_duplicate_target_values(monkeypatch):
    migration_engine = create_engine("sqlite:///:memory:", poolclass=StaticPool)
    monkeypatch.setattr(database, "engine", migration_engine)
    with migration_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE watchlist (id INTEGER PRIMARY KEY, target_type VARCHAR, value VARCHAR)"
        )
        connection.exec_driver_sql(
            "INSERT INTO watchlist (id, target_type, value) VALUES "
            "(1, 'email', 'Secret@Example.com'), (2, 'email', 'secret@example.com')"
        )
    with pytest.raises(RuntimeError) as exc:
        main.run_database_migrations()
    assert "secret@example.com" not in str(exc.value).lower()
    assert "1/2" in str(exc.value)
    migration_engine.dispose()


def test_legacy_migration_preserves_invalid_targets_but_excludes_them_from_snapshot(monkeypatch):
    migration_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(database, "engine", migration_engine)
    with migration_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE watchlist (id INTEGER PRIMARY KEY, target_type VARCHAR, "
            "value VARCHAR, is_active BOOLEAN, added_at DATETIME)"
        )
        connection.exec_driver_sql(
            "INSERT INTO watchlist (id, target_type, value, is_active, added_at) VALUES "
            "(1, 'domain', '.', 1, '2026-01-01'), "
            "(2, 'domain', '.com', 1, '2026-01-01'), "
            "(3, 'domain', 'example.com', 1, '2026-01-01'), "
            "(4, 'cpf', '123.456.789-01', 1, '2026-01-01'), "
            "(5, 'email', 'not-an-email', 1, '2026-01-01'), "
            "(6, 'domain', 'inactive.example', 0, '2026-01-01')"
        )

    main.run_database_migrations()

    legacy_session = sessionmaker(bind=migration_engine)
    with legacy_session() as db:
        assert db.query(models.Watchlist).count() == 6
        assert db.get(models.Watchlist, 1).value == "."
        assert db.get(models.Watchlist, 2).value == ".com"
        assert db.get(models.Watchlist, 5).value == "not-an-email"

    def get_legacy_db():
        with legacy_session() as db:
            yield db

    main.app.dependency_overrides[database.get_db] = get_legacy_db
    try:
        response = client.get("/internal/monitoring-config", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["watchlist"] == [
            {"value": "example.com", "target_type": "domain"},
            {"value": "12345678901", "target_type": "cpf"},
        ]
        listed = client.get("/watchlist/", headers=AUTH)
        assert listed.status_code == 200
        assert {item["value"] for item in listed.json()} >= {".", ".com", "not-an-email"}
    finally:
        main.app.dependency_overrides[database.get_db] = override_get_db
        migration_engine.dispose()


def test_watchlist_crud():
    created = client.post(
        "/watchlist/",
        json={"target_type": "email", "value": "ceo@empresa.com"},
        headers=AUTH,
    )
    assert created.status_code == 200
    item = created.json()
    assert item["value"] == "ceo@empresa.com"

    listed = client.get("/watchlist/", headers=AUTH)
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    deleted = client.delete(f"/watchlist/{item['id']}", headers=AUTH)
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}


def test_invalid_watchlist_target_is_rejected():
    response = client.post(
        "/watchlist/",
        json={"target_type": "email", "value": "not-an-email"},
        headers=AUTH,
    )
    assert response.status_code == 422


@pytest.mark.parametrize("value", [".", "..", ".com", "example..com", "-bad.com"])
def test_invalid_domains_are_rejected(value):
    response = client.post(
        "/watchlist/",
        json={"target_type": "domain", "value": value},
        headers=AUTH,
    )
    assert response.status_code == 422


def test_watchlist_cpf_is_stored_normalized_and_duplicates_are_case_insensitive():
    created = client.post(
        "/watchlist/",
        json={"target_type": "cpf", "value": "123.456.789-01"},
        headers=AUTH,
    )
    assert created.status_code == 200
    assert created.json()["value"] == "12345678901"

    duplicate = client.post(
        "/watchlist/",
        json={"target_type": "cpf", "value": "12345678901"},
        headers=AUTH,
    )
    assert duplicate.status_code == 400


@pytest.mark.parametrize("value", ["123.456789-01", "123/456/78901", "123..456789-01"])
def test_malformed_cpf_is_rejected_before_normalization(value):
    response = client.post(
        "/watchlist/",
        json={"target_type": "cpf", "value": value},
        headers=AUTH,
    )
    assert response.status_code == 422


def test_group_creation_rejects_normalized_duplicate():
    assert client.post(
        "/groups/", json={"name": "@Example"}, headers=AUTH
    ).status_code == 200
    duplicate = client.post(
        "/groups/", json={"name": "example"}, headers=AUTH
    )
    assert duplicate.status_code == 400


def test_groups_crud():
    created = client.post(
        "/groups/",
        json={"name": "@testgroup"},
        headers=AUTH,
    )
    assert created.status_code == 200
    group = created.json()

    listed = client.get("/groups/", headers=AUTH)
    assert listed.status_code == 200
    assert listed.json()[0]["name"] == "@testgroup"

    deleted = client.delete(f"/groups/{group['id']}", headers=AUTH)
    assert deleted.status_code == 200


def test_worker_command_poll_limit_preserves_unconsumed_commands():
    main.worker_commands.add("auth_code", code="11111")
    main.worker_commands.add("auth_code", code="22222")

    first = client.get(
        "/internal/worker/commands?limit=1", headers=AUTH
    ).json()["commands"]
    second = client.get(
        "/internal/worker/commands?limit=1", headers=AUTH
    ).json()["commands"]

    assert first == [{"type": "auth_code", "code": "11111"}]
    assert second == [{"type": "auth_code", "code": "22222"}]


def test_credentials_keep_secret_when_blank_and_mask_public_value():
    created = client.post(
        "/credentials/",
        json={
            "service": "telegram",
            "api_id": "12345",
            "api_hash": "real-secret",
            "phone": "+5511999999999",
        },
        headers=AUTH,
    )
    assert created.status_code == 200
    assert created.json()["api_hash"] == "********"

    updated = client.post(
        "/credentials/",
        json={
            "service": "telegram",
            "api_id": "12345",
            "api_hash": "",
            "phone": "+5511888888888",
        },
        headers=AUTH,
    )
    assert updated.status_code == 200
    assert updated.json()["api_hash"] == "********"

    internal = client.get("/internal/credentials/telegram", headers=AUTH)
    assert internal.status_code == 200
    assert internal.json()["api_hash"] == "real-secret"
    assert internal.json()["phone"] == "+5511888888888"


def test_internal_monitoring_config_snapshot():
    client.post(
        "/watchlist/",
        json={"target_type": "domain", "value": "empresa.com"},
        headers=AUTH,
    )
    client.post(
        "/groups/",
        json={"name": "@canal", "telegram_chat_id": "-100456"},
        headers=AUTH,
    )

    response = client.get("/internal/monitoring-config", headers=AUTH)
    assert response.status_code == 200
    data = response.json()
    assert data["watchlist"] == [
        {"value": "empresa.com", "target_type": "domain"}
    ]
    group = client.get("/groups/", headers=AUTH).json()[0]
    token = data["groups"][0]["source_token"]
    assert data["groups"] == [
        {
            "id": group["id"],
            "name": "@canal",
            "telegram_chat_id": "-100456",
            "source_token": token,
        }
    ]


def test_ready_source_health_persists_and_returns_resolved_chat_id():
    group = client.post(
        "/groups/",
        json={"name": "@resolved-channel"},
        headers=AUTH,
    ).json()
    token = client.get("/internal/monitoring-config", headers=AUTH).json()["groups"][0]["source_token"]
    response = client.post(
        "/internal/worker/sources/health",
        json={
            "instance_id": "worker-instance-1",
            "reports": [
                {
                    "group_id": group["id"],
                    "source_token": token,
                    "status": "ready",
                    "resolved_chat_id": "-100123456",
                }
            ],
        },
        headers=AUTH,
    )
    assert response.status_code == 200
    snapshot = client.get("/internal/monitoring-config", headers=AUTH).json()
    assert snapshot["groups"][0]["resolved_chat_id"] == "-100123456"


def test_old_source_report_is_ignored_when_sqlite_reuses_group_id():
    group = client.post("/groups/", json={"name": "@old"}, headers=AUTH).json()
    old_token = client.get("/internal/monitoring-config", headers=AUTH).json()["groups"][0]["source_token"]
    client.delete(f"/groups/{group['id']}", headers=AUTH)
    replacement = client.post("/groups/", json={"name": "@new"}, headers=AUTH).json()
    assert replacement["id"] == group["id"]
    client.post(
        "/internal/worker/sources/health",
        json={"instance_id": "old", "reports": [{
            "group_id": group["id"], "source_token": old_token,
            "status": "ready", "resolved_chat_id": "-100123",
        }]},
        headers=AUTH,
    )
    snapshot = client.get("/internal/monitoring-config", headers=AUTH).json()
    assert snapshot["groups"][0]["source_token"] != old_token
    assert "resolved_chat_id" not in snapshot["groups"][0]


def test_source_health_reports_only_configured_groups_and_exposes_current_details():
    group = client.post(
        "/groups/",
        json={"name": "@canal", "telegram_chat_id": "-100123"},
        headers=AUTH,
    ).json()
    token = client.get("/internal/monitoring-config", headers=AUTH).json()["groups"][0]["source_token"]
    other_group = client.post(
        "/groups/",
        json={"name": "@outro"},
        headers=AUTH,
    ).json()

    report = {
        "instance_id": "worker-instance-1",
        "reports": [
            {
                "group_id": group["id"],
                "source_token": token,
                "status": "access_error",
                "detail_code": "channel_private",
            },
            {
                "group_id": other_group["id"] + 1000,
                "status": "ready",
                "detail_code": "ignored_unconfigured_group",
            },
        ],
    }
    assert client.post(
        "/internal/worker/sources/health",
        json=report,
    ).status_code == 401

    accepted = client.post(
        "/internal/worker/sources/health",
        json=report,
        headers=AUTH,
    )
    assert accepted.status_code == 200
    assert accepted.json() == {"ok": True}

    # Without a current heartbeat, reports are kept but never presented as live.
    sources = client.get("/groups/status", headers=AUTH).json()["sources"]
    assert [source["status"] for source in sources] == ["unknown", "unknown"]
    assert sources[0]["last_reported_at"] is not None
    assert "detail_code" not in sources[0]

    client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(instance_id="worker-instance-1"),
        headers=AUTH,
    )
    sources = client.get("/groups/status", headers=AUTH).json()["sources"]
    assert sources[0]["status"] == "access_error"
    assert sources[0]["detail_code"] == "channel_private"
    assert sources[0]["name"] == "@canal"
    assert sources[0]["telegram_chat_id"] == "-100123"
    assert sources[1]["status"] == "unknown"
    assert sources[1]["last_reported_at"] is None


def test_source_status_is_unknown_when_worker_is_stale_or_report_is_from_old_instance():
    group = client.post(
        "/groups/",
        json={"name": "@canal"},
        headers=AUTH,
    ).json()
    token = client.get("/internal/monitoring-config", headers=AUTH).json()["groups"][0]["source_token"]
    client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(instance_id="worker-instance-1"),
        headers=AUTH,
    )
    client.post(
        "/internal/worker/sources/health",
        json={
            "instance_id": "worker-instance-1",
            "reports": [{"group_id": group["id"], "source_token": token, "status": "ready"}],
        },
        headers=AUTH,
    )
    assert client.get("/groups/status", headers=AUTH).json()["sources"][0][
        "status"
    ] == "ready"

    client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(instance_id="worker-instance-2"),
        headers=AUTH,
    )
    assert client.get("/groups/status", headers=AUTH).json()["sources"][0][
        "status"
    ] == "unknown"

    db = TestingSessionLocal()
    try:
        state = db.get(models.WorkerState, 1)
        state.last_heartbeat = datetime.now(timezone.utc) - timedelta(
            seconds=main.WORKER_STALE_AFTER_SECONDS + 1
        )
        db.commit()
    finally:
        db.close()

    source = client.get("/groups/status", headers=AUTH).json()["sources"][0]
    assert source["status"] == "unknown"
    assert source["last_reported_at"] is not None


def test_source_health_rejects_invalid_status_and_groups_status_requires_auth():
    assert client.get("/groups/status").status_code == 401
    assert client.post(
        "/internal/worker/sources/health",
        json={
            "instance_id": "worker-instance-1",
            "reports": [{"group_id": 1, "status": "monitoring"}],
        },
        headers=AUTH,
    ).status_code == 422


def test_heartbeat_accumulates_stats_across_worker_instances():
    first = client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(analyzed_messages=5),
        headers=AUTH,
    )
    assert first.status_code == 200
    assert first.json()["analyzed_messages"] == 5

    repeated = client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(analyzed_messages=8),
        headers=AUTH,
    )
    assert repeated.json()["analyzed_messages"] == 8

    restarted = client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(
            instance_id="worker-instance-2",
            analyzed_messages=2,
        ),
        headers=AUTH,
    )
    assert restarted.json()["analyzed_messages"] == 10

    status = client.get("/system/status", headers=AUTH)
    assert status.status_code == 200
    data = status.json()
    assert data["telegram"]["status"] == "online"
    assert data["worker"]["status"] == "online"
    assert data["stats"]["analyzed_messages"] == 10


def test_worker_can_be_reported_as_disconnected_after_stale_heartbeat():
    # No heartbeat in this test database.
    response = client.get("/internal/worker/status", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["connected"] is False

    status = client.get("/system/status", headers=AUTH)
    assert status.json()["telegram"]["status"] == "offline"

    client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(),
        headers=AUTH,
    )
    db = TestingSessionLocal()
    try:
        state = db.get(models.WorkerState, 1)
        state.last_heartbeat = datetime.now(timezone.utc) - timedelta(
            seconds=main.WORKER_STALE_AFTER_SECONDS + 1
        )
        db.commit()
    finally:
        db.close()

    status = client.get("/system/status", headers=AUTH)
    assert status.json()["telegram"]["status"] == "offline"
    assert status.json()["worker"]["status"] == "offline"
    assert client.get("/internal/worker/status", headers=AUTH).json()["connected"] is False


def test_alert_ingestion_is_idempotent_and_filterable():
    created = client.post(
        "/internal/alerts",
        json=alert_payload(),
        headers=AUTH,
    )
    assert created.status_code == 201
    assert created.json()["status"] == "created"

    duplicate = client.post(
        "/internal/alerts",
        json=alert_payload(message_text="Retry do worker"),
        headers=AUTH,
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate"

    history = client.get("/feed/history", headers=AUTH)
    assert history.status_code == 200
    alerts = history.json()
    assert len(alerts) == 1
    assert alerts[0]["telegram_message_id"] == "42"

    by_text = client.get("/feed/history", params={"q": "vazamento"}, headers=AUTH)
    assert len(by_text.json()) == 1

    by_type = client.get(
        "/feed/history", params={"target_type": "email"}, headers=AUTH
    )
    assert len(by_type.json()) == 1

    by_group = client.get(
        "/feed/history", params={"group": "Grupo Teste"}, headers=AUTH
    )
    assert len(by_group.json()) == 1

    other_type = client.get(
        "/feed/history", params={"target_type": "cpf"}, headers=AUTH
    )
    assert other_type.json() == []


def test_context_lookup_is_correlated_transient_and_uses_saved_alert_identity(
    monkeypatch,
):
    alert_ids = []
    for message_id in ("42", "43"):
        created = client.post(
            "/internal/alerts",
            json=alert_payload(
                telegram_group_id="-100123",
                telegram_message_id=message_id,
            ),
            headers=AUTH,
        )
        alert_ids.append(created.json()["alert"]["id"])

    client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(),
        headers=AUTH,
    )

    monkeypatch.setattr(main, "WORKER_CONTEXT_TIMEOUT_SECONDS", 5)
    requests = []
    responses = []
    with ThreadPoolExecutor(max_workers=1) as executor:
        request_client = TestClient(main.app)
        for alert_id in alert_ids:
            future = executor.submit(
                request_client.post,
                f"/feed/{alert_id}/context",
                # Browser-supplied identifiers are ignored; the alert row is
                # the sole source of the worker's chat/message pair.
                json={"chat_id": "-100999", "message_id": "999"},
                headers=AUTH,
            )

            polled_requests = []
            deadline = time.monotonic() + 3
            while not polled_requests and time.monotonic() < deadline:
                polled = client.get(
                    "/internal/worker/context-requests?limit=8",
                    headers=AUTH,
                )
                assert polled.status_code == 200
                polled_requests.extend(polled.json()["requests"])
                if not polled_requests:
                    time.sleep(0.01)

            assert len(polled_requests) == 1
            request = polled_requests[0]
            requests.append(request)
            assert request["chat_id"] == "-100123"

            result = client.post(
                "/internal/worker/context-results",
                json={
                    "request_id": request["request_id"],
                    "status": "found",
                    "message_text": f"Contexto privado de {request['message_id']}",
                    "message_id": str(int(request["message_id"]) - 1),
                    "date": datetime.now(timezone.utc).isoformat(),
                    "link": (
                        "https://t.me/canal_publico/"
                        f"{int(request['message_id']) - 1}"
                    ),
                },
                headers=AUTH,
            )
            assert result.status_code == 200
            assert result.json() == {"accepted": True}

            response = future.result(timeout=2)
            assert response.status_code == 200
            responses.append(response.json())

    by_message_id = {request["message_id"]: request for request in requests}
    assert by_message_id["42"]["chat_id"] == "-100123"
    assert by_message_id["43"]["chat_id"] == "-100123"

    contexts = {response["message_text"]: response for response in responses}
    assert contexts["Contexto privado de 42"]["message_id"] == "41"
    assert contexts["Contexto privado de 43"]["message_id"] == "42"
    assert contexts["Contexto privado de 42"]["link"] == (
        "https://t.me/canal_publico/41"
    )
    assert contexts["Contexto privado de 43"]["link"] == (
        "https://t.me/canal_publico/42"
    )

    late = client.post(
        "/internal/worker/context-results",
        json={
            "request_id": requests[0]["request_id"],
            "status": "found",
            "message_text": "resposta atrasada",
        },
        headers=AUTH,
    )
    assert late.json() == {"accepted": False}


def test_context_lookup_reports_offline_missing_and_rejects_internal_access():
    alert_id = client.post(
        "/internal/alerts",
        json=alert_payload(),
        headers=AUTH,
    ).json()["alert"]["id"]

    assert client.post(f"/feed/{alert_id}/context", headers=AUTH).json() == {
        "status": "worker_offline"
    }
    assert client.post(f"/feed/{uuid.uuid4()}/context", headers=AUTH).status_code == 404
    assert client.post("/feed/not-a-uuid/context", headers=AUTH).status_code == 422
    assert client.post(f"/feed/{alert_id}/context").status_code == 401
    assert client.get("/internal/worker/context-requests").status_code == 401
    assert client.post(
        "/internal/worker/context-results",
        json={
            "request_id": str(uuid.uuid4()),
            "status": "found",
            "message_text": "sem correlação",
        },
        headers=AUTH,
    ).json() == {"accepted": False}


def test_context_lookup_drops_untrusted_or_non_telegram_links():
    assert main._safe_telegram_message_link(
        "javascript:alert(1)",
        "42",
    ) is None
    assert main._safe_telegram_message_link(
        "https://t.me.evil.example/canal/42",
        "42",
    ) is None
    assert main._safe_telegram_message_link(
        "https://t.me/canal_publico/43",
        "42",
    ) is None
    assert main._safe_telegram_message_link(
        "https://t.me/canal_publico/42",
        "42",
    ) == "https://t.me/canal_publico/42"


def test_context_lookup_times_out_without_leaving_a_pending_request(monkeypatch):
    alert_id = client.post(
        "/internal/alerts",
        json=alert_payload(),
        headers=AUTH,
    ).json()["alert"]["id"]
    client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(),
        headers=AUTH,
    )
    monkeypatch.setattr(main, "WORKER_CONTEXT_TIMEOUT_SECONDS", 0.01)

    response = client.post(f"/feed/{alert_id}/context", headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {"status": "unavailable"}
    assert main.worker_context_requests.consume(8) == []


def test_context_request_queue_is_bounded_and_ignores_late_results():
    queue = main.WorkerContextRequestQueue(max_pending=1, ttl_seconds=30)
    request_id, future = queue.add("-100123", "42")

    assert queue.add("-100123", "43") is None
    assert queue.consume(1) == [
        {
            "request_id": request_id,
            "chat_id": "-100123",
            "message_id": "42",
        }
    ]

    result = main.schemas.WorkerContextResult(
        request_id=request_id,
        status="found",
        message_text="transient",
    )
    assert queue.complete(result) is True
    assert future.result().message_text == "transient"
    queue.discard(request_id)
    assert queue.complete(result) is False


def test_context_request_queue_correlates_results_completed_out_of_order():
    queue = main.WorkerContextRequestQueue(max_pending=2, ttl_seconds=30)
    request_id_42, future_42 = queue.add("-100123", "42")
    request_id_43, future_43 = queue.add("-100123", "43")

    requests = queue.consume(2)
    assert requests == [
        {
            "request_id": request_id_42,
            "chat_id": "-100123",
            "message_id": "42",
        },
        {
            "request_id": request_id_43,
            "chat_id": "-100123",
            "message_id": "43",
        },
    ]

    result_43 = main.schemas.WorkerContextResult(
        request_id=request_id_43,
        status="found",
        message_text="Contexto privado de 43",
    )
    result_42 = main.schemas.WorkerContextResult(
        request_id=request_id_42,
        status="found",
        message_text="Contexto privado de 42",
    )
    assert queue.complete(result_43) is True
    assert queue.complete(result_42) is True

    assert future_42.result().message_text == "Contexto privado de 42"
    assert future_43.result().message_text == "Contexto privado de 43"


def test_retention_settings_default_persist_and_validate():
    default = client.get("/settings/retention", headers=AUTH)
    assert default.status_code == 200
    assert default.json() == {"enabled": False, "retention_days": 30}

    updated = client.post(
        "/settings/retention",
        json={"retention_days": 45},
        headers=AUTH,
    )
    assert updated.status_code == 200
    assert updated.json() == {
        "enabled": True,
        "retention_days": 45,
        "deleted_alerts": 0,
    }
    assert client.get("/settings/retention", headers=AUTH).json() == {
        "enabled": True,
        "retention_days": 45,
    }

    assert client.post(
        "/settings/retention",
        json={"retention_days": 0},
        headers=AUTH,
    ).status_code == 422
    assert client.post(
        "/settings/retention",
        json={"retention_days": 3651},
        headers=AUTH,
    ).status_code == 422

    old_received = datetime.now(timezone.utc) - timedelta(days=100)
    db = TestingSessionLocal()
    try:
        db.add(
            models.Alert(
                id="retention-disabled-alert",
                target_value="ceo@empresa.com",
                target_type="email",
                telegram_group_id="123",
                telegram_group_name="Grupo",
                telegram_message_id="retention-disabled-message",
                message_text="Alerta mantido ao desativar retenção",
                timestamp=old_received,
                received_at=old_received,
            )
        )
        db.commit()
    finally:
        db.close()

    disabled = client.post(
        "/settings/retention",
        json={"enabled": False, "retention_days": 45},
        headers=AUTH,
    )
    assert disabled.status_code == 200
    assert disabled.json() == {
        "enabled": False,
        "retention_days": 45,
        "deleted_alerts": 0,
    }
    assert client.get("/settings/retention", headers=AUTH).json() == {
        "enabled": False,
        "retention_days": 45,
    }
    assert "retention-disabled-alert" in [
        item["id"] for item in client.get("/feed/history", headers=AUTH).json()
    ]
    db = TestingSessionLocal()
    try:
        saved = db.get(models.RetentionSettings, 1)
        assert saved is not None
        assert saved.enabled is False
        assert saved.retention_days == 45
    finally:
        db.close()

    reenabled = client.post(
        "/settings/retention",
        json={"enabled": True, "retention_days": 45},
        headers=AUTH,
    )
    assert reenabled.status_code == 200
    assert reenabled.json()["deleted_alerts"] == 1


def test_unconfigured_retention_keeps_old_alerts_visible_and_cleanup_is_noop(
    monkeypatch,
):
    old_received = datetime.now(timezone.utc) - timedelta(days=100)
    db = TestingSessionLocal()
    try:
        db.add(
            models.Alert(
                id="legacy-alert",
                target_value="ceo@empresa.com",
                target_type="email",
                telegram_group_id="123",
                telegram_group_name="Grupo",
                telegram_message_id="legacy-message",
                message_text="Alerta histórico",
                timestamp=old_received,
                received_at=old_received,
            )
        )
        db.commit()
    finally:
        db.close()

    assert client.get("/settings/retention", headers=AUTH).json() == {
        "enabled": False,
        "retention_days": 30,
    }
    assert [item["id"] for item in client.get(
        "/feed/history", headers=AUTH
    ).json()] == ["legacy-alert"]
    assert client.get("/system/status", headers=AUTH).json()["stats"]["alerts"] == 1

    monkeypatch.setattr(main.database, "SessionLocal", TestingSessionLocal)
    assert main.run_retention_cleanup() == 0

    db = TestingSessionLocal()
    try:
        assert db.query(models.Alert).filter_by(id="legacy-alert").count() == 1
        assert db.get(models.RetentionSettings, 1) is None
    finally:
        db.close()


def test_reducing_retention_prunes_by_received_at_and_emits_feed_reset():
    now = datetime.now(timezone.utc)
    db = TestingSessionLocal()
    try:
        db.add_all(
            [
                models.Alert(
                    id="expired",
                    target_value="ceo@empresa.com",
                    target_type="email",
                    telegram_group_id="123",
                    telegram_group_name="Grupo",
                    telegram_message_id="old-received",
                    message_text="Alerta recebido há seis dias",
                    # Message timestamp must not determine retention.
                    timestamp=now,
                    received_at=now - timedelta(days=6),
                ),
                models.Alert(
                    id="retained",
                    target_value="ceo@empresa.com",
                    target_type="email",
                    telegram_group_id="123",
                    telegram_group_name="Grupo",
                    telegram_message_id="old-message",
                    message_text="Mensagem antiga recebida ontem",
                    timestamp=now - timedelta(days=100),
                    received_at=now - timedelta(days=1),
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    queue = main.event_broker.subscribe()
    try:
        response = client.post(
            "/settings/retention",
            json={"retention_days": 5},
            headers=AUTH,
        )
        assert response.status_code == 200
        assert response.json() == {
            "enabled": True,
            "retention_days": 5,
            "deleted_alerts": 1,
        }

        event_name, payload = queue.get_nowait()
        assert event_name == "feed-reset"
        assert json.loads(payload) == {"retention_days": 5, "deleted_alerts": 1}
    finally:
        main.event_broker.unsubscribe(queue)

    history = client.get("/feed/history", headers=AUTH)
    assert history.status_code == 200
    assert [item["id"] for item in history.json()] == ["retained"]


def test_increasing_retention_does_not_purge_expired_alerts_on_save():
    configured = client.post(
        "/settings/retention",
        json={"retention_days": 5},
        headers=AUTH,
    )
    assert configured.status_code == 200

    received_at = datetime.now(timezone.utc) - timedelta(days=20)
    db = TestingSessionLocal()
    try:
        db.add(
            models.Alert(
                id="outside-new-limit",
                target_value="ceo@empresa.com",
                target_type="email",
                telegram_group_id="123",
                telegram_group_name="Grupo",
                telegram_message_id="outside-new-limit-message",
                message_text="Alerta fora do novo prazo",
                timestamp=received_at,
                received_at=received_at,
            )
        )
        db.commit()
    finally:
        db.close()

    increased = client.post(
        "/settings/retention",
        json={"retention_days": 10},
        headers=AUTH,
    )
    assert increased.status_code == 200
    assert increased.json() == {
        "enabled": True,
        "retention_days": 10,
        "deleted_alerts": 0,
    }

    db = TestingSessionLocal()
    try:
        assert db.query(models.Alert).filter_by(id="outside-new-limit").count() == 1
    finally:
        db.close()


def test_feed_is_ordered_by_event_timestamp():
    older = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).isoformat()
    newer = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc).isoformat()

    client.post(
        "/internal/alerts",
        json=alert_payload(
            telegram_message_id="1",
            timestamp=older,
            message_text="alerta antigo",
        ),
        headers=AUTH,
    )
    client.post(
        "/internal/alerts",
        json=alert_payload(
            telegram_message_id="2",
            timestamp=newer,
            message_text="alerta novo",
        ),
        headers=AUTH,
    )

    response = client.get("/feed/history", headers=AUTH)
    assert [item["telegram_message_id"] for item in response.json()] == ["2", "1"]


def test_telegram_commands_are_transient_and_consumed_once():
    response = client.post(
        "/telegram/auth-code",
        json={"code": "12345"},
        headers=AUTH,
    )
    assert response.status_code == 200

    first = client.get("/internal/worker/commands", headers=AUTH)
    assert first.json()["commands"] == [{"type": "auth_code", "code": "12345"}]

    second = client.get("/internal/worker/commands", headers=AUTH)
    assert second.json()["commands"] == []


def test_new_session_requires_connected_worker_and_enqueues_reset():
    rejected = client.post("/telegram/new-session", headers=AUTH)
    assert rejected.status_code == 409

    client.post(
        "/internal/worker/heartbeat",
        json=heartbeat_payload(),
        headers=AUTH,
    )
    accepted = client.post("/telegram/new-session", headers=AUTH)
    assert accepted.status_code == 200

    commands = client.get("/internal/worker/commands", headers=AUTH)
    assert {"type": "reset_session"} in commands.json()["commands"]


def test_internal_endpoints_require_api_key():
    assert client.get("/internal/worker/status").status_code == 401
    assert client.get("/system/status").status_code == 401
    assert client.get("/settings/retention").status_code == 401
    assert client.get("/system/health").status_code == 200


def test_event_broker_serializes_sse_payloads():
    async def scenario():
        queue = main.event_broker.subscribe()
        try:
            main.event_broker.publish({"analyzed_messages": 7})
            return await asyncio.wait_for(queue.get(), timeout=1)
        finally:
            main.event_broker.unsubscribe(queue)

    message = asyncio.run(scenario())
    assert json.loads(message) == {"analyzed_messages": 7}
