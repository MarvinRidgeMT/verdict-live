"""integration/config.yaml names the default slot; slot_ports() moves it to this slot."""

from __future__ import annotations

import pytest

from integration.config import CONFIG_PATH, load_config


@pytest.fixture
def no_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VERDICT_PORT_OFFSET", raising=False)
    monkeypatch.delenv("VERDICT_CLUSTER", raising=False)


def test_default_slot_config_is_unchanged(no_slot: None) -> None:
    import yaml

    assert load_config() == yaml.safe_load(CONFIG_PATH.read_text())


def test_slot_three_moves_receiver_port_and_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERDICT_PORT_OFFSET", "200")
    cfg = load_config()
    assert cfg["e2e"]["incidents_url"] == "http://127.0.0.1:9295/incidents"
    assert "http://127.0.0.1:9295/healthz" in cfg["components"]["receiver_check"]["real"]["cmd"]
    start = cfg["components"]["receiver_start"]["real"]["cmd"]
    assert start[start.index("--port") + 1] == "9295"
    assert "9095" not in repr(cfg)
