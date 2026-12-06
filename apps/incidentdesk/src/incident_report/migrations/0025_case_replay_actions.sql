CREATE TABLE workspace_case_replay_actions (
 case_id uuid NOT NULL REFERENCES workspace_cases(case_id),
 action_id uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 fingerprint text NOT NULL,
 worker_request jsonb NOT NULL,
 worker_response jsonb,
 response jsonb,
 status_code integer,
 PRIMARY KEY(case_id, action_id),
 CHECK ((response IS NULL) = (status_code IS NULL))
);
