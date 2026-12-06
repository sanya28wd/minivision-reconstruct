CREATE TABLE workspace_case_jobs (
 job_id uuid PRIMARY KEY,
 case_id uuid NOT NULL REFERENCES workspace_cases(case_id),
 operation text NOT NULL CHECK(operation IN ('track','calibrate','build','review','analyse')),
 status text NOT NULL CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
 case_snapshot jsonb NOT NULL,
 parameters jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 lease_owner uuid,
 lease_until timestamptz,
 attempts integer NOT NULL DEFAULT 0,
 phase text NOT NULL DEFAULT 'Queued',
 cancel_requested boolean NOT NULL DEFAULT false,
 error text,
 finished_revision integer,
 output jsonb
);
CREATE INDEX workspace_case_jobs_claim ON workspace_case_jobs(status,lease_until,created_at);
CREATE INDEX workspace_case_jobs_case ON workspace_case_jobs(case_id,created_at DESC);
CREATE TABLE workspace_case_workers (
 worker_id uuid PRIMARY KEY,
 heartbeat_at timestamptz NOT NULL,
 process_id integer NOT NULL
);
