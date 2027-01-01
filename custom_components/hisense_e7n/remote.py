"""Remote entity that sends VIDAA / 爱家 KEY_* codes.

Layout follows official Sony Bravia: unnamed entity on the same device,
``remote.send_command`` with ``num_repeats``. HomeKit TV / iOS Control
Center Remote is built from the media_player, not this entity.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from homeassistant.components.remote import RemoteEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback

import voluptuous as vol

try:
    from homeassistant.components.remote import (
        ATTR_DELAY_SECS,
        ATTR_NUM_REPEATS,
        DEFAULT_DELAY_SECS,
    )
except ImportError:  # pragma: no cover
    ATTR_DELAY_SECS = "delay_secs"
    ATTR_NUM_REPEATS = "num_repeats"
    DEFAULT_DELAY_SECS = 0.12

from .entity import HisenseTvEntity, tv_errors
from .hub import HisenseTvHub, hub_from_entry
from .keys import KEY_POWER, aijia_send_commands, normalize_key

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    hub = hub_from_entry(hass, entry)
    async_add_entities([HisenseTvRemote(hub, entry)])
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        "send_key",
        {vol.Required("key"): cv.string},
        "async_send_key_service",
    )
    platform.async_register_entity_service(
        "submit_code",
        {vol.Required("code"): cv.string},
        "async_submit_code",
    )


class HisenseTvRemote(HisenseTvEntity, RemoteEntity):
    """Send individual remote keys (works with Universal Remote Card).

    ``_attr_name = None`` matches official braviatv and tcl_tv: HA uses the
    device name and the remote platform default icon. ``send_command``
    accepts 爱家 ``KEY_*``, short aliases, HomeKit names (``arrow_up``),
    and Sony IRCC names (``Confirm``, ``Return``).
    """

    _attr_name = None

    def __init__(self, hub: HisenseTvHub, entry: ConfigEntry) -> None:
        super().__init__(hub, entry)
        self._attr_unique_id = f"{entry.entry_id}_remote"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.hub.remote_entity_id = self.entity_id

    @property
    def available(self) -> bool:
        # Home Assistant drops remote.send_command when the entity is
        # unavailable, with no error. LAN keys still work while MQTT is
        # down, so the remote stays callable and a failed send raises.
        return True

    @property
    def is_on(self) -> bool:
        return self.hub.tv.available

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.hub.async_turn_on()

    async def async_turn_off(self, **kwargs: Any) -> None:
        with tv_errors():
            await self.hub.client.async_turn_off()

    async def async_send_key_service(self, key: str) -> None:
        with tv_errors():
            await self.hub.async_send_key(normalize_key(key))

    async def async_submit_code(self, code: str) -> None:
        with tv_errors():
            await self.hub.client.async_submit_code(code)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        ble = self.hub.client.ble
        return {
            "commands": aijia_send_commands(),
            "ble_connected": bool(ble is not None and getattr(ble, "connected", False)),
        }

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        repeats = int(kwargs.get(ATTR_NUM_REPEATS) or kwargs.get("num_repeats") or 1)
        delay = float(
            kwargs.get(ATTR_DELAY_SECS)
            or kwargs.get("delay_secs")
            or DEFAULT_DELAY_SECS
        )
        if isinstance(command, str):
            names = [command]
        else:
            names = [str(item) for item in command]
        with tv_errors():
            first = True
            for _ in range(max(1, repeats)):
                for raw in names:
                    if not first and delay:
                        await asyncio.sleep(delay)
                    first = False
                    key = normalize_key(str(raw))
                    if key == KEY_POWER and not self.hub.client.state.available:
                        await self.hub.async_turn_on()
                    else:
                        await self.hub.async_send_key(key)
