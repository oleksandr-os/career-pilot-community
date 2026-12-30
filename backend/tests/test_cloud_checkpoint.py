import sqlite3

import pytest
from cryptography.fernet import Fernet, InvalidToken

from backend.app.daily import initialize
from backend.app.jobs import JobStore
from scripts.cloud_checkpoint import pack, restore


def test_encrypted_checkpoint_preserves_seen_jobs_and_refuses_wrong_key(tmp_path):
    source, target, asset = [tmp_path / name for name in ("source.db", "restored.db", "state.fernet")]
    initialize(JobStore(source))
    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO discovered_listings(external_id,url) VALUES(1,'https://example.test/job')")
    cipher = Fernet(Fernet.generate_key())
    pack(source, asset, cipher)
    with pytest.raises(InvalidToken):
        restore(target, asset, Fernet(Fernet.generate_key()))
    assert not target.exists()
    restore(target, asset, cipher)
    with pytest.raises(FileExistsError):
        restore(target, asset, cipher)
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT external_id,url FROM discovered_listings").fetchall() == [(1, "https://example.test/job")]
