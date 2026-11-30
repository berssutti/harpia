from loguru import logger
import asyncio
import json
import os
import re
import time
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Optional

import httpx
from telethon import TelegramClient, events, errors, utils

VERSION = "0.2.0"

# In-memory configuration. The API is the source of truth; this copy is only
# replaced after a complete snapshot is fetched successfully.
watchlist: dict[str, tuple[str, str]] = {}  # lower(value) -> (original value, type)
monitored_groups: set[str] = set()  # normalized names/ids
monitoring_sources: list[dict] = []
monitored_source_chat_ids: dict[int, dict] = {}
source_health_states: dict[str, dict] = {}
source_config_generation = 0
source_config_wakeup = asyncio.Event()
monitoring_started_at: Optional[datetime] = None
source_health_retry_after = 0.0

BACKEND_URL = os.getenv("BACKEND_URL", "http://harpia-backend:8000").rstrip("/")
BACKEND_API_KEY = os.getenv("HARPIA_API_KEY", "").strip()
CREDENTIALS_ENDPOINT = "/internal/credentials/telegram"
SESSION_PATH = Path("session/harpia_session.session")
ALERT_SPOOL_PATH = Path(
    os.getenv("WORKER_ALERT_SPOOL_PATH", "session/pending_alerts.jsonl")
)
INSTANCE_ID = uuid.uuid4().hex


def _positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


CONFIG_POLL_SECONDS = _positive_int_env("WORKER_CONFIG_POLL_SECONDS", 30)
HEARTBEAT_SECONDS = _positive_int_env("WORKER_HEARTBEAT_SECONDS", 15)
COMMAND_POLL_SECONDS = _positive_int_env("WORKER_COMMAND_POLL_SECONDS", 2)
ALERT_QUEUE_SIZE = _positive_int_env("WORKER_ALERT_QUEUE_SIZE", 1000)
ALERT_SPOOL_MAX_BYTES = _positive_int_env(
    "WORKER_ALERT_SPOOL_MAX_BYTES", 128 * 1024 * 1024
)
ALERT_SENDER_CONCURRENCY = min(
    _positive_int_env("WORKER_ALERT_SENDER_CONCURRENCY", 3), 10
)
SOURCE_RESOLUTION_TIMEOUT_SECONDS = _positive_int_env(
    "WORKER_SOURCE_RESOLUTION_TIMEOUT_SECONDS", 15
)
SOURCE_RECHECK_SECONDS = _positive_int_env("WORKER_SOURCE_RECHECK_SECONDS", 300)
SOURCE_TRANSIENT_RETRY_SECONDS = _positive_int_env(
    "WORKER_SOURCE_TRANSIENT_RETRY_SECONDS", 30
)
SOURCE_HEALTH_ENDPOINT_RETRY_SECONDS = _positive_int_env(
    "WORKER_SOURCE_HEALTH_RETRY_SECONDS", 300
)
CONTEXT_REQUEST_POLL_SECONDS = _positive_int_env(
    "WORKER_CONTEXT_REQUEST_POLL_SECONDS", 1
)
CONTEXT_TELEGRAM_TIMEOUT_SECONDS = _positive_int_env(
    "WORKER_CONTEXT_TELEGRAM_TIMEOUT_SECONDS", 8
)
MAX_CONTEXT_LOOKUPS_IN_FLIGHT = 5

http_client: Optional[httpx.AsyncClient] = None

worker_status = {
    "status": "starting",
    "analyzed_messages": 0,
}
heartbeat_wakeup = asyncio.Event()


def set_worker_status(status: str) -> None:
    worker_status["status"] = status
    heartbeat_wakeup.set()

# Guards against duplicated Telethon event deliveries during a short window.
recent_processed: dict[str, float] = {}
analyzed_messages = 0
alert_queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=ALERT_QUEUE_SIZE)
spooled_queued_keys: set[tuple[str, str]] = set()
spool_lock = RLock()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def apply_monitoring_config(data: dict) -> bool:
    """Replace the in-memory snapshot only after a full payload is parsed."""
    global source_config_generation

    new_watchlist: dict[str, tuple[str, str]] = {}
    for item in data.get("watchlist") or []:
        value = str(item.get("value") or "").strip()
        if not value:
            continue
        target_type = str(item.get("target_type") or "unknown")
        new_watchlist[value.lower()] = (value, target_type)

    new_groups: set[str] = set()
    new_sources: list[dict] = []
    for group in data.get("groups") or []:
        name = str(group.get("name") or "").strip()
        configured_chat_id = group.get("telegram_chat_id")
        if configured_chat_id is not None:
            configured_chat_id = str(configured_chat_id).strip() or None
        group_id = group.get("id")
        group_id_key = str(group_id).strip() if group_id is not None else ""
        if not group_id_key:
            group_id = None

        if name:
            new_groups.add(name.lower().replace("@", ""))
        if not name and not configured_chat_id and not group_id_key:
            continue

        source_key = (
            f"id:{group_id_key}"
            if group_id_key
            else f"legacy:{name.lower().replace('@', '') or configured_chat_id}"
        )
        source = {
            "key": source_key,
            "id": group_id,
            "name": name or None,
            "telegram_chat_id": configured_chat_id,
        }
        if group.get("source_token"):
            source["source_token"] = str(group["source_token"])
        resolved_chat_id = group.get("resolved_chat_id")
        if resolved_chat_id is not None:
            source["resolved_chat_id"] = str(resolved_chat_id)
        new_sources.append(source)

    sources_changed = new_sources != monitoring_sources
    changed = (
        new_watchlist != watchlist
        or new_groups != monitored_groups
        or sources_changed
    )
    watchlist.clear()
    watchlist.update(new_watchlist)
    monitored_groups.clear()
    monitored_groups.update(new_groups)

    if changed:
        if sources_changed:
            new_sources_by_key = {source["key"]: source for source in new_sources}
            retained_chat_ids = {}
            retained_states = {}
            for chat_id, old_source in monitored_source_chat_ids.items():
                new_source = new_sources_by_key.get(old_source["key"])
                if new_source is None:
                    continue
                old_chat_id = old_source.get("telegram_chat_id")
                new_chat_id = new_source.get("telegram_chat_id")
                old_resolved_id = old_source.get("resolved_chat_id")
                new_resolved_id = new_source.get("resolved_chat_id")
                same_configured_source = (
                    old_chat_id == new_chat_id
                    and old_resolved_id == new_resolved_id
                    and old_source.get("name") == new_source.get("name")
                    and old_source.get("source_token") == new_source.get("source_token")
                )
                if same_configured_source:
                    retained_chat_ids[chat_id] = new_source
                    old_state = source_health_states.get(old_source["key"])
                    if old_state is not None:
                        retained_states[old_source["key"]] = _source_state(
                            new_source,
                            old_state.get("status", "ready"),
                            detail_code=old_state.get("detail_code"),
                        )
            monitoring_sources.clear()
            monitoring_sources.extend(new_sources)
            monitored_source_chat_ids.clear()
            monitored_source_chat_ids.update(retained_chat_ids)
            source_health_states.clear()
            source_health_states.update(retained_states)
            source_config_generation += 1
            source_config_wakeup.set()
        logger.info(
            f"Monitoramento atualizado: {len(watchlist)} alvos e "
            f"{len(monitoring_sources)} fontes."
        )
    return changed


async def api_request(
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    retries: int = 3,
    timeout: float = 10.0,
) -> httpx.Response:
    if http_client is None:
        raise RuntimeError("HTTP client is not initialized")

    last_error: Optional[Exception] = None
    for attempt in range(retries):
        try:
            response = await http_client.request(
                method,
                path,
                json=json_body,
                timeout=timeout,
            )
            if response.status_code >= 500 or response.status_code == 429:
                last_error = httpx.HTTPStatusError(
                    f"Backend returned {response.status_code}",
                    request=response.request,
                    response=response,
                )
            else:
                return response
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc

        if attempt + 1 < retries:
            await asyncio.sleep(min(2 ** attempt, 5))

    if last_error:
        raise last_error
    raise RuntimeError("HTTP request failed without a response")


async def refresh_monitoring_config() -> bool:
    try:
        response = await api_request("GET", "/internal/monitoring-config", retries=2)
        if response.status_code != 200:
            logger.warning(
                f"Backend returned {response.status_code} when fetching configuration."
            )
            return False
        apply_monitoring_config(response.json())
        return True
    except Exception as exc:
        logger.warning(f"Failed to fetch monitoring configuration: {exc}")
        return False


def _source_state(
    source: dict,
    status: str,
    *,
    detail_code: Optional[str] = None,
) -> dict:
    state = {
        "key": source["key"],
        "id": source.get("id"),
        "name": source.get("name"),
        "telegram_chat_id": source.get("telegram_chat_id"),
        "status": status,
    }
    if source.get("resolved_chat_id") is not None:
        state["resolved_chat_id"] = str(source["resolved_chat_id"])
    if detail_code:
        state["detail_code"] = detail_code
    return state


def _source_candidates(source: dict) -> list:
    configured_chat_id = source.get("telegram_chat_id")
    if configured_chat_id is not None and str(configured_chat_id).strip():
        try:
            return [int(configured_chat_id)]
        except (TypeError, ValueError):
            # This field is a numeric peer ID, never a username fallback.
            return []

    resolved_chat_id = source.get("resolved_chat_id")
    if resolved_chat_id is not None and str(resolved_chat_id).strip():
        try:
            return [int(resolved_chat_id)]
        except (TypeError, ValueError):
            return []

    name = source.get("name")
    if name:
        candidate = name.strip()
        # Positive integers are user peers in Telethon, not group/channel IDs.
        if re.fullmatch(r"-[0-9]+", candidate):
            candidate = int(candidate)
        elif re.fullmatch(r"[0-9]+", candidate):
            return []
        return [candidate]
    return []


def _is_transient_resolution_error(exc: Exception) -> bool:
    if isinstance(
        exc,
        (
            asyncio.TimeoutError,
            TimeoutError,
            ConnectionError,
            OSError,
            httpx.TransportError,
        ),
    ):
        return True
    return type(exc).__name__ in {
        "FloodWaitError",
        "InterdcCallErrorError",
        "InterdcCallRichErrorError",
        "InterdcCallUnknownError",
        "RpcCallFailError",
        "ServerError",
        "TimedOutError",
    }


def _resolution_error_status(exc: Exception) -> str:
    error_name = type(exc).__name__
    if error_name in {
        "ChannelPrivateError",
        "ChatForbiddenError",
        "ChatAdminRequiredError",
        "UserBannedInChannelError",
        "UserNotParticipantError",
    }:
        return "access_error"
    if error_name in {
        "PeerIdInvalidError",
        "UsernameInvalidError",
        "UsernameNotOccupiedError",
    }:
        return "unresolved"
    return "error"


async def _resolve_one_source(client: TelegramClient, source: dict) -> tuple[dict, Optional[int]]:
    candidates = _source_candidates(source)
    if not candidates:
        return (
            _source_state(
                source,
                "unresolved",
                detail_code="missing_identifier",
            ),
            None,
        )

    last_error: Optional[Exception] = None
    for candidate in candidates:
        try:
            entity = await asyncio.wait_for(
                client.get_entity(candidate),
                timeout=SOURCE_RESOLUTION_TIMEOUT_SECONDS,
            )
            permissions = await asyncio.wait_for(
                client.get_permissions(entity, "me"),
                timeout=SOURCE_RESOLUTION_TIMEOUT_SECONDS,
            )
            if permissions is None:
                return (
                    _source_state(
                        source,
                        "error",
                        detail_code="unsupported_entity_type",
                    ),
                    None,
                )
            if getattr(permissions, "is_banned", False) or getattr(
                permissions,
                "has_left",
                False,
            ):
                return (
                    _source_state(
                        source,
                        "access_error",
                        detail_code="not_active_participant",
                    ),
                    None,
                )
            canonical_id = int(utils.get_peer_id(entity))
            resolved = _source_state(source, "ready")
            resolved["resolved_chat_id"] = str(canonical_id)
            return resolved, canonical_id
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_error = exc

    assert last_error is not None
    status = _resolution_error_status(last_error)
    detail_code = type(last_error).__name__
    if _is_transient_resolution_error(last_error):
        detail_code = f"transient_{detail_code}"
    return (
        _source_state(source, status, detail_code=detail_code),
        None,
    )


def _source_health_payload() -> dict:
    reports = []
    for source in monitoring_sources:
        state = source_health_states.get(source["key"])
        if state is None:
            state = _source_state(source, "unresolved", detail_code="resolving")
        try:
            group_id = int(state["id"])
        except (KeyError, TypeError, ValueError):
            # Legacy snapshots did not include the group database ID.
            continue
        report = {
            "group_id": group_id,
            "status": state["status"],
        }
        if source.get("source_token"):
            report["source_token"] = source["source_token"]
        if state.get("detail_code") is not None:
            report["detail_code"] = state["detail_code"]
        if state["status"] == "ready" and state.get("resolved_chat_id") is not None:
            report["resolved_chat_id"] = str(state["resolved_chat_id"])
        reports.append(report)
    return {"instance_id": INSTANCE_ID, "reports": reports}


async def report_source_health() -> None:
    global source_health_retry_after

    if time.monotonic() < source_health_retry_after:
        return
    try:
        response = await api_request(
            "POST",
            "/internal/worker/sources/health",
            json_body=_source_health_payload(),
            retries=1,
            timeout=10.0,
        )
        if response.status_code in (404, 405):
            # Older backend deployments do not have this endpoint yet. Back
            # off so reconciliation does not probe it on every source pass.
            source_health_retry_after = (
                time.monotonic() + SOURCE_HEALTH_ENDPOINT_RETRY_SECONDS
            )
            return
        if response.status_code not in (200, 201, 204):
            logger.warning(
                "Backend rejected source health report "
                f"({response.status_code})."
            )
    except Exception as exc:
        logger.debug(f"Failed to report source health: {exc}")


async def _lookup_replied_message(client: TelegramClient, request: dict) -> dict:
    """Resolve context only for a currently monitored chat and persisted hit."""
    try:
        request_id = str(request["request_id"])
        chat_id = int(request["chat_id"])
        message_id = int(request["message_id"])
        if message_id <= 0 or chat_id not in monitored_source_chat_ids:
            return {"request_id": request_id, "status": "unavailable"}
    except (KeyError, TypeError, ValueError):
        return {
            "request_id": str(request.get("request_id") or ""),
            "status": "unavailable",
        }

    try:
        entity = await asyncio.wait_for(
            client.get_entity(chat_id),
            timeout=CONTEXT_TELEGRAM_TIMEOUT_SECONDS,
        )
        hit = await asyncio.wait_for(
            client.get_messages(entity, ids=message_id),
            timeout=CONTEXT_TELEGRAM_TIMEOUT_SECONDS,
        )
        if hit is None or int(getattr(hit, "id", 0)) != message_id:
            return {"request_id": request_id, "status": "unavailable"}

        reply_header = getattr(hit, "reply_to", None)
        replied_message_id = getattr(reply_header, "reply_to_msg_id", None)
        if replied_message_id is None:
            replied_message_id = getattr(hit, "reply_to_msg_id", None)
        if replied_message_id is None:
            return {"request_id": request_id, "status": "not_a_reply"}

        reply_peer = getattr(reply_header, "reply_to_peer_id", None)
        if reply_peer is not None:
            try:
                if int(utils.get_peer_id(reply_peer)) != chat_id:
                    return {"request_id": request_id, "status": "unavailable"}
            except (TypeError, ValueError):
                return {"request_id": request_id, "status": "unavailable"}

        replied = await asyncio.wait_for(
            client.get_messages(entity, ids=int(replied_message_id)),
            timeout=CONTEXT_TELEGRAM_TIMEOUT_SECONDS,
        )
        if replied is None or getattr(replied, "id", None) != int(replied_message_id):
            return {"request_id": request_id, "status": "unavailable"}

        message_text = getattr(replied, "raw_text", None)
        if message_text is None:
            message_text = getattr(replied, "message", "") or ""
        if not isinstance(message_text, str) or len(message_text) > 65536:
            return {"request_id": request_id, "status": "unavailable"}

        result = {
            "request_id": request_id,
            "status": "found",
            "message_text": message_text,
            "message_id": str(replied.id),
        }
        message_date = getattr(replied, "date", None)
        if message_date is not None:
            result["date"] = message_date.isoformat()

        # A public t.me link is emitted only for a username returned by the
        # resolved Telegram entity and a positive Telegram message ID.
        username = getattr(entity, "username", None)
        if (
            isinstance(username, str)
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username)
        ):
            result["link"] = f"https://t.me/{username}/{replied.id}"
        return result
    except asyncio.CancelledError:
        raise
    except Exception:
        # Telegram errors can be verbose; never log message contents or payloads.
        return {"request_id": request_id, "status": "unavailable"}


async def _process_context_request(client: TelegramClient, request: dict) -> None:
    result = await _lookup_replied_message(client, request)
    try:
        response = await api_request(
            "POST",
            "/internal/worker/context-results",
            json_body=result,
            retries=1,
            timeout=10.0,
        )
        if response.status_code != 200:
            logger.debug(
                "Backend did not accept a context lookup result "
                f"({response.status_code})."
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(
            "Failed to return a context lookup result "
            f"({type(exc).__name__})."
        )


async def context_request_loop(client: TelegramClient) -> None:
    """Polls its own transient queue; auth/reset commands remain independent."""
    tasks: set[asyncio.Task] = set()
    try:
        while True:
            tasks = {task for task in tasks if not task.done()}
            available = MAX_CONTEXT_LOOKUPS_IN_FLIGHT - len(tasks)
            if available > 0:
                try:
                    response = await api_request(
                        "GET",
                        f"/internal/worker/context-requests?limit={available}",
                        retries=1,
                        timeout=5.0,
                    )
                    if response.status_code == 200:
                        for request in response.json().get("requests", []):
                            tasks.add(
                                asyncio.create_task(
                                    _process_context_request(client, request)
                                )
                            )
                    elif response.status_code not in (404, 405):
                        logger.debug(
                            "Backend rejected context lookup polling "
                            f"({response.status_code})."
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug(
                        "Failed to poll context lookups "
                        f"({type(exc).__name__})."
                    )
            await asyncio.sleep(CONTEXT_REQUEST_POLL_SECONDS)
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def reconcile_monitoring_sources(client: TelegramClient) -> bool:
    """Resolve every configured source independently to its canonical peer ID."""
    generation = source_config_generation
    sources = list(monitoring_sources)
    configured_keys = {source["key"] for source in sources}
    monitored_source_chat_ids_copy = {
        chat_id: source
        for chat_id, source in monitored_source_chat_ids.items()
        if source["key"] in configured_keys
    }
    monitored_source_chat_ids.clear()
    monitored_source_chat_ids.update(monitored_source_chat_ids_copy)

    for source in sources:
        if (
            source["key"] not in source_health_states
            or not any(
                configured_source["key"] == source["key"]
                for configured_source in monitored_source_chat_ids.values()
            )
        ):
            source_health_states[source["key"]] = _source_state(
                source,
                "unresolved",
                detail_code="resolving",
            )

    async def resolve_with_source(source: dict):
        try:
            return source, await _resolve_one_source(client, source)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return source, exc

    semaphore = asyncio.Semaphore(5)

    async def resolve_bounded(source: dict):
        async with semaphore:
            return await resolve_with_source(source)

    resolution_tasks = [
        asyncio.create_task(resolve_bounded(source)) for source in sources
    ]
    health_report_task: Optional[asyncio.Task] = None
    health_report_dirty = False

    def schedule_health_report() -> None:
        nonlocal health_report_task, health_report_dirty
        health_report_dirty = True
        if health_report_task is None or health_report_task.done():
            health_report_task = asyncio.create_task(report_source_health())
            health_report_dirty = False

    try:
        for completed in asyncio.as_completed(resolution_tasks):
            source, result = await completed
            if generation != source_config_generation:
                continue
            if isinstance(result, Exception):
                transient = _is_transient_resolution_error(result)
                state = _source_state(
                    source,
                    _resolution_error_status(result),
                    detail_code=(
                        f"transient_{type(result).__name__}"
                        if transient
                        else type(result).__name__
                    ),
                )
                canonical_id = None
            else:
                state, canonical_id = result
                transient = str(state.get("detail_code") or "").startswith(
                    "transient_"
                )

            if not transient:
                for chat_id, mapped_source in list(monitored_source_chat_ids.items()):
                    if mapped_source["key"] == source["key"]:
                        del monitored_source_chat_ids[chat_id]

            source_health_states[source["key"]] = state
            if canonical_id is not None:
                monitored_source_chat_ids[canonical_id] = source
                logger.info(
                    f"Fonte monitorada: {source.get('name') or source.get('key')} "
                    f"(Telegram ID {canonical_id})."
                )
            elif transient and any(
                mapped_source["key"] == source["key"]
                for mapped_source in monitored_source_chat_ids.values()
            ):
                logger.warning(
                    f"Verificação temporariamente indisponível para "
                    f"{source.get('name') or source.get('key')}; "
                    "mantendo o último ID Telegram confirmado."
                )
            else:
                logger.warning(
                    f"Fonte não monitorada: {source.get('name') or source.get('key')} "
                    f"({state['status']})."
                )
            schedule_health_report()

        if health_report_task is not None:
            await health_report_task
        if health_report_dirty or not sources:
            await report_source_health()

        if generation != source_config_generation:
            # A newer full snapshot arrived while Telethon was resolving this one.
            return False
        return True
    finally:
        for task in resolution_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*resolution_tasks, return_exceptions=True)
        if health_report_task is not None:
            if not health_report_task.done():
                health_report_task.cancel()
            await asyncio.gather(health_report_task, return_exceptions=True)


async def source_monitor_loop(client: TelegramClient, last_generation: int):
    """Re-resolves sources on config changes and periodically retries failures."""
    while True:
        if source_config_generation == last_generation:
            source_config_wakeup.clear()
            # Do not lose a config update that raced with clearing the event.
            if source_config_generation == last_generation:
                has_transient_error = any(
                    str(state.get("detail_code") or "").startswith("transient_")
                    for state in source_health_states.values()
                )
                retry_seconds = (
                    SOURCE_TRANSIENT_RETRY_SECONDS
                    if has_transient_error
                    else SOURCE_RECHECK_SECONDS
                )
                try:
                    await asyncio.wait_for(
                        source_config_wakeup.wait(),
                        timeout=retry_seconds,
                    )
                except asyncio.TimeoutError:
                    pass
        if await reconcile_monitoring_sources(client):
            last_generation = source_config_generation


async def config_poll_loop():
    delay = CONFIG_POLL_SECONDS
    while True:
        ok = await refresh_monitoring_config()
        if ok:
            delay = CONFIG_POLL_SECONDS
        else:
            delay = min(delay * 2, 60)
        await asyncio.sleep(delay)


async def heartbeat_loop():
    last_error_log = 0.0
    while True:
        payload = {
            "status": worker_status["status"],
            "version": VERSION,
            "instance_id": INSTANCE_ID,
            "analyzed_messages": analyzed_messages,
            "watchlist_size": len(watchlist),
            "monitored_groups_count": len(monitoring_sources),
        }
        try:
            response = await api_request(
                "POST",
                "/internal/worker/heartbeat",
                json_body=payload,
                retries=2,
            )
            if response.status_code not in (200, 201):
                raise RuntimeError(f"Backend returned {response.status_code}")
        except Exception as exc:
            now = time.monotonic()
            if now - last_error_log >= 60:
                logger.warning(f"Failed to send worker heartbeat: {exc}")
                last_error_log = now

        try:
            await asyncio.wait_for(heartbeat_wakeup.wait(), timeout=HEARTBEAT_SECONDS)
        except asyncio.TimeoutError:
            pass
        heartbeat_wakeup.clear()


async def fetch_worker_commands(limit: int = 20) -> list[dict]:
    try:
        response = await api_request(
            "GET",
            f"/internal/worker/commands?limit={max(1, min(limit, 20))}",
            retries=2,
            timeout=10.0,
        )
        if response.status_code != 200:
            logger.warning(
                f"Backend returned {response.status_code} when fetching commands."
            )
            return []
        return response.json().get("commands", [])
    except Exception as exc:
        logger.debug(f"Failed to fetch worker commands: {exc}")
        return []


async def wait_for_credentials() -> tuple[str, str, str]:
    logger.info("Waiting for Telegram credentials to be configured in the UI...")
    while True:
        try:
            response = await api_request("GET", CREDENTIALS_ENDPOINT, retries=2)
            if response.status_code == 200:
                creds = response.json()
                if creds.get("api_id") and creds.get("api_hash") and creds.get("phone"):
                    logger.info("Telegram credentials found in the database.")
                    return creds["api_id"], creds["api_hash"], creds["phone"]
        except Exception as exc:
            logger.debug(f"Failed to fetch Telegram credentials: {exc}")
        await asyncio.sleep(5)


async def wait_for_credentials_change(
    last_api_id: str,
    last_api_hash: str,
    last_phone: Optional[str] = None,
):
    while True:
        await asyncio.sleep(5)
        try:
            response = await api_request("GET", CREDENTIALS_ENDPOINT, retries=1)
            if response.status_code != 200:
                continue
            creds = response.json()
            if (
                creds.get("api_id") != last_api_id
                or creds.get("api_hash") != last_api_hash
                or (last_phone is not None and creds.get("phone") != last_phone)
            ):
                logger.info("Credentials updated, restarting client...")
                return
        except Exception:
            continue


def remove_session_file():
    try:
        SESSION_PATH.unlink(missing_ok=True)
        logger.info("Arquivo de sessão local removido.")
    except OSError as exc:
        logger.error(f"Falha ao remover arquivo de sessão: {exc}")


async def end_current_session(client: TelegramClient):
    """Ends the worker session so the next client must request a fresh code."""
    logger.info("Nova sessão solicitada. Encerrando a sessão atual do Telegram...")
    set_worker_status("restarting")
    try:
        logged_out = await client.log_out()
        if logged_out:
            logger.info("Sessão encerrada no Telegram.")
        else:
            logger.warning(
                "O Telegram não confirmou o encerramento; removendo apenas a sessão local."
            )
    except Exception as exc:
        logger.error(f"Falha ao encerrar a sessão no Telegram: {exc}")
    finally:
        # log_out() deletes the file on success; removing it again is harmless
        # and guarantees the next client starts unauthenticated.
        remove_session_file()
        if client.is_connected():
            try:
                await client.disconnect()
            except Exception:
                pass


async def monitor_session_commands(client: TelegramClient, session_ending: asyncio.Event):
    """Listens for a reset request coming from the backend (UI action)."""
    while not session_ending.is_set():
        commands = await fetch_worker_commands()
        if any(command.get("type") == "reset_session" for command in commands):
            session_ending.set()
            await end_current_session(client)
            return
        await asyncio.sleep(COMMAND_POLL_SECONDS)


async def wait_for_auth_value(expected_key: str):
    """Polls transient commands until the expected value or a reset arrives."""
    while True:
        commands = await fetch_worker_commands(limit=1)
        for command in commands:
            if command.get("type") == "reset_session":
                return None
            if expected_key == "code" and command.get("type") == "auth_code":
                if command.get("code"):
                    return command["code"]
            if expected_key == "password" and command.get("type") == "auth_password":
                if command.get("password"):
                    return command["password"]
        await asyncio.sleep(COMMAND_POLL_SECONDS)


async def authenticate(client: TelegramClient, phone: str) -> bool:
    """Drives the interactive login. Returns False when a reset was requested."""
    if await client.is_user_authorized():
        return True

    logger.info("Sessão não autorizada. Solicitando código ao Telegram...")
    send_code_result = await client.send_code_request(phone)
    phone_code_hash = send_code_result.phone_code_hash

    while True:
        set_worker_status("waiting_for_code")
        logger.info("Waiting for auth code from UI...")
        auth_code = await wait_for_auth_value("code")
        if auth_code is None:
            return False

        logger.info("Got code, trying to sign in...")
        try:
            await client.sign_in(
                phone=phone,
                code=auth_code,
                phone_code_hash=phone_code_hash,
            )
            logger.info("Login realizado com sucesso!")
            return True
        except errors.SessionPasswordNeededError:
            logger.warning("2FA Password needed!")
            while True:
                set_worker_status("waiting_for_password")
                password = await wait_for_auth_value("password")
                if password is None:
                    return False
                logger.info("Got 2FA password, trying to sign in...")
                try:
                    await client.sign_in(password=password)
                    logger.info("Login 2FA realizado com sucesso!")
                    return True
                except errors.PasswordHashInvalidError:
                    logger.warning("Senha 2FA inválida. Aguardando nova senha...")
        except (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError):
            logger.warning("Código inválido. Aguardando novo código...")
        except errors.PhoneCodeExpiredError:
            logger.warning("Código expirado. Solicitando um novo código...")
            send_code_result = await client.send_code_request(phone)
            phone_code_hash = send_code_result.phone_code_hash


def mark_message_analyzed(chat_id: int, message_id: int) -> None:
    global analyzed_messages

    key = f"{chat_id}:{message_id}"
    now = time.monotonic()
    if key in recent_processed:
        return

    recent_processed[key] = now
    analyzed_messages += 1
    worker_status["analyzed_messages"] = analyzed_messages

    cutoff = now - 120
    while recent_processed:
        oldest_key = next(iter(recent_processed))
        if len(recent_processed) <= 2000 and recent_processed[oldest_key] >= cutoff:
            break
        del recent_processed[oldest_key]


def target_matches(text: str, target_key: str, target_type: str) -> bool:
    if target_type != "cpf":
        return bool(target_key) and target_key in text.lower()
    digits = re.sub(r"\D", "", target_key)
    if len(digits) != 11:
        return False
    formatted = f"{digits[:3]}\\.{digits[3:6]}\\.{digits[6:9]}-{digits[9:]}"
    pattern = rf"(?<!\d)(?:{digits}|{formatted})(?!\d)"
    return re.search(pattern, text) is not None


async def queue_alert(payload: dict) -> None:
    persisted = False
    try:
        await asyncio.to_thread(_append_spooled_alert, payload)
        persisted = True
    except OSError as exc:
        logger.error(f"Could not persist a matched alert to the local spool: {exc}")
    try:
        alert_queue.put_nowait(payload)
        spooled_queued_keys.add(_alert_key(payload))
    except asyncio.QueueFull:
        if persisted:
            logger.error("Alert queue is full; hit remains in the local spool.")
        else:
            logger.error("Alert queue and spool are unavailable; hit was lost.")


def _alert_key(payload: dict) -> tuple[str, str]:
    return (
        str(payload.get("telegram_group_id") or ""),
        str(payload.get("telegram_message_id") or ""),
    )


def _read_spooled_alerts() -> list[dict]:
    with spool_lock:
        return _read_spooled_alerts_locked()


def _read_spooled_alerts_locked() -> list[dict]:
    try:
        spool = ALERT_SPOOL_PATH.open("rb")
    except FileNotFoundError:
        return []
    alerts = []
    with spool:
        for line_number, line in enumerate(spool, start=1):
            try:
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError("record is not an object")
                alerts.append(value)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                logger.error(
                    f"Skipping malformed record in alert spool at line {line_number}; "
                    "raw bytes are retained for inspection."
                )
    return alerts


def _append_spooled_alert(payload: dict) -> None:
    with spool_lock:
        _append_spooled_alert_locked(payload)


def _append_spooled_alert_locked(payload: dict) -> None:
    ALERT_SPOOL_PATH.parent.mkdir(parents=True, exist_ok=True)
    serialized = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    current_size = ALERT_SPOOL_PATH.stat().st_size if ALERT_SPOOL_PATH.exists() else 0
    separator = b""
    if current_size:
        with ALERT_SPOOL_PATH.open("rb") as spool:
            spool.seek(-1, os.SEEK_END)
            if spool.read(1) != b"\n":
                separator = b"\n"
    if current_size + len(separator) + len(serialized) > ALERT_SPOOL_MAX_BYTES:
        raise OSError("alert spool size limit reached")
    descriptor = os.open(
        ALERT_SPOOL_PATH,
        os.O_CREAT | os.O_APPEND | os.O_WRONLY,
        0o600,
    )
    with os.fdopen(descriptor, "ab") as spool:
        spool.write(separator)
        spool.write(serialized)
        spool.flush()
        os.fsync(spool.fileno())
    os.chmod(ALERT_SPOOL_PATH, 0o600)


async def _replay_spooled_alerts() -> None:
    for payload in await asyncio.to_thread(_read_spooled_alerts):
        key = _alert_key(payload)
        if key in spooled_queued_keys:
            continue
        try:
            alert_queue.put_nowait(payload)
        except asyncio.QueueFull:
            return
        spooled_queued_keys.add(key)


def _remove_spooled_alert(payload: dict) -> None:
    with spool_lock:
        _remove_spooled_alert_locked(payload)


def _remove_spooled_alert_locked(payload: dict) -> None:
    key = _alert_key(payload)
    try:
        with ALERT_SPOOL_PATH.open("rb") as spool:
            lines = spool.readlines()
    except FileNotFoundError:
        return
    remaining = []
    for line in lines:
        try:
            item = json.loads(line)
            if isinstance(item, dict) and _alert_key(item) == key:
                continue
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            pass
        remaining.append(line)
    if remaining:
        temporary_path = ALERT_SPOOL_PATH.with_suffix(
            ALERT_SPOOL_PATH.suffix + ".tmp"
        )
        descriptor = os.open(
            temporary_path,
            os.O_CREAT | os.O_TRUNC | os.O_WRONLY,
            0o600,
        )
        with os.fdopen(descriptor, "wb") as spool:
            spool.writelines(remaining)
            spool.flush()
            os.fsync(spool.fileno())
        os.replace(temporary_path, ALERT_SPOOL_PATH)
    else:
        ALERT_SPOOL_PATH.unlink(missing_ok=True)


async def alert_sender_loop():
    """Sends persisted hits to the API and retries until accepted."""
    while True:
        payload = await alert_queue.get()
        try:
            delay = 2
            while True:
                try:
                    response = await api_request(
                        "POST",
                        "/internal/alerts",
                        json_body=payload,
                        retries=1,
                        timeout=15.0,
                    )
                    if response.status_code in (200, 201):
                        result = response.json()
                        logger.info(
                            f"Alerta enviado ao backend ({result.get('status', 'ok')})."
                        )
                        await asyncio.to_thread(_remove_spooled_alert, payload)
                        spooled_queued_keys.discard(_alert_key(payload))
                        break
                    if response.status_code in (400, 413, 422):
                        logger.error(
                            "Backend rejected an alert "
                            f"({response.status_code}): {response.text[:200]}"
                        )
                        await asyncio.to_thread(_remove_spooled_alert, payload)
                        spooled_queued_keys.discard(_alert_key(payload))
                        break
                    logger.warning(
                        f"Backend returned {response.status_code}; retaining alert for retry."
                    )
                except Exception as exc:
                    logger.warning(f"Failed to send alert to backend: {exc}")

                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)
        finally:
            alert_queue.task_done()
            await _replay_spooled_alerts()


def build_event_handler():
    async def handler(event):
        try:
            started_at = monitoring_started_at
            if started_at is None or not monitored_source_chat_ids:
                return

            event_date = getattr(event, "date", None)
            if event_date is None:
                event_date = getattr(getattr(event, "message", None), "date", None)
            if event_date is None:
                return
            if event_date.tzinfo is None:
                event_date = event_date.replace(tzinfo=timezone.utc)
            if event_date < started_at:
                return

            try:
                canonical_chat_id = int(event.chat_id)
            except (AttributeError, TypeError, ValueError):
                return
            source = monitored_source_chat_ids.get(canonical_chat_id)
            if source is None:
                return

            chat_id = str(canonical_chat_id)

            mark_message_analyzed(canonical_chat_id, event.id)

            text = event.raw_text or ""
            match = next(
                (
                    (target_value, target_type)
                    for target_key, (target_value, target_type) in watchlist.items()
                    if target_matches(text, target_key, target_type)
                ),
                None,
            )
            if match is not None:
                target_value, target_type = match
                chat = await event.get_chat()
                chat_username = getattr(chat, "username", None)
                event_date = event_date.astimezone(timezone.utc)
                chat_name = (
                    getattr(chat, "title", None) or chat_username or chat_id
                )
                await queue_alert(
                    {
                        "target_value": target_value,
                        "target_type": target_type,
                        "telegram_group_id": chat_id,
                        "telegram_group_name": str(chat_name),
                        "telegram_message_id": str(event.id),
                        "message_text": text,
                        "timestamp": event_date.isoformat(),
                    }
                )
                logger.info("Hit found for a monitored target!")
        except Exception as exc:
            logger.error(f"Error processing Telegram message: {exc}")

    return handler


async def telegram_loop():
    while True:
        api_id, api_hash, phone = await wait_for_credentials()

        try:
            api_id_int = int(api_id)
        except ValueError:
            logger.error(f"Invalid API ID: '{api_id}'. API ID must be an integer.")
            await wait_for_credentials_change(api_id, api_hash, phone)
            continue

        global monitoring_started_at
        monitoring_started_at = None
        monitored_source_chat_ids.clear()
        client = TelegramClient(
            "session/harpia_session",
            api_id_int,
            api_hash,
            catch_up=False,
        )
        client.add_event_handler(
            build_event_handler(),
            events.NewMessage(outgoing=True, incoming=True),
        )

        command_task: Optional[asyncio.Task] = None
        source_task: Optional[asyncio.Task] = None
        context_task: Optional[asyncio.Task] = None
        session_ending = asyncio.Event()

        try:
            logger.info("Starting Telegram Client...")
            await client.connect()

            authenticated = await authenticate(client, phone)
            if not authenticated:
                logger.info("Autenticação reiniciada; solicitando novo código.")
                continue

            # Establish the live-only cutoff before resolving sources. Each
            # source becomes eligible as soon as its own check succeeds.
            monitoring_started_at = datetime.now(timezone.utc)
            set_worker_status("connected")
            logger.info("Worker is connected to Telegram and monitoring!")

            command_task = asyncio.create_task(
                monitor_session_commands(client, session_ending)
            )
            while not await reconcile_monitoring_sources(client):
                pass
            if session_ending.is_set():
                continue

            source_task = asyncio.create_task(
                source_monitor_loop(client, source_config_generation)
            )
            context_task = asyncio.create_task(context_request_loop(client))

            await client.run_until_disconnected()

            if not session_ending.is_set():
                logger.warning("Sessão do Telegram encerrada inesperadamente.")
            set_worker_status("restarting")
            await asyncio.sleep(2)
        except errors.FloodWaitError as exc:
            wait_seconds = max(int(getattr(exc, "seconds", 0)) + 5, 60)
            logger.warning(
                "Telegram limitou novas tentativas. "
                f"Aguardando {wait_seconds}s antes de solicitar outro código."
            )
            set_worker_status("restarting")
            await asyncio.sleep(wait_seconds)
        except Exception as exc:
            if type(exc).__name__ == "ApiIdInvalidError":
                logger.error(
                    "Invalid API ID/Hash combination. "
                    "Please check your credentials in the UI."
                )
                await wait_for_credentials_change(api_id, api_hash, phone)
            elif type(exc).__name__ in {
                "AuthKeyUnregisteredError",
                "SessionRevokedError",
            }:
                logger.warning("Telegram session is revoked; requesting fresh login.")
                remove_session_file()
                set_worker_status("restarting")
                await asyncio.sleep(2)
            else:
                logger.error(f"Error starting Telegram Client: {exc}")
                set_worker_status("restarting")
                await asyncio.sleep(5)
        finally:
            for task in (command_task, source_task, context_task):
                if task:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            monitoring_started_at = None
            monitored_source_chat_ids.clear()
            if client.is_connected():
                try:
                    await client.disconnect()
                except Exception:
                    pass


async def run():
    global http_client

    if not BACKEND_API_KEY:
        logger.error("HARPIA_API_KEY is not configured; the worker cannot reach the API.")

    http_client = httpx.AsyncClient(
        base_url=BACKEND_URL,
        headers={"X-API-Key": BACKEND_API_KEY},
        timeout=httpx.Timeout(10.0, connect=5.0),
    )

    background_tasks: list[asyncio.Task] = []
    try:
        SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
        await _replay_spooled_alerts()
        await refresh_monitoring_config()
        background_tasks = [
            asyncio.create_task(heartbeat_loop()),
            asyncio.create_task(config_poll_loop()),
            *[
                asyncio.create_task(alert_sender_loop())
                for _ in range(ALERT_SENDER_CONCURRENCY)
            ],
        ]
        await telegram_loop()
    finally:
        for task in background_tasks:
            task.cancel()
        for task in background_tasks:
            with suppress(asyncio.CancelledError):
                await task
        await http_client.aclose()


if __name__ == "__main__":
    asyncio.run(run())
