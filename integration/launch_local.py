"""Launch the report app and independent analysis/reconstruction workers in their own environments.

Requires DATABASE_URL, INCIDENT_EVIDENCE_DIR, INCIDENTDESK_CASES_ROOT,
INCIDENTDESK_EVIDENCE_EXPORTS_ROOT, RECONSTRUCTION_PYTHON, and INCIDENTDESK_APP_PYTHON.
Run from the repository with --port specifying the app's loopback port. Each process
uses its existing locked environment. Two queue consumers run the same upload's analysis
and reconstruction branches concurrently. The shared worker token stays in process memory.
"""

from __future__ import annotations

import argparse
import os
import secrets
import signal
import socket
import subprocess
import time
from pathlib import Path


def check_port(port: int) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or args.port == 8520:
        raise ValueError(
            "Choose an app port between 1024 and 65535, different from worker port 8520."
        )
    root = Path(__file__).resolve().parents[1]
    required = (
        "DATABASE_URL",
        "INCIDENT_EVIDENCE_DIR",
        "INCIDENTDESK_CASES_ROOT",
        "INCIDENTDESK_EVIDENCE_EXPORTS_ROOT",
        "RECONSTRUCTION_PYTHON",
        "INCIDENTDESK_APP_PYTHON",
    )
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise ValueError("Configure local settings: " + ", ".join(missing))
    for name in (
        "INCIDENT_EVIDENCE_DIR",
        "INCIDENTDESK_CASES_ROOT",
        "INCIDENTDESK_EVIDENCE_EXPORTS_ROOT",
    ):
        path = Path(os.environ[name])
        if not path.is_absolute():
            raise ValueError(f"{name} must be an absolute directory.")
        path.mkdir(parents=True, exist_ok=True)
    check_port(args.port)
    check_port(8520)
    environment = {
        **os.environ,
        "INCIDENT_ENV": "dev",
        "INCIDENTDESK_RECONSTRUCTION": "true",
        "INCIDENTDESK_NATIVE_TOOLS": "true",
        "INCIDENTDESK_TOOLS_TOKEN": secrets.token_urlsafe(32),
        "INCIDENTDESK_JOB_LOG_ROOT": str(
            Path(os.environ["INCIDENTDESK_CASES_ROOT"]).parent / "job-logs"
        ),
        "INCIDENTDESK_REPOSITORY": str(root),
        "PYTHONPATH": str(root) + os.pathsep + str(root / "src"),
        "INCIDENTDESK_DETECTOR_CONFIG": str(root / "configs/yolov8n_tracking.json"),
        # P03-05d confirmed tracker (BoT-SORT, fuse_score off), approved for the app default at the integration gate.
        # An explicit INCIDENTDESK_TRACKER_CONFIG in the caller's environment still wins.
        "INCIDENTDESK_TRACKER_CONFIG": os.environ.get(
            "INCIDENTDESK_TRACKER_CONFIG", str(root / "configs/botsort_p03_noreid_nofuse.json")
        ),
        "INCIDENTDESK_MOVEMENT_CONFIG": str(root / "configs/movement.json"),
        "INCIDENTDESK_INCIDENT_CONFIG": str(root / "configs/incident.json"),
        "INCIDENTDESK_IMAGE_INCIDENT_CONFIG": str(root / "configs/incident_image.json"),
        "INCIDENTDESK_OCR_CONFIG": str(root / "configs/ocr.json"),
        "RECONSTRUCTION_FFMPEG": "ffmpeg",
        "RECONSTRUCTION_FFPROBE": "ffprobe",
    }
    # Phase 6 operations: crash-window tracking with the adopted P03-06d setting, and known-camera profiles.
    # An explicit value in the caller's environment wins; the contact pass stays off (P03-06d results).
    profiles = Path(os.environ["INCIDENTDESK_CASES_ROOT"]).parent / "camera-profiles"
    profiles.mkdir(exist_ok=True)
    for name, value in (
        ("INCIDENTDESK_CRASH_WINDOW_DETECTOR_CONFIG", str(root / "configs/yolov8x_crash_window.json")),
        ("INCIDENTDESK_CRASH_WINDOW_TRACKER_CONFIG", str(root / "configs/botsort_crash_window.json")),
        ("INCIDENTDESK_CAMERA_PROFILES_ROOT", str(profiles)),
        ("INCIDENTDESK_AUTO_CAMERA_LOOKUP", "1"),
    ):
        environment[name] = os.environ.get(name, value)
    # P04-08 crash-alert model (adopted 2026-12-06); offered only when its model file is present locally.
    if (root / "models/a6-finetune-mvit-p005.pt").is_file():
        environment["INCIDENTDESK_CRASH_ALERT_CONFIG"] = os.environ.get("INCIDENTDESK_CRASH_ALERT_CONFIG", str(root / "configs/crash_alert_p04_08.json"))
    commands = (
        [
            os.environ["INCIDENTDESK_APP_PYTHON"],
            "-m",
            "incident_report.case_worker",
            "--lane",
            "reconstruction",
        ],
        [
            os.environ["INCIDENTDESK_APP_PYTHON"],
            "-m",
            "incident_report.case_worker",
            "--lane",
            "analysis",
        ],
        [os.environ["RECONSTRUCTION_PYTHON"], "-m", "integration.tools_worker"],
        [
            os.environ["INCIDENTDESK_APP_PYTHON"],
            "-m",
            "uvicorn",
            "--factory",
            "incident_report.web:create_app",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
        ],
    )
    processes: list[subprocess.Popen[bytes]] = []

    def stop(_signal: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        for command in commands:
            processes.append(subprocess.Popen(command, cwd=root, env=environment))  # noqa: S603 server-owned Python executables; no shell
        print(f"IncidentDesk: http://localhost:{args.port}/cases", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(0.25)
        codes = [process.poll() for process in processes]
        raise RuntimeError(
            f"A local service exited; inspect its startup log. Process exit codes: {codes}"
        )
    except KeyboardInterrupt:
        print("Stopping IncidentDesk services started by this launcher.", flush=True)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    main()
