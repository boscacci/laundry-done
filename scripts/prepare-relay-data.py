"""Back up the live SQLite database and grant the non-root image write access."""

import os
from pathlib import Path
import sqlite3
import tempfile

root = Path("/data")
db = root / "events.sqlite3"
if db.is_symlink() or not db.is_file():
    raise SystemExit("Expected a regular relay database")
backup = Path("/backup") / (os.environ["RELEASE_COMMIT"] + ".sqlite3")
if not backup.exists():
    with tempfile.NamedTemporaryFile(dir=backup.parent) as temp:
        with (
            sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as src,
            sqlite3.connect(temp.name) as dst,
        ):
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise SystemExit("SQLite backup verification failed")
        os.link(temp.name, backup)
for entry in [root, db]:
    os.chown(entry, -1, 10001)
    entry.chmod(entry.stat().st_mode | (0o070 if entry.is_dir() else 0o060))
