CREATE TABLE workspace_cases (
 case_id uuid PRIMARY KEY,
 link_id uuid NOT NULL REFERENCES share_links(link_id),
 title text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 source_view jsonb NOT NULL,
 report_run_id uuid NOT NULL,
 stage text NOT NULL,
 revision integer NOT NULL DEFAULT 0,
 operation_id uuid,
 error text,
 result jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX workspace_cases_link_created ON workspace_cases(link_id, created_at DESC);
CREATE TABLE workspace_case_history (
 event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 case_id uuid NOT NULL REFERENCES workspace_cases(case_id),
 created_at timestamptz NOT NULL DEFAULT now(),
 stage text NOT NULL,
 revision integer NOT NULL,
 actor text NOT NULL,
 detail text NOT NULL
);
CREATE TABLE workspace_case_approvals (
 case_id uuid NOT NULL REFERENCES workspace_cases(case_id),
 version integer NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 snapshot jsonb NOT NULL,
 snapshot_sha256 text NOT NULL,
 PRIMARY KEY(case_id, version)
);
CREATE TRIGGER workspace_case_history_immutable BEFORE UPDATE OR DELETE ON workspace_case_history FOR EACH ROW EXECUTE FUNCTION evidence_import_prevent_mutation();
CREATE TRIGGER workspace_case_approvals_immutable BEFORE UPDATE OR DELETE ON workspace_case_approvals FOR EACH ROW EXECUTE FUNCTION evidence_import_prevent_mutation();
