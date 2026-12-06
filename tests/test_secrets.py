from __future__ import annotations

import stat

import pytest

from eol_tako.secrets import SecretError, SecretStore


def test_secret_store_roundtrip_is_private(tmp_path) -> None:
    store = SecretStore(tmp_path / "secrets.env")

    store.set({"SLACK_WEBHOOK": "slack://a/b/c", "NTFY": "topic"})

    assert store.load() == {"SLACK_WEBHOOK": "slack://a/b/c", "NTFY": "topic"}
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert not (tmp_path / "secrets.env.bak").exists()


def test_update_merges_existing_values(tmp_path) -> None:
    store = SecretStore(tmp_path / "secrets.env")
    store.set({"A": "1", "B": "2"})

    store.update(lambda values: {**values, "C": "3"})

    assert store.load() == {"A": "1", "B": "2", "C": "3"}


def test_delete_removes_only_named_values(tmp_path) -> None:
    store = SecretStore(tmp_path / "secrets.env")
    store.set({"A": "1", "B": "2"})

    store.delete(["A"])

    assert store.load() == {"B": "2"}


def test_missing_sidecar_loads_empty(tmp_path) -> None:
    assert SecretStore(tmp_path / "missing.env").load() == {}


def test_invalid_line_is_rejected(tmp_path) -> None:
    path = tmp_path / "secrets.env"
    path.write_text("not a setting\n", encoding="utf-8")

    with pytest.raises(SecretError, match="expected NAME=value"):
        SecretStore(path).load()


def test_newline_in_a_value_is_rejected(tmp_path) -> None:
    store = SecretStore(tmp_path / "secrets.env")

    with pytest.raises(SecretError, match="newline"):
        store.set({"TOKEN": "one\ntwo"})
