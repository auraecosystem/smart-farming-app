CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS telemetry_readings (
  event_id           UUID NOT NULL,
  recorded_at        TIMESTAMPTZ NOT NULL,
  ingested_at        TIMESTAMPTZ NOT NULL,
  farm_id            TEXT NOT NULL,
  node_id            TEXT NOT NULL,
  sensor_id          TEXT NOT NULL,
  seq_no             BIGINT NOT NULL,
  metric             TEXT NOT NULL,
  value              DOUBLE PRECISION NOT NULL,
  unit               TEXT NOT NULL,
  quality_flags      INTEGER NOT NULL DEFAULT 0,
  payload_sha256     TEXT NOT NULL,
  PRIMARY KEY (event_id, recorded_at),
  UNIQUE (node_id, seq_no, recorded_at)
);

SELECT create_hypertable(
  'telemetry_readings',
  by_range('recorded_at', INTERVAL '7 days'),
  partitioning_column => 'farm_id',
  number_partitions => 8,
  if_not_exists => TRUE
);

CREATE TABLE IF NOT EXISTS telemetry_rejects (
  event_id           UUID,
  farm_id            TEXT NOT NULL,
  node_id            TEXT NOT NULL,
  seq_no             BIGINT,
  error_code         TEXT NOT NULL,
  error_detail       TEXT NOT NULL,
  received_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS server_node_watermarks (
  farm_id            TEXT NOT NULL,
  node_id            TEXT NOT NULL,
  last_contiguous_seq BIGINT NOT NULL DEFAULT 0,
  max_seen_seq       BIGINT NOT NULL DEFAULT 0,
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (farm_id, node_id)
);

-- Idempotent batch ingest query (bind JSONB array of records)
WITH incoming AS (
  SELECT *
  FROM jsonb_to_recordset($1::jsonb) AS r(
    event_id UUID,
    recorded_at TIMESTAMPTZ,
    ingested_at TIMESTAMPTZ,
    farm_id TEXT,
    node_id TEXT,
    sensor_id TEXT,
    seq_no BIGINT,
    metric TEXT,
    value DOUBLE PRECISION,
    unit TEXT,
    quality_flags INTEGER,
    payload_sha256 TEXT
  )
),
inserted AS (
  INSERT INTO telemetry_readings (
    event_id, recorded_at, ingested_at, farm_id, node_id, sensor_id,
    seq_no, metric, value, unit, quality_flags, payload_sha256
  )
  SELECT
    event_id, recorded_at, ingested_at, farm_id, node_id, sensor_id,
    seq_no, metric, value, unit, COALESCE(quality_flags, 0), payload_sha256
  FROM incoming
  ON CONFLICT (event_id, recorded_at) DO NOTHING
  RETURNING event_id, 'acked'::text AS status
)
SELECT event_id, status FROM inserted;

-- Gap / watermark reconciliation view
SELECT
  w.farm_id,
  w.node_id,
  w.last_contiguous_seq,
  w.max_seen_seq,
  GREATEST(0, w.max_seen_seq - w.last_contiguous_seq) AS observed_seq_span
FROM server_node_watermarks w
WHERE w.max_seen_seq > w.last_contiguous_seq;
