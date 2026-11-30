import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import main
import pytest


@pytest.fixture(autouse=True)
def isolate_alert_spool(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ALERT_SPOOL_PATH", tmp_path / "pending.jsonl")
    main.spooled_queued_keys.clear()
    yield


def reset_state():
    main.monitoring_sources.clear()
    main.monitored_source_chat_ids.clear()
    main.source_health_states.clear()
    main.watchlist.clear()
    main.monitored_groups.clear()
    main.recent_processed.clear()
    main.analyzed_messages = 0
    main.worker_status["analyzed_messages"] = 0
    main.source_config_generation = 0
    main.source_config_wakeup = asyncio.Event()
    main.monitoring_started_at = None
    main.source_health_retry_after = 0.0
    main.spooled_queued_keys.clear()
    main.ALERT_SPOOL_PATH.unlink(missing_ok=True)
    while not main.alert_queue.empty():
        main.alert_queue.get_nowait()
        main.alert_queue.task_done()


def test_apply_monitoring_config_replaces_snapshot():
    reset_state()

    changed = main.apply_monitoring_config(
        {
            "watchlist": [
                {"value": "Test@Example.com", "target_type": "email"},
                {"value": "empresa.com", "target_type": "domain"},
            ],
            "groups": [{"name": "@TestGroup"}, {"name": "1234567"}],
        }
    )

    assert changed is True
    assert main.watchlist["test@example.com"] == ("Test@Example.com", "email")
    assert "empresa.com" in main.watchlist
    assert main.monitored_groups == {"testgroup", "1234567"}

    unchanged = main.apply_monitoring_config(
        {
            "watchlist": [
                {"value": "Test@Example.com", "target_type": "email"},
                {"value": "empresa.com", "target_type": "domain"},
            ],
            "groups": [{"name": "@TestGroup"}, {"name": "1234567"}],
        }
    )
    assert unchanged is False

    replaced = main.apply_monitoring_config(
        {
            "watchlist": [{"value": "novo.com", "target_type": "domain"}],
            "groups": [{"name": "@Outro"}],
        }
    )
    assert replaced is True
    assert main.watchlist == {"novo.com": ("novo.com", "domain")}
    assert main.monitored_groups == {"outro"}


def test_apply_monitoring_config_ignores_empty_items():
    reset_state()

    main.apply_monitoring_config(
        {
            "watchlist": [{"value": "", "target_type": "email"}],
            "groups": [{"name": ""}],
        }
    )

    assert main.watchlist == {}
    assert main.monitored_groups == set()
    assert main.monitoring_sources == []


def test_cpf_matching_accepts_formatted_and_unformatted_target():
    assert main.target_matches("CPF 123.456.789-01", "12345678901", "cpf")
    assert main.target_matches("CPF 12345678901", "123.456.789-01", "cpf")
    assert not main.target_matches("CPF 123456789012", "12345678901", "cpf")
    assert not main.target_matches("123 456 789 01", "12345678901", "cpf")


def test_numeric_positive_source_name_is_not_resolved_as_telegram_user():
    assert main._source_candidates({"name": "1234567"}) == []
    assert main._source_candidates({"name": "-1001234567"}) == [-1001234567]
    assert main._source_candidates(
        {"name": "old-name", "resolved_chat_id": "-100987654"}
    ) == [-100987654]


def test_alert_spool_replays_pending_hit_and_removes_it_after_acceptance():
    payload = {
        "telegram_group_id": "-100123",
        "telegram_message_id": "42",
        "message_text": "matching alert text",
    }
    asyncio.run(main.queue_alert(payload))
    assert main.ALERT_SPOOL_PATH.exists()

    main.alert_queue.get_nowait()
    main.alert_queue.task_done()
    main.spooled_queued_keys.clear()
    asyncio.run(main._replay_spooled_alerts())
    assert main.alert_queue.get_nowait() == payload
    main.alert_queue.task_done()

    main._remove_spooled_alert(payload)
    assert not main.ALERT_SPOOL_PATH.exists()


@pytest.mark.parametrize("status", [401, 403, 404, 405, 429])
def test_alert_sender_retains_spool_on_retryable_errors(monkeypatch, status):
    reset_state()
    payload = {"telegram_group_id": "-100123", "telegram_message_id": "42"}

    async def scenario():
        await main.queue_alert(payload)
        attempted = asyncio.Event()

        async def fake_request(*args, **kwargs):
            attempted.set()
            return SimpleNamespace(status_code=status)

        monkeypatch.setattr(main, "api_request", fake_request)
        task = asyncio.create_task(main.alert_sender_loop())
        await asyncio.wait_for(attempted.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert main._read_spooled_alerts() == [payload]

    asyncio.run(scenario())


def test_truncated_utf8_record_does_not_block_replay_or_get_discarded():
    reset_state()
    first = {"telegram_group_id": "-1001", "telegram_message_id": "1"}
    second = {"telegram_group_id": "-1001", "telegram_message_id": "2"}
    corrupt = b'{"text":"\xc3'
    main.ALERT_SPOOL_PATH.write_bytes(
        (json.dumps(first) + "\n").encode() + corrupt
    )

    asyncio.run(main._replay_spooled_alerts())
    assert main.alert_queue.get_nowait() == first
    main.alert_queue.task_done()

    asyncio.run(main.queue_alert(second))
    assert main._read_spooled_alerts() == [first, second]
    main._remove_spooled_alert(first)
    assert corrupt + b"\n" in main.ALERT_SPOOL_PATH.read_bytes()
    assert main._read_spooled_alerts() == [second]
    main._remove_spooled_alert(second)
    assert main.ALERT_SPOOL_PATH.read_bytes() == corrupt + b"\n"
    reset_state()


def test_apply_monitoring_config_supports_source_fields_and_legacy_groups():
    reset_state()

    main.apply_monitoring_config(
        {
            "groups": [
                {"id": 12, "name": "@Channel", "telegram_chat_id": "-100123"},
                {"name": "legacy-channel"},
                {"id": 15},
            ]
        }
    )

    assert main.monitoring_sources == [
        {
            "key": "id:12",
            "id": 12,
            "name": "@Channel",
            "telegram_chat_id": "-100123",
        },
        {
            "key": "legacy:legacy-channel",
            "id": None,
            "name": "legacy-channel",
            "telegram_chat_id": None,
        },
        {
            "key": "id:15",
            "id": 15,
            "name": None,
            "telegram_chat_id": None,
        },
    ]
    assert main.monitored_groups == {"channel", "legacy-channel"}


def test_changing_source_identity_discards_previous_chat_mapping():
    reset_state()
    main.apply_monitoring_config(
        {"groups": [{"id": 6, "name": "same-name"}]}
    )
    old_source = main.monitoring_sources[0]
    main.monitored_source_chat_ids[-100606] = old_source
    main.source_health_states["id:6"] = {
        "key": "id:6",
        "id": 6,
        "name": "same-name",
        "telegram_chat_id": -100606,
        "status": "ready",
    }

    main.apply_monitoring_config(
        {
            "groups": [
                {
                    "id": 6,
                    "name": "same-name",
                    "telegram_chat_id": "-100607",
                }
            ]
        }
    )

    assert main.monitored_source_chat_ids == {}
    assert main.source_health_states == {}


def test_source_resolution_is_independent_and_uses_canonical_peer_ids(monkeypatch):
    reset_state()
    main.apply_monitoring_config(
        {
            "groups": [
                {"id": 1, "name": "available"},
                {"id": 2, "name": "private"},
            ]
        }
    )
    monkeypatch.setattr(main.utils, "get_peer_id", lambda entity: entity.peer_id)

    class FakeClient:
        async def get_entity(self, candidate):
            if candidate == "available":
                return SimpleNamespace(peer_id=-100111)
            raise type("ChannelPrivateError", (Exception,), {})()

        async def get_permissions(self, entity, user):
            return SimpleNamespace(can_read_messages=True)

    asyncio.run(main.reconcile_monitoring_sources(FakeClient()))

    assert set(main.monitored_source_chat_ids) == {-100111}
    assert main.source_health_states["id:1"]["status"] == "ready"
    assert main.source_health_states["id:1"]["resolved_chat_id"] == "-100111"
    assert main._source_health_payload()["reports"][0]["resolved_chat_id"] == "-100111"
    assert main.source_health_states["id:2"]["status"] == "access_error"


def test_configured_chat_id_is_authoritative_and_does_not_fall_back_to_name(
    monkeypatch,
):
    reset_state()
    main.apply_monitoring_config(
        {
            "groups": [
                {
                    "id": 4,
                    "name": "different-channel",
                    "telegram_chat_id": "-100404",
                },
                {
                    "id": 7,
                    "name": "name-that-must-not-be-used",
                    "telegram_chat_id": "not-a-numeric-id",
                },
            ]
        }
    )
    monkeypatch.setattr(
        main,
        "api_request",
        lambda *args, **kwargs: asyncio.sleep(
            0, result=SimpleNamespace(status_code=200)
        ),
    )

    attempted = []

    class PeerIdInvalidError(Exception):
        pass

    class FakeClient:
        async def get_entity(self, candidate):
            attempted.append(candidate)
            raise PeerIdInvalidError()

    asyncio.run(main.reconcile_monitoring_sources(FakeClient()))

    assert attempted == [-100404]
    assert main.monitored_source_chat_ids == {}
    assert main.source_health_states["id:4"]["status"] == "unresolved"
    assert main.source_health_states["id:7"]["status"] == "unresolved"


def test_temporary_source_resolution_failure_keeps_last_verified_chat_id(
    monkeypatch,
):
    reset_state()
    main.apply_monitoring_config(
        {"groups": [{"id": 5, "name": "temporarily-unavailable"}]}
    )
    source = main.monitoring_sources[0]
    main.monitored_source_chat_ids[-100505] = source
    main.source_health_states["id:5"] = {
        "key": "id:5",
        "id": 5,
        "name": "temporarily-unavailable",
        "telegram_chat_id": -100505,
        "status": "ready",
    }
    monkeypatch.setattr(
        main,
        "api_request",
        lambda *args, **kwargs: asyncio.sleep(
            0, result=SimpleNamespace(status_code=200)
        ),
    )

    class FakeClient:
        async def get_entity(self, candidate):
            raise asyncio.TimeoutError()

    asyncio.run(main.reconcile_monitoring_sources(FakeClient()))

    assert main.monitored_source_chat_ids[-100505] == source
    assert main.source_health_states["id:5"]["status"] == "error"
    assert main.source_health_states["id:5"]["detail_code"].startswith(
        "transient_"
    )


def test_source_must_be_an_active_participant_to_be_ready(monkeypatch):
    reset_state()
    main.apply_monitoring_config(
        {"groups": [{"id": 3, "name": "left-channel"}]}
    )
    monkeypatch.setattr(main.utils, "get_peer_id", lambda entity: entity.peer_id)

    class FakeClient:
        async def get_entity(self, candidate):
            return SimpleNamespace(peer_id=-100333)

        async def get_permissions(self, entity, user):
            return SimpleNamespace(has_left=True, is_banned=False)

    asyncio.run(main.reconcile_monitoring_sources(FakeClient()))

    assert main.source_health_states["id:3"]["status"] == "access_error"
    assert main.source_health_states["id:3"]["detail_code"] == (
        "not_active_participant"
    )
    assert -100333 not in main.monitored_source_chat_ids


def test_slow_source_does_not_block_another_source_from_becoming_ready(monkeypatch):
    reset_state()
    main.apply_monitoring_config(
        {
            "groups": [
                {"id": 1, "name": "fast"},
                {"id": 2, "name": "slow"},
            ]
        }
    )
    monkeypatch.setattr(main.utils, "get_peer_id", lambda entity: entity.peer_id)

    async def run_reconciliation():
        slow_started = asyncio.Event()
        release_slow = asyncio.Event()

        class FakeClient:
            async def get_entity(self, candidate):
                if candidate == "slow":
                    slow_started.set()
                    await release_slow.wait()
                    raise type("ChannelPrivateError", (Exception,), {})()
                return SimpleNamespace(peer_id=-100111)

            async def get_permissions(self, entity, user):
                return SimpleNamespace()

        task = asyncio.create_task(
            main.reconcile_monitoring_sources(FakeClient())
        )
        try:
            await slow_started.wait()
            for _ in range(3):
                await asyncio.sleep(0)
            assert -100111 in main.monitored_source_chat_ids
        finally:
            release_slow.set()
        await task

    asyncio.run(run_reconciliation())


def test_event_handler_matches_only_resolved_canonical_id_and_live_events():
    reset_state()
    main.apply_monitoring_config(
        {
            "watchlist": [{"value": "needle", "target_type": "keyword"}],
            "groups": [{"id": 1, "name": "channel"}],
        }
    )
    main.monitoring_started_at = datetime.now(timezone.utc)
    main.monitored_source_chat_ids[-100111] = main.monitoring_sources[0]

    class FakeEvent:
        chat_id = -100111
        id = 10
        raw_text = "a NEEDLE here"
        date = main.monitoring_started_at + timedelta(seconds=1)

        async def get_chat(self):
            return SimpleNamespace(title="Channel", username="channel")

    handler = main.build_event_handler()

    async def run_events():
        await handler(FakeEvent())
        old_event = FakeEvent()
        old_event.date = main.monitoring_started_at - timedelta(seconds=1)
        await handler(old_event)
        wrong_source = FakeEvent()
        wrong_source.chat_id = -100222
        await handler(wrong_source)

    asyncio.run(run_events())

    assert main.analyzed_messages == 1
    assert main.alert_queue.qsize() == 1
    assert main.alert_queue.get_nowait()["telegram_group_id"] == "-100111"
    main.alert_queue.task_done()


def test_source_health_payload_matches_backend_contract():
    reset_state()
    main.apply_monitoring_config(
        {
            "groups": [
                {"id": 1, "name": "channel"},
                {"name": "legacy-channel"},
            ]
        }
    )
    main.source_health_states["id:1"] = {
        "key": "id:1",
        "id": 1,
        "name": "channel",
        "telegram_chat_id": -100111,
        "status": "ready",
    }

    payload = main._source_health_payload()

    assert payload == {
        "instance_id": main.INSTANCE_ID,
        "reports": [{"group_id": 1, "status": "ready"}],
    }


def test_missing_source_health_endpoint_is_tolerated_and_backed_off(monkeypatch):
    reset_state()
    main.apply_monitoring_config(
        {"groups": [{"id": 1, "name": "channel"}]}
    )
    calls = []

    async def missing_endpoint(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(status_code=405)

    monkeypatch.setattr(main, "api_request", missing_endpoint)

    async def report_twice():
        await main.report_source_health()
        await main.report_source_health()

    asyncio.run(report_twice())

    assert len(calls) == 1
    assert calls[0][0] == (
        "POST",
        "/internal/worker/sources/health",
    )
    assert calls[0][1]["json_body"] == {
        "instance_id": main.INSTANCE_ID,
        "reports": [
            {
                "group_id": 1,
                "status": "unresolved",
                "detail_code": "resolving",
            }
        ],
    }


def test_mark_message_analyzed_deduplicates_recent_events():
    reset_state()

    main.mark_message_analyzed(123, 1)
    main.mark_message_analyzed(123, 1)
    main.mark_message_analyzed(123, 2)

    assert main.analyzed_messages == 2
    assert main.worker_status["analyzed_messages"] == 2


def test_on_demand_context_reads_parent_in_same_configured_chat(monkeypatch):
    reset_state()
    main.monitored_source_chat_ids[-100123] = {
        "key": "id:1",
        "id": 1,
        "name": "public_channel",
        "telegram_chat_id": -100123,
    }
    parent_date = datetime(2026, 11, 27, 12, 30, tzinfo=timezone.utc)
    hit = SimpleNamespace(
        id=42,
        reply_to=SimpleNamespace(reply_to_msg_id=41, reply_to_peer_id=None),
    )
    parent = SimpleNamespace(
        id=41,
        raw_text="context message",
        message="context message",
        date=parent_date,
    )

    class FakeClient:
        async def get_entity(self, chat_id):
            assert chat_id == -100123
            return SimpleNamespace(username="public_channel")

        async def get_messages(self, entity, ids):
            assert entity.username == "public_channel"
            return {42: hit, 41: parent}[ids]

    result = asyncio.run(
        main._lookup_replied_message(
            FakeClient(),
            {
                "request_id": "request-1",
                "chat_id": "-100123",
                "message_id": "42",
            },
        )
    )

    assert result == {
        "request_id": "request-1",
        "status": "found",
        "message_text": "context message",
        "message_id": "41",
        "date": parent_date.isoformat(),
        "link": "https://t.me/public_channel/41",
    }


def test_on_demand_context_handles_non_replies_missing_messages_and_unknown_sources():
    reset_state()
    main.monitored_source_chat_ids[-100123] = {"key": "source"}

    class FakeClient:
        async def get_entity(self, chat_id):
            return SimpleNamespace(username=None)

        async def get_messages(self, entity, ids):
            if ids == 42:
                return SimpleNamespace(id=42, reply_to=None, reply_to_msg_id=None)
            return None

    request = {
        "request_id": "request-2",
        "chat_id": "-100123",
        "message_id": "42",
    }
    assert asyncio.run(
        main._lookup_replied_message(FakeClient(), request)
    ) == {"request_id": "request-2", "status": "not_a_reply"}

    request["message_id"] = "43"
    assert asyncio.run(
        main._lookup_replied_message(FakeClient(), request)
    ) == {"request_id": "request-2", "status": "unavailable"}

    request["chat_id"] = "-100999"
    assert asyncio.run(
        main._lookup_replied_message(FakeClient(), request)
    ) == {"request_id": "request-2", "status": "unavailable"}


def test_on_demand_context_rejects_reply_to_a_different_peer(monkeypatch):
    reset_state()
    main.monitored_source_chat_ids[-100123] = {"key": "source"}
    monkeypatch.setattr(main.utils, "get_peer_id", lambda peer: peer.peer_id)

    class FakeClient:
        async def get_entity(self, chat_id):
            return SimpleNamespace(username=None)

        async def get_messages(self, entity, ids):
            return SimpleNamespace(
                id=42,
                reply_to=SimpleNamespace(
                    reply_to_msg_id=41,
                    reply_to_peer_id=SimpleNamespace(peer_id=-100999),
                ),
            )

    result = asyncio.run(
        main._lookup_replied_message(
            FakeClient(),
            {
                "request_id": "request-3",
                "chat_id": "-100123",
                "message_id": "42",
            },
        )
    )

    assert result == {"request_id": "request-3", "status": "unavailable"}
