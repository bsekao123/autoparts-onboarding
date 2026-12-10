# M1 Plain-Language Guide: Storage, Sink & Safety Contracts

Why did we build Milestone M1's storage and sink layer the way we did? Below is a plain-language guide connecting each engineering mechanism to a real-world analogy and the AutoParts.com business problem it solves.

---

## 1. Content-Addressed Blob Vault (`DATA_DIR/uploads/<sha256[:2]>/<sha256>.blob`)
- **Analogy — A Digital Fingerprint Coat Check:** Instead of filing coats by the customer's name ("inventory_final_v2.csv", which 12 suppliers might use), you hash the exact fabric and stitch pattern (SHA-256) and hang it on hook `#a3/a39f...`. If the same supplier uploads the exact same file twice, the coat check hands back the same ticket immediately without storing a second copy.
- **Why It Matters:** Every publish receipt points to the exact `input_sha256` bytes that entered the pipeline, and streaming in 64 KB chunks up to a 50 MB cap means a 500 MB accidental dump is rejected at the door without crashing the server.

## 2. `STRICT` SQLite WAL Ledger (`onboard.db`)
- **Analogy — A Bank Vault Ledger With Typed Columns:** A regular spreadsheet lets someone type `"N/A"` into a `Quantity` column and silently keeps going. SQLite `STRICT` mode acts like a strict bank teller: if a column is `INTEGER`, anything that isn't a whole number is rejected on the spot. WAL (Write-Ahead Logging) + `busy_timeout=5000` lets readers inspect live progress while writers append events without colliding.
- **Why It Matters:** Prevents silent data corruption and `database is locked` errors when the Web UI streams live progress while background stages write findings.

## 3. Covering Brand + Part-Number Index (`idx_staged_skus_brand_part`)
- **Analogy — A Parts Counter Cross-Reference Book Sorted by `(Supplier, Brand, Part#)`:** Instead of flipping through every page of a 50,000-part catalogue to check if `BOSCH 0986494561` already exists, you jump straight to the exact tab. Because the index covers the lookup columns, SQLite doesn't even have to open the main binder.
- **Why It Matters:** Keeps duplicate SKU detection and ACES/PIES fitment joins fast even as supplier catalogues scale.

## 4. 500-Row Finding Cap + Exact Failure Count (`gate_findings`)
- **Analogy — A Building Inspector's Defect Sample:** If a warehouse has 12,000 cracked tiles, the inspector doesn't photograph all 12,000 tiles to prove the floor is broken—they attach 500 representative photos and write *"Total cracked tiles: 12,000 (sample capped at 500)"* on the cover sheet.
- **Why It Matters:** A supplier feed with 50,000 broken rows won't blow up `onboard.db` or freeze the browser UI, while the operator and supplier still see the exact total failure count.

## 5. Two-Key Nuclear Launch Publish (`FileSink.promote`)
- **Analogy — Dual-Key Missile Launch:** Turning one key isn't enough. Key 1 is the automated Gate (`PASS` or `WARN_APPROVED`—never `BLOCK`). Key 2 is a named human operator (`approved_by="alice.ops"`, never `"system"`). Both keys must turn before a staged catalogue goes live on AutoParts.com.
- **Why It Matters:** Guarantees no broken feed slips through unreviewed, and no automated script can silently bypass a `BLOCK` gate.

## 6. Idempotency Key (`idempotency_key`)
- **Analogy — A Check Number on a Wire Transfer:** If your browser freezes and you click "Send Payment" twice with the same check number (`idem-run42-v1`), the bank processes it once and hands back the original confirmation receipt (`idempotent_replay=True`) the second time.
- **Why It Matters:** Network retries or operator double-clicks can never publish duplicate snapshots or corrupt audit history.

## 7. Snapshot Rollback (`FileSink.rollback`)
- **Analogy — Time-Machine Restore Point With a Paper Trail:** Rolling back doesn't erase history—it restores yesterday's known-good `active.json` snapshot and writes a new `ROLLBACK` entry in the ledger pointing back to the restored `parent_snapshot_id`.
- **Why It Matters:** If a newly published supplier feed breaks live search or pricing, the operator can revert to the prior good catalogue in one click while keeping a complete forensic trail.

## 8. The One-Email Rule (`OneEmailDiagnostic`)
- **Analogy — One Complete Car Inspection Report Instead of Five Separate Phone Calls:** Nobody wants a mechanic to call Monday about a flat tire, Tuesday about a dead battery, and Wednesday about brake pads. By running Gate 1 (syntax/encoding/SPC) and Gate 2 (ACES fitment & PIES specs) together on the very first upload, the operator sends **one** crystal-clear email listing every issue at once.
- **Why It Matters:** Cuts supplier onboarding calendar time from weeks of email ping-pong down to a single turnaround.
