# fuzz_telemetry_harness.py
from __future__ import annotations

import argparse
import hashlib
import random
import sqlite3
import struct
import sys
from dataclasses import dataclass, field

from lora_sms_codec import HEADER_SIZE, MAX_FRAG_BYTES, fragment_blob, pack_frame, unpack_frame
from sync_validator import (
    BatchReceipt,
    SyncInvariantError,
    apply_receipts,
    canonical_payload_sha256,
    checkout_batch,
    init_db,
    ingest_record,
    reap_expired_leases,
)

DAY_MS = 86_400_000
BASE_EPOCH_S = 1_766_808_000


@dataclass
class FragmentBuffer:
    ttl_s: int = 300
    chunks: dict[tuple[int, int], dict[int, bytes]] = field(default_factory=dict)
    first_seen_s: dict[tuple[int, int], int] = field(default_factory=dict)
    assembled: list[tuple[int, int, bytes]] = field(default_factory=list)
    dropped_expired: int = 0
    dropped_invalid: int = 0

    def push(self, frame: bytes, now_s: int) -> None:
        self.evict_expired(now_s)
        try:
            meta = unpack_frame(frame)
        except ValueError:
            self.dropped_invalid += 1
            return

        key = (meta["node_hash32"], meta["seq_no"])
        cnt = meta["frag_cnt"]
        idx = meta["frag_idx"]
        if cnt == 0 or idx >= cnt:
            self.dropped_invalid += 1
            return

        bucket = self.chunks.setdefault(key, {})
        self.first_seen_s.setdefault(key, now_s)
        # Idempotent chunk overwrite only for identical bytes; reject conflicting duplicates.
        if idx in bucket and bucket[idx] != meta["payload"]:
            self.dropped_invalid += 1
            return
        bucket[idx] = meta["payload"]

        if len(bucket) == cnt:
            blob = b"".join(bucket[i] for i in range(cnt))
            self.assembled.append((key[0], key[1], blob))
            del self.chunks[key]
            del self.first_seen_s[key]

    def evict_expired(self, now_s: int) -> None:
        expired = [k for k, ts in self.first_seen_s.items() if now_s - ts > self.ttl_s]
        for k in expired:
            del self.chunks[k]
            del self.first_seen_s[k]
            self.dropped_expired += 1


def _flip_random_byte(rng: random.Random, data: bytes) -> bytes:
    if not data:
        return data
    buf = bytearray(data)
    idx = rng.randrange(len(buf))
    buf[idx] ^= 1 << rng.randrange(8)
    return bytes(buf)


def run_fuzz(seed: int, iterations: int = 500) -> dict[str, int]:
    rng = random.Random(seed)
    conn = sqlite3.connect(":memory:")
    init_db(conn)
    frag_buf = FragmentBuffer(ttl_s=120)

    metrics = {
        "frames_packed": 0,
        "frames_corrupted": 0,
        "fragments_reordered": 0,
        "blobs_assembled": 0,
        "records_inserted": 0,
        "records_duplicate": 0,
        "records_quarantined": 0,
        "stale_clock_flagged": 0,
        "leases_reaped": 0,
        "batches_acked": 0,
        "batches_rejected": 0,
    }

    now_ms = BASE_EPOCH_S * 1000
    seq_by_node: dict[int, int] = {0xA101: 0, 0xA102: 0}
    inflight_ids: list[str] = []

    for step in range(iterations):
        node_hash = rng.choice([0xA101, 0xA102])
        # Occasionally replay a prior seq_no to test duplicate suppression.
        if rng.random() < 0.15 and seq_by_node[node_hash] > 0:
            seq_no = rng.randrange(1, seq_by_node[node_hash] + 1)
        else:
            seq_by_node[node_hash] += 1
            seq_no = seq_by_node[node_hash]

        now_s = BASE_EPOCH_S + step * 10
        now_ms = now_s * 1000

        # Skew modes: normal, future jitter, stale (>24h), negative/epoch-zero.
        skew_mode = rng.choices(
            ["normal", "stale_24h", "future_skew", "zero_epoch"],
            weights=[0.65, 0.20, 0.10, 0.05],
        )[0]
        if skew_mode == "stale_24h":
            recorded_ms = now_ms - (DAY_MS + rng.randint(1_000, DAY_MS * 3))
        elif skew_mode == "future_skew":
            recorded_ms = now_ms + rng.randint(5_000, 600_000)
        elif skew_mode == "zero_epoch":
            recorded_ms = 0
        else:
            recorded_ms = now_ms - rng.randint(0, 30_000)

        value = rng.uniform(-80.0, 150.0)
        raw_blob = f"node={node_hash:x};seq={seq_no};val={value:.4f}".encode("utf-8")
        parts = fragment_blob(raw_blob, chunk_size=rng.choice([8, 16, 32]))
        frag_cnt = len(parts)

        frames: list[bytes] = []
        for idx, part in enumerate(parts):
            frame = pack_frame(
                node_hash32=node_hash,
                seq_no=seq_no,
                epoch_s=max(0, recorded_ms // 1000),
                metric_id=1,
                value=value,
                frag_idx=idx,
                frag_cnt=frag_cnt,
                payload=part[:MAX_FRAG_BYTES],
            )
            if rng.random() < 0.08:
                frame = _flip_random_byte(rng, frame)
                metrics["frames_corrupted"] += 1
            if rng.random() < 0.03:
                frame = frame[: max(1, HEADER_SIZE // 2)]
                metrics["frames_corrupted"] += 1
            frames.append(frame)
            metrics["frames_packed"] += 1

        # Simulate out-of-order delivery and optional packet drop on one fragment.
        delivery_order = list(range(len(frames)))
        rng.shuffle(delivery_order)
        metrics["fragments_reordered"] += 1
        drop_idx = rng.randrange(len(frames)) if (frag_cnt > 1 and rng.random() < 0.05) else -1

        for i in delivery_order:
            if i == drop_idx:
                continue
            frag_buf.push(frames[i], now_s=now_s)

        while frag_buf.assembled:
            assembled_node, assembled_seq, _ = frag_buf.assembled.pop(0)
            metrics["blobs_assembled"] += 1
            event_id = hashlib.sha256(f"{seed}:{assembled_node}:{assembled_seq}".encode()).hexdigest()[:24]
            rec = {
                "event_id": event_id,
                "schema_version": 1,
                "farm_id": "farm:ng-01",
                "node_id": f"node-{assembled_node:x}",
                "sensor_id": "s-moisture-01",
                "seq_no": assembled_seq,
                "recorded_at_ms": recorded_ms,
                "ingested_at_ms": now_ms,
                "metric": "soil_moisture_pct",
                "value": value,
                "unit": "pct",
                "quality_flags": 0,
            }
            rec["payload_sha256"] = canonical_payload_sha256(rec)
            if rng.random() < 0.05:
                rec["payload_sha256"] = "0" * 64  # deliberate digest fault

            status = ingest_record(conn, rec)
            if status == "inserted":
                metrics["records_inserted"] += 1
            elif status == "duplicate":
                metrics["records_duplicate"] += 1
            else:
                metrics["records_quarantined"] += 1

        # Lease expiry + checkout + partial receipts.
        reaped = reap_expired_leases(conn, now_ms=now_ms + 60_000)
        metrics["leases_reaped"] += reaped

        if step % 7 == 0:
            batch = checkout_batch(conn, limit=16, now_ms=now_ms, lease_ms=10_000)
            inflight_ids = [b["event_id"] for b in batch]
            receipts: list[BatchReceipt] = []
            for eid in inflight_ids:
                roll = rng.random()
                if roll < 0.80:
                    receipts.append(BatchReceipt(eid, "acked"))
                    metrics["batches_acked"] += 1
                elif roll < 0.90:
                    receipts.append(BatchReceipt(eid, "duplicate"))
                    metrics["batches_acked"] += 1
                else:
                    receipts.append(BatchReceipt(eid, "rejected", "ERR_OUT_OF_RANGE"))
                    metrics["batches_rejected"] += 1
            if receipts:
                apply_receipts(conn, receipts, now_ms=now_ms + 500)

    # Hard invariants after fuzz run.
    dup_seq = conn.execute(
        "SELECT COUNT(*) FROM (SELECT node_id, seq_no FROM telemetry_outbox GROUP BY node_id, seq_no HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    if dup_seq != 0:
        raise SyncInvariantError(f"duplicate (node_id, seq_no) detected: {dup_seq}")

    stale_cnt = conn.execute(
        "SELECT COUNT(*) FROM telemetry_outbox WHERE (quality_flags & 1) = 1"
    ).fetchone()[0]
    metrics["stale_clock_flagged"] = stale_cnt

    # Sanity check: unaligned truncation always fails unpack_frame.
    try:
        unpack_frame(struct.pack("!H", 0x4146))
        raise SyncInvariantError("truncated magic frame unexpectedly unpacked")
    except ValueError:
        pass

    return metrics


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261227)
    parser.add_argument("--iterations", type=int, default=500)
    args = parser.parse_args()
    stats = run_fuzz(seed=args.seed, iterations=args.iterations)
    print(f"seed={args.seed} " + " ".join(f"{k}={v}" for k, v in sorted(stats.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
