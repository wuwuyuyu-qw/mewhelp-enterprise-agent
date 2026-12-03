"""Read both LangGraph row counts in one snapshot on a read-only volume."""
from contextlib import closing
from pathlib import Path
import sqlite3


def checkpoint_counts(path: Path, *, stopped: bool) -> dict[str, int]:
    uri = path.as_uri() + "?mode=ro"
    if stopped and not any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        # A cleanly stopped WAL database on a read-only mount cannot create -shm.
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("BEGIN")
        return {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("checkpoints", "writes")}
