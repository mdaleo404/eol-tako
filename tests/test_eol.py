from __future__ import annotations

from datetime import date

import httpx
import pytest

from eol_tako.eol import EolApiError, EolClient, UnknownProduct, parse_cycle, parse_date
from support import FETCHED


def _client(handler) -> EolClient:
    return EolClient(base_url="https://eol.test/api", transport=httpx.MockTransport(handler))


def test_dated_cycle_leaves_the_eol_decision_to_the_evaluator() -> None:
    snapshot = parse_cycle(
        {"cycle": "3.13", "eol": "2026-01-05"},
        product="python",
        fetched_at=FETCHED,
    )
    assert snapshot.eol_date == date(2026, 1, 5)
    assert snapshot.is_eol is None


def test_boolean_upstream_flags_are_preserved() -> None:
    assert parse_cycle({"cycle": "1", "eol": True}, product="python", fetched_at=FETCHED).is_eol is True
    assert parse_cycle({"cycle": "1", "eol": False}, product="python", fetched_at=FETCHED).is_eol is False


def test_parse_date_accepts_dates_and_ignores_other_values() -> None:
    assert parse_date("2026-01-05") == date(2026, 1, 5)
    assert parse_date("not-a-date") is None
    assert parse_date(None) is None


def test_cycle_without_a_value_is_rejected() -> None:
    with pytest.raises(EolApiError, match="missing a cycle"):
        parse_cycle({"eol": "2026-01-05"}, product="python", fetched_at=FETCHED)


def test_list_products_sorts_the_catalogue() -> None:
    client = _client(lambda request: httpx.Response(200, json=["python", "alpine"]))
    try:
        assert client.list_products() == ["alpine", "python"]
    finally:
        client.close()


def test_list_products_rejects_a_non_list() -> None:
    client = _client(lambda request: httpx.Response(200, json={"products": []}))
    try:
        with pytest.raises(EolApiError, match="not a list"):
            client.list_products()
    finally:
        client.close()


def test_list_products_wraps_http_errors() -> None:
    client = _client(lambda request: httpx.Response(500))
    try:
        with pytest.raises(EolApiError, match="could not list products"):
            client.list_products()
    finally:
        client.close()


def test_unknown_product_maps_to_a_specific_error() -> None:
    client = _client(lambda request: httpx.Response(404))
    try:
        with pytest.raises(UnknownProduct, match="unknown product"):
            client.get_cycles("python")
    finally:
        client.close()


def test_cycle_fetch_wraps_http_errors() -> None:
    client = _client(lambda request: httpx.Response(503))
    try:
        with pytest.raises(EolApiError, match="could not fetch python"):
            client.get_cycles("python")
    finally:
        client.close()


def test_cycle_fetch_rejects_a_non_list() -> None:
    client = _client(lambda request: httpx.Response(200, json={"cycle": "1"}))
    try:
        with pytest.raises(EolApiError, match="were not a list"):
            client.get_cycles("python")
    finally:
        client.close()


def test_cycle_fetch_parses_entries() -> None:
    client = _client(
        lambda request: httpx.Response(
            200,
            json=[
                {"cycle": "3.13", "eol": "2027-10-31", "latest": "3.13.5"},
                {"cycle": "3.12", "eol": True},
                "not-a-mapping",
            ],
        )
    )
    try:
        cycles = client.get_cycles("python")
    finally:
        client.close()

    assert [cycle.cycle for cycle in cycles] == ["3.13", "3.12"]
    assert cycles[0].eol_date == date(2027, 10, 31)
    assert cycles[0].is_eol is None
    assert cycles[1].is_eol is True
