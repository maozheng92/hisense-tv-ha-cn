"""Volume OSD crop and RapidOCR classification, without Home Assistant."""

from __future__ import annotations

import io

from PIL import Image


def _jpeg(width: int = 1920, height: int = 1080) -> bytes:
    image = Image.new("RGB", (width, height), (12, 16, 24))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_crop_keeps_the_top_center_volume_band(proto_volume_ocr) -> None:
    cropped = proto_volume_ocr.crop_volume_osd(_jpeg())
    with Image.open(io.BytesIO(cropped)) as frame:
        assert frame.size == (840, 120)


def test_speaker_adjust_kind(proto_volume_ocr) -> None:
    assert proto_volume_ocr.speaker_adjust_kind(0) == "none"
    assert proto_volume_ocr.speaker_adjust_kind(1) == "burst"
    assert proto_volume_ocr.speaker_adjust_kind(-2) == "burst"
    assert proto_volume_ocr.speaker_adjust_kind(3) == "exact"
    assert proto_volume_ocr.speaker_adjust_kind(-3) == "exact"
    assert proto_volume_ocr.speaker_adjust_kind(4) == "probe"
    assert proto_volume_ocr.speaker_adjust_kind(-10) == "probe"


def test_speaker_level_and_earc_modes(proto_volume_ocr) -> None:
    speaker = proto_volume_ocr.parse_volume_ocr(["HDMI3", "4"])
    assert speaker.mode == proto_volume_ocr.AUDIO_SPEAKER
    assert speaker.level == 4
    assert speaker.missed is False

    atv = proto_volume_ocr.parse_volume_ocr(["ATV", "10"])
    assert atv.mode == proto_volume_ocr.AUDIO_SPEAKER
    assert atv.level == 10

    bare = proto_volume_ocr.parse_volume_ocr(["5"])
    assert bare.mode == proto_volume_ocr.AUDIO_SPEAKER
    assert bare.level == 5

    earc = proto_volume_ocr.parse_volume_ocr(["HDMI eARC", "+"])
    assert earc.mode == proto_volume_ocr.AUDIO_EARC
    assert earc.level is None
    assert earc.saw_earc is True
    assert earc.missed is False

    missed = proto_volume_ocr.parse_volume_ocr(["+"])
    assert missed.mode == proto_volume_ocr.AUDIO_EARC
    assert missed.missed is True

    empty = proto_volume_ocr.parse_volume_ocr([])
    assert empty.mode == proto_volume_ocr.AUDIO_EARC
    assert empty.missed is True


def _load_hub_with_ha_stubs():
    """Import hub.py without requiring Home Assistant in the test venv."""
    import importlib.util
    import sys
    import types
    from pathlib import Path

    pkg_dir = Path(__file__).resolve().parents[1] / "custom_components" / "hisense_e7n"
    pkg_name = "hisense_e7n_hub_test"
    if f"{pkg_name}.hub" in sys.modules:
        return sys.modules[f"{pkg_name}.hub"]

    def _stub(name: str, attrs: dict | None = None) -> None:
        if name in sys.modules:
            return
        mod = types.ModuleType(name)
        for key, value in (attrs or {}).items():
            setattr(mod, key, value)
        sys.modules[name] = mod

    class _FakeCoordinator:
        def __init__(self, hass, logger=None, name=None, update_interval=None):
            self.hass = hass
            self.logger = logger
            self.name = name
            self.data = None

        def __class_getitem__(cls, _item):
            return cls

        def async_set_updated_data(self, data):
            self.data = data

    class _HomeAssistantError(Exception):
        pass

    _stub("homeassistant")
    _stub("homeassistant.components")
    _stub(
        "homeassistant.components.persistent_notification",
        {"async_create": lambda *a, **k: None, "async_dismiss": lambda *a, **k: None},
    )
    _stub("homeassistant.config_entries", {"ConfigEntry": object})
    _stub("homeassistant.const", {"ATTR_ENTITY_ID": "entity_id"})
    _stub(
        "homeassistant.core",
        {"HomeAssistant": object, "callback": lambda fn: fn},
    )
    _stub("homeassistant.exceptions", {"HomeAssistantError": _HomeAssistantError})
    _stub("homeassistant.helpers")
    _stub(
        "homeassistant.helpers.update_coordinator",
        {"DataUpdateCoordinator": _FakeCoordinator},
    )
    _stub("homeassistant.helpers.aiohttp_client", {"async_get_clientsession": lambda _h: None})

    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(pkg_dir)]  # type: ignore[attr-defined]
    pkg.__package__ = pkg_name
    sys.modules[pkg_name] = pkg

    # Stub paho.mqtt.client only if paho is genuinely absent in the test env.
    try:
        import paho.mqtt.client  # noqa: F401
    except ImportError:
        _stub("paho")
        _stub("paho.mqtt")
        _stub(
            "paho.mqtt.client",
            {"Client": object, "MQTTMessage": object, "MQTT_ERR_SUCCESS": 0},
        )

    spec = importlib.util.spec_from_file_location(f"{pkg_name}.hub", pkg_dir / "hub.py")
    assert spec is not None and spec.loader is not None
    hub_mod = importlib.util.module_from_spec(spec)
    hub_mod.__package__ = pkg_name
    sys.modules[f"{pkg_name}.hub"] = hub_mod
    spec.loader.exec_module(hub_mod)
    return hub_mod


class _FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, bool]] = []

    async def async_call(self, domain: str, service: str, data: dict, blocking: bool = False):
        self.calls.append((domain, service, dict(data), blocking))


class _FakeHass:
    def __init__(self) -> None:
        self.loop = None
        self.services = _FakeServices()

    def async_create_task(self, coro):
        import asyncio

        return asyncio.create_task(coro)

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class _FakeClient:
    def __init__(self, initial_volume: int | None = 14) -> None:
        from types import SimpleNamespace

        self.host = "192.168.1.103"
        self.tv_mac = None
        self.creds = None
        self.mqtt_connected = True
        self.state = SimpleNamespace(
            available=True,
            power_on=True,
            volume=initial_volume,
            volume_type=0,
            muted=False,
            sources=[],
            apps=[],
            source_name=None,
            current_app=None,
            statetype=None,
            auth_mode="static",
            source_id=None,
            already_paired=True,
            needs_pin=False,
            pin_requested=False,
            access_token=None,
            refresh_token=None,
            screenshot_note="",
        )
        self.sent_keys: list[str] = []
        self.key_sequences: list[tuple[list[str], float]] = []
        self.speaker_keys: list[str] = []
        self.on_speaker_key = None

    def add_listener(self, _cb) -> None:
        return None

    def schedule_mqtt_reconnect(self) -> None:
        return None

    async def async_send_key(self, key: str) -> None:
        self.sent_keys.append(key)

    async def async_run_key_sequence(self, keys: list[str], *, delay: float = 0.1) -> None:
        self.key_sequences.append((list(keys), delay))

    async def async_send_speaker_volume_key(self, key: str) -> bool:
        self.speaker_keys.append(key)
        if self.on_speaker_key is not None:
            await self.on_speaker_key(key)
        return True

    async def async_capture_screenshot(self) -> bytes:
        return _jpeg()


def test_speaker_ocr_miss_keeps_speaker_mode() -> None:
    import asyncio

    hub_mod = _load_hub_with_ha_stubs()
    orig_recognize = hub_mod.recognize_image
    try:
        hub_mod.recognize_image = lambda _url, _crop: []

        async def _run():
            client = _FakeClient(initial_volume=14)
            hub = hub_mod.HisenseTvHub(_FakeHass(), client, "tv")
            hub.ocr_url_value = "http://ocr.local/ocr"
            hub.audio_output_override = hub_mod.AUDIO_SPEAKER
            hub.speaker_volume = 14

            result = await hub.async_refresh_volume_from_ocr(delay=0)
            assert result is not None and result.missed is True
            assert hub.audio_output == hub_mod.AUDIO_SPEAKER
            assert hub.speaker_mode is True
            assert hub.speaker_volume == 14

            # Explicit HDMI eARC text still switches to HDMI eARC.
            hub_mod.recognize_image = lambda _url, _crop: ["HDMI eARC", "+"]
            earc = await hub.async_refresh_volume_from_ocr(delay=0)
            assert earc is not None and earc.saw_earc is True
            assert hub.audio_output == hub_mod.AUDIO_EARC
            assert hub.speaker_mode is False
            assert hub.speaker_volume is None

        asyncio.run(_run())
    finally:
        hub_mod.recognize_image = orig_recognize


def test_speaker_slider_coalesces_and_does_not_drop_operations() -> None:
    import asyncio

    hub_mod = _load_hub_with_ha_stubs()
    orig_coalesce = hub_mod.SPEAKER_TARGET_COALESCE_DELAY
    orig_ocr_delay = hub_mod.VOLUME_OCR_DELAY
    orig_recognize = hub_mod.recognize_image
    try:
        hub_mod.SPEAKER_TARGET_COALESCE_DELAY = 0.02
        hub_mod.VOLUME_OCR_DELAY = 0.0
        ocr_calls = 0

        def fake_ocr(_url, _crop):
            nonlocal ocr_calls
            ocr_calls += 1
            return []  # Simulate OSD miss; must stay in speaker mode!

        hub_mod.recognize_image = fake_ocr

        async def _run():
            client = _FakeClient(initial_volume=14)
            hub = hub_mod.HisenseTvHub(_FakeHass(), client, "tv")
            hub.ocr_url_value = "http://ocr.local/ocr"
            hub.audio_output_override = hub_mod.AUDIO_SPEAKER
            hub.speaker_volume = 14

            # Simulate rapid slider drag firing 5 volume_set calls back to back.
            for target in (16, 18, 20, 22, 24):
                await hub.async_set_speaker_volume(target)
            assert hub.reported_speaker_volume == 24

            task = hub._speaker_volume_task
            assert task is not None
            await task
            if hub._volume_ocr_task is not None:
                await hub._volume_ocr_task

            # 14 -> 24 = 10 KEY_VOLUMEUP presses, zero errors, stays in speaker mode.
            assert hub.speaker_mode is True
            assert hub.speaker_volume == 24
            assert client.speaker_keys == ["KEY_VOLUMEUP"] * 10
            assert ocr_calls >= 1

        asyncio.run(_run())
    finally:
        hub_mod.SPEAKER_TARGET_COALESCE_DELAY = orig_coalesce
        hub_mod.VOLUME_OCR_DELAY = orig_ocr_delay
        hub_mod.recognize_image = orig_recognize


def test_speaker_rapid_steps_accumulate_and_midflight_target_reverses() -> None:
    import asyncio

    hub_mod = _load_hub_with_ha_stubs()
    orig_coalesce = hub_mod.SPEAKER_TARGET_COALESCE_DELAY
    try:
        hub_mod.SPEAKER_TARGET_COALESCE_DELAY = 0.0

        async def _run():
            client = _FakeClient(initial_volume=10)
            hub = hub_mod.HisenseTvHub(_FakeHass(), client, "tv")
            hub.audio_output_override = hub_mod.AUDIO_SPEAKER
            hub.speaker_volume = 10

            # 3 rapid volume_up clicks -> 9 keys, none dropped.
            await hub.async_volume_step(1)
            await hub.async_volume_step(1)
            await hub.async_volume_step(1)
            assert hub._speaker_volume_task is not None
            await hub._speaker_volume_task
            assert client.speaker_keys == ["KEY_VOLUMEUP"] * 9
            assert hub.speaker_volume == 19

            # Mid-flight reversal: start moving 19 -> 30, after 2 keys switch target to 17.
            client.speaker_keys.clear()
            switched = False

            async def _on_key(_key):
                nonlocal switched
                if not switched and len(client.speaker_keys) == 2:
                    switched = True
                    await hub.async_set_speaker_volume(17)

            client.on_speaker_key = _on_key
            await hub.async_set_speaker_volume(30)
            assert hub._speaker_volume_task is not None
            await hub._speaker_volume_task
            assert hub.speaker_volume == 17
            assert client.speaker_keys == [
                "KEY_VOLUMEUP",
                "KEY_VOLUMEUP",
                "KEY_VOLUMEDOWN",
                "KEY_VOLUMEDOWN",
                "KEY_VOLUMEDOWN",
                "KEY_VOLUMEDOWN",
            ]

        asyncio.run(_run())
    finally:
        hub_mod.SPEAKER_TARGET_COALESCE_DELAY = orig_coalesce


def test_audio_output_switches_via_configured_button_sequences() -> None:
    import asyncio

    hub_mod = _load_hub_with_ha_stubs()

    async def _run():
        hass = _FakeHass()
        client = _FakeClient(initial_volume=14)
        hub = hub_mod.HisenseTvHub(hass, client, "tv")
        hub.configure_audio_outputs(
            [
                {
                    "name": hub_mod.AUDIO_SPEAKER,
                    "buttons": ["settings", "down", "ok"],
                    "interval": 0.2,
                },
                {
                    "name": hub_mod.AUDIO_EARC,
                    "buttons": ["button.audio_menu", "right", "button.audio_ok"],
                    "interval": 0.0,
                },
            ]
        )

        # Pure TV keys sequence -> uses async_run_key_sequence with configured interval.
        await hub.async_select_audio_output(hub_mod.AUDIO_SPEAKER)
        assert hub.audio_output == hub_mod.AUDIO_SPEAKER
        assert client.key_sequences == [
            (["KEY_CONTROL_CENTER", "KEY_DOWN", "KEY_OK"], 0.2)
        ]

        # Mixed HA button.* + TV key sequence -> calls button.press and async_send_key in order.
        hub.speaker_volume = 18
        await hub.async_select_audio_output(hub_mod.AUDIO_EARC)
        assert hub.audio_output == hub_mod.AUDIO_EARC
        assert hub.speaker_volume is None
        assert hass.services.calls == [
            ("button", "press", {"entity_id": "button.audio_menu"}, True),
            ("button", "press", {"entity_id": "button.audio_ok"}, True),
        ]
        assert client.sent_keys == ["KEY_RIGHT"]

        # Unconfigured audio output raises a clear error instead of calling voice.
        hub.configure_audio_outputs([])
        raised = False
        try:
            await hub.async_select_audio_output(hub_mod.AUDIO_SPEAKER)
        except hub_mod.HomeAssistantError as err:
            raised = "未配置" in str(err)
        assert raised is True

    asyncio.run(_run())
