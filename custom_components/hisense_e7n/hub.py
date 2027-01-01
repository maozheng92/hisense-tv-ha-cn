"""Runtime hub for one Hisense E7N Pro (TCL TclTvHub layout).

MQTT push still lands on DataUpdateCoordinator so existing CoordinatorEntity
rows keep working. Platforms read ``entry.runtime_data``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .aijia_account import (
    AijiaAuthError,
    AijiaError,
    AijiaTokens,
    async_fetch_apps,
    tokens_from_entry,
)
from .apps import app_choice_name, resolve_app
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_CONTROL_USERNAME,
    CONF_OCR_DELAY,
    CONF_OCR_POWER_ON_DELAY,
    CONF_OCR_URL,
    CONF_REFRESH_TOKEN,
    DATA_COORDINATOR,
    DEFAULT_POWER_ON_COMMAND,
    DEFAULT_SOURCE_KEY_DELAY,
    DOMAIN,
    LEGACY_SOURCE_KEY_DELAYS,
    POWER_ON_MODE_WOL,
    VOLUME_TYPE_ARC,
    VOLUME_TYPE_TV,
)
from .custom_sources import (
    ATTR_NAME,
    KIND_KEY,
    actions_to_wire_keys,
    classify_source_action,
    copy_sources,
    find_custom_source,
    normalize_custom_sources,
    resolve_reported_source,
    source_actions,
    source_key_delay,
    source_ocr_labels,
    visible_source_names,
)
from .ocr import (
    DEFAULT_OCR_DELAY,
    DEFAULT_OCR_POWER_ON_DELAY,
    OcrError,
    clean_ocr_texts,
    match_source_labels,
    normalize_ocr_url,
    parse_ocr_delay,
    recognize_image,
)
from .mute_match import (
    DEFAULT_MATCH_DELAY,
    DEFAULT_MATCH_TEMPLATE,
    DEFAULT_MATCH_THRESHOLD,
    MatchError,
    MatchResult,
    match_image,
    normalize_match_template,
    normalize_match_url,
    parse_match_delay,
    parse_match_threshold,
)
from .keys import KEY_MUTE, KEY_VOLUMEDOWN, KEY_VOLUMEUP, normalize_key
from .volume_ocr import (
    AUDIO_EARC,
    AUDIO_OUTPUTS,
    AUDIO_SPEAKER,
    SPEAKER_SMALL_BURST,
    SPEAKER_TARGET_COALESCE_DELAY,
    VOLUME_OCR_DELAY,
    VolumeOcr,
    crop_volume_osd,
    parse_volume_ocr,
    speaker_adjust_kind,
)
from .local_http import fetch_device_identity
from .power import (
    entity_press_call,
    infer_power_on_mode,
    normalize_power_on_entity,
    power_on_call,
)
from .screenshot_store import async_save_screenshot
from .tv_client import HisenseTvClient, TvState

_LOGGER = logging.getLogger(__name__)


def hub_from_entry(hass: HomeAssistant, entry: ConfigEntry) -> HisenseTvHub:
    """Prefer ConfigEntry.runtime_data; fall back to hass.data for older HA."""
    hub = getattr(entry, "runtime_data", None)
    if isinstance(hub, HisenseTvHub):
        return hub
    return hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]


class HisenseTvHub(DataUpdateCoordinator[TvState]):
    """Expose TV state to entities. Updates come from MQTT, not polling."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: HisenseTvClient,
        name: str,
        entry: ConfigEntry | None = None,
        *,
        power_on_button: str | None = None,
    ) -> None:
        super().__init__(
            hass,
            logger=logging.getLogger(__name__),
            name=f"{DOMAIN}_{name}",
            update_interval=None,
        )
        self.client = client
        self.config_entry = entry
        self.device_name = name
        self.power_on_button = normalize_power_on_entity(power_on_button)
        self.power_on_mode = POWER_ON_MODE_WOL
        self.power_on_remote: str | None = None
        self.power_on_command = DEFAULT_POWER_ON_COMMAND
        self.power_on_device = ""
        self.volume_up_button: str | None = None
        self.volume_down_button: str | None = None
        self.custom_sources: list[dict] = []
        self.audio_outputs: list[dict] = []
        self.source_key_delay = DEFAULT_SOURCE_KEY_DELAY
        self.selected_source: str | None = None
        self.ocr_texts: list[str] = []
        self.ocr_url_value: str | None = None
        self.ocr_delay = DEFAULT_OCR_DELAY
        self.ocr_power_on_delay = DEFAULT_OCR_POWER_ON_DELAY
        self.match_url_value: str | None = None
        self.match_template = DEFAULT_MATCH_TEMPLATE
        self.match_threshold = DEFAULT_MATCH_THRESHOLD
        self.match_delay = DEFAULT_MATCH_DELAY
        self.mute_matched: bool | None = None
        self.mute_match: MatchResult | None = None
        self.media_player_entity_id: str | None = None
        self.remote_entity_id: str | None = None
        self.last_app: str | None = None
        self.audio_output_override: str | None = None
        self.speaker_volume: int | None = None
        self.volume_ocr: VolumeOcr | None = None
        self.volume_ocr_texts: list[str] = []
        self.aijia: AijiaTokens | None = None
        self._aijia_fetch_at = 0.0
        self._pin_notified = False
        self._ocr_gen = 0
        self._mute_gen = 0
        self._volume_ocr_gen = 0
        self._pending_speaker_target: int | None = None
        self._pending_speaker_steps = 0
        self._speaker_target_updated_at = 0.0
        self._speaker_volume_task: asyncio.Task[None] | None = None
        self._volume_ocr_task: asyncio.Task[None] | None = None
        self._was_available = False
        client.add_listener(self._on_client_state)

    @property
    def aijia_logged_in(self) -> bool:
        return bool(self.aijia and self.aijia.logged_in)

    def sync_aijia_from_entry(self) -> None:
        """Reload 爱家 tokens from the config entry (options login persists immediately)."""
        entry = self.config_entry
        if entry is None:
            return
        tokens = tokens_from_entry({**entry.data, **(entry.options or {})})
        if tokens is not None and tokens.logged_in:
            self.aijia = tokens

    @property
    def tv(self) -> TvState:
        return self.data or self.client.state

    @property
    def visible_source_names(self) -> list[str]:
        names = visible_source_names(self.custom_sources)
        seen = set(names)
        for item in self.tv.sources:
            name = item.get("name")
            if name and str(name) not in seen:
                names.append(str(name))
                seen.add(str(name))
        return names

    def configure_power_on(
        self,
        *,
        mode: str | None,
        button: str | None,
        remote: str | None,
        command: str | None,
        device: str | None,
        mac: str | None,
    ) -> None:
        """Store this TV's wake method. Each config entry has its own."""
        self.power_on_button = normalize_power_on_entity(button)
        self.power_on_remote = normalize_power_on_entity(remote)
        self.power_on_command = (command or "").strip() or DEFAULT_POWER_ON_COMMAND
        self.power_on_device = (device or "").strip()
        self.power_on_mode = infer_power_on_mode(mode, button, remote, mac)

    def configure_volume_buttons(
        self,
        *,
        volume_up: str | None,
        volume_down: str | None,
    ) -> None:
        """Backup HA buttons. Used only when an eARC volume step shows no OSD."""
        self.volume_up_button = normalize_power_on_entity(volume_up)
        self.volume_down_button = normalize_power_on_entity(volume_down)

    @property
    def audio_output(self) -> str:
        """内置音箱 or HDMI eARC. OCR wins, then the last switch, then MQTT."""
        if self.volume_ocr is not None:
            return self.volume_ocr.mode
        if self.audio_output_override in AUDIO_OUTPUTS:
            return self.audio_output_override
        if self.tv.volume_type == VOLUME_TYPE_TV:
            return AUDIO_SPEAKER
        if self.tv.volume_type == VOLUME_TYPE_ARC:
            return AUDIO_EARC
        return AUDIO_EARC

    @property
    def speaker_mode(self) -> bool:
        return self.audio_output == AUDIO_SPEAKER

    @property
    def reported_speaker_volume(self) -> int | None:
        """Slider target while moving, else the tracked/calibrated speaker level."""
        if self._pending_speaker_target is not None:
            return int(self._pending_speaker_target)
        return self.speaker_volume

    def async_shutdown(self) -> None:
        """Cancel background volume/OCR tasks on entry unload."""
        self._cancel_speaker_volume_work()
        self._cancel_volume_ocr_task()

    def _cancel_speaker_volume_work(self) -> None:
        self._pending_speaker_target = None
        self._pending_speaker_steps = 0
        task = self._speaker_volume_task
        self._speaker_volume_task = None
        if task is not None and not task.done():
            task.cancel()

    def _cancel_volume_ocr_task(self) -> None:
        self._volume_ocr_gen += 1
        task = self._volume_ocr_task
        self._volume_ocr_task = None
        if task is not None and not task.done():
            task.cancel()

    def _create_background_task(self, coro: Any) -> asyncio.Task[Any]:
        if self.hass is not None and hasattr(self.hass, "async_create_task"):
            return self.hass.async_create_task(coro)
        return asyncio.create_task(coro)

    def _ensure_speaker_volume_worker(self) -> asyncio.Task[None]:
        task = self._speaker_volume_task
        if task is not None and not task.done():
            return task
        task = self._create_background_task(self._async_run_speaker_volume_worker())
        self._speaker_volume_task = task
        return task

    def _schedule_volume_ocr(self, *, delay: float = VOLUME_OCR_DELAY) -> None:
        if not self.ocr_url:
            return
        self._cancel_volume_ocr_task()
        generation = self._volume_ocr_gen

        async def _runner() -> None:
            try:
                await self.async_refresh_volume_from_ocr(
                    delay=delay, generation=generation
                )
            except asyncio.CancelledError:
                return
            finally:
                if self._volume_ocr_task is asyncio.current_task():
                    self._volume_ocr_task = None

        self._volume_ocr_task = self._create_background_task(_runner())

    async def async_send_key(self, key: str) -> None:
        name = normalize_key(key)
        if name == KEY_VOLUMEUP:
            await self.async_volume_step(1)
            return
        if name == KEY_VOLUMEDOWN:
            await self.async_volume_step(-1)
            return
        if name in {"screenshot", "capture", "capturescreen", "截屏"}:
            await self.async_capture_and_store_screenshot()
            return
        if name == KEY_MUTE:
            await self.async_toggle_mute()
            return
        await self.client.async_send_key(key)
        self.client.schedule_mqtt_reconnect()

    async def async_volume_step(self, delta: int) -> None:
        """LAN KEY_VOLUME*, then crop the OSD and read it with RapidOCR.

        Built-in speakers queue bursts onto the fast speaker worker so rapid
        +/- clicks accumulate instead of blocking on OCR or 0.9s CEC pacing.
        Configured volume buttons are only a backup: in HDMI eARC mode, if
        the crop has neither ``HDMI eARC`` nor a level, press that button once.
        """
        mode_before = self.audio_output
        if mode_before == AUDIO_SPEAKER:
            # One up/down is a change of 1, which is under 3: enqueue 3 keys
            # (accumulating rapid presses) and calibrate in the background.
            burst = SPEAKER_SMALL_BURST if delta > 0 else -SPEAKER_SMALL_BURST
            self._pending_speaker_target = None
            self._pending_speaker_steps += burst
            self._cancel_volume_ocr_task()
            self._ensure_speaker_volume_worker()
            self.client.schedule_mqtt_reconnect()
            return
        key = KEY_VOLUMEUP if delta > 0 else KEY_VOLUMEDOWN
        await self.client.async_send_key(key)
        self.client.schedule_mqtt_reconnect()
        # eARC calibration screenshots can take tens of seconds. Return after
        # the key so the next remote.send_command can run.
        self._schedule_volume_feedback(delta, mode_before)

    async def async_set_speaker_volume(self, target: int) -> None:
        """Coalesce built-in speaker slider moves and chase the latest target."""
        if not self.speaker_mode:
            raise HomeAssistantError("HDMI eARC 模式没有音量滑块")
        level = max(0, min(100, int(target)))
        if self._speaker_level() is None and not self.ocr_url:
            raise HomeAssistantError("还没有识别到内置音箱音量")
        self._pending_speaker_steps = 0
        self._pending_speaker_target = level
        self._speaker_target_updated_at = time.monotonic()
        self._cancel_volume_ocr_task()
        self._ensure_speaker_volume_worker()

    async def _async_send_speaker_key(self, direction: int) -> bool:
        step_dir = 1 if direction > 0 else -1
        key = KEY_VOLUMEUP if step_dir > 0 else KEY_VOLUMEDOWN
        delivered = await self.client.async_send_speaker_volume_key(key)
        if delivered:
            base = self._speaker_level()
            if base is not None:
                self.speaker_volume = max(0, min(100, base + step_dir))
                self.client.state.volume = self.speaker_volume
            self.async_set_updated_data(self.client.state)
        return delivered

    async def _async_run_speaker_volume_worker(self) -> None:
        """Drain queued speaker steps / latest slider target, then calibrate."""
        sent_any = False
        probed_this_run = False
        try:
            while self.speaker_mode and (
                self._pending_speaker_steps != 0
                or self._pending_speaker_target is not None
            ):
                if self._pending_speaker_steps != 0:
                    step_dir = 1 if self._pending_speaker_steps > 0 else -1
                    self._pending_speaker_steps -= step_dir
                    delivered = await self._async_send_speaker_key(step_dir)
                    if delivered:
                        sent_any = True
                    else:
                        _LOGGER.warning(
                            "TV %s speaker volume step %s failed; stopping queued burst",
                            self.client.host,
                            "up" if step_dir > 0 else "down",
                        )
                        self._pending_speaker_steps = 0
                    continue

                # Coalesce rapid slider drags into the latest target.
                while (
                    self.speaker_mode
                    and self._pending_speaker_steps == 0
                    and self._pending_speaker_target is not None
                ):
                    wait = SPEAKER_TARGET_COALESCE_DELAY - (
                        time.monotonic() - self._speaker_target_updated_at
                    )
                    if wait <= 0:
                        break
                    await asyncio.sleep(wait)

                if (
                    not self.speaker_mode
                    or self._pending_speaker_steps != 0
                    or self._pending_speaker_target is None
                ):
                    continue

                target = self._pending_speaker_target
                current = self._speaker_level()
                if current is None:
                    delivered = await self._async_send_speaker_key(1)
                    if delivered:
                        sent_any = True
                    probed = await self.async_refresh_volume_from_ocr()
                    probed_this_run = True
                    current = self._level_from_ocr(probed)
                    if current is None:
                        _LOGGER.warning(
                            "TV %s could not determine built-in speaker volume via OCR",
                            self.client.host,
                        )
                        if self._pending_speaker_target == target:
                            self._pending_speaker_target = None
                        break
                    if (
                        not self.speaker_mode
                        or self._pending_speaker_steps != 0
                        or self._pending_speaker_target is None
                    ):
                        continue
                    target = self._pending_speaker_target

                delta = target - int(current)
                kind = speaker_adjust_kind(delta)
                if kind == "none":
                    if self._pending_speaker_target == target:
                        self._pending_speaker_target = None
                    if not sent_any:
                        self._schedule_volume_ocr()
                    continue

                if not probed_this_run and kind in {"burst", "exact"}:
                    count = SPEAKER_SMALL_BURST if kind == "burst" else abs(delta)
                    step_dir = 1 if delta > 0 else -1
                    interrupted = False
                    for _ in range(count):
                        if (
                            not self.speaker_mode
                            or self._pending_speaker_steps != 0
                            or self._pending_speaker_target != target
                        ):
                            interrupted = True
                            break
                        delivered = await self._async_send_speaker_key(step_dir)
                        if delivered:
                            sent_any = True
                        else:
                            _LOGGER.warning(
                                "TV %s speaker volume key failed while moving to %s",
                                self.client.host,
                                target,
                            )
                            self._pending_speaker_target = None
                            interrupted = True
                            break
                    if not interrupted and self._pending_speaker_target == target:
                        self._pending_speaker_target = None
                    continue

                # Change > 3: probe once per active adjustment burst if OCR is enabled,
                # then chase the latest target step by step.
                if not probed_this_run and self.ocr_url:
                    step_dir = 1 if delta > 0 else -1
                    delivered = await self._async_send_speaker_key(step_dir)
                    if delivered:
                        sent_any = True
                    else:
                        _LOGGER.warning(
                            "TV %s speaker volume probe key failed",
                            self.client.host,
                        )
                        self._pending_speaker_target = None
                        break
                    probed_this_run = True
                    await self.async_refresh_volume_from_ocr()
                    continue

                # Chase remaining steps toward the latest target one key at a time.
                while (
                    self.speaker_mode
                    and self._pending_speaker_steps == 0
                    and self._pending_speaker_target is not None
                ):
                    latest = self._pending_speaker_target
                    level_now = self._speaker_level()
                    if level_now is None:
                        break
                    remaining = latest - int(level_now)
                    if remaining == 0:
                        self._pending_speaker_target = None
                        break
                    step_dir = 1 if remaining > 0 else -1
                    delivered = await self._async_send_speaker_key(step_dir)
                    if delivered:
                        sent_any = True
                    else:
                        _LOGGER.warning(
                            "TV %s speaker volume key failed at %s -> %s",
                            self.client.host,
                            level_now,
                            latest,
                        )
                        self._pending_speaker_target = None
                        break
        except asyncio.CancelledError:
            raise
        finally:
            if self._speaker_volume_task is asyncio.current_task():
                self._speaker_volume_task = None
            if not self.speaker_mode:
                self._pending_speaker_target = None
                self._pending_speaker_steps = 0
            self.async_set_updated_data(self.client.state)
        if sent_any and self.speaker_mode:
            self._schedule_volume_ocr()

    def _speaker_level(self) -> int | None:
        if self.speaker_volume is not None:
            return int(self.speaker_volume)
        if self.tv.volume is not None:
            return int(self.tv.volume)
        return None

    def _level_from_ocr(self, result: VolumeOcr | None) -> int | None:
        if result is not None and result.mode == AUDIO_SPEAKER and result.level is not None:
            return int(result.level)
        return self._speaker_level()

    async def _async_send_volume_keys(self, delta: int, count: int) -> None:
        step_dir = 1 if delta > 0 else -1
        for _ in range(max(0, int(count))):
            if not await self._async_send_speaker_key(step_dir):
                break

    async def async_select_audio_output(self, mode: str) -> None:
        """Switch 内置音箱 or HDMI eARC using its configured button sequence."""
        if mode not in AUDIO_OUTPUTS:
            raise HomeAssistantError(f"未知音源 {mode}")
        custom = find_custom_source(self.audio_outputs, mode)
        if custom is None:
            raise HomeAssistantError(
                f"未配置「{mode}」的切换按键序列，请在集成选项「音源」中配置"
            )
        actions = source_actions(custom)
        if not actions:
            raise HomeAssistantError(
                f"「{mode}」没有配置任何按键，请在集成选项「音源」中配置"
            )
        delay = source_key_delay(custom, self.source_key_delay)
        self._cancel_speaker_volume_work()
        self._cancel_volume_ocr_task()
        try:
            await self._async_run_action_sequence(actions, delay=delay)
        except HomeAssistantError:
            raise
        except (RuntimeError, ConnectionError, OSError) as err:
            raise HomeAssistantError(str(err) or f"无法切换音源到 {mode}") from err
        self.audio_output_override = mode
        self.volume_ocr = None
        if mode == AUDIO_EARC:
            self.speaker_volume = None
        self.async_set_updated_data(self.client.state)

    async def async_refresh_volume_from_ocr(
        self,
        *,
        delay: float = VOLUME_OCR_DELAY,
        generation: int | None = None,
    ) -> VolumeOcr | None:
        """Screenshot, crop the volume pill, and POST the crop to RapidOCR."""
        url = self.ocr_url
        if not url:
            return None
        if generation is None:
            self._volume_ocr_gen += 1
            generation = self._volume_ocr_gen
        if delay > 0:
            await asyncio.sleep(delay)
        if generation != self._volume_ocr_gen:
            return None
        try:
            image = await self.client.async_capture_screenshot()
            crop = await self.hass.async_add_executor_job(crop_volume_osd, image)
            texts = await self.hass.async_add_executor_job(recognize_image, url, crop)
        except (OcrError, OSError, RuntimeError, ConnectionError, ValueError) as err:
            _LOGGER.warning("TV %s volume OCR failed: %s", self.client.host, err)
            return None
        if generation != self._volume_ocr_gen:
            return None
        result = parse_volume_ocr(texts)
        self.volume_ocr_texts = list(result.texts)
        if not result.missed:
            self.volume_ocr = result
            self.audio_output_override = result.mode
            if result.mode == AUDIO_SPEAKER and result.level is not None:
                self.speaker_volume = result.level
                self.client.state.volume = result.level
            elif result.mode == AUDIO_EARC:
                self.speaker_volume = None
        _LOGGER.debug(
            "TV %s volume OCR mode=%s level=%s missed=%s texts=%s",
            self.client.host,
            result.mode,
            result.level,
            result.missed,
            result.texts,
        )
        self.async_set_updated_data(self.client.state)
        return result

    async def _async_press_volume_backup(self, delta: int) -> None:
        """Press the configured volume button once after a missed eARC step."""
        entity = self.volume_up_button if delta > 0 else self.volume_down_button
        call = entity_press_call(entity)
        if call is None:
            _LOGGER.info(
                "TV %s eARC volume OSD missed and no backup volume button is set",
                self.client.host,
            )
            return
        _LOGGER.info(
            "Volume %s backup via %s.%s %s",
            "up" if delta > 0 else "down",
            call.domain,
            call.service,
            call.data.get(ATTR_ENTITY_ID),
        )
        try:
            await self.hass.services.async_call(
                call.domain,
                call.service,
                call.data,
                blocking=True,
            )
        except HomeAssistantError:
            _LOGGER.exception(
                "Volume backup button %s.%s failed", call.domain, call.service
            )

    def configure_audio_outputs(self, outputs: object | None) -> None:
        """Store user-defined 内置音箱 / HDMI eARC press sequences."""
        try:
            self.audio_outputs = copy_sources(normalize_custom_sources(outputs))
        except ValueError:
            _LOGGER.warning("Ignoring invalid audio outputs", exc_info=True)
            self.audio_outputs = []

    def configure_custom_sources(
        self,
        sources: object | None,
        *,
        delay: float | None = None,
    ) -> None:
        """Store user-defined inputs and the pause between remoter keys."""
        try:
            self.custom_sources = copy_sources(normalize_custom_sources(sources))
        except ValueError:
            _LOGGER.warning("Ignoring invalid custom sources", exc_info=True)
            self.custom_sources = []
        try:
            wait = DEFAULT_SOURCE_KEY_DELAY if delay is None else float(delay)
        except (TypeError, ValueError):
            wait = DEFAULT_SOURCE_KEY_DELAY
        # Prior shipped defaults felt sluggish between RIGHT/OK presses.
        if any(abs(wait - legacy) < 1e-9 for legacy in LEGACY_SOURCE_KEY_DELAYS):
            wait = DEFAULT_SOURCE_KEY_DELAY
        self.source_key_delay = max(0.0, min(5.0, wait))

    def configure_ocr(
        self,
        *,
        url: object | None,
        delay: object | None = None,
        power_on_delay: object | None = None,
    ) -> None:
        """Store RapidOCR URL and screenshot delays. Empty URL disables OCR."""
        try:
            self.ocr_url_value = normalize_ocr_url(url)
        except ValueError:
            _LOGGER.warning("Ignoring invalid RapidOCR URL")
            self.ocr_url_value = None
        self.ocr_delay = parse_ocr_delay(delay, DEFAULT_OCR_DELAY)
        self.ocr_power_on_delay = parse_ocr_delay(
            power_on_delay, DEFAULT_OCR_POWER_ON_DELAY
        )

    def configure_mute_match(
        self,
        *,
        url: object | None,
        template: object | None = None,
        threshold: object | None = None,
        delay: object | None = None,
    ) -> None:
        """Store OpenCV /match URL used after mute and unmute. Empty URL disables it."""
        try:
            self.match_url_value = normalize_match_url(url)
        except ValueError:
            _LOGGER.warning("Ignoring invalid OpenCV match URL")
            self.match_url_value = None
        self.match_template = normalize_match_template(template)
        self.match_threshold = parse_match_threshold(threshold)
        self.match_delay = parse_match_delay(delay, DEFAULT_MATCH_DELAY)

    @property
    def ocr_url(self) -> str | None:
        return self.ocr_url_value

    @property
    def mute_match_url(self) -> str | None:
        return self.match_url_value

    @property
    def reported_muted(self) -> bool:
        """Prefer the last OpenCV mute-icon result when matching is enabled."""
        if self.mute_match_url and self.mute_matched is not None:
            return self.mute_matched
        return bool(self.tv.muted)

    def _schedule_volume_feedback(self, delta: int, mode_before: str) -> None:
        self._create_background_task(self._async_volume_feedback(delta, mode_before))

    async def _async_volume_feedback(self, delta: int, mode_before: str) -> None:
        """Crop the volume OSD after the keys, and retry eARC once on a miss."""
        try:
            result = await self.async_refresh_volume_from_ocr()
            if (
                mode_before == AUDIO_EARC
                and result is not None
                and result.missed
            ):
                await self._async_press_volume_backup(delta)
                await self.async_refresh_volume_from_ocr()
        except Exception:  # noqa: BLE001 — feedback must not break the next key
            _LOGGER.exception("TV %s volume feedback failed", self.client.host)

    def _schedule_mute_match(self) -> None:
        self._create_background_task(self._async_mute_feedback())

    async def _async_mute_feedback(self) -> None:
        try:
            await self.async_refresh_mute_from_match()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("TV %s mute feedback failed", self.client.host)

    async def async_toggle_mute(self) -> None:
        """Send KEY_MUTE, then screenshot and match the mute icon."""
        await self.client.async_toggle_mute()
        self._schedule_mute_match()

    async def async_set_mute(self, mute: bool) -> None:
        """Mute or unmute, then screenshot so OpenCV can confirm the icon."""
        if self.reported_muted != mute:
            await self.client.async_toggle_mute()
        self._schedule_mute_match()

    async def async_refresh_mute_from_match(
        self, *, delay: float | None = None, generation: int | None = None
    ) -> None:
        """Screenshot after mute/unmute and POST the frame to OpenCV /match."""
        url = self.mute_match_url
        if not url:
            return
        if generation is None:
            self._mute_gen += 1
            generation = self._mute_gen
        wait = self.match_delay if delay is None else delay
        if wait > 0:
            await asyncio.sleep(wait)
        if generation != self._mute_gen:
            return
        try:
            image = await self.client.async_capture_screenshot()
            result = await self.hass.async_add_executor_job(
                lambda: match_image(
                    url,
                    image,
                    template_name=self.match_template,
                    threshold=self.match_threshold,
                )
            )
        except (MatchError, OSError, RuntimeError, ConnectionError) as err:
            _LOGGER.warning("TV %s mute icon match failed: %s", self.client.host, err)
            return
        if generation != self._mute_gen:
            return
        self.mute_match = result
        self.mute_matched = result.matched
        self.client.state.muted = result.matched
        _LOGGER.debug(
            "TV %s mute icon match=%s score=%s template=%s",
            self.client.host,
            result.matched,
            result.score,
            self.match_template,
        )
        self.async_set_updated_data(self.client.state)

    async def _ensure_source_control(self) -> None:
        """Reconnect MQTT if needed, else wait for the LAN remoter (volume path)."""
        client = self.client
        if client.mqtt_connected:
            return
        try:
            await client.async_connect()
        except (ConnectionError, OSError, RuntimeError) as err:
            _LOGGER.info("MQTT reconnect before source macro failed: %s", err)
        if not client.mqtt_connected:
            await asyncio.get_running_loop().run_in_executor(
                None, client._wait_for_remoter
            )

    async def _async_run_action_sequence(
        self, actions: list[str], *, delay: float
    ) -> None:
        """Run a mixed TV-key / HA-button sequence (shared by sources & audio outputs)."""
        kinds = {
            classified[0]
            for action in actions
            if (classified := classify_source_action(action)) is not None
        }
        if KIND_KEY in kinds:
            await self._ensure_source_control()
        if kinds == {KIND_KEY}:
            await self.client.async_run_key_sequence(
                actions_to_wire_keys(actions), delay=delay
            )
            return
        for step, action in enumerate(actions):
            classified = classify_source_action(action)
            if classified is None:
                raise HomeAssistantError(f"Unknown source action {action!r}")
            kind, value = classified
            if kind == KIND_KEY:
                await self.async_send_key(value)
            else:
                await self.hass.services.async_call(
                    "button",
                    "press",
                    {ATTR_ENTITY_ID: value},
                    blocking=True,
                )
            if step < len(actions) - 1 and delay > 0:
                await asyncio.sleep(delay)

    async def async_press_source_buttons(self, source: str) -> None:
        """Run a custom source KEY / HA-button sequence (TCL layout)."""
        custom = find_custom_source(self.custom_sources, source)
        if custom is None:
            raise HomeAssistantError(f"Unknown custom source {source!r}")
        actions = source_actions(custom)
        if not actions:
            raise HomeAssistantError(f"Custom source {source!r} has no presses")
        delay = source_key_delay(custom, self.source_key_delay)
        try:
            await self._async_run_action_sequence(actions, delay=delay)
        except HomeAssistantError:
            raise
        except (RuntimeError, ConnectionError, OSError) as err:
            raise HomeAssistantError(str(err) or "Could not send source keys") from err
        self.selected_source = str(custom["name"])
        self.async_set_updated_data(self.client.state)
        await self.async_refresh_source_from_ocr(delay=self.ocr_delay)

    async def async_select_source(self, source: str) -> None:
        """Custom KEY macro, MQTT HDMI id, or VIDAA app name (1.22.14 fallback)."""
        custom = find_custom_source(self.custom_sources, source)
        if custom is not None:
            await self.async_press_source_buttons(source)
            return
        tv = self.tv
        for item in tv.sources:
            if item.get("name") == source:
                await self.client.async_change_source(item["id"], source)
                self.selected_source = source
                self.async_set_updated_data(self.client.state)
                await self.async_refresh_source_from_ocr(delay=self.ocr_delay)
                return
        app = resolve_app(tv.apps, source)
        if app is not None:
            await self.async_launch_resolved_app(app)
            return
        await self.client.async_launch_app(source)

    async def async_refresh_apps(self, wait: float = 3.0) -> None:
        """Load 我的应用 from 爱家云 when logged in; otherwise probe VIDAA MQTT."""
        self.sync_aijia_from_entry()
        if self.aijia_logged_in:
            try:
                await self.async_refresh_aijia_apps()
            except (AijiaError, OSError) as err:
                _LOGGER.warning("爱家云刷新我的应用失败: %s", err)
            if self.tv.apps:
                return
        await self.client.async_refresh_apps(wait)

    async def async_refresh_aijia_apps(self, force: bool = False) -> None:
        """Fetch 爱家栏目 and apply the installed-app tiles."""
        self.sync_aijia_from_entry()
        tokens = self.aijia
        if tokens is None or not tokens.logged_in:
            return
        now = time.time()
        if not force and self._aijia_fetch_at and now - self._aijia_fetch_at < 3:
            return
        self._aijia_fetch_at = now
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        session = async_get_clientsession(self.hass)
        tokens = await self._async_merge_lan_identity(tokens)
        try:
            updated, apps = await async_fetch_apps(
                session,
                tokens,
                host=self.client.host,
                mac=self.client.tv_mac,
            )
        except AijiaAuthError:
            _LOGGER.warning("爱家令牌已失效，请在集成选项重新登录")
            raise
        self.aijia = updated
        self._store_aijia_tokens(updated)
        if apps:
            self.client.apply_cloud_apps(apps)
            self.async_set_updated_data(self.client.state)

    async def _async_merge_lan_identity(self, tokens: AijiaTokens) -> AijiaTokens:
        """``/..deviceid`` may hold the ticket getExtendState keeps asking for."""
        if tokens.ticket:
            return tokens
        try:
            identity = await self.hass.async_add_executor_job(
                fetch_device_identity, self.client.host
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("LAN /..deviceid failed", exc_info=True)
            return tokens
        if not isinstance(identity, dict) or not identity:
            return tokens
        ticket = str(
            identity.get("ticket")
            or identity.get("hiTicket")
            or identity.get("deviceTicket")
            or ""
        ).strip()
        wifi = str(identity.get("wifiId") or identity.get("wifi_id") or "").strip()
        login = str(
            identity.get("tvLoginedId")
            or identity.get("tvLoginId")
            or identity.get("license")
            or ""
        ).strip()
        if not ticket and not wifi and not login:
            return tokens
        _LOGGER.debug("LAN /..deviceid keys=%s", ",".join(str(key) for key in identity))
        return replace(
            tokens,
            ticket=tokens.ticket or ticket,
            wifi_id=tokens.wifi_id or wifi,
            tv_login_id=tokens.tv_login_id or login,
        )

    def configure_aijia(self, data: dict[str, Any] | None) -> None:
        self.aijia = tokens_from_entry(data)

    def _store_aijia_tokens(self, tokens: AijiaTokens) -> None:
        entry = self.config_entry
        if entry is None:
            return
        payload = tokens.to_entry()
        merged = {**entry.data, **payload}
        if all(entry.data.get(key) == value for key, value in payload.items()):
            return
        self.hass.config_entries.async_update_entry(entry, data=merged)

    async def async_launch_resolved_app(self, app: dict[str, Any]) -> None:
        name = str(app.get("name") or "")
        url = app.get("url") or app.get("app_id")
        await self.client.async_launch_app(
            name,
            str(url) if url else None,
            int(app.get("url_type") or 37),
            int(app.get("store_type") or 0),
            str(app["package"]) if app.get("package") else None,
        )
        self.last_app = app_choice_name(app) or name
        self.async_set_updated_data(self.client.state)

    async def async_launch_app(self, name: str, url: str | None = None) -> None:
        apps = self.tv.apps
        app = resolve_app(apps, name)
        if app is None and url:
            app = resolve_app(apps, url)
        if app is not None:
            await self.async_launch_resolved_app(app)
            return
        await self.client.async_launch_app(name, url)
        self.last_app = name
        self.async_set_updated_data(self.client.state)

    async def async_capture_and_store_screenshot(self) -> str:
        """Capture a frame and save it to Image upload (TCL screenshot path)."""
        image = await self.client.async_capture_screenshot()
        entry = self.config_entry
        entry_id = entry.entry_id if entry is not None else "hisense"
        title = ((entry.title if entry is not None else None) or "海信").strip() or "海信"
        filename = f"{title} 截屏.jpg".replace("/", " ").replace("\\", " ")
        media_id = await async_save_screenshot(self.hass, entry_id, image, filename)
        self.client.remember_screenshot(media_id)
        note = self.client.state.screenshot_note
        message = (
            f"截屏已保存到媒体浏览器的 Image upload，文件名是「{filename}」。"
            f"直接打开 /api/image/serve/{media_id}/original 。"
        )
        if note:
            message = f"{note}\n{message}"
        persistent_notification.async_create(
            self.hass,
            message,
            title="海信截屏",
            notification_id=f"{DOMAIN}_screenshot_{entry_id}",
        )
        return media_id

    def _schedule_ocr_after_connect(self) -> None:
        """Read the source OSD once MQTT is up (any power-on path)."""
        if not self.ocr_url:
            return
        self._ocr_gen += 1
        generation = self._ocr_gen
        self.hass.async_create_task(
            self.async_refresh_source_from_ocr(
                delay=self.ocr_power_on_delay, generation=generation
            )
        )

    async def async_refresh_source_from_ocr(
        self, *, delay: float, generation: int | None = None
    ) -> None:
        """Screenshot the OSD, OCR it, and set ``selected_source`` on a match."""
        url = self.ocr_url
        if not url:
            return
        if generation is None:
            self._ocr_gen += 1
            generation = self._ocr_gen
        if delay > 0:
            await asyncio.sleep(delay)
        if generation != self._ocr_gen:
            return
        try:
            image = await self.client.async_capture_screenshot()
            texts = await self.hass.async_add_executor_job(recognize_image, url, image)
        except (OcrError, OSError, RuntimeError, ConnectionError) as err:
            _LOGGER.warning("TV %s source OCR failed: %s", self.client.host, err)
            return
        if generation != self._ocr_gen:
            return
        self.ocr_texts = clean_ocr_texts(texts)
        visible = set(self.visible_source_names)
        entries = [
            (str(source[ATTR_NAME]), *source_ocr_labels(source))
            for source in self.custom_sources
        ]
        for name in self.visible_source_names:
            if not any(entry[0] == name for entry in entries):
                entries.append((name, [name], False))
        matched = match_source_labels(
            [entry for entry in entries if entry[0] in visible], self.ocr_texts
        ) or match_source_labels(entries, self.ocr_texts)
        if matched:
            self.selected_source = matched
            _LOGGER.debug(
                "TV %s source OCR matched %s from %s",
                self.client.host,
                matched,
                texts,
            )
        else:
            _LOGGER.debug(
                "TV %s source OCR did not match configured names: %s",
                self.client.host,
                texts,
            )
        self.async_set_updated_data(self.client.state)

    def _sync_selected_source_from_tv(self, state: TvState) -> None:
        """Map MQTT sourcename onto source_list when OCR is idle.

        Apps stay off source_list (official Sony Bravia). A running app must
        not replace the last HDMI / custom input name.
        """
        names = self.visible_source_names
        mapped = resolve_reported_source(state.source_name, names)
        if mapped:
            self.selected_source = mapped

    @property
    def can_power_on(self) -> bool:
        if self.power_on_mode == POWER_ON_MODE_WOL:
            return bool(self.client.tv_mac)
        return power_on_call(
            self.power_on_mode,
            self.power_on_button,
            self.power_on_remote,
            self.power_on_command,
            self.power_on_device,
            self.client.tv_mac,
        ) is not None or bool(self.client.tv_mac)

    @callback
    def _on_client_state(self, state: TvState) -> None:
        self.hass.loop.call_soon_threadsafe(self._deliver_state, state)

    def _store_control_password(self, state: TvState) -> None:
        """Persist the access token and reload so the next login uses it."""
        entry = self.config_entry
        token = (state.access_token or "").strip()
        if entry is None or not token or entry.data.get(CONF_ACCESS_TOKEN) == token:
            return
        refresh = (state.refresh_token or "").strip() or entry.data.get(CONF_REFRESH_TOKEN, "")
        username = entry.data.get(CONF_CONTROL_USERNAME, "")
        creds = self.client.creds
        if creds is not None and creds.mode != "access_token" and creds.username:
            username = creds.username
        _LOGGER.info("TV issued a control password; reconnecting with it")
        self.hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_ACCESS_TOKEN: token,
                CONF_REFRESH_TOKEN: refresh,
                CONF_CONTROL_USERNAME: username,
            },
        )

    @callback
    def _deliver_state(self, state: TvState) -> None:
        became_available = bool(state.available) and not self._was_available
        self._was_available = bool(state.available)
        self._sync_selected_source_from_tv(state)
        self.async_set_updated_data(state)
        if became_available:
            self._schedule_ocr_after_connect()
        self._store_control_password(state)
        notification_id = f"{DOMAIN}_pair_{self.device_name}"
        if state.already_paired and not state.needs_pin:
            self._pin_notified = False
            persistent_notification.async_dismiss(self.hass, notification_id)
            return
        if (state.needs_pin or state.pin_requested) and not self._pin_notified:
            self._pin_notified = True
            persistent_notification.async_create(
                self.hass,
                (
                    "请马上看电视机画面，数字出现在画面上方或中间，大约一分钟后消失。"
                    "看到 4 位数字后，在开发者工具里调用 "
                    f"`{DOMAIN}.submit_code`，目标选这台电视的 Remote，"
                    "把数字填进 code。没有数字时，只按一次「请求授权码」按钮，"
                    "同时盯着电视。连按会把刚出现的数字换成新的。"
                ),
                title="海信电视需要授权",
                notification_id=notification_id,
            )

    async def _async_update_data(self) -> TvState:
        if self.client.state.available:
            try:
                await self.hass.async_add_executor_job(self.client.refresh_status)
            except Exception:  # noqa: BLE001
                self.logger.debug("Manual status refresh failed", exc_info=True)
        return self.client.state

    async def async_turn_on(self) -> None:
        """Power on via the configured button device, then wait for MQTT.

        Aijia cannot start a fully off E7N Pro: KEY_POWER needs the TV broker.
        Press (or turn on) the chosen HA entity instead, then reconnect.
        """
        if self.client.state.available:
            return
        if self.power_on_mode == POWER_ON_MODE_WOL:
            await self.client.async_turn_on()
            return
        call = power_on_call(
            self.power_on_mode,
            self.power_on_button,
            self.power_on_remote,
            self.power_on_command,
            self.power_on_device,
            self.client.tv_mac,
        )
        if call is None:
            await self.client.async_turn_on()
            return
        _LOGGER.info(
            "Powering on TV by calling %s.%s with %s",
            call.domain,
            call.service,
            call.data.get(ATTR_ENTITY_ID),
        )
        try:
            await self.hass.services.async_call(
                call.domain,
                call.service,
                call.data,
                blocking=True,
            )
        except HomeAssistantError:
            _LOGGER.exception("Power-on call %s.%s failed", call.domain, call.service)
            return
        await self.client.async_wait_for_broker()
