"""Core storage boundary (100% Python stdlib).

Owns SQLite STRICT WAL connections, idempotent PRAGMA user_version migrations,
and content-addressed raw blob deduplication (<sha256[:2]>/<sha256>.blob).
"""

__all__: list[str] = []
