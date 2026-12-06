from __future__ import annotations

import pytest

from eol_tako.delivery import AppriseNotifier, redact


def test_redact_replaces_the_secret_and_bounds_the_message() -> None:
    secret = "https://example.test/hook/SECRET"
    text = redact(f"failed {secret} " + "x" * 3000, {secret: "ops"})

    assert "SECRET" not in text
    assert "<ops>" in text
    assert len(text) == 2000


def test_apprise_rejects_an_unusable_url() -> None:
    notifier = AppriseNotifier()

    with pytest.raises(ValueError, match="rejected"):
        notifier.send(channel="ops", url="not-a-valid-url", title="title", body="body")
