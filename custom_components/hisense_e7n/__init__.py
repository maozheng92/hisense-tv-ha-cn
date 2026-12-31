"""Hisense E7N Pro local VIDAA MQTT integration."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .button_visibility import async_remove_legacy_button_entities
from .certs_util import resolve_cert_candidates
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_AUTH_MODE,
    CONF_AUDIO_OUTPUTS,
    CONF_CLIENT_CERT,
    CONF_CLIENT_KEY,
    CONF_CLIENT_UUID,
    CONF_CONTROL_USERNAME,
    CONF_CUSTOM_SOURCES,
    CONF_MATCH_DELAY,
    CONF_MATCH_TEMPLATE,
    CONF_MATCH_THRESHOLD,
    CONF_MATCH_URL,
    CONF_OCR_DELAY,
    CONF_OCR_POWER_ON_DELAY,
    CONF_OCR_URL,
    CONF_POWER_ON_BUTTON,
    CONF_POWER_ON_COMMAND,
    CONF_POWER_ON_DEVICE,
    CONF_POWER_ON_MODE,
    CONF_POWER_ON_REMOTE,
    CONF_VOLUME_DOWN_BUTTON,
    CONF_VOLUME_UP_BUTTON,
    CONF_REFRESH_TOKEN,
    CONF_SOURCE_KEY_DELAY,
    CONF_USE_SSL,
    DATA_CLIENT,
    DATA_COORDINATOR,
    DEFAULT_AUTH_MODE,
    DEFAULT_PORT,
    DEFAULT_SOURCE_KEY_DELAY,
    DOMAIN,
    PLATFORMS,
)
from .credentials import stable_client_uuid
from .hub import HisenseTvHub
from .power import normalize_power_on_entity
from .tv_client import HisenseTvClient

_LOGGER = logging.getLogger(__name__)

HisenseTvConfigEntry = ConfigEntry


async def async_setup(hass: HomeAssistant, _config: dict) -> bool:
    """Register the options-dialog footer script (TCL extra_js_url pattern)."""
    from .flow_ui import async_setup_flow_ui

    await async_setup_flow_ui(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one E7N Pro from a config entry."""
    from .flow_ui import async_setup_flow_ui

    await async_setup_flow_ui(hass)
    hass.data.setdefault(DOMAIN, {})

    data = {**entry.data, **entry.options}
    host = data[CONF_HOST]
    port = int(data.get(CONF_PORT, DEFAULT_PORT))
    uuid = stable_client_uuid(data.get(CONF_CLIENT_UUID), data.get(CONF_MAC))
    if uuid != data.get(CONF_CLIENT_UUID):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_CLIENT_UUID: uuid}
        )
    certfile = data.get(CONF_CLIENT_CERT)
    keyfile = data.get(CONF_CLIENT_KEY)
    cert_dir = Path(hass.config.config_dir) / "hisense_e7n" / entry.entry_id
    search_roots = [Path(hass.config.config_dir), Path(__file__).resolve().parents[2]]
    cert_pairs = await hass.async_add_executor_job(
        resolve_cert_candidates,
        cert_dir,
        certfile,
        keyfile,
        search_roots,
    )
    if cert_pairs:
        certfile, keyfile = cert_pairs[0]
    use_ssl = data.get(CONF_USE_SSL)
    if isinstance(use_ssl, str):
        use_ssl = use_ssl.lower() in {"1", "true", "yes"}

    power_on_button = normalize_power_on_entity(data.get(CONF_POWER_ON_BUTTON))
    power_on_remote = normalize_power_on_entity(data.get(CONF_POWER_ON_REMOTE))
    client = HisenseTvClient(
        host,
        port=port,
        uuid=uuid,
        tv_mac=data.get(CONF_MAC),
        auth_mode=data.get(CONF_AUTH_MODE, DEFAULT_AUTH_MODE),
        certfile=certfile,
        keyfile=keyfile,
        cert_pairs=cert_pairs,
        use_ssl=use_ssl,
        access_token=data.get(CONF_ACCESS_TOKEN),
        refresh_token=data.get(CONF_REFRESH_TOKEN),
        control_username=data.get(CONF_CONTROL_USERNAME),
        loop=hass.loop,
    )

    try:
        await client.async_connect()
    except ConnectionError as err:
        # Broker is down when the TV is fully off; still load if we can press
        # a power-on button or fall back to Wake-on-LAN.
        if not power_on_button and not power_on_remote and not data.get(CONF_MAC):
            raise ConfigEntryNotReady(f"Cannot reach Hisense TV at {host}:{port}") from err
        _LOGGER.warning(
            "TV at %s:%s is offline; turn-on will call %s (%s)",
            host,
            port,
            power_on_button or power_on_remote or data.get(CONF_MAC),
            err,
        )

    hub = HisenseTvHub(
        hass,
        client,
        data.get(CONF_NAME, host),
        entry,
        power_on_button=power_on_button,
    )
    hub.configure_power_on(
        mode=data.get(CONF_POWER_ON_MODE),
        button=power_on_button,
        remote=power_on_remote,
        command=data.get(CONF_POWER_ON_COMMAND),
        device=data.get(CONF_POWER_ON_DEVICE),
        mac=data.get(CONF_MAC),
    )
    hub.configure_volume_buttons(
        volume_up=data.get(CONF_VOLUME_UP_BUTTON),
        volume_down=data.get(CONF_VOLUME_DOWN_BUTTON),
    )
    hub.configure_custom_sources(
        data.get(CONF_CUSTOM_SOURCES),
        delay=data.get(CONF_SOURCE_KEY_DELAY, DEFAULT_SOURCE_KEY_DELAY),
    )
    hub.configure_audio_outputs(data.get(CONF_AUDIO_OUTPUTS))
    hub.configure_ocr(
        url=data.get(CONF_OCR_URL),
        delay=data.get(CONF_OCR_DELAY),
        power_on_delay=data.get(CONF_OCR_POWER_ON_DELAY),
    )
    hub.configure_mute_match(
        url=data.get(CONF_MATCH_URL),
        template=data.get(CONF_MATCH_TEMPLATE),
        threshold=data.get(CONF_MATCH_THRESHOLD),
        delay=data.get(CONF_MATCH_DELAY),
    )
    hub.configure_aijia(data)
    await hub.async_config_entry_first_refresh()
    try:
        await hub.async_refresh_aijia_apps()
    except Exception:  # noqa: BLE001
        _LOGGER.warning("爱家云我的应用加载失败，浏览媒体里会提示登录或列表为空", exc_info=True)
    async_remove_legacy_button_entities(hass, entry)

    entry.runtime_data = hub
    hass.data[DOMAIN][entry.entry_id] = {
        DATA_CLIENT: client,
        DATA_COORDINATOR: hub,
    }
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    from .config_flow import OPTIONS_FLOW_RELOADS

    if not OPTIONS_FLOW_RELOADS:
        entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    stored = hass.data[DOMAIN].pop(entry.entry_id, None)
    if stored and DATA_COORDINATOR in stored:
        stored[DATA_COORDINATOR].async_shutdown()
    if stored and DATA_CLIENT in stored:
        await stored[DATA_CLIENT].async_disconnect()
    if getattr(entry, "runtime_data", None) is not None:
        try:
            entry.runtime_data = None  # type: ignore[assignment]
        except (AttributeError, TypeError):
            pass
    return unload_ok


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
