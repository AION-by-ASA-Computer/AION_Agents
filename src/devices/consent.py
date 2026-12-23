"""Capture consent: may this call take a picture / record now, and must the
person in front of the device be asked first?

The policy of a device (``ask`` / ``session`` / ``station`` / ``never``) can
only be tightened by the port it is bound to. ``ask`` is answered *on the
device*; an unattended turn (schedule, automation, sub-agent) has nobody to
answer for, so it is refused before anything reaches the Node.
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v

GRANTED = "granted"
ASK = "ask"

# (session, device, capability) already confirmed under the ``session`` policy.
# In process: after a restart the person is simply asked again.
_confirmed: Dict[Tuple[str, str, str], bool] = {}
_MAX_CONFIRMED = 5000


def effective_policy(device_policy: str, port_policy: Optional[str]) -> str:
    """Strictest of the two (order of ``CONSENT_POLICIES``)."""
    order = v.CONSENT_POLICIES
    known = [p for p in (device_policy, port_policy) if p in order]
    if not known:
        return v.CONSENT_ASK
    return max(known, key=order.index)


def resolve(
    device_policy: str,
    *,
    phone_unattended: bool = False,
    binding_policy: Optional[str] = None,
    port_min: Optional[str] = None,
) -> Tuple[str, str]:
    """``(policy, source)`` in force: the single place that combines the rules.

    ``phone_unattended`` (the person holding a personal node switched questions
    off) turns the device's own ``ask`` / ``session`` into ``station``; it never
    lifts ``never``. The binding and the port can then only make it stricter.
    ``source`` says which of ``device`` / ``phone`` / ``binding`` / ``port``
    decided.
    """
    policy, source = effective_policy(device_policy, None), "device"
    if phone_unattended and policy in (v.CONSENT_ASK, v.CONSENT_SESSION):
        policy, source = v.CONSENT_STATION, "phone"
    for name, stricter in (("binding", binding_policy), ("port", port_min)):
        if stricter and effective_policy(policy, stricter) != policy:
            policy, source = effective_policy(policy, stricter), name
    return policy, source


def needs_consent(tool: str) -> bool:
    """Capture tools, and vendor tools whose effect we cannot know."""
    return tool in v.CAPTURE_TOOLS or tool not in v.STANDARD_TOOLS


def decide(
    tool: str, policy: str, *, attended: bool, session_id: str, device_id: str
) -> str:
    """Value for ``_meta["com.aion-asa/consent"]``; raises when refused."""
    if not needs_consent(tool):
        return GRANTED
    if policy == v.CONSENT_NEVER:
        raise DeviceError("permission_denied", 403, "Capture is off for this device")
    if policy == v.CONSENT_STATION:
        return GRANTED
    if policy == v.CONSENT_SESSION and (session_id, device_id, tool) in _confirmed:
        return GRANTED
    if not attended:
        raise DeviceError(
            "user_declined", 403, "Unattended turns cannot ask for consent"
        )
    return ASK


def confirmed(tool: str, policy: str, session_id: str, device_id: str) -> None:
    """Remember a successful capture under the ``session`` policy."""
    if policy != v.CONSENT_SESSION or not needs_consent(tool):
        return
    while len(_confirmed) >= _MAX_CONFIRMED:
        _confirmed.pop(next(iter(_confirmed)))
    _confirmed[(session_id, device_id, tool)] = True


def reset_state() -> None:
    _confirmed.clear()
