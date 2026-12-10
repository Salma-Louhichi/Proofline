"""The web app and the worker are two processes of one deployment. A setting only one
of them has is how features passed every test and still failed on Azure: the web app
seals a secret the worker cannot open, or describes a sandbox the worker lacks."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SHARED = {
    "PROOFLINE_DATABASE_URL",
    "PROOFLINE_SESSION_SECRET",  # sealed test access, tracker tokens, webhooks
    "PROOFLINE_PLATFORM_MONTHLY_USD",  # runs start in both: pages and schedules
    "PROOFLINE_PUBLIC_URL",  # links in pages, emails and chat messages
    "PROOFLINE_TARGETS_FILE",  # the sample application's address
    "PROOFLINE_SANDBOX_BACKEND",  # whether there is a browser to explore with
    "PROOFLINE_REMOTE_SANDBOX_TOKEN",
}


@pytest.mark.parametrize("app", ["api", "worker"])
def test_both_processes_get_the_settings_they_share(repo_root: Path, app: str) -> None:
    text = (repo_root / "infra/terraform/modules/containerapps/main.tf").read_text()
    block = re.search(rf'resource "azurerm_container_app" "{app}" \{{(.*?)\n\}}', text, re.DOTALL)
    assert block is not None
    given = set(re.findall(r"PROOFLINE_[A-Z_]+", block.group(1)))
    assert given >= SHARED, f"{app} lacks {sorted(SHARED - given)}"
    secrets = re.search(r"contains\(\[(.*?)\], k\)", block.group(1))
    assert secrets is not None
    assert "session-secret" in secrets.group(1)
