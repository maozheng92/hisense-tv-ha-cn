"""TV media player for Hisense E7N Pro.

Layout follows official Sony Bravia ``braviatv``: unnamed TV entity,
``PARALLEL_UPDATES = 1``, ON/OFF state, ``source`` always a ``source_list``
title, and apps opened from the media browser rather than the input list.
Built-in speakers use the Sony volume slider. HDMI eARC keeps volume +/-.

爱家 我的应用 is a cloud column; the media browser is always advertised
so more-info keeps 「浏览媒体」. iOS Control Center Remote keys arrive as
``homekit_tv_remote_key_pressed``.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaClass,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

try:
    from homeassistant.components.media_player.errors import BrowseError
except ImportError:  # pragma: no cover
    BrowseError = HomeAssistantError  # type: ignore[misc,assignment]

try:
    from homeassistant.exceptions import ServiceValidationError
except ImportError:  # pragma: no cover
    ServiceValidationError = HomeAssistantError  # type: ignore[misc,assignment]

from .aijia_account import status_text as aijia_status_text
from .apps import (
    app_media_id,
    app_summary,
    default_launch_apps,
    format_app_title,
    resolve_app,
)
from .const import EVENT_HOMEKIT_TV_REMOTE_KEY_PRESSED
from .volume_ocr import AUDIO_EARC, AUDIO_OUTPUTS, AUDIO_SPEAKER
from .custom_sources import resolve_reported_source
from .entity import HisenseTvEntity, tv_errors
from .hub import HisenseTvHub, hub_from_entry
from .keys import (
    KEY_CHANNELDOWN,
    KEY_CHANNELUP,
    KEY_PAUSE,
    KEY_PLAY,
    KEY_STOP,
    KEY_VOLUMEDOWN,
    KEY_VOLUMEUP,
    normalize_key,
)

_LOGGER = logging.getLogger(__name__)
_HINT_MEDIA_IDS = frozenset({"apps", "aijia-login", "apps-hint", "apps-refresh"})

PARALLEL_UPDATES = 1

# VOLUME_SET is added only in 内置音箱 mode. HDMI eARC stays VOLUME_STEP.
# Otherwise the same mask as braviatv, plus sound-mode switching.
_BASE_SUPPORT = (
    MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.SELECT_SOUND_MODE
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    hub = hub_from_entry(hass, entry)
    async_add_entities([HisenseTvMediaPlayer(hub, entry)])
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        "launch_app",
        {
            vol.Required("name"): cv.string,
            vol.Optional("url"): cv.string,
        },
        "async_launch_app_service",
    )
    platform.async_register_entity_service(
        "refresh_apps",
        {},
        "async_refresh_apps_service",
    )


class HisenseTvMediaPlayer(HisenseTvEntity, RestoreEntity, MediaPlayerEntity):
    """One E7N Pro as a Home Assistant TV, matching official braviatv."""

    _attr_device_class = MediaPlayerDeviceClass.TV
    _attr_name = None
    _attr_source: str | None = None
    _attr_source_list: list[str] | None = None
    _attr_sound_mode_list = list(AUDIO_OUTPUTS)

    def __init__(self, hub: HisenseTvHub, entry: ConfigEntry) -> None:
        super().__init__(hub, entry)
        self._attr_unique_id = f"{entry.entry_id}_media_player"
        self._apply_hub_source()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.hub.media_player_entity_id = self.entity_id
        last = await self.async_get_last_state()
        if last is not None and not self.hub.selected_source:
            restored = last.attributes.get("source")
            if isinstance(restored, str) and restored.strip():
                self.hub.selected_source = restored.strip()
        self._apply_hub_source()
        self.async_on_remove(
            self.hass.bus.async_listen(
                EVENT_HOMEKIT_TV_REMOTE_KEY_PRESSED,
                self._async_homekit_tv_remote_key,
            )
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self._apply_hub_source()
        super()._handle_coordinator_update()

    def _apply_hub_source(self) -> None:
        # Sony Bravia: source is always a title from source_list. HomeKit TV
        # only moves Active Identifier when attributes.source is in source_list.
        # Replace the list only when the names change so HomeKit does not rebuild.
        names = list(self.hub.visible_source_names)
        cached = names or None
        if self._attr_source_list != cached:
            self._attr_source_list = cached
        lookup = names
        self._attr_source = resolve_reported_source(
            self.hub.selected_source, lookup
        ) or resolve_reported_source(self.hub.tv.source_name, lookup)

    @property
    def state(self) -> MediaPlayerState:
        tv = self.hub.tv
        if not tv.available or not tv.power_on:
            return MediaPlayerState.OFF
        return MediaPlayerState.ON

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        flags = _BASE_SUPPORT
        if self.hub.speaker_mode:
            flags |= MediaPlayerEntityFeature.VOLUME_SET
        return flags

    @property
    def sound_mode(self) -> str | None:
        return self.hub.audio_output

    @property
    def volume_level(self) -> float | None:
        if self.hub.speaker_mode:
            level = self.hub.reported_speaker_volume
            if level is not None:
                return max(0.0, min(1.0, level / 100.0))
        volume = self.hub.tv.volume
        if volume is None:
            return None
        return max(0.0, min(1.0, volume / 100.0))

    @property
    def is_volume_muted(self) -> bool | None:
        """OpenCV mute-icon match when configured, else MQTT ``volumechange``."""
        tv = self.hub.tv
        if not tv.available:
            return None
        return self.hub.reported_muted

    @property
    def media_title(self) -> str | None:
        if self.state != MediaPlayerState.ON:
            return None
        tv = self.hub.tv
        kind = (tv.statetype or "").lower()
        if kind == "livetv":
            return tv.source_name or "TV"
        if kind == "app" or tv.current_app:
            return tv.current_app or self.hub.last_app or "Smart TV"
        return self.source

    @property
    def media_channel(self) -> str | None:
        if self.state != MediaPlayerState.ON:
            return None
        if (self.hub.tv.statetype or "").lower() != "livetv":
            return None
        return self.hub.tv.source_name or "TV"

    @property
    def media_content_id(self) -> str | None:
        if self.state != MediaPlayerState.ON:
            return None
        tv = self.hub.tv
        kind = (tv.statetype or "").lower()
        if kind == "livetv":
            return tv.source_id or tv.source_name
        if kind == "app" or tv.current_app:
            app = resolve_app(tv.apps, tv.current_app or "")
            if app is not None:
                return app_media_id(app) or tv.current_app
            return tv.current_app or self.hub.last_app
        return None

    @property
    def media_content_type(self) -> MediaType | None:
        if self.state != MediaPlayerState.ON:
            return None
        tv = self.hub.tv
        kind = (tv.statetype or "").lower()
        if kind == "livetv":
            return MediaType.CHANNEL
        if kind == "app" or tv.current_app:
            return MediaType.APP
        return None

    @property
    def source(self) -> str | None:
        return self._attr_source

    @property
    def source_list(self) -> list[str] | None:
        return self._attr_source_list

    async def async_turn_on(self) -> None:
        await self.hub.async_turn_on()

    async def async_turn_off(self) -> None:
        with tv_errors():
            await self.hub.client.async_turn_off()

    async def async_volume_up(self) -> None:
        await self.hub.async_volume_step(1)
        self.async_write_ha_state()

    async def async_volume_down(self) -> None:
        await self.hub.async_volume_step(-1)
        self.async_write_ha_state()

    async def async_set_volume_level(self, volume: float) -> None:
        with tv_errors():
            await self.hub.async_set_speaker_volume(round(volume * 100))
        self.async_write_ha_state()

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        wanted = sound_mode.strip()
        if wanted not in AUDIO_OUTPUTS:
            folded = wanted.casefold().replace(" ", "")
            if folded in {"内置音箱", "电视扬声器", "speaker", "tvspeaker"}:
                wanted = AUDIO_SPEAKER
            elif "earc" in folded or folded in {"hdmiarc", "arc"}:
                wanted = AUDIO_EARC
            else:
                raise ServiceValidationError(
                    f"Unknown audio output {sound_mode!r}; use 内置音箱 or HDMI eARC"
                )
        with tv_errors():
            await self.hub.async_select_audio_output(wanted)
        self.async_write_ha_state()

    async def async_mute_volume(self, mute: bool) -> None:
        with tv_errors():
            await self.hub.async_set_mute(mute)
        self.async_write_ha_state()

    async def async_media_play(self) -> None:
        await self._async_send_media_key(KEY_PLAY)

    async def async_media_pause(self) -> None:
        await self._async_send_media_key(KEY_PAUSE)

    async def async_media_play_pause(self) -> None:
        """Toggle play/pause. Sony Bravia sends pause; this TV has separate keys."""
        kind = (self.hub.tv.statetype or "").lower()
        key = KEY_PLAY if "pause" in kind else KEY_PAUSE
        await self._async_send_media_key(key)

    async def async_media_stop(self) -> None:
        await self._async_send_media_key(KEY_STOP)

    async def async_media_next_track(self) -> None:
        await self._async_send_media_key(KEY_CHANNELUP)

    async def async_media_previous_track(self) -> None:
        await self._async_send_media_key(KEY_CHANNELDOWN)

    async def _async_send_media_key(self, key: str) -> None:
        with tv_errors():
            await self.hub.async_send_key(key)

    async def _async_homekit_tv_remote_key(self, event: Event) -> None:
        """Map iOS Control Center Remote D-pad keys onto VIDAA KEY_* codes."""
        data = event.data or {}
        allowed = {self.entity_id, self.hub.remote_entity_id}
        allowed.discard(None)
        if data.get("entity_id") not in allowed:
            return
        key_name = data.get("key_name")
        if not isinstance(key_name, str):
            return
        try:
            key = normalize_key(key_name)
        except ValueError:
            return
        try:
            await self.hub.async_send_key(key)
        except (HomeAssistantError, ConnectionError, OSError, RuntimeError):
            return

    async def async_select_source(self, source: str) -> None:
        names = list(self.source_list or [])
        resolved = resolve_reported_source(source, names) or source
        with tv_errors():
            await self.hub.async_select_source(resolved)

    async def async_launch_app_service(self, name: str, url: str | None = None) -> None:
        with tv_errors():
            await self.hub.async_launch_app(name, url)

    async def async_refresh_apps_service(self) -> None:
        with tv_errors():
            await self.hub.async_refresh_apps()

    async def async_play_media(
        self, media_type: str, media_id: str, **kwargs: Any
    ) -> None:
        if media_type not in (MediaType.APP, "app", MediaType.APPS, "apps"):
            raise ServiceValidationError(
                f"Unsupported media type {media_type!r}; use app"
            )
        await self._async_ensure_cloud_apps(force=media_id in _HINT_MEDIA_IDS)
        if media_id in _HINT_MEDIA_IDS or media_id in ("", None):
            if self.hub.tv.apps:
                return
            raise ServiceValidationError(_apps_empty_message(self.hub))
        app = resolve_app(self.hub.tv.apps, media_id)
        if app is None:
            await self._async_ensure_cloud_apps(force=True)
            app = resolve_app(self.hub.tv.apps, media_id)
        if app is None:
            app = resolve_app(default_launch_apps(), media_id)
        if app is None:
            raise ServiceValidationError(
                f"Unknown app {media_id!r}; open Applications on this media player"
            )
        with tv_errors():
            await self.hub.async_launch_resolved_app(app)

    async def async_browse_media(
        self,
        media_content_type: str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        if not media_content_id:
            await self._async_ensure_cloud_apps()
            return await self._async_browse_root()
        if (
            media_content_id in _HINT_MEDIA_IDS
            or media_content_id == "apps"
            or media_content_type in (MediaType.APPS, "apps")
        ):
            return await self._async_browse_apps(
                expanded=True,
                force=media_content_id in ("apps-refresh", "aijia-login"),
            )
        raise BrowseError("Media not found")

    async def _async_browse_root(self) -> BrowseMedia:
        """Sony Bravia root: a directory whose first child is Applications."""
        return BrowseMedia(
            title=self.hub.device_name or "Hisense TV",
            media_class=MediaClass.DIRECTORY,
            media_content_id="",
            media_content_type="",
            can_play=False,
            can_expand=True,
            children=[await self._async_browse_apps(expanded=False)],
        )

    async def _async_browse_apps(
        self, *, expanded: bool, force: bool = False
    ) -> BrowseMedia:
        if not expanded:
            return BrowseMedia(
                title="Applications",
                media_class=MediaClass.DIRECTORY,
                media_content_id="apps",
                media_content_type=MediaType.APPS,
                can_play=False,
                can_expand=True,
                children_media_class=MediaClass.APP,
            )
        apps = list(self.hub.tv.apps)
        if not apps:
            await self._async_ensure_cloud_apps(force=force)
            apps = list(self.hub.tv.apps)
        children = [_app_item(app) for app in apps]
        if not children:
            children = [_app_item(app) for app in default_launch_apps()]
        if children:
            return BrowseMedia(
                title="Applications",
                media_class=MediaClass.APP,
                media_content_id="apps",
                media_content_type=MediaType.APPS,
                can_play=False,
                can_expand=True,
                children=children,
                children_media_class=MediaClass.APP,
            )
        return BrowseMedia(
            title="Applications",
            media_class=MediaClass.DIRECTORY,
            media_content_id="apps",
            media_content_type=MediaType.APPS,
            can_play=False,
            can_expand=True,
            children=[_apps_placeholder(self.hub.aijia_logged_in)],
            children_media_class=MediaClass.DIRECTORY,
        )

    async def _async_ensure_cloud_apps(self, force: bool = False) -> None:
        self.hub.sync_aijia_from_entry()
        if not self.hub.aijia_logged_in:
            return
        if self.hub.tv.apps and not force:
            return
        try:
            await self.hub.async_refresh_aijia_apps(force=force)
        except HomeAssistantError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.debug("爱家云刷新我的应用失败", exc_info=True)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        self.hub.sync_aijia_from_entry()
        tv = self.hub.client.state
        attrs: dict[str, Any] = {
            "statetype": tv.statetype,
            "auth_mode": tv.auth_mode,
            "source_id": tv.source_id,
            "power_on_mode": self.hub.power_on_mode,
            "current_app": tv.current_app,
            "aijia": aijia_status_text(
                self.hub.aijia,
                (self.hub.aijia.username if self.hub.aijia else "") or "",
            ),
            "aijia_account": (self.hub.aijia.username if self.hub.aijia else "") or None,
            "aijia_logged_in": self.hub.aijia_logged_in,
            "apps": [format_app_title(app) for app in tv.apps if format_app_title(app)],
            "installed_apps": [app_summary(app) for app in tv.apps],
            "custom_sources": [
                {
                    "name": item["name"],
                    "keys": list(item.get("keys") or []),
                    "buttons": list(item.get("buttons") or item.get("keys") or []),
                    **({"hidden": True} if item.get("hidden") else {}),
                    **(
                        {"识别关键字": item["识别关键字"]}
                        if item.get("识别关键字")
                        else {}
                    ),
                }
                for item in self.hub.custom_sources
            ],
        }
        # HA strips media_player.source while state is off. HomeKit reads
        # attributes.source, so keep the canonical source_list name here.
        current = self.source
        if current:
            attrs["source"] = current
        attrs["audio_output"] = self.hub.audio_output
        attrs["audio_outputs"] = [
            {
                "name": item["name"],
                "keys": list(item.get("keys") or []),
                "buttons": list(item.get("buttons") or item.get("keys") or []),
            }
            for item in self.hub.audio_outputs
        ]
        if self.hub.ocr_url:
            attrs["source_ocr"] = list(self.hub.ocr_texts)
            attrs["volume_ocr"] = list(self.hub.volume_ocr_texts)
        if self.hub.mute_match_url and self.hub.mute_match is not None:
            attrs["mute_match"] = {
                "matched": self.hub.mute_match.matched,
                "score": self.hub.mute_match.score,
                "template": self.hub.match_template,
            }
        return attrs


def _apps_empty_message(hub: HisenseTvHub) -> str:
    if hub.aijia_logged_in:
        account = (hub.aijia.username if hub.aijia else "") or ""
        who = f"（{account}）" if account else ""
        return (
            f"已登录爱家{who}，但没有拉到「我的应用」。"
            "请确认这台电视已绑定到该账号，并查看 Home Assistant 日志里的「爱家」。"
        )
    return "请在集成选项登录爱家账号后再打开「我的应用」。提交账号后令牌会立刻生效，不必等选项菜单里的「保存」。"


def _apps_placeholder(logged_in: bool) -> BrowseMedia:
    """Keep 浏览媒体 from rendering HA's empty 「没有项目」dialog.

    Must not be MediaType.APP: the more-info browser still calls play_media
    on APP rows even when can_play is False.
    """
    title = (
        "已登录爱家，点这里重新加载「我的应用」"
        if logged_in
        else "请在集成选项登录爱家账号以加载「我的应用」"
    )
    return BrowseMedia(
        title=title,
        media_class=MediaClass.DIRECTORY,
        media_content_id="apps-refresh",
        media_content_type=MediaType.APPS,
        can_play=False,
        can_expand=True,
    )


def _app_item(app: dict[str, Any]) -> BrowseMedia:
    icon = str(app.get("icon") or "")
    thumbnail = icon if icon.startswith("http") else None
    return BrowseMedia(
        title=format_app_title(app) or str(app.get("name") or ""),
        media_class=MediaClass.APP,
        media_content_id=app_media_id(app),
        media_content_type=MediaType.APP,
        can_play=True,
        can_expand=False,
        thumbnail=thumbnail,
    )
