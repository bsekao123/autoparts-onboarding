# ADR-002: Content-Addressed Blob Vault & Sync-Folder Isolation

- **Status:** Accepted (Milestone M1)
- **Deciders:** AutoParts.com Onboarding Engineering (FDE Orchestrator)
- **Commercial Outcome (`[A]` Altitude):** Guarantee byte-level forensic reproducibility of every supplier feed ever uploaded while preventing cloud-sync file-lock crashes and unbounded disk/memory exhaustion on malformed or oversized feeds.
- **Related Contracts:** [PLAN.md](../../PLAN.md), [AGENTS.md](../../AGENTS.md), [ui/api-contract.json](../../ui/api-contract.json)

---

## Context

Supplier feeds arrive in sizes up to tens of megabytes across `.csv`, `.xlsx`, `.xml`, `.json`, and legacy flat files. Storing raw payloads inside SQLite BLOB columns bloats the transactional database, degrades WAL checkpointing, and complicates deduplication. Additionally, placing `onboard.db` (and its `.db-wal` / `.db-shm` sidecars) inside desktop-synced folders such as OneDrive or Google Drive Desktop causes silent file-lock corruption. Finally, unbounded HTTP uploads expose the server to memory exhaustion and slow denial-of-service failures.

## Decision

We adopt a **Three-Tier Storage & Sync-Isolation Architecture**:

1. **Tier 1 — Content-Addressed Blob Vault (`DATA_DIR/uploads/`):**
   - `store_blob_stream()` reads incoming binary streams in **64 KB (`65536`-byte) chunks**, computing `SHA-256` incrementally while writing to a temporary file under `DATA_DIR/uploads/.tmp/`.
   - Once complete, the blob is atomically moved to `DATA_DIR/uploads/<sha256[:2]>/<sha256>.blob`. If that content-addressed path already exists, the temporary file is discarded and `BlobRecord(..., deduplicated=True)` is returned with zero duplicate disk usage.
2. **Bounded 50 MB Upload Cap (`52,428,800` bytes):**
   - Streaming halts immediately if cumulative bytes exceed `max_bytes` (default `50 * 1024 * 1024 = 52,428,800` bytes), cleans up the `.tmp` partial file, and raises `UploadSizeLimitError` (mapped to HTTP `413` in the API contract).
3. **Tier 2 — Relational Metadata (`DATA_DIR/onboard.db`):**
   - SQLite stores only the 64-character `input_sha256` reference, `byte_size`, and structured run/finding metadata—never raw file bytes.
4. **Tier 3 — Sync-Folder Isolation & Edge Collaboration:**
   - `DATA_DIR` (`onboard.db`, `uploads/`, `staging/`, `published/`) must reside on a non-synced local filesystem path. `python3 tasks.py doctor` explicitly rejects paths matching cloud-sync folder tokens (`onedrive`, `google drive`, `dropbox`, `icloud`, etc.).
   - External collaboration (exporting Class-E templates or sharing signed Onboarding Receipts) happens strictly via explicit Google Drive edge API export/import (`transport.type = "gdrive_edge"`), never via live synced folders.

## Consequences

- **Positive:** Re-uploading an identical feed (e.g., operator retry or supplier re-send) deduplicates in O(1) disk space; memory usage during upload remains O(64 KB) regardless of file size; zero `.db-wal` cloud-sync corruption.
- **Negative / Trade-offs:** Operators cannot place `ONBOARD_DATA_DIR` inside OneDrive/Google Drive Desktop; temporary `.tmp` remnants from hard crashes require `gc_staging()` cleanup.
- **Verification:** Enforced by `tests/test_store.py` (64 KB chunked dedup, `52,428,801`-byte `UploadSizeLimitError`, `.tmp` cleanup) and `python3 tasks.py doctor`.
