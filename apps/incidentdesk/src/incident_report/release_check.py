"""Assess a controlled internal pilot from hash-bound evidence; missing evidence never passes.

python -m incident_report.release_check --case UUID --link UUID --repository PATH
--policy policy.json --evidence release-evidence.json --output readiness.json

Policy and deployment/reviewer acceptance are owner-supplied. Benchmark artifacts must
come from independently annotated development clips. Code checks do not certify a deployed system.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from incident_report.cases import CaseRecord, CaseStage, CaseStore
from incident_report.domain import RunStatus
from incident_report.runlog import RunLog


class GateRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ReleasePolicy(GateRecord):
    target: Literal["internal_pilot"]
    approved_by: str = Field(min_length=1)
    acceptance_reference: str = Field(min_length=1)
    minimum_benchmark_clips: int = Field(ge=1)
    minimum_labelled_frames: int = Field(ge=1)
    minimum_tracking_precision: float = Field(ge=0, le=1)
    minimum_tracking_recall: float = Field(ge=0, le=1)
    maximum_identity_switches: int = Field(ge=0)
    maximum_fragmentations: int = Field(ge=0)
    minimum_event_recall: float = Field(ge=0, le=1)
    maximum_false_alarms_per_clip: float = Field(ge=0)
    require_video_analysis: bool


class EvidenceArtifact(GateRecord):
    kind: Literal[
        "tracking_benchmark",
        "event_benchmark",
        "access_tests",
        "recovery_tests",
        "backup_tests",
        "deployment_review",
        "reviewer_acceptance",
    ]
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class ReleaseEvidence(GateRecord):
    format: Literal["incidentdesk.release-evidence/1"]
    candidate_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    artifacts: tuple[EvidenceArtifact, ...]


class ReadinessCheck(GateRecord):
    name: str
    state: Literal["passed", "blocked", "missing"]
    message: str


def candidate_fingerprint(repository: Path) -> str:
    """Fingerprint source/configuration/tests, excluding machine settings, credentials and runtime evidence."""
    digest = hashlib.sha256()
    folders = (
        "src/minivision_reconstruct",
        "apps/incidentdesk/src",
        "apps/incidentdesk/tests",
        "tests",
        "integration",
        "configs",
        "scripts",
    )
    extensions = {".py", ".ts", ".js", ".css", ".html", ".sql", ".json", ".toml"}
    paths = sorted(
        path
        for folder in folders
        for path in (repository / folder).rglob("*")
        if path.is_file()
        and path.suffix in extensions
        and "__pycache__" not in path.parts
        and "node_modules" not in path.parts
    )
    for path in paths:
        digest.update(path.relative_to(repository).as_posix().encode())
        digest.update(path.read_bytes())
    for relative in ("pyproject.toml", "uv.lock", "apps/incidentdesk/pyproject.toml", "apps/incidentdesk/uv.lock"):
        path = repository / relative
        digest.update(relative.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def case_readiness(case: CaseRecord) -> tuple[ReadinessCheck, ...]:
    quality = case.result.quality
    eligible = (
        quality is not None
        and quality.review_allowed
        and not case.busy
        and case.stage is CaseStage.READY
        and case.result.import_id is not None
        and quality.source_video_sha256 == case.source_view.sha256
    )
    return (
        ReadinessCheck(
            name="case_quality",
            state="passed" if eligible else "blocked",
            message="Selected calibration, road geometry and tracking assessment passed."
            if eligible
            else "Generate and satisfy the selected source-bound quality assessment.",
        ),
        ReadinessCheck(
            name="tracking_benchmark",
            state="missing",
            message="Independent development-clip tracking labels and measured precision, recall, identity switches and fragmentation are required.",
        ),
        ReadinessCheck(
            name="event_benchmark",
            state="missing",
            message="Complete positive and negative clip labels and event false-alarm/recall measurements are required.",
        ),
        ReadinessCheck(
            name="access_tests", state="missing", message="Attach candidate-bound access isolation test results."
        ),
        ReadinessCheck(
            name="recovery_tests",
            state="missing",
            message="Attach candidate-bound worker recovery and cancellation results.",
        ),
        ReadinessCheck(
            name="backup_tests", state="missing", message="Attach successful database and evidence restoration checks."
        ),
        ReadinessCheck(
            name="deployment_review",
            state="missing",
            message="A named reviewer must assess storage, roles, retention, TLS, resource limits and worker isolation on the target deployment.",
        ),
        ReadinessCheck(
            name="reviewer_acceptance",
            state="missing",
            message="Independent reviewer acceptance of the intended pilot scope is required.",
        ),
    )


def verified_document(item: EvidenceArtifact, directory: Path) -> dict[str, Any]:
    path = Path(item.path)
    if not path.is_absolute():
        path = directory / path
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != item.sha256:
        raise ValueError(f"Evidence artifact integrity failed: {item.kind}.")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError(f"Evidence artifact must contain a JSON object: {item.kind}.")
    return value


def check_receipt(document: dict[str, Any], kind: str, candidate: str, directory: Path) -> bool:
    if (
        document.get("format") != "incidentdesk.check/1"
        or document.get("candidate_fingerprint") != candidate
        or document.get("kind") != kind
        or document.get("exit_code") != 0
    ):
        return False
    junit = Path(str(document["junit_path"]))
    if not junit.is_absolute():
        junit = directory / junit
    content = junit.read_bytes()
    if hashlib.sha256(content).hexdigest() != document["junit_sha256"]:
        return False
    if len(content) > 10 * 1024 * 1024 or b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
        raise ValueError("JUnit evidence must be bounded XML without DTDs or entities.")
    tree = ET.fromstring(content)  # noqa: S314 local hash-bound JUnit; DTDs and entities refused above
    tests = tree.findall(".//testcase")
    required = {
        "access_tests": {
            "test_case_ownership_gates_the_page_status_and_original_video",
            "test_requests_without_a_share_session_are_refused",
        },
        "recovery_tests": {
            "test_expired_lease_is_recovered_and_old_worker_cannot_publish",
            "test_http_cancellation_and_explicit_recovery_preserve_the_same_intent",
        },
        "backup_tests": {"test_case_jobs_survive_backup_restore"},
    }
    names = {test.attrib.get("name", "") for test in tests}
    return (
        bool(tests)
        and required[kind] <= names
        and not tree.findall(".//failure")
        and not tree.findall(".//error")
        and not tree.findall(".//skipped")
    )


def benchmark_gate(documents: list[dict[str, Any]], policy: ReleasePolicy, kind: str, case: CaseRecord) -> bool:
    if len({str(d.get("source_video_sha256")) for d in documents}) < policy.minimum_benchmark_clips:
        return False
    if not any(d.get("source_video_sha256") == case.source_view.sha256 for d in documents):
        return False
    if any(d.get("split") != "development" for d in documents):
        return False
    if kind == "tracking_benchmark":
        references = [
            run
            for document in documents
            if document.get("source_video_sha256") == case.source_view.sha256
            for run in document["runs"]
            if run["run_id"] == case.result.tracking_run
        ]
        if len(references) != 1 or not references[0].get("configuration_fingerprint"):
            return False
        for document in documents:
            if document.get("format") != "minivision.tracking-benchmark/1":
                return False
            runs = document["runs"]
            selected = (
                [run for run in runs if run["run_id"] == case.result.tracking_run]
                if document["source_video_sha256"] == case.source_view.sha256
                else runs
            )
            if not selected:
                return False
            for run in selected:
                if run.get("configuration_fingerprint") != references[0]["configuration_fingerprint"]:
                    return False
                m = run["metrics"]
                if (
                    m["frames"] < policy.minimum_labelled_frames
                    or m["precision"] is None
                    or m["recall"] is None
                    or m["precision"] < policy.minimum_tracking_precision
                    or m["recall"] < policy.minimum_tracking_recall
                    or m["identity_switches"] > policy.maximum_identity_switches
                    or m["fragmentations"] > policy.maximum_fragmentations
                ):
                    return False
        return True
    if any(d.get("format") != "minivision.event-benchmark/1" for d in documents):
        return False
    configurations = {d.get("configuration_fingerprint") for d in documents}
    if (
        len(configurations) != 1
        or None in configurations
        or not any(
            d.get("source_video_sha256") == case.source_view.sha256
            and d.get("incident_run") == case.result.incident_run
            for d in documents
        )
    ):
        return False
    if not any(d["metrics"]["negative_clip"] for d in documents) or not any(
        d["metrics"]["ground_truth_events"] > 0 for d in documents
    ):
        return False
    truth = sum(d["metrics"]["ground_truth_events"] for d in documents)
    matched = sum(d["metrics"]["matched_events"] for d in documents)
    false_alarms = sum(d["metrics"]["false_positives"] for d in documents)
    return bool(
        truth > 0
        and matched / truth >= policy.minimum_event_recall
        and false_alarms / len(documents) <= policy.maximum_false_alarms_per_clip
    )


def evaluate_release(
    case: CaseRecord,
    policy: ReleasePolicy,
    evidence: ReleaseEvidence,
    directory: Path,
    candidate: str,
    analysis_succeeded: bool,
) -> tuple[ReadinessCheck, ...]:
    if evidence.candidate_fingerprint != candidate:
        raise ValueError("Release evidence belongs to a different candidate source/configuration fingerprint.")
    grouped: dict[str, list[dict[str, Any]]] = {}
    policy_fingerprint = hashlib.sha256(
        json.dumps(policy.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    for artifact in evidence.artifacts:
        grouped.setdefault(artifact.kind, []).append(verified_document(artifact, directory))
    checks: list[ReadinessCheck] = [case_readiness(case)[0]]
    for previous in case_readiness(case)[1:]:
        documents = grouped.get(previous.name, [])
        if not documents:
            checks.append(previous)
            continue
        if previous.name in {"tracking_benchmark", "event_benchmark"}:
            passed = benchmark_gate(documents, policy, previous.name, case)
        elif previous.name.endswith("_tests"):
            passed = len(documents) == 1 and check_receipt(documents[0], previous.name, candidate, directory)
        else:
            record = documents[0]
            passed = (
                len(documents) == 1
                and record.get("candidate_fingerprint") == candidate
                and bool(str(record.get("reviewer", "")).strip())
                and bool(str(record.get("acceptance_reference", "")).strip())
                and record.get("policy_fingerprint") == policy_fingerprint
            )
            if previous.name == "deployment_review":
                required = {
                    "encrypted_evidence_storage",
                    "backup_restored_on_target",
                    "access_roles_reviewed",
                    "retention_policy_configured",
                    "tls_configured",
                    "worker_isolation_configured",
                    "resource_limits_configured",
                }
                controls = record.get("controls", {})
                passed = (
                    passed
                    and record.get("target") == policy.target
                    and record.get("format") == "incidentdesk.deployment-review/1"
                    and all(controls.get(name) is True for name in required)
                )
            else:
                passed = (
                    passed
                    and record.get("source_video_sha256") == case.source_view.sha256
                    and record.get("decision") == "accept"
                    and record.get("format") == "incidentdesk.reviewer-acceptance/1"
                    and record.get("case_revision") == case.revision
                    and record.get("import_id") == case.result.import_id
                )
        checks.append(
            ReadinessCheck(
                name=previous.name,
                state="passed" if passed else "blocked",
                message="Evidence satisfies the declared pilot policy."
                if passed
                else "Evidence failed the declared policy or is incomplete, stale or outside the pilot scope.",
            )
        )
    if policy.require_video_analysis:
        checks.append(
            ReadinessCheck(
                name="video_analysis",
                state="passed" if analysis_succeeded else "blocked",
                message="Independent video analysis is available."
                if analysis_succeeded
                else "The selected release policy requires completed independent video analysis.",
            )
        )
    return tuple(checks)


def readiness_document(case: CaseRecord, checks: tuple[ReadinessCheck, ...]) -> dict[str, object]:
    return {
        "format": "incidentdesk.readiness/1",
        "case_id": str(case.case_id),
        "case_revision": case.revision,
        "source_video_sha256": case.source_view.sha256,
        "ready_for_internal_pilot": all(check.state == "passed" for check in checks),
        "checks": [check.model_dump(mode="json") for check in checks],
        "scope": "Controlled internal fixed-camera pilot. This assessment does not certify forensic accuracy or a public deployment.",
    }


def main() -> int:

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=uuid.UUID, required=True)
    parser.add_argument("--link", type=uuid.UUID, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    case = CaseStore(os.environ["DATABASE_URL"]).get(args.case, args.link)
    policy_bytes = args.policy.read_bytes()
    evidence_bytes = args.evidence.read_bytes()
    policy = ReleasePolicy.model_validate_json(policy_bytes)
    evidence = ReleaseEvidence.model_validate_json(evidence_bytes)
    candidate = candidate_fingerprint(args.repository)
    analysis = RunLog(os.environ["DATABASE_URL"]).get(case.report_run_id)
    checks = evaluate_release(
        case,
        policy,
        evidence,
        args.evidence.parent,
        candidate,
        analysis.status is RunStatus.SUCCEEDED,
    )
    document = {
        **readiness_document(case, checks),
        "candidate_fingerprint": candidate,
        "release_policy": policy.model_dump(mode="json"),
        "policy_file_sha256": hashlib.sha256(policy_bytes).hexdigest(),
        "evidence_file_sha256": hashlib.sha256(evidence_bytes).hexdigest(),
    }
    with args.output.open("x") as stream:
        stream.write(json.dumps(document, sort_keys=True, indent=2) + "\n")
    print(args.output)
    return 0 if document["ready_for_internal_pilot"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
