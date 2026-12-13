"""Phase 4: Safe SQLite backup utility with rotation."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict


def create_sqlite_backup(
    db_path: Path,
    backup_dir: Path,
    keep_last: int = 7,
) -> Dict[str, Any]:
    """Create a consistent SQLite backup using sqlite3.Connection.backup() and rotate old files."""
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    dest = backup_dir / f"vpn_backup_{ts}.db"

    src_conn = sqlite3.connect(str(db_path))
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    backups = sorted(backup_dir.glob("vpn_backup_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[max(1, keep_last):]:
        old.unlink(missing_ok=True)

    remaining = sorted(backup_dir.glob("vpn_backup_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return {
        "backup_file": str(dest),
        "size_bytes": dest.stat().st_size,
        "total_backups": len(remaining),
    }
