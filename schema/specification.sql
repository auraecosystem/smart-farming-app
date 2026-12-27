CREATE TABLE IF NOT EXISTS telemetry_outbox (
  event_id           TEXT PRIMARY KEY,              -- UUIDv7 or hex BLAKE3 digest
  schema_version     INTEGER NOT NULL CHECK (schema_version >= 1),
  farm_id            TEXT NOT NULL,
  node_id            TEXT NOT NULL,
  sensor_id          TEXT NOT NULL,
  seq_no             INTEGER NOT NULL CHECK (seq_no >= 0),
  recorded_at_ms     INTEGER NOT NULL,
  ingested_at_ms     INTEGER NOT NULL,
  metric             TEXT NOT NULL,                 -- e.g. soil_moisture_pct, temp_c, ph
  value              REAL NOT NULL,
  unit               TEXT NOT NULL,
  quality_flags      INTEGER NOT NULL DEFAULT 0,    -- bitmask: 1=stale_clock, 2=out_of_range, 4=low_batt
  payload_sha256     TEXT NOT NULL,
  sync_state         TEXT NOT NULL CHECK (sync_state IN ('pending','inflight','acked','rejected','conflict')),
  attempt_count      INTEGER NOT NULL DEFAULT 0,
  lease_expires_ms   INTEGER,
  last_error_code    TEXT,
  UNIQUE (node_id, seq_no)
);

CREATE INDEX IF NOT EXISTS idx_outbox_sync_cursor
  ON telemetry_outbox (sync_state, lease_expires_ms, recorded_at_ms, event_id);

CREATE TABLE IF NOT EXISTS telemetry_quarantine (
  quarantine_id      TEXT PRIMARY KEY,
  raw_frame_b64      TEXT NOT NULL,
  source_transport   TEXT NOT NULL,
  ingested_at_ms     INTEGER NOT NULL,
  error_code         TEXT NOT NULL,
  error_detail       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_cursors (
  channel_id         TEXT PRIMARY KEY,              -- e.g. farm:<id>:telemetry
  last_acked_seq     INTEGER NOT NULL DEFAULT 0,
  server_watermark   TEXT NOT NULL DEFAULT '',
  updated_at_ms      INTEGER NOT NULL
);
