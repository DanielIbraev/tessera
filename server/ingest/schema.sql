-- Tessera database schema. Runs automatically the first time the TimescaleDB
-- container starts (mounted into /docker-entrypoint-initdb.d by docker-compose.yml).
-- Every table keeps the full message in `payload`, plus a few columns pulled out
-- for fast queries.

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS detections (
    ts          timestamptz NOT NULL,
    sensor_id   text        NOT NULL,
    sensor_type text        NOT NULL,
    kind        text        NOT NULL,
    id_hint     text,
    lat         double precision,
    lon         double precision,
    alt_m       double precision,
    payload     jsonb       NOT NULL
);
SELECT create_hypertable('detections', 'ts', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS detections_id_hint_ts ON detections (id_hint, ts DESC);

CREATE TABLE IF NOT EXISTS tracks (
    ts          timestamptz NOT NULL,
    track_id    text        NOT NULL,
    id_hint     text,
    lat         double precision,
    lon         double precision,
    alt_m       double precision,
    speed_mps   double precision,
    heading_deg double precision,
    p_genuine   double precision,
    threat      double precision,
    payload     jsonb       NOT NULL
);
SELECT create_hypertable('tracks', 'ts', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS tracks_track_id_ts ON tracks (track_id, ts DESC);

CREATE TABLE IF NOT EXISTS alerts (
    ts       timestamptz NOT NULL,
    track_id text,
    kind     text,
    message  text,
    payload  jsonb NOT NULL
);
SELECT create_hypertable('alerts', 'ts', if_not_exists => TRUE);
