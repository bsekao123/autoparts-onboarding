#!/usr/bin/env python3
"""Deterministic >50 MiB streaming probe generator (100% Python stdlib).

Generates an exact-byte-count automotive inventory CSV stream on demand
without committing a 50+ MiB blob into git history.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

DEFAULT_OVERSIZE_BYTES: int = 52_428_801  # 50 MiB + 1 byte
_HEADER_LINE: bytes = b"part_number,brand,qoh,atp,unit_price,core_charge,aces_year,aces_make,aces_model\n"
_ROW_TEMPLATE: str = "AP-{idx:07d},ACDELCO,{qoh},{atp},{price:.2f},{core:.2f},{year},Ford,F-150\n"


def write_oversize_probe(
    dest: Path,
    target_bytes: int = DEFAULT_OVERSIZE_BYTES,
) -> tuple[Path, str, int]:
    """Stream deterministic automotive CSV rows to *dest* up to exact *target_bytes*.

    Returns ``(dest_path, sha256_hex, exact_byte_count)``.
    """
    if target_bytes < len(_HEADER_LINE):
        raise ValueError(f"target_bytes must be >= {len(_HEADER_LINE)}, got {target_bytes}")

    dest_path = Path(dest)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    hasher = hashlib.sha256()
    written = 0

    with dest_path.open("wb") as fh:
        fh.write(_HEADER_LINE)
        hasher.update(_HEADER_LINE)
        written += len(_HEADER_LINE)

        idx = 1
        chunk_buf = bytearray()
        flush_threshold = 65_536

        while written < target_bytes:
            qoh = 10 + (idx % 45)
            atp = max(0, qoh - 2)
            price = 19.95 + (idx % 200) * 0.5
            core = 15.00 if (idx % 10 == 0) else 0.00
            year = 2015 + (idx % 11)
            row_bytes = _ROW_TEMPLATE.format(
                idx=idx,
                qoh=qoh,
                atp=atp,
                price=price,
                core=core,
                year=year,
            ).encode("ascii")

            remaining = target_bytes - written
            if len(row_bytes) > remaining:
                row_bytes = row_bytes[:remaining]

            chunk_buf.extend(row_bytes)
            written += len(row_bytes)
            idx += 1

            if len(chunk_buf) >= flush_threshold or written >= target_bytes:
                data = bytes(chunk_buf)
                fh.write(data)
                hasher.update(data)
                chunk_buf.clear()

    return dest_path, hasher.hexdigest(), written
