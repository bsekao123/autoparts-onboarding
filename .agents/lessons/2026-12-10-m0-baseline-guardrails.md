# M0 Baseline Guardrails (2026-12-10)

- **Never open `.yaml` or `.yml` files without `encoding="utf-8-sig"` and `.lstrip("\ufeff")` stripping when parsing configs or lessons.**  
  Supplier and Windows-authored YAML files frequently carry a UTF-8 BOM (`\xef\xbb\xbf`) that breaks naive YAML parsers and causes silent key-lookup failures.

- **Never define SQLite tables without `STRICT` or open `onboard.db` without `PRAGMA journal_mode=WAL;`, `PRAGMA busy_timeout=5000;`, and `PRAGMA foreign_keys=ON;`.**  
  Non-strict SQLite tables allow silent type-affinity coercion bugs, while missing WAL/busy-timeout settings cause `database is locked` failures under concurrent Web UI and CLI runs.

- **Never place `DATA_DIR` (`onboard.db`, `uploads/`, `staging/`) inside a desktop cloud-synced folder (OneDrive, Google Drive, Dropbox, iCloud, Box Sync).**  
  Desktop sync daemons lock and conflict on `.db-wal` and `.db-shm` sidecar files, corrupting active SQLite transactions.

- **Never pass raw supplier feeds or more than 5 masked sample rows to an LLM mapping helper.**  
  Restricting LLM context to column headers and at most 5 masked sample rows prevents PII/pricing leakage and keeps onboarding deterministic and low-cost.
