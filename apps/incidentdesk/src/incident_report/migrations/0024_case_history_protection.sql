CREATE TRIGGER workspace_case_history_no_truncate BEFORE TRUNCATE ON workspace_case_history FOR EACH STATEMENT EXECUTE FUNCTION evidence_import_prevent_mutation();
CREATE TRIGGER workspace_case_approvals_no_truncate BEFORE TRUNCATE ON workspace_case_approvals FOR EACH STATEMENT EXECUTE FUNCTION evidence_import_prevent_mutation();
REVOKE UPDATE, DELETE, TRUNCATE ON workspace_case_history, workspace_case_approvals FROM PUBLIC;
-- Link existence is checked under a row lock in CaseStore, matching the run-log reset strategy.
ALTER TABLE workspace_cases DROP CONSTRAINT workspace_cases_link_id_fkey;
