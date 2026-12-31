"""Custom TV inputs are remoter key macros."""

from __future__ import annotations

import pytest


def test_parse_source_right_ok(proto_custom_sources) -> None:
    sources = proto_custom_sources.parse_custom_sources_text(
        "HDMI1: KEY_SOURCE, KEY_RIGHT, KEY_OK\n"
        "HDMI2: source, right, right, ok\n"
        "# comment\n"
    )
    assert sources == [
        {"name": "HDMI1", "keys": ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"]},
        {"name": "HDMI2", "keys": ["KEY_SOURCE", "KEY_RIGHT", "KEY_RIGHT", "KEY_OK"]},
    ]


def test_parse_accepts_chinese_separators(proto_custom_sources) -> None:
    sources = proto_custom_sources.parse_custom_sources_text(
        "机顶盒：source、right、ok"
    )
    assert sources == [
        {"name": "机顶盒", "keys": ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"]},
    ]


def test_serialize_roundtrip(proto_custom_sources) -> None:
    text = "HDMI1: KEY_SOURCE, KEY_RIGHT, KEY_OK"
    sources = proto_custom_sources.parse_custom_sources_text(text)
    assert proto_custom_sources.serialize_custom_sources(sources) == text


def test_normalize_dict_and_list(proto_custom_sources) -> None:
    assert proto_custom_sources.normalize_custom_sources(
        {"AV": "source, down, ok"}
    ) == [{"name": "AV", "keys": ["KEY_SOURCE", "KEY_DOWN", "KEY_OK"]}]
    assert proto_custom_sources.normalize_custom_sources(
        [{"name": "USB", "keys": ["KEY_SOURCE", "KEY_OK"]}]
    ) == [{"name": "USB", "keys": ["KEY_SOURCE", "KEY_OK"]}]


def test_rejects_bad_lines(proto_custom_sources) -> None:
    with pytest.raises(ValueError):
        proto_custom_sources.parse_custom_sources_text("only-name")
    with pytest.raises(ValueError):
        proto_custom_sources.parse_custom_sources_text("A: KEY_OK\nA: KEY_HOME")


def test_slug_is_stable(proto_custom_sources) -> None:
    first = proto_custom_sources.custom_source_slug("HDMI1")
    second = proto_custom_sources.custom_source_slug("HDMI1")
    assert first == second
    assert "hdmi1" in first


def test_format_and_summarize_sequences(proto_custom_sources) -> None:
    assert (
        proto_custom_sources.format_key_sequence(
            ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"]
        )
        == "source → right → ok"
    )
    summary = proto_custom_sources.summarize_custom_sources(
        [
            {"name": "HDMI1", "keys": ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"]},
            {"name": "HDMI2", "keys": ["KEY_SOURCE", "KEY_RIGHT", "KEY_RIGHT", "KEY_OK"]},
        ]
    )
    assert "1. HDMI1: source → right → ok" in summary
    assert "2. HDMI2: source → right → right → ok" in summary
    assert "KEY_SOURCE" in proto_custom_sources.SEQUENCE_BUTTON_KEYS
    assert "KEY_RIGHT" in proto_custom_sources.SEQUENCE_BUTTON_KEYS


def test_move_custom_source_reorders_list(proto_custom_sources) -> None:
    sources = [
        {"name": "HDMI1", "keys": ["KEY_SOURCE", "KEY_OK"]},
        {"name": "HDMI2", "keys": ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"]},
        {"name": "AV", "keys": ["KEY_SOURCE", "KEY_DOWN", "KEY_OK"]},
    ]
    down = proto_custom_sources.move_custom_source(
        sources, "HDMI1", direction="move_down"
    )
    assert [item["name"] for item in down] == ["HDMI2", "HDMI1", "AV"]
    up = proto_custom_sources.move_custom_source(down, "AV", direction="move_up")
    assert [item["name"] for item in up] == ["HDMI2", "AV", "HDMI1"]
    same = proto_custom_sources.move_custom_source(
        up, "HDMI2", direction="move_up"
    )
    assert [item["name"] for item in same] == ["HDMI2", "AV", "HDMI1"]
    jump = proto_custom_sources.move_custom_source(
        sources, "HDMI1", direction="move_down", steps=2
    )
    assert [item["name"] for item in jump] == ["HDMI2", "AV", "HDMI1"]
    clamped = proto_custom_sources.move_custom_source(
        sources, "AV", direction="move_up", steps=99
    )
    assert [item["name"] for item in clamped] == ["AV", "HDMI1", "HDMI2"]


def test_classify_source_action_keys_and_ha_buttons(proto_custom_sources) -> None:
    classify = proto_custom_sources.classify_source_action
    assert classify("source") == ("key", "KEY_SOURCE")
    assert classify("KEY_RIGHT") == ("key", "KEY_RIGHT")
    assert classify("ok") == ("key", "KEY_OK")
    assert classify("button.living_hdmi") == ("button", "button.living_hdmi")
    assert classify("switch.not_a_button") is None
    assert classify("key:source") == ("key", "KEY_SOURCE")
    assert classify("key:nope") is None
    payload = proto_custom_sources.source_payload(
        name="HDMI1",
        hidden=False,
        buttons=["source", "right", "right", "ok"],
        interval=0.1,
    )
    assert payload["keys"] == ["KEY_SOURCE", "KEY_RIGHT", "KEY_RIGHT", "KEY_OK"]
    assert payload["buttons"] == ["source", "right", "right", "ok"]
    collapsed = proto_custom_sources.collapse_source_actions(payload["buttons"])
    assert collapsed == [("source", 1), ("right", 2), ("ok", 1)]
    assert proto_custom_sources.expand_source_steps(collapsed) == [
        "source",
        "right",
        "right",
        "ok",
    ]


def test_copy_sources_keeps_ocr_keywords(proto_custom_sources) -> None:
    parsed = proto_custom_sources.copy_sources(
        [
            {
                "name": "HDMI 2",
                "buttons": ["source", "ok"],
                "ocr_keyword": " HDMI3 ; 机顶盒 ",
                "识别关键字": " HDMI3 , 暂无发现信号源 ",
            }
        ]
    )
    assert parsed[0]["识别关键字"] == "HDMI3, 暂无发现信号源"
    assert proto_custom_sources.source_ocr_labels(parsed[0]) == (
        ["HDMI3", "暂无发现信号源"],
        True,
    )
    named = proto_custom_sources.copy_sources(
        [{"name": "HDMI 1", "buttons": ["source", "ok"]}]
    )
    assert proto_custom_sources.source_ocr_labels(named[0]) == (["HDMI 1"], False)


def test_resolve_reported_source_matches_homekit_names(proto_custom_sources) -> None:
    names = ["HDMI 1", "HDMI 3", "机顶盒"]
    resolve = proto_custom_sources.resolve_reported_source
    assert resolve("HDMI 1", names) == "HDMI 1"
    assert resolve("hdmi1", names) == "HDMI 1"
    assert resolve("HDMI3", names) == "HDMI 3"
    assert resolve("TV", names) is None
    assert resolve(None, names) is None


def test_hidden_sources_stay_callable_but_leave_source_list(proto_custom_sources) -> None:
    sources = proto_custom_sources.normalize_custom_sources(
        [
            {"name": "HDMI1", "keys": ["KEY_SOURCE", "KEY_OK"]},
            {
                "name": "HDMI2",
                "keys": ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"],
                "hidden": True,
                "interval": 0.2,
            },
        ]
    )
    assert proto_custom_sources.visible_source_names(sources) == ["HDMI1"]
    copied = proto_custom_sources.copy_sources(sources)
    assert copied[1]["hidden"] is True
    assert copied[1]["interval"] == 0.2
    found = proto_custom_sources.find_custom_source(sources, "hdmi2")
    assert found is not None and found["name"] == "HDMI2"
    assert proto_custom_sources.source_key_delay(found, 0.1) == 0.2
    assert proto_custom_sources.source_key_delay(sources[0], 0.1) == 0.1


def test_default_key_delay_is_snappier(proto_const) -> None:
    assert proto_const.DEFAULT_SOURCE_KEY_DELAY == 0.1
    assert 0.5 in proto_const.LEGACY_SOURCE_KEY_DELAYS
    assert 0.25 in proto_const.LEGACY_SOURCE_KEY_DELAYS


def test_run_key_sequence_pauses_between_keys(proto_client) -> None:
    client = proto_client.HisenseTvClient("127.0.0.1", uuid="aa:bb:cc:dd:ee:ff")
    client._control_warmup = False
    opened: list[str] = []
    sent: list[str] = []
    waits: list[float] = []

    def fake_open(**kwargs) -> bool:
        opened.append("open")
        return True

    def fake_send(key: str) -> None:
        sent.append(key)

    def fake_pause(seconds: float) -> None:
        waits.append(seconds)

    client.open_source = fake_open  # type: ignore[method-assign]
    client.send_key = fake_send  # type: ignore[method-assign]
    client.run_key_sequence(
        ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"],
        delay=0.4,
        pause=fake_pause,
    )
    assert opened == ["open"]
    assert sent == ["KEY_RIGHT", "KEY_OK"]
    assert waits == [0.4, 0.4]


def test_key_source_uses_open_source(proto_client) -> None:
    client = proto_client.HisenseTvClient("127.0.0.1", uuid="aa:bb:cc:dd:ee:ff")
    opened: list[str] = []

    def fake_open(**kwargs) -> bool:
        opened.append("open")
        return True

    client.open_source = fake_open  # type: ignore[method-assign]
    client.send_key("KEY_SOURCE")
    client.send_key("source")
    assert opened == ["open", "open"]


def test_cold_start_source_sequence_waits_and_retries(proto_client, proto_const) -> None:
    client = proto_client.HisenseTvClient("127.0.0.1", uuid="aa:bb:cc:dd:ee:ff")
    assert client._control_warmup is True
    ready_calls = 0
    open_kwargs: list[dict] = []
    sent: list[str] = []
    waits: list[float] = []

    def fake_wait(**kwargs) -> bool:
        nonlocal ready_calls
        ready_calls += 1
        return True

    def fake_open(**kwargs) -> bool:
        open_kwargs.append(kwargs)
        return True

    def fake_send(key: str) -> None:
        sent.append(key)

    def fake_pause(seconds: float) -> None:
        waits.append(seconds)

    client._wait_for_remoter = fake_wait  # type: ignore[method-assign]
    client.open_source = fake_open  # type: ignore[method-assign]
    client.send_key = fake_send  # type: ignore[method-assign]
    client.run_key_sequence(
        ["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"],
        delay=0.4,
        pause=fake_pause,
    )
    assert ready_calls == 1
    assert open_kwargs[0]["retries"] == proto_const.SOURCE_OPEN_RETRIES
    assert sent == ["KEY_RIGHT", "KEY_OK"]
    assert waits[0] == proto_const.SOURCE_MENU_SETTLE
    assert waits[1:] == [0.4, 0.4]
    assert client._control_warmup is False


def test_open_source_retries_local_before_mqtt(proto_client) -> None:
    import sys

    client = proto_client.HisenseTvClient("127.0.0.1", uuid="aa:bb:cc:dd:ee:ff")
    attempts = {"voice": 0, "key": 0, "mqtt": 0}
    pauses: list[float] = []
    mod = sys.modules[client.__class__.__module__]

    def fake_voice(host, text, **kwargs):
        attempts["voice"] += 1
        return None

    def fake_key(host, key, **kwargs):
        attempts["key"] += 1
        if attempts["key"] < 3:
            return None
        return 200

    def fake_publish(*args, **kwargs):
        attempts["mqtt"] += 1

    orig_voice = mod.push_voice
    orig_key = mod.send_local_key
    mod.push_voice = fake_voice
    mod.send_local_key = fake_key
    client._publish_action = fake_publish  # type: ignore[method-assign]
    try:
        ok = client.open_source(retries=4, retry_delay=0.1, pause=pauses.append)
    finally:
        mod.push_voice = orig_voice
        mod.send_local_key = orig_key
    assert ok is True
    assert attempts["voice"] == 3
    assert attempts["key"] == 3
    assert attempts["mqtt"] == 0
    assert pauses == [0.1, 0.1]


def test_send_key_without_mqtt_uses_lan_remoter(proto_client, monkeypatch) -> None:
    client = proto_client.HisenseTvClient("192.0.2.10", uuid="aa:bb:cc:dd:ee:ff")
    sent: list[str] = []

    def fake_lan(host, key, **kwargs):
        sent.append(key)
        return 200

    monkeypatch.setattr(proto_client, "send_local_key", fake_lan)
    client.send_key("KEY_RIGHT")
    assert sent == ["KEY_RIGHT"]


def test_send_key_without_mqtt_or_lan_is_connection_error(
    proto_client, monkeypatch
) -> None:
    client = proto_client.HisenseTvClient("192.0.2.10", uuid="aa:bb:cc:dd:ee:ff")
    monkeypatch.setattr(proto_client, "send_local_key", lambda *a, **k: None)
    with pytest.raises(ConnectionError, match="not connected"):
        client.send_key("KEY_RIGHT")


def test_open_source_without_mqtt_or_lan_is_connection_error(
    proto_client, monkeypatch
) -> None:
    client = proto_client.HisenseTvClient("192.0.2.10", uuid="aa:bb:cc:dd:ee:ff")
    monkeypatch.setattr(proto_client, "push_voice", lambda *a, **k: None)
    monkeypatch.setattr(proto_client, "send_local_key", lambda *a, **k: None)
    with pytest.raises(ConnectionError, match="not connected"):
        client.open_source()


def test_run_key_sequence_without_mqtt_uses_lan(proto_client, monkeypatch) -> None:
    client = proto_client.HisenseTvClient("192.0.2.10", uuid="aa:bb:cc:dd:ee:ff")
    client._control_warmup = False
    sent: list[str] = []

    def fake_lan(host, key, **kwargs):
        sent.append(key)
        return 200

    monkeypatch.setattr(proto_client, "send_local_key", fake_lan)
    monkeypatch.setattr(proto_client, "push_voice", lambda *a, **k: 200)
    client.run_key_sequence(["KEY_SOURCE", "KEY_RIGHT", "KEY_OK"], delay=0)
    assert sent == ["KEY_RIGHT", "KEY_OK"]


def test_require_creds_is_connection_error(proto_client) -> None:
    client = proto_client.HisenseTvClient("192.0.2.10", uuid="aa:bb:cc:dd:ee:ff")
    with pytest.raises(ConnectionError, match="Not connected"):
        client._require_creds()


def test_hub_source_macros_reconnect_and_fail_soft() -> None:
    from pathlib import Path

    hub = (
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / "hisense_e7n"
        / "hub.py"
    ).read_text(encoding="utf-8")
    assert "_ensure_source_control" in hub
    assert "mqtt_connected" in hub
    assert "Could not send source keys" in hub
    entity = (
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / "hisense_e7n"
        / "entity.py"
    ).read_text(encoding="utf-8")
    assert "except RuntimeError as err" in entity


def test_ordered_sequence_text_supports_non_adjacent_repeats(
    proto_custom_sources,
) -> None:
    cs = proto_custom_sources
    actions, unknown = cs.parse_ordered_sequence_text("下, 右, 下")
    assert unknown == []
    assert actions == ["down", "right", "down"]
    assert cs.has_non_adjacent_repeats(actions) is True
    assert cs.format_sequence_text(actions, chinese=True) == "下, 右, 下"

    actions2, unknown2 = cs.parse_ordered_sequence_text("设置 → 下*2 → 右 → 下 → 确认")
    assert unknown2 == []
    assert actions2 == ["settings", "down", "down", "right", "down", "ok"]
    assert cs.format_sequence_text(actions2, chinese=True) == "设置, 下×2, 右, 下, 确认"

    actions3, unknown3 = cs.parse_ordered_sequence_text(
        "button.audio_menu, right, button.audio_menu"
    )
    assert unknown3 == []
    assert actions3 == ["button.audio_menu", "right", "button.audio_menu"]
    assert cs.has_non_adjacent_repeats(actions3) is True

    actions4, unknown4 = cs.parse_ordered_sequence_text("下, 无效按键, 右")
    assert actions4 == ["down", "right"]
    assert unknown4 == ["无效按键"]

    assert cs.has_non_adjacent_repeats(["source", "right", "right", "ok"]) is False
