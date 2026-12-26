"""Mixed request load against a disposable in-process WSGI app and file-backed SQLite."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Barrier, Event
import time

from smartlock_protocol.v3 import Client, Envelope

HEARTBEAT = "/api/device/heartbeat"
ACTIONS = ({"action": "acknowledge"}, {"status": "resolved"}, {"status": "pending"})


def percentiles(histogram):
    """Nearest ranks in integer milliseconds, rounded up. Memory does not grow per request."""
    count = sum(histogram.values())
    result = {"requests": count}
    cumulative = 0
    for milliseconds, frequency in sorted(histogram.items()):
        cumulative += frequency
        for percent in (50, 95, 99):
            if cumulative * 100 >= count * percent:
                result.setdefault(f"p{percent}_ms", milliseconds)
    return result


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def device_session(client, name, password):
    device = Client(name, password)
    state, start = device.begin()
    reply = client.post("/api/security/spake2/start", json=start)
    require(reply.status_code == 200, "Device session failed")
    session = device.finish(state, reply.json)
    reply = client.post("/api/security/spake2/confirm", json=device.confirmation(session))
    require(reply.status_code == 200, "Device confirmation failed")
    device.confirm(session, reply.json)
    return session


def run_load(app, headers, doors, seconds, limit_ms):
    measurements = defaultdict(Counter)
    stop = Event()
    start = None

    def begin():
        nonlocal start
        start = time.monotonic()

    barrier = Barrier(len(doors), action=begin, timeout=45)

    def run(door):
        client = app.test_client()
        name, password, alarm = door
        history = defaultdict(Counter)
        revision = 0
        renewals = 0

        def request(label, method, path, **kwargs):
            before = time.monotonic()
            response = client.open(path, method=method, **kwargs)
            elapsed = ceil((time.monotonic() - before) * 1000)
            require(response.status_code == 200, f"{label} returned HTTP {response.status_code}")
            history[label][elapsed] += 1
            return response.json

        try:
            session = device_session(client, name, password)
            barrier.wait()
            while not stop.is_set() and time.monotonic() < start + seconds:
                if session.expires_at < time.time() + 15:
                    session = device_session(client, name, password)
                    renewals += 1
                packet = Envelope.seal(
                    session,
                    {"lock_status": "LOCKED", "execution_mode": "SIMULATED"},
                    endpoint=HEARTBEAT,
                )
                heartbeat = request("heartbeat", "POST", HEARTBEAT, json=packet)
                require(heartbeat["device"]["device_id"] == name, "Heartbeat mismatch")
                status = request(
                    "status",
                    "GET",
                    "/api/device/status",
                    headers=headers,
                    query_string={"device_id": name},
                )
                require(
                    status["is_online"] and status["reported_status"] == "LOCKED",
                    "Device feedback mismatch",
                )
                url = f"/api/alarms/{alarm}"
                action = ACTIONS[revision % len(ACTIONS)]
                row = request(
                    "transition",
                    "PATCH",
                    url,
                    headers=headers,
                    json={**action, "expected_revision": revision},
                )
                revision += 1
                require(
                    row["revision"] == revision
                    and row["status"] == action.get("status", "pending"),
                    "Alarm update lost",
                )
                events = request("history", "GET", url + "/history", headers=headers)
                require(events["items"][0]["revision"] == revision, "Alarm history diverged")
                listing = request(
                    "alarms",
                    "GET",
                    "/api/alarms",
                    headers=headers,
                    query_string={"device_id": name, "limit": 1},
                )
                require(listing[0]["revision"] == revision, "Alarm list diverged")
                if revision % 5 == 1:
                    report = request(
                        "evidence", "GET", "/api/admin/security/evidence", headers=headers
                    )
                    require(report["operations"]["devices_online"] > 0, "Missing device metrics")
            return history, revision, renewals
        except BaseException:
            stop.set()
            barrier.abort()
            raise

    with ThreadPoolExecutor(max_workers=len(doors)) as pool:
        try:
            results = list(pool.map(run, doors))
        finally:
            stop.set()
    elapsed = time.monotonic() - start
    for history, _, _ in results:
        for label, bins in history.items():
            measurements[label].update(bins)
    stats = {name: percentiles(bins) for name, bins in measurements.items()}
    total = sum(row["requests"] for row in stats.values())
    return {
        "workers": len(doors),
        "session_renewals": sum(renewals for _, _, renewals in results),
        "min_renewals_per_worker": min(renewals for _, _, renewals in results),
        "target_seconds": seconds,
        "elapsed_seconds": round(elapsed, 3),
        "requests": total,
        "requests_per_second": round(total / elapsed, 2),
        "requests_by_operation": stats,
        "p95_limit_ms": limit_ms,
        "min_cycles_per_worker": min(revision for _, revision, _ in results),
        "passed": all(stat["p95_ms"] <= limit_ms for stat in stats.values())
        and all(revision >= len(ACTIONS) for _, revision, _ in results),
    }
