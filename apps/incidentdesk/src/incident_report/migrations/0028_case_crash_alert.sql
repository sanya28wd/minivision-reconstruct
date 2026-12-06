-- P04-08: the crash-alert scan (alert model + track check) runs as a queued reconstruction operation.
ALTER TABLE workspace_case_jobs DROP CONSTRAINT workspace_case_jobs_operation_check;
ALTER TABLE workspace_case_jobs ADD CONSTRAINT workspace_case_jobs_operation_check
 CHECK(operation IN ('track','calibrate','build','review','analyse','crash_window','camera_profile','crash_alert'));
