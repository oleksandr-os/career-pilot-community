"""Transfer one consistent SQLite snapshot to or from an encrypted release asset."""

import argparse
import gzip
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet


def validate(db):
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("Invalid SQLite checkpoint")
    db.execute("SELECT external_id, url FROM discovered_listings LIMIT 0")


def pack(database, asset, cipher):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(":memory:")) as snapshot:
            source.backup(snapshot)
            validate(snapshot)
            encrypted = cipher.encrypt(gzip.compress(snapshot.serialize(), compresslevel=5))
    with asset.open("xb") as output:
        output.write(encrypted)


def restore(database, asset, cipher):
    image = gzip.decompress(cipher.decrypt(asset.read_bytes()))
    with closing(sqlite3.connect(":memory:")) as snapshot:
        snapshot.deserialize(image)
        validate(snapshot)
    with database.open("xb") as output:
        output.write(image)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("pack", "restore"))
    parser.add_argument("database", type=Path)
    parser.add_argument("asset", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    operation = pack if args.operation == "pack" else restore
    operation(args.database, args.asset, Fernet(os.environ["CHECKPOINT_KEY"]))
