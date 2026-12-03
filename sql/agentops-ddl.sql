-- Additive AgentOps schema. Apply only to the explicitly selected isolated database.
CREATE TABLE IF NOT EXISTS job_runs (
  run_id VARCHAR(32) PRIMARY KEY,
  name VARCHAR(64) NOT NULL,
  spec_digest VARCHAR(64) NOT NULL,
  requested_by VARCHAR(64) NOT NULL,
  idempotency_key VARCHAR(128) NOT NULL,
  status VARCHAR(16) NOT NULL,
  desired_action VARCHAR(8) NOT NULL,
  owner VARCHAR(32), version INTEGER NOT NULL,
  pid INTEGER, created_at DOUBLE NOT NULL, started_at DOUBLE,
  finished_at DOUBLE, heartbeat_at DOUBLE, dispatch_after DOUBLE NOT NULL,
  returncode INTEGER, reason VARCHAR(128), cancelled_by VARCHAR(64),
  resolved_by VARCHAR(64), resolution_note TEXT,
  CONSTRAINT uq_job_request UNIQUE (requested_by, idempotency_key),
  INDEX ix_job_runs_name (name), INDEX ix_job_runs_status (status)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS job_control (
  id INTEGER PRIMARY KEY, active_run_id VARCHAR(32), controller_owner VARCHAR(32),
  controller_until DOUBLE NOT NULL, controller_seen DOUBLE
) ENGINE=InnoDB;
INSERT IGNORE INTO job_control (id, controller_until) VALUES (1, 0);
