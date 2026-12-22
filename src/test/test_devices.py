"""Device gateway: pairing, sessions, live connections, ports and tools.

A fake Node (``device_fake_node.py``) drives the real endpoints and WebSocket.
Scenarios: wire test vectors, happy path, code reuse, expired ticket, signature
for the wrong host, revocation, other user's and other tenant's device,
unapproved child, oversized frame, bad media, duplicate event, missing binding,
consent in unattended turns, kill switch, token separation and audit content.
See ``docs/devices/``.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.test.device_fake_node import CAMERA, HOST, FakeNode, jpeg
from src.test.test_api_endpoints import _reset_unified_db
from src.test.test_api_keys import _bearer, _make_user

AGENT = "aion_std"


async def _allow(uid: str, rules: dict) -> None:
    from src.access import store

    await store.set_user_rules(uid, rules)


@pytest.fixture()
def env(monkeypatch, tmp_path: Path):
    asyncio.run(_reset_unified_db(monkeypatch, tmp_path))
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_SETUP_ADMIN_BOOTSTRAP", "0")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("AION_DEVICES_FORCE_DISABLE", raising=False)
    # The login mode is cached process wide: an SSO test elsewhere must not
    # leave these password tokens refused.
    monkeypatch.setenv("AION_SSO_FORCE_PASSWORD", "1")

    from src.agent_profile import profile_manager
    from src.api.auth_login import issue_chat_token
    from src.api.main import app
    from src.api.v1 import devices as node_api
    from src.devices import consent, pairing

    # Rate limiter and in-memory stores are process wide.
    for limit in ("PAIR_LIMIT", "SESSION_LIMIT", "MEDIA_LIMIT"):
        monkeypatch.setattr(node_api, limit, (10_000, 60))
    monkeypatch.setattr(
        profile_manager, "resolve_profile", lambda n: SimpleNamespace(slug=n)
    )
    pairing.reset_state()
    consent.reset_state()

    with TestClient(app) as client:
        call = client.portal.call
        ids = {
            "boss": call(lambda: _make_user("boss", roles=["admin"])),
            "alice": call(lambda: _make_user("alice")),
            "bob": call(lambda: _make_user("bob")),
        }
        for name in ("alice", "bob"):
            rules = {
                "chat_feature": {"allow": ["devices"]},
                "profile": {"allow": [AGENT]},
            }
            call(_allow, ids[name], rules)
        headers = {
            name: _bearer(
                issue_chat_token(
                    user_row_id=uid,
                    user_identifier=name,
                    roles=["admin"] if name == "boss" else None,
                )
            )
            for name, uid in ids.items()
        }
        res = client.put(
            "/admin/device-settings",
            headers=headers["boss"],
            json={"enabled": True, "public_api_url": f"https://{HOST}/api"},
        )
        assert res.status_code == 200, res.text
        try:
            yield SimpleNamespace(client=client, call=call, ids=ids, h=headers)
        finally:
            FakeNode.close_all()


def _code(env, who="alice") -> str:
    url = (
        "/admin/devices/pairing-codes"
        if who == "boss"
        else "/v1/me/devices/pairing-codes"
    )
    res = env.client.post(url, headers=env.h[who])
    assert res.status_code == 201, res.text
    return res.json()["code"]


def _base(who: str) -> str:
    return "/admin/devices" if who == "boss" else "/v1/me/devices"


def _approved_node(env, who="alice", **kw) -> FakeNode:
    """Paired and approved node (children still pending)."""
    node = FakeNode(env.client, **kw)
    assert node.pair(_code(env, who)).status_code == 200
    res = env.client.post(
        f"{_base(who)}/{node.node_id}/approve",
        headers=env.h[who],
        json={"confirmation_code": node.confirmation},
    )
    assert res.status_code == 200, res.text
    return node


def _child_id(env, node, who="alice") -> str:
    res = env.client.get(f"{_base(who)}/{node.node_id}", headers=env.h[who])
    return res.json()["children"][0]["id"]


def _approve_child(env, node, who="alice", **extra) -> str:
    child = _child_id(env, node, who)
    body = {
        "capabilities": ["camera.snapshot"],
        "events": ["vision.person_entered"],
        "name": "Door camera",
        **extra,
    }
    res = env.client.post(
        f"{_base(who)}/{node.node_id}/children/{child}/approve",
        headers=env.h[who],
        json=body,
    )
    assert res.status_code == 200, res.text
    return child


def _define(env, port="door", provided_by="user", kind="camera", **extra):
    """Declare a port of the agent, as the admin does."""
    res = env.client.put(
        f"/admin/devices/ports/{AGENT}/{port}",
        headers=env.h["boss"],
        json={"kind": kind, "provided_by": provided_by, **extra},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _bind(env, device_id, who="alice", port="door"):
    """Define the port for the caller's side if needed, then connect."""
    defined = env.client.get(
        f"/admin/devices/ports/{AGENT}", headers=env.h["boss"]
    ).json()["items"]
    if port not in [d["name"] for d in defined]:
        _define(env, port, "company" if who == "boss" else "user")
    if who == "boss":
        return env.client.put(
            f"/admin/devices/ports/{AGENT}/{port}",
            headers=env.h[who],
            json={"kind": "camera", "provided_by": "company", "device_id": device_id},
        )
    return env.client.put(
        f"/v1/me/devices/ports/{AGENT}/{port}",
        headers=env.h[who],
        json={"device_id": device_id},
    )


def _turn(env, who="alice", attended=True):
    from src.devices.actions import Turn

    return Turn(
        session_id="sess-1", user_id=env.ids[who], profile_slug=AGENT, attended=attended
    )


def _snapshot(env, turn, device="door"):
    """Resolve the port, then take a picture: what ``device_look`` does."""
    from src.devices import actions

    async def run():
        port = await actions.resolve(turn, device, ("camera.snapshot",))
        out = await actions.invoke(turn, port, "camera.snapshot", {})
        return await actions.fetch_media(turn, port, out["mediaId"], "image")

    return env.call(run)


def _error_of(env, turn, device="door") -> str:
    from src.devices.errors import DeviceError

    try:
        _snapshot(env, turn, device)
    except DeviceError as exc:
        return exc.code
    return ""


def _audit(env):
    async def run():
        from sqlalchemy import select

        from src.data.engine import get_async_session_maker
        from src.data.models import AuditLog

        async with get_async_session_maker()() as s:
            rows = (await s.execute(select(AuditLog))).scalars().all()
        return [(r.operation, str(r.payload)) for r in rows]

    return env.call(run)


def _events(env, who="alice"):
    return env.client.get("/v1/me/devices/events", headers=env.h[who]).json()["items"]


def _online_node(env, **kw):
    node = _approved_node(env)
    child = _approve_child(env, node, **kw)
    assert _bind(env, child).status_code == 200
    assert node.session().status_code == 200
    node.connect()
    node.wait(lambda: node.streams)
    return node, child


def test_wire_vectors():
    """Binary header and signing input match the contract's test vectors."""
    from src.devices.protocol import frames

    frame = frames.BinaryFrame(
        type=2,
        flags=1,
        stream_id=7,
        sequence=42,
        timestamp_ms=840,
        payload=bytes.fromhex("0001ff7f"),
    )
    encoded = "01020001000000070000002a000003480001ff7f"
    assert frame.encode().hex() == encoded
    assert frames.decode_binary(bytes.fromhex(encoded)) == frame
    assert (
        frames.signing_input("node_test", "aion.example.com", "abc123").hex()
        == "61646c2e76310a6e6f64655f746573740a61696f6e2e6578616d706c652e636f6d0a"
        "616263313233"
    )


def test_pair_approve_connect_and_capture(env):
    """Happy path: the picture lands in the session workspace without metadata."""
    node, _ = _online_node(env)

    path, mime, data = _snapshot(env, _turn(env))

    assert path.startswith("derived/devices/cam-1-") and mime == "image/jpeg"
    assert b"secret-place" not in data
    assert node.calls[0]["arguments"]["target"] == "cam-1"
    assert node.calls[0]["_meta"]["com.aion-asa/consent"] == "ask"
    audit = _audit(env)
    operations = [op for op, _ in audit]
    for expected in (
        "device.pair",
        "device.approve",
        "device.child.approve",
        "device.binding.set",
        "device.capture",
    ):
        assert expected in operations
    # Labels, names and content never enter the chain.
    assert not any("Ignore previous" in p or "Door camera" in p for _, p in audit)


def test_look_tool_returns_the_answer_of_the_vision_model(env, monkeypatch):
    """``device_look`` end to end, with the vision model replaced."""
    from src.devices import vision
    from src.runtime.context import clear_context, set_context
    from src.runtime.native_tools.device_tools import build_device_look_tool

    async def describe(picture, mime, question, provider):
        return "a red square"

    monkeypatch.setattr(vision, "describe", describe)
    _online_node(env)
    profile = SimpleNamespace(slug=AGENT, llm=None)
    tool = build_device_look_tool("sess-1", env.ids["alice"], profile)
    set_context("sess-1", None, None, None, message_source="user_input")
    try:
        out = json.loads(tool.function(device="door", question="What is there?"))
    finally:
        clear_context()
    assert out["ok"] is True and out["answer"] == "a red square", out


def test_unattended_turn_cannot_satisfy_ask(env):
    """A schedule or sub-agent is refused before the node is called."""
    node, _ = _online_node(env)

    assert _error_of(env, _turn(env, attended=False)) == "user_declined"
    assert node.calls == []


def test_pairing_code_is_single_use(env):
    """A second node cannot claim a used code; bad codes look alike."""
    code = _code(env)
    assert FakeNode(env.client).pair(code).status_code == 200

    for bad in (code, "aiondev_aaaaaaaa_" + "a" * 28, "nonsense"):
        res = FakeNode(env.client).pair(bad)
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "invalid_pairing_code"


def test_pending_node_gets_no_session(env):
    """No challenge before approval, and the number must match to approve."""
    node = FakeNode(env.client)
    node.pair(_code(env))
    res = node.challenge()
    assert (res.status_code, res.json()["detail"]["code"]) == (409, "pending_approval")

    wrong = "000000" if node.confirmation != "000000" else "111111"
    res = env.client.post(
        f"/v1/me/devices/{node.node_id}/approve",
        headers=env.h["alice"],
        json={"confirmation_code": wrong},
    )
    assert res.status_code >= 400


def test_signature_for_another_host_is_refused(env):
    """The signed host is checked against the configured one, and a nonce is
    good for one attempt."""
    node = _approved_node(env)
    res = node.session(host="evil.example.net")
    assert (res.status_code, res.json()["detail"]["code"]) == (401, "invalid_signature")

    nonce = node.challenge().json()["nonce"]
    body = {"nodeId": node.node_id, "nonce": nonce, "signature": node.sign(nonce)}
    assert env.client.post("/v1/devices/session", json=body).status_code == 200
    res = env.client.post("/v1/devices/session", json=body)
    assert res.json()["detail"]["code"] == "invalid_nonce"


def test_expired_ticket_is_refused(env, monkeypatch):
    """Upload and connect both stop working when the ticket expires."""
    from src.devices import pairing

    monkeypatch.setattr(pairing, "TICKET_TTL_SEC", -1)
    node = _approved_node(env)
    _approve_child(env, node)
    assert node.session().status_code == 200

    res = node.upload(jpeg())
    assert (res.status_code, res.json()["detail"]["code"]) == (401, "invalid_ticket")
    node.connect()
    node.wait(lambda: node.close_code == 4401)


def test_tickets_and_user_tokens_do_not_mix(env):
    """A node ticket opens no user endpoint and a user token no node endpoint."""
    node = _approved_node(env)
    _approve_child(env, node)
    node.session()
    res = env.client.get("/v1/me/devices", headers=_bearer(node.ticket))
    assert res.status_code in (401, 403)
    token = env.h["alice"]["Authorization"].split()[1]
    assert node.upload(jpeg(), ticket=token).status_code == 401


def test_revoked_node_is_disconnected_at_once(env):
    """Revocation closes the socket (4403) and kills ticket and key."""
    node, _ = _online_node(env)

    res = env.client.post(
        f"/v1/me/devices/{node.node_id}/revoke", headers=env.h["alice"]
    )

    assert res.status_code == 200, res.text
    node.wait(lambda: node.close_code == 4403)
    assert node.upload(jpeg()).status_code == 401
    res = node.challenge()
    assert (res.status_code, res.json()["detail"]["code"]) == (410, "revoked")
    assert _error_of(env, _turn(env)) == "device_not_connected"


def test_newest_connection_wins(env):
    """A second socket of the same node replaces the first (4409)."""
    node, _ = _online_node(env)
    second = FakeNode(env.client)
    second.node_id, second.key = node.node_id, node.key
    second.session()
    second.connect()

    node.wait(lambda: node.close_code == 4409)
    assert second.close_code is None


def test_other_users_device_is_invisible(env):
    """Bob can neither see, bind, use nor download Alice's device."""
    node, child = _online_node(env)
    _snapshot(env, _turn(env))
    media_id = node.wait(lambda: _last_media(env))

    res = env.client.get(f"/v1/me/devices/{node.node_id}", headers=env.h["bob"])
    assert res.status_code == 404
    assert _bind(env, child, who="bob").status_code == 404
    assert _bind(env, child, who="boss").status_code == 404  # not a company device
    assert _error_of(env, _turn(env, "bob")) == "device_not_connected"
    url = f"/v1/me/devices/media/{media_id}"
    assert env.client.get(url, headers=env.h["bob"]).status_code == 404
    assert env.client.get(url, headers=env.h["alice"]).status_code == 200
    # The admin sees that it exists and nothing inside it.
    items = env.client.get("/admin/devices", headers=env.h["boss"]).json()["items"]
    assert items[0]["private"] is True and "children" not in items[0]


def _last_media(env):
    async def run():
        from sqlalchemy import select

        from src.data.engine import get_async_session_maker
        from src.data.models import DeviceMedia

        async with get_async_session_maker()() as s:
            return (await s.execute(select(DeviceMedia.id))).scalars().first()

    return env.call(run)


def test_other_tenants_device_is_invisible(env):
    """A node of another tenant does not exist for this tenant's APIs."""
    node = _approved_node(env)

    async def move():
        from sqlalchemy import update

        from src.data.engine import get_async_session_maker
        from src.data.models import Device, Tenant

        async with get_async_session_maker()() as s:
            s.add(Tenant(id="other", name="other"))
            await s.flush()
            await s.execute(update(Device).values(tenant_id="other"))
            await s.commit()

    env.call(move)
    for who, url in (("alice", "/v1/me/devices"), ("boss", "/admin/devices")):
        res = env.client.get(f"{url}/{node.node_id}", headers=env.h[who])
        assert res.status_code == 404
    res = env.client.post(
        f"/admin/devices/{node.node_id}/revoke", headers=env.h["boss"]
    )
    assert res.status_code == 404


def test_company_device_needs_a_rule(env):
    """Binding alone grants nothing: the user needs a ``device`` rule."""
    node = _approved_node(env, who="boss")
    child = _approve_child(env, node, who="boss")
    assert _bind(env, child, who="boss").status_code == 200
    node.session()
    node.connect()
    node.wait(lambda: node.streams)

    assert _error_of(env, _turn(env)) == "device_not_connected"
    rules = {
        "chat_feature": {"allow": ["devices"]},
        "device": {"allow": [child]},
    }
    env.call(_allow, env.ids["alice"], rules)
    path, _mime, _data = _snapshot(env, _turn(env))
    assert path.startswith("derived/devices/")
    # Company stations are announced posts: no per-capture question.
    assert node.calls[0]["_meta"]["com.aion-asa/consent"] == "granted"


def test_unapproved_child_is_unreachable(env):
    """A pending child can be neither bound nor fed with media."""
    node = _approved_node(env)
    child = _child_id(env, node)
    assert _bind(env, child).status_code == 409
    node.session()

    res = node.upload(jpeg())
    assert res.json()["detail"]["code"] == "target_not_approved"
    res = node.upload(jpeg(), target="nope")
    assert res.json()["detail"]["code"] == "unknown_target"


def test_missing_binding(env):
    """An approved device without a port does not exist for the agent."""
    node = _approved_node(env)
    _approve_child(env, node)
    assert _error_of(env, _turn(env)) == "device_not_connected"


def test_bad_media_is_refused(env):
    """Type, magic bytes, hash, size and unreadable pictures."""
    node = _approved_node(env)
    _approve_child(env, node)
    node.session()

    cases = [
        (dict(data=b"hello", mime="text/html"), "media_type_not_allowed"),
        (dict(data=b"<html></html>", mime="image/jpeg"), "media_type_not_allowed"),
        (dict(data=b"\xff\xd8\xff" + b"0" * 50), "media_type_not_allowed"),
        (dict(data=jpeg(), sha256="0" * 64), "hash_mismatch"),
        (dict(data=b"\xff\xd8\xff" + b"0" * (5 * 1024 * 1024)), "media_too_large"),
    ]
    for kwargs, code in cases:
        res = node.upload(**kwargs)
        assert res.json()["detail"]["code"] == code, (kwargs.get("mime"), res.text)
    assert _last_media(env) is None


@pytest.mark.parametrize("binary", [False, True])
def test_oversized_frame_closes_the_socket(env, binary):
    """Text over 256 KiB and binary over 64 KiB close with 1009."""
    node, _ = _online_node(env)

    if binary:
        node.ws.send_bytes(b"\x01" * (64 * 1024 + 1))
    else:
        node.ws.send_text("x" * (256 * 1024 + 1))

    node.wait(lambda: node.close_code == 1009)


def test_events_are_stored_once_and_only_when_subscribed(env):
    """Duplicates and events for another target are ignored."""
    node, _ = _online_node(env)

    node.emit("vision.person_entered", "e1", count=1)
    node.emit("vision.person_entered", "e1", count=1)
    node.emit("vision.person_entered", "e2", target="cam-9")
    node.emit("vision.person_entered", "e3", count=2)

    node.wait(lambda: len(_events(env)) >= 2)
    time.sleep(0.2)
    assert len(_events(env)) == 2
    assert _events(env, "bob") == []


def test_kill_switch_and_disabled_feature(env, monkeypatch):
    """Off means no codes, no sessions and no tools."""
    node = _approved_node(env)
    monkeypatch.setenv("AION_DEVICES_FORCE_DISABLE", "1")

    res = env.client.post("/v1/me/devices/pairing-codes", headers=env.h["alice"])
    assert (res.status_code, res.json()["detail"]["code"]) == (503, "devices_disabled")
    assert node.challenge().status_code == 503
    assert _error_of(env, _turn(env)) == "devices_disabled"


def test_feature_is_off_for_users_without_the_rule(env):
    """``devices`` is a chat feature nobody has by default."""
    carol = env.call(lambda: _make_user("carol"))
    from src.api.auth_login import issue_chat_token

    headers = _bearer(issue_chat_token(user_row_id=carol, user_identifier="carol"))
    res = env.client.post("/v1/me/devices/pairing-codes", headers=headers)
    assert res.status_code == 403
    res = env.client.get("/admin/devices", headers=env.h["alice"])
    assert res.status_code == 403


def test_unknown_capability_cannot_be_granted(env):
    """Only what the node declares may be approved."""
    node = _approved_node(env, children=[dict(CAMERA)])
    child = _child_id(env, node)
    res = env.client.post(
        f"/v1/me/devices/{node.node_id}/children/{child}/approve",
        headers=env.h["alice"],
        json={"capabilities": ["mic.record"]},
    )
    assert res.status_code == 422


def test_stream_position_survives_a_reconnect_without_events(env):
    """ADL 6: the cursor of ``active`` / ``heartbeat`` is replayed from, and a
    removed grant forgets it."""
    node = _approved_node(env)
    child = _approve_child(env, node, events=["vision.person_entered"])
    node.active_cursor = "c-start"
    node.session()
    node.connect()
    node.wait(lambda: node.stream_requests)
    assert node.stream_requests[0]["cursor"] is None
    sub = next(iter(node.streams))
    node.notify("heartbeat", sub, cursor="c-later")
    node.wait(lambda: _cursor(env, child) == "c-later")

    node.active_cursor = None
    node.connect()  # newest connection wins
    node.wait(lambda: len(node.stream_requests) == 2)
    assert node.stream_requests[1]["cursor"] == "c-later"

    res = env.client.post(
        f"{_base('alice')}/{node.node_id}/children/{child}/disable",
        headers=env.h["alice"],
    )
    assert res.status_code == 200
    node.notify("heartbeat", sub, cursor="c-late")
    time.sleep(0.2)
    assert _cursor(env, child) is None


def _cursor(env, child_id, name="vision.person_entered"):
    from src.devices import events_store

    return env.client.portal.call(events_store.last_cursor, child_id, name)


def test_rate_limit_and_disabled_answers_say_when_to_retry(env, monkeypatch):
    """ADL 2: 429 and 503 carry ``Retry-After``, readable across origins."""
    from src.api.v1 import devices as devices_api

    node = _approved_node(env)
    monkeypatch.setattr(devices_api, "SESSION_LIMIT", (0, 60))
    res = node.challenge()
    assert res.status_code == 429 and 1 <= int(res.headers["retry-after"]) <= 60
    monkeypatch.setattr(devices_api, "SESSION_LIMIT", (100, 60))
    monkeypatch.setenv("AION_DEVICES_FORCE_DISABLE", "1")
    res = env.client.post(
        "/v1/devices/session/challenge",
        json={"nodeId": node.node_id},
        headers={"Origin": "http://localhost:8003"},
    )
    assert res.status_code == 503 and res.headers["retry-after"] == "60"
    assert "Retry-After" in res.headers["access-control-expose-headers"]


def test_capture_allowed_by_policy_is_sent_as_granted(env):
    """ADL 5: a Node treats a missing consent value as ``ask``."""
    node = _approved_node(env)
    child = _approve_child(env, node, consent_policy="station")
    _bind(env, child)
    node.session()
    node.connect()
    _snapshot(env, _turn(env, attended=False))
    assert node.calls[0]["_meta"]["com.aion-asa/consent"] == "granted"


def _pending_node(env, who="alice") -> FakeNode:
    node = FakeNode(env.client)
    assert node.pair(_code(env, who)).status_code == 200
    return node


def _wrong(node) -> str:
    return f"{(int(node.confirmation) + 1) % 1_000_000:06d}"


def _try(env, node, number, who="alice"):
    return env.client.post(
        f"{_base(who)}/{node.node_id}/approve",
        headers=env.h[who],
        json={"confirmation_code": number},
    )


@pytest.mark.parametrize("who", ["alice", "boss"])
def test_confirmation_number_is_never_returned_to_the_approver(env, who):
    """ADL 2.1: only the pair response carries it, so it has to be read on the
    device."""
    node = _pending_node(env, who)
    seen = [
        env.client.get(_base(who), headers=env.h[who]),
        env.client.get(f"{_base(who)}/{node.node_id}", headers=env.h[who]),
        _try(env, node, _wrong(node), who),
        _try(env, node, node.confirmation, who),
        _try(env, node, node.confirmation, who),  # not_pending
    ]
    assert [r.status_code for r in seen] == [200, 200, 400, 200, 409]
    for res in seen:
        assert node.confirmation not in res.text
        assert 'confirmation_code":' not in res.text
    assert node.confirmation not in " ".join(p for _, p in _audit(env))


def test_five_wrong_numbers_revoke_the_pending_node(env):
    """The fifth wrong attempt revokes; the right number is then refused."""
    node = _pending_node(env)
    codes = [_try(env, node, _wrong(node)).json()["detail"]["code"] for _ in range(5)]
    assert codes == ["wrong_confirmation_code"] * 4 + ["too_many_attempts"]
    late = _try(env, node, node.confirmation)
    assert late.status_code == 404 and node.confirmation not in late.text
    assert node.challenge().status_code == 410
    assert "device.revoke" in [op for op, _ in _audit(env)]


def test_parallel_wrong_numbers_cannot_exceed_five(env):
    """The attempt counter is claimed atomically before comparing."""
    from src.devices import registry, settings

    node = _pending_node(env)

    async def run():
        row = await registry.get_device(node.node_id, settings.tenant_id())

        async def one():
            try:
                await registry.approve_node(
                    row, confirmation_code=_wrong(node), approved_by="x"
                )
            except Exception as exc:  # noqa: BLE001 - the code is what counts
                return getattr(exc, "code", type(exc).__name__)

        codes = await asyncio.gather(*(one() for _ in range(20)))
        return codes, (
            await registry.get_device(node.node_id, settings.tenant_id())
        ).confirmation_attempts

    codes, attempts = env.call(run)
    assert attempts == 5
    assert codes.count("wrong_confirmation_code") <= 4
    assert set(codes) <= {"wrong_confirmation_code", "too_many_attempts"}
