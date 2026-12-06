-- Fails while crash_alert jobs exist: their history is never deleted by a downgrade.
ALTER TABLE workspace_case_jobs DROP CONSTRAINT workspace_case_jobs_operation_check;
ALTER TABLE workspace_case_jobs ADD CONSTRAINT workspace_case_jobs_operation_check
 CHECK(operation IN ('track','calibrate','build','review','analyse','crash_window','camera_profile'));
