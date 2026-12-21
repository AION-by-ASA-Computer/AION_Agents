"""Who may use a device.

* A **personal** device (``owner_user_id`` set) is usable by its owner only,
  while the owner has the chat feature ``devices``. Nobody else, super-admins
  included.
* A **company** device follows the ``device`` rules of ``access_grants``
  (groups and personal rules, nothing by default), decided by
  ``src/access/policy.py``.
"""

from __future__ import annotations

from src.access.policy import (
    FEATURE_DEVICES,
    RESOURCE_DEVICE,
    can,
    can_use_feature,
)
from src.access.principal import Principal
from src.data.models import Device


def can_use_device(principal: Principal, device: Device) -> bool:
    """True if ``principal`` may use this (child) device."""
    if device.owner_user_id:
        return principal.user_row_id == device.owner_user_id and can_use_feature(
            principal, FEATURE_DEVICES
        )
    return can(principal, "use", RESOURCE_DEVICE, device.id)
