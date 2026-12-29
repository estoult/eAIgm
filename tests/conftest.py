"""Shared fixtures: every test runs against an isolated data directory."""
from __future__ import annotations

import os

import pytest

from app.campaigns import CampaignService
from app.database import CampaignDB
from app.memory_files import MemoryStore
from app.settings import SettingsStore


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("GM_DATA_DIR", str(d))
    return d


@pytest.fixture
def settings(data_dir):
    return SettingsStore(data_dir / "settings.json")


@pytest.fixture
def service(data_dir):
    return CampaignService(data_dir / "campaigns")


@pytest.fixture
def campaign(service):
    c = service.create(
        name="Test Campaign",
        character_name="Aria",
        character_description="A traveling cartographer.",
        premise="A melancholic fantasy of isolation and belonging.",
        themes=["isolation", "belonging"],
    )
    yield c
    c.close()


@pytest.fixture
def store(campaign):
    return campaign.store


@pytest.fixture
def db(campaign):
    return campaign.db