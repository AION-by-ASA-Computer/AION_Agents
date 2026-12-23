"""Port definitions: who may connect what, and what the server refuses.

Covers the rules of company and user ports (cross-user, cross-tenant, personal
device on a company port, kind mismatch, definition changes, checks at every
call), ``personal_kinds``, the one-step connect, the user's agent list, private
agents, readiness (including that it leaks nothing), the company port test, the
agent cache signature and the migration. See ``docs/devices/``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from src.test.device_fake_node import CAMERA, FakeNode
from src.test.test_devices import (  # noqa: F401 - ``env`` is a fixture
    AGENT,
    _approve_child,
    _approved_node,
    _audit,
    _bind,
    _child_id,
    _code,
    _define,
    _turn,
    env,
)

MIC = {
    "id": "mic-1",
    "class": "microphone",
    "label": "Array",
    "bus": "usb",
    "stableId": "serial",
    "state": "online",
    "capabilities": {"mic.record": {}, "device.status": {}},
    "events": [],
}
ADMIN = f"/admin/devices/ports/{AGENT}"
MINE = f"/v1/me/devices/ports/{AGENT}"


@pytest.fixture()
def agents(env, monkeypatch):  # noqa: F811
    """The stub agents, with the fields the agent list reads."""
    from src.agent_profile import profile_manager
    from src.devices import readiness

    def profile(name):
        return SimpleNamespace(slug=name, name=name.title(), llm_provider=None)

    monkeypatch.setattr(profile_manager, "resolve_profile", profile)
    monkeypatch.setattr(profile_manager, "get_profile", profile)
    # No test reaches out to the network or depends on the installed libraries.
    monkeypatch.setattr(readiness, "_url_reachable", _true)
    monkeypatch.setattr("src.tools.audio_transcribe._has_module", lambda name: True)
    monkeypatch.delenv("AION_STT_BASE_URL", raising=False)
    monkeypatch.setattr(
        "src.tools.audio_transcribe.find_local_model", lambda name: "/models/x"
    )
    readiness.reset_state()
    return env


async def _true(_base):
    return True


def _code_of(res) -> str:
    return res.json()["detail"]["code"]


def _settings(env, **body):  # noqa: F811
    res = env.client.put("/admin/device-settings", headers=env.h["boss"], json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _device(env, who="alice", **approve) -> tuple:  # noqa: F811
    node = _approved_node(env, who)
    return node, _approve_child(env, node, who, **approve)


def _resolve(env, who="alice", device="door"):  # noqa: F811
    """Error code of resolving ``device`` now (empty when it works)."""
    from src.devices import actions
    from src.devices.errors import DeviceError

    try:
        env.call(actions.resolve, _turn(env, who), device, ())
    except DeviceError as exc:
        return exc.code
    return ""


def _connect(env, node, who="alice", **body):  # noqa: F811
    return env.client.post(
        f"/v1/me/devices/{node.node_id}/connect",
        headers=env.h[who],
        json={"agent": AGENT, **body},
    )


def _agent_list(env, who="alice"):  # noqa: F811
    res = env.client.get("/v1/me/devices/agents", headers=env.h[who])
    assert res.status_code == 200, res.text
    return res.json()


# --- definitions and bindings -----------------------------------------------------


def test_binding_needs_a_definition_and_the_right_kind(agents):
    """No definition: 404. A camera on a microphone port: 409."""
    _node, child = _device(agents)
    res = agents.client.put(
        f"{MINE}/door", headers=agents.h["alice"], json={"device_id": child}
    )
    assert (res.status_code, _code_of(res)) == (404, "port_not_found")
    _define(agents, "door", kind="microphone")
    res = _bind(agents, child)
    assert (res.status_code, _code_of(res)) == (409, "port_kind_mismatch")


def test_company_and_user_ports_never_cross(agents):
    """A personal device cannot take a company port, nor the reverse."""
    _n1, personal = _device(agents)
    _n2, company = _device(agents, "boss")
    _define(agents, "door", "company")
    _define(agents, "mine", "user")

    res = _bind(agents, personal, port="door")
    assert (res.status_code, _code_of(res)) == (403, "port_not_for_users")
    res = agents.client.put(
        f"{ADMIN}/mine",
        headers=agents.h["boss"],
        json={"kind": "camera", "provided_by": "user", "device_id": company},
    )
    assert (res.status_code, _code_of(res)) == (422, "port_not_for_company")
    # An admin cannot wire somebody's personal device to a company port.
    res = _bind(agents, personal, "boss", port="door")
    assert res.status_code == 404
    # A user cannot wire a company device as their own.
    res = _bind(agents, company, port="mine")
    assert res.status_code == 404


def test_company_port_is_not_overridden_at_run_time(agents):
    """A stale personal row on a company port is ignored on every call."""
    from src.data.engine import get_async_session_maker
    from src.data.ids import new_uuid7_str
    from src.data.models import DeviceBinding

    _n1, personal = _device(agents, name="Phone")
    _n2, company = _device(agents, "boss", name="Entrance")
    assert _bind(agents, company, "boss").status_code == 200
    from src.access import store

    agents.call(
        store.set_user_rules,
        agents.ids["alice"],
        {
            "chat_feature": {"allow": ["devices"]},
            "profile": {"allow": [AGENT]},
            "device": {"allow": [company]},
        },
    )

    async def forge():
        async with get_async_session_maker()() as session:
            session.add(
                DeviceBinding(
                    id=new_uuid7_str(),
                    tenant_id="default",
                    profile_slug=AGENT,
                    port_name="door",
                    device_id=personal,
                    scope=agents.ids["alice"],
                )
            )
            await session.commit()

    agents.call(forge)
    from src.devices import actions

    port = agents.call(actions.resolve, _turn(agents), "door", ())
    assert port.child.id == company


def test_another_user_and_tenant_see_nothing(agents):
    """Bob cannot bind Alice's camera; a definition of another tenant is none."""
    from src.devices import ports

    node, child = _device(agents)
    assert _bind(agents, child).status_code == 200
    assert _bind(agents, child, "bob").status_code == 404
    assert _connect(agents, node, "bob").status_code == 404
    assert _agent_list(agents, "bob")["items"][0]["ports"][0]["connected"] is None
    assert _resolve(agents, "bob") == "device_not_connected"

    assert agents.call(ports.list_definitions, "other-tenant") == []
    res = agents.call(ports.get_definition, "other-tenant", AGENT, "door")
    assert res is None


def test_admin_view_never_says_who_connected(agents):
    """A user port shows a count only."""
    _node, child = _device(agents, name="Secret phone")
    assert _bind(agents, child).status_code == 200
    res = agents.client.get(ADMIN, headers=agents.h["boss"])
    item = res.json()["items"][0]
    assert item["device"] is None
    assert item["users_connected"] == 1
    for secret in ("Secret phone", "alice", agents.ids["alice"], child):
        assert secret not in res.text


def test_changing_a_definition_drops_what_no_longer_fits(agents):
    """Another kind or side removes the binding; the same ones keep it."""
    _node, child = _device(agents)
    assert _bind(agents, child).status_code == 200

    def mine():
        res = agents.client.get("/v1/me/devices/ports", headers=agents.h["alice"])
        return [p["port"] for p in res.json()["items"]]

    _define(agents, "door", "user", required=True, consent_min="ask")
    assert mine() == ["door"]
    _define(agents, "door", "user", kind="microphone")
    assert mine() == []

    _define(agents, "door", "user")
    assert _bind(agents, child).status_code == 200
    _define(agents, "door", "company")
    assert mine() == []

    _define(agents, "door", "user")
    assert _bind(agents, child).status_code == 200
    res = agents.client.delete(f"{ADMIN}/door", headers=agents.h["boss"])
    assert res.status_code == 200
    assert mine() == []
    assert _resolve(agents) == "device_not_connected"


def test_consent_minimum_only_tightens(agents):
    """``never`` on the port beats a permissive device policy."""
    from src.devices import actions
    from src.devices.errors import DeviceError

    node, child = _device(agents, consent_policy="station")
    _define(agents, "door", "user", consent_min="never")
    assert _bind(agents, child).status_code == 200

    async def shoot():
        port = await actions.resolve(_turn(agents), "door", ("camera.snapshot",))
        await actions.invoke(_turn(agents), port, "camera.snapshot", {})

    with pytest.raises(DeviceError) as refused:
        agents.call(shoot)
    assert refused.value.code == "permission_denied"


def test_personal_kinds_are_enforced_everywhere(agents):
    """A kind taken away stops working; ``[]`` stops pairing too."""
    node, child = _device(agents)
    assert _bind(agents, child).status_code == 200
    assert _resolve(agents) == ""

    assert _settings(agents, personal_kinds=["microphone"])["personal_kinds"] == [
        "microphone"
    ]
    assert _resolve(agents) == "device_not_connected"
    res = _bind(agents, child)
    assert (res.status_code, _code_of(res)) == (403, "personal_devices_disabled")
    assert _agent_list(agents)["items"][0]["unavailable"] == ["camera"]

    _settings(agents, personal_kinds=[])
    for res in (
        agents.client.post("/v1/me/devices/pairing-codes", headers=agents.h["alice"]),
        _bind(agents, child),
        _connect(agents, node),
    ):
        assert (res.status_code, _code_of(res)) == (403, "personal_devices_disabled")
    # Company devices are not personal ones.
    _code(agents, "boss")

    res = agents.client.put(
        "/admin/device-settings",
        headers=agents.h["boss"],
        json={"personal_kinds": ["toaster"]},
    )
    assert res.status_code == 422


# --- connect in one step -------------------------------------------------------------


def _phone(env, children=(CAMERA, MIC)) -> FakeNode:  # noqa: F811
    node = FakeNode(env.client, children=list(children))
    assert node.pair(_code(env)).status_code == 200
    res = env.client.post(
        f"/v1/me/devices/{node.node_id}/approve",
        headers=env.h["alice"],
        json={"confirmation_code": node.confirmation},
    )
    assert res.status_code == 200, res.text
    return node


def _children(env, node) -> dict:  # noqa: F811
    res = env.client.get(f"/v1/me/devices/{node.node_id}", headers=env.h["alice"])
    return {c["key"]: c for c in res.json()["children"]}


def test_connect_approves_the_minimum_and_binds(agents):
    """Children matched by kind get one capability, consent ``ask``."""
    _define(agents, "eyes", "user")
    _define(agents, "ears", "user", kind="microphone")
    _define(agents, "voice", "user", kind="speaker")
    _define(agents, "door", "company")
    node = _phone(agents)

    res = _connect(agents, node)
    assert res.status_code == 200, res.text
    assert res.json() == {
        "connected": ["ears", "eyes"],
        "missing": ["voice"],
        "reasons": {"voice": "no_device"},
    }
    children = _children(agents, node)
    assert children["cam-1"]["granted_capabilities"] == ["camera.snapshot"]
    assert children["cam-1"]["granted_events"] == []
    assert children["cam-1"]["consent_policy"] == "ask"
    assert children["mic-1"]["granted_capabilities"] == ["mic.record"]
    assert _resolve(agents, device="eyes") == ""
    operations = [op for op, _ in _audit(agents)]
    assert operations.count("device.child.approve") == 2
    assert operations.count("device.binding.set") == 2


def test_connect_never_widens_an_approved_child(agents):
    """An approved camera keeps its grants and policy."""
    _define(agents, "eyes", "user")
    node = _phone(agents)
    _approve_child(
        agents, node, consent_policy="never", events=["vision.person_entered"]
    )
    assert _connect(agents, node).json()["connected"] == ["eyes"]
    camera = _children(agents, node)["cam-1"]
    assert camera["consent_policy"] == "never"
    assert camera["granted_events"] == ["vision.person_entered"]


def test_connect_with_an_explicit_choice_is_all_or_nothing(agents):
    """A wrong kind or a company port refuses the whole request."""
    _define(agents, "eyes", "user")
    _define(agents, "ears", "user", kind="microphone")
    _define(agents, "door", "company")
    node = _phone(agents)
    cam = _children(agents, node)["cam-1"]["id"]

    res = _connect(agents, node, ports={"eyes": cam, "ears": cam})
    assert (res.status_code, _code_of(res)) == (409, "port_kind_mismatch")
    assert _children(agents, node)["cam-1"]["approval_state"] == "pending"

    res = _connect(agents, node, ports={"door": cam})
    assert (res.status_code, _code_of(res)) == (403, "port_not_for_users")
    res = _connect(agents, node, ports={"eyes": "dev_nope"})
    assert res.status_code == 404


def test_connect_needs_an_approved_node_and_a_usable_agent(agents):
    _define(agents, "eyes", "user")
    pending = FakeNode(agents.client)
    assert pending.pair(_code(agents)).status_code == 200
    res = _connect(agents, pending)
    assert (res.status_code, _code_of(res)) == (409, "node_not_approved")

    res = agents.client.post(
        f"/v1/me/devices/{pending.node_id}/connect",
        headers=agents.h["alice"],
        json={"agent": "other_agent"},
    )
    assert (res.status_code, _code_of(res)) == (404, "agent_not_found")


def test_agent_list_shows_my_ports_only(agents):
    """Company ports and other people's devices are not in the list."""
    _define(agents, "eyes", "user", required=True, description="Your camera")
    _define(agents, "door", "company")
    body = _agent_list(agents)
    assert body["personal_kinds"] == ["camera", "microphone", "speaker", "display"]
    (agent,) = body["items"]
    assert agent["slug"] == AGENT and agent["ready"] is False
    assert [p["name"] for p in agent["ports"]] == ["eyes"]
    assert agent["ports"][0]["description"] == "Your camera"

    node = _phone(agents)
    assert _connect(agents, node).status_code == 200
    (agent,) = _agent_list(agents)["items"]
    assert agent["ready"] is True and agent["unavailable"] == []
    assert agent["ports"][0]["connected"]["node_id"] == node.node_id


def test_device_list_names_the_empty_ports(agents):
    """The agent learns what a person could connect."""
    from src.devices import actions

    _define(agents, "eyes", "user")
    assert agents.call(actions.list_devices, _turn(agents)) == [
        {
            "device": "eyes",
            "class": "camera",
            "connected": False,
            "provided_by": "user",
        }
    ]


# --- private agents ----------------------------------------------------------------


def test_private_agent_ports_belong_to_the_owner(agents, monkeypatch):
    from src.access import private_profiles

    monkeypatch.setattr(
        private_profiles, "is_private_slug", lambda slug: slug.startswith("usr_")
    )
    monkeypatch.setattr(
        "src.api.v1.me_device_ports.can_use_profile",
        lambda principal, slug: (
            not slug.startswith("usr_") or principal.user_row_id == agents.ids["alice"]
        ),
    )
    url = "/v1/me/devices/agents/usr_a_mine/ports/eyes"
    res = agents.client.put(url, headers=agents.h["alice"], json={"kind": "camera"})
    assert res.status_code == 200, res.text
    assert res.json()["provided_by"] == "user"

    body = {"kind": "camera", "provided_by": "company"}
    res = agents.client.put(url, headers=agents.h["alice"], json=body)
    assert res.status_code == 422
    res = agents.client.put(url, headers=agents.h["bob"], json={"kind": "camera"})
    assert res.status_code == 404
    # A global agent is defined by admins only.
    res = agents.client.put(
        f"/v1/me/devices/agents/{AGENT}/ports/eyes",
        headers=agents.h["alice"],
        json={"kind": "camera"},
    )
    assert res.status_code == 404
    # Admins do not manage private agents.
    res = agents.client.get("/admin/devices/ports/usr_a_mine", headers=agents.h["boss"])
    assert res.status_code == 404
    assert agents.client.delete(url, headers=agents.h["alice"]).status_code == 200


def test_port_routes_need_the_admin_area(agents):
    for method, url in (
        ("get", ADMIN),
        ("put", f"{ADMIN}/door"),
        ("delete", f"{ADMIN}/door"),
        ("post", f"{ADMIN}/door/test"),
        ("get", "/admin/devices/readiness"),
        ("post", "/admin/devices/readiness/vision-test"),
        ("get", "/admin/devices/test-media/x"),
    ):
        res = getattr(agents.client, method)(url, headers=agents.h["alice"])
        assert res.status_code == 403, (method, url, res.text)


# --- tools and cache key ------------------------------------------------------------


def test_tools_follow_ports_and_change_the_cache_key(agents):
    from src.devices import ports

    plain = SimpleNamespace(slug=AGENT, native_tool_groups=["web_research", "devices"])
    assert ports.with_device_tools(plain, []).native_tool_groups == ["web_research"]
    assert plain.native_tool_groups == ["web_research", "devices"]

    def current():
        return agents.call(ports.list_definitions, "default")

    assert ports.signature(current()) == ""
    _define(agents, "eyes")
    first = ports.signature(current())
    assert first
    assert ports.with_device_tools(
        SimpleNamespace(native_tool_groups=[]), current()
    ).native_tool_groups == ["devices"]
    _define(agents, "eyes", consent_min="never")
    assert ports.signature(current()) not in ("", first)


# --- readiness --------------------------------------------------------------------


def _readiness(env, query=""):  # noqa: F811
    res = env.client.get(f"/admin/devices/readiness{query}", headers=env.h["boss"])
    assert res.status_code == 200, res.text
    return res


def _by_id(res) -> dict:
    return {c["id"]: c for c in res.json()["items"]}


def test_readiness_follows_the_ports_of_the_agent(agents):
    assert set(_by_id(_readiness(agents, f"?agent={AGENT}"))) == {
        "feature_enabled",
        "public_url",
        "public_url_reachable",
    }
    _define(agents, "ears", kind="microphone")
    assert "stt_model" in _by_id(_readiness(agents, f"?agent={AGENT}"))
    assert "vision_model" not in _by_id(_readiness(agents, f"?agent={AGENT}"))
    assert "vision_model" in _by_id(_readiness(agents))


def test_missing_transcription_model_blocks_listening(agents, monkeypatch):
    monkeypatch.setattr(
        "src.tools.audio_transcribe.find_local_model", lambda name: None
    )
    monkeypatch.setenv("AION_STT_LOCAL_MODEL", "small")
    _define(agents, "ears", kind="microphone")
    check = _by_id(_readiness(agents))["stt_model"]
    assert check["status"] == "missing"
    assert check["action"] == {
        "kind": "download_stt_model",
        "model": "small",
        "size_bytes": 486_000_000,
        "allowed": True,
    }
    item = agents.client.get(ADMIN, headers=agents.h["boss"]).json()["items"][0]
    assert item["status"] == "requirements_missing"
    assert _agent_list(agents)["items"][0]["unavailable"] == ["microphone"]


def test_missing_library_gives_the_command(agents, monkeypatch):
    monkeypatch.setattr("src.tools.audio_transcribe._has_module", lambda name: False)
    check = _by_id(_readiness(agents))["stt_engine"]
    assert check["action"]["kind"] == "install_dependency"
    assert check["action"]["command"].startswith("pip install")


def test_readiness_leaks_nothing(agents, monkeypatch):
    """No key, internal address, path or hand-set model name in the answer."""
    monkeypatch.setenv("AION_STT_LOCAL_MODEL", "/srv/private/whisper")
    monkeypatch.setattr(
        "src.tools.audio_transcribe.find_local_model", lambda name: None
    )
    monkeypatch.setenv("AION_API_URL", "http://10.1.2.3:8000/v1")
    monkeypatch.setenv("AION_API_KEY", "sk-secret-value")
    text = _readiness(agents).text
    for secret in ("10.1.2.3", "sk-secret-value", "/srv/private"):
        assert secret not in text


def test_vision_is_tested_only_on_demand(agents, monkeypatch):
    from src.devices import vision

    asked = []

    async def describe(picture, mime, question, provider):
        asked.append(mime)
        return "Red."

    async def endpoint(provider):
        return "http://llm.internal", "model-a", "k", 5

    monkeypatch.setattr(vision, "describe", describe)
    monkeypatch.setattr(vision, "_endpoint", endpoint)
    assert _by_id(_readiness(agents))["vision_model"]["status"] == "unknown"
    assert asked == []
    res = agents.client.post(
        "/admin/devices/readiness/vision-test", headers=agents.h["boss"]
    )
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is True and asked == ["image/png"]
    assert _by_id(_readiness(agents))["vision_model"]["status"] == "ok"

    # Another model: the old outcome says nothing about it.
    async def other(provider):
        return "http://llm.internal", "model-b", "k", 5

    monkeypatch.setattr(vision, "_endpoint", other)
    assert _by_id(_readiness(agents))["vision_model"]["status"] == "unknown"


# --- the Test button ---------------------------------------------------------------


def test_company_port_test(agents):
    node, child = _device(agents, "boss", name="Entrance")
    assert _bind(agents, child, "boss").status_code == 200
    test = f"{ADMIN}/door/test"

    res = agents.client.post(test, headers=agents.h["boss"])
    assert res.json()["ok"] is False  # offline
    assert node.session().status_code == 200
    node.connect()
    node.wait(lambda: node.streams)
    res = agents.client.post(test, headers=agents.h["boss"])
    body = res.json()
    assert body["ok"] is True, body
    media = agents.client.get(body["media_url"], headers=agents.h["boss"])
    assert media.status_code == 200
    assert media.headers["content-type"] == "image/jpeg"
    captures = [p for op, p in _audit(agents) if op == "device.capture"]
    assert len(captures) == 2 and all('"attended": true' in c for c in captures)

    _define(agents, "mine", "user")
    res = agents.client.post(f"{ADMIN}/mine/test", headers=agents.h["boss"])
    assert (res.status_code, _code_of(res)) == (422, "port_not_for_company")


# --- listening never downloads a model ---------------------------------------------

_WAV = b"RIFF$\x00\x00\x00WAVEfmt " + b"\x00" * 24


def _mic(env, who):  # noqa: F811
    """An online microphone node with its device approved."""
    node = _approved_node(env, who, children=[dict(MIC)])
    child = _approve_child(env, node, who, capabilities=["mic.record"], events=[])
    node.handlers["mic.record"] = lambda params: {
        "mediaId": node.upload(_WAV, "audio/wav", "mic-1").json()["mediaId"]
    }
    assert node.session().status_code == 200
    node.connect()
    # No events are granted, so no stream opens: wait until the device is online.
    base = "/admin/devices" if who == "boss" else "/v1/me/devices"
    node.wait(
        lambda: env.client.get(f"{base}/{node.node_id}", headers=env.h[who]).json()[
            "online"
        ]
    )
    return node, child


@pytest.fixture()
def no_model(agents, monkeypatch):
    """Local transcription whose model is not on disk; any download fails the test."""
    downloads: list = []

    def download(name):
        downloads.append(name)
        raise AssertionError("a model download was started")

    monkeypatch.setattr(
        "src.tools.audio_transcribe.find_local_model", lambda name: None
    )
    monkeypatch.setattr("src.tools.audio_transcribe.download_local_model", download)
    return downloads


def test_microphone_port_test_without_model_records_nothing(agents, no_model):
    node, child = _mic(agents, "boss")
    _define(agents, "ears", "company", kind="microphone", device_id=child)

    res = agents.client.post(f"{ADMIN}/ears/test", headers=agents.h["boss"])

    assert res.json()["error"]["code"] == "transcription_unavailable", res.text
    assert node.calls == [] and no_model == []
    assert not [op for op, _ in _audit(agents) if op == "device.capture"]


def test_device_listen_without_model_records_nothing(agents, no_model):
    from src.runtime.context import clear_context, set_context
    from src.runtime.native_tools.device_tools import build_device_listen_tool

    node, child = _mic(agents, "alice")
    _define(agents, "ears", "user", kind="microphone")
    res = agents.client.put(
        f"{MINE}/ears", headers=agents.h["alice"], json={"device_id": child}
    )
    assert res.status_code == 200, res.text
    profile = SimpleNamespace(slug=AGENT, llm=None)
    tool = build_device_listen_tool("sess-1", agents.ids["alice"], profile)
    set_context("sess-1", None, None, None, message_source="user_input")
    try:
        out = json.loads(tool.function(device="ears"))
    finally:
        clear_context()

    assert out["error"] == "transcription_unavailable", out
    assert node.calls == [] and no_model == []


@pytest.mark.parametrize(
    "outcome, expected",
    [
        ({"ok": False, "error": "empty"}, {"ok": True, "transcript": ""}),
        ({"ok": False, "error": "engine_failed"}, {"ok": False}),
    ],
)
def test_microphone_port_test_reports_what_was_heard(
    agents, monkeypatch, outcome, expected
):
    """Silence is a successful test with an empty transcript; a failure is one."""

    async def transcribe(*_args, **_kwargs):
        return outcome

    monkeypatch.setattr(
        "src.tools.audio_transcribe.transcribe_audio_to_text", transcribe
    )
    _node, child = _mic(agents, "boss")
    _define(agents, "ears", "company", kind="microphone", device_id=child)

    body = agents.client.post(f"{ADMIN}/ears/test", headers=agents.h["boss"]).json()

    assert {k: body.get(k) for k in expected} == expected, body
    if not expected["ok"]:
        assert body["error"]["code"] == "transcription_failed"


def test_recordings_are_transcribed_in_the_configured_language(agents, monkeypatch):
    """Port test and ``device_listen`` pass ``AION_STT_LANGUAGE`` to the engine."""
    from src.runtime.context import clear_context, set_context
    from src.runtime.native_tools.device_tools import build_device_listen_tool

    languages: list = []

    async def transcribe(*_args, **kwargs):
        languages.append(kwargs.get("language"))
        return {"ok": True, "text": "ciao", "language": kwargs.get("language")}

    monkeypatch.setenv("AION_STT_LANGUAGE", "it")
    monkeypatch.setattr(
        "src.tools.audio_transcribe.transcribe_audio_to_text", transcribe
    )
    _node, child = _mic(agents, "boss")
    _define(agents, "ears", "company", kind="microphone", device_id=child)

    res = agents.client.post(f"{ADMIN}/ears/test", headers=agents.h["boss"])
    assert res.json()["ok"] is True, res.text
    tool = build_device_listen_tool(
        "sess-1", agents.ids["boss"], SimpleNamespace(slug=AGENT, llm=None)
    )
    set_context("sess-1", None, None, None, message_source="user_input")
    try:
        out = json.loads(tool.function(device="ears"))
    finally:
        clear_context()

    assert out["ok"] is True, out
    assert languages == ["it", "it"]


def test_a_black_picture_is_reported(agents):
    """The Node's ``picture_black`` warning reaches the port test; others do not."""
    node, child = _device(agents, "boss", name="Entrance")
    assert _bind(agents, child, "boss").status_code == 200
    node.session()
    node.connect()
    node.wait(lambda: node.streams)
    for sent, expected in (("picture_black", "picture_black"), ("do this", None)):
        node.handlers["camera.snapshot"] = lambda params: {
            **node._snapshot(params),
            "warning": sent,
        }
        body = agents.client.post(f"{ADMIN}/door/test", headers=agents.h["boss"]).json()
        assert (body["ok"], body.get("warning")) == (True, expected), body
