"""Exercise the credit-only execution guard and sealed-source refusal using real artifact parsing."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from minivision_reconstruct.evidence.phase_zero import (
    CloudPolicy,
    PhaseZeroPlan,
    prepare_image_inputs,
)


def test_cloud_policy_refuses_card_or_cloud_execution() -> None:
    policy: dict[str, object] = {
        "execution_allowed": False,
        "maximum_card_charge_usd": 0,
        "maximum_cloud_spend_usd": 0,
        "account_status_evidence": "Synthetic configuration fixture",
        "reason": "Credit coverage not established",
    }
    assert CloudPolicy.model_validate(policy).execution_allowed is False
    with pytest.raises(ValidationError):
        CloudPolicy.model_validate({**policy, "execution_allowed": True})
    with pytest.raises(ValidationError):
        CloudPolicy.model_validate({**policy, "maximum_card_charge_usd": 1})


def test_timing_data_refuses_reserved_sequence_before_media_access(
    tmp_path: Path,
) -> None:
    repo: Path = Path(__file__).resolve().parents[2]
    plan: PhaseZeroPlan = PhaseZeroPlan.model_validate_json(
        (
            repo / "evaluation/system-improvement-001/plans/phase-zero-local.json"
        ).read_bytes()
    ).model_copy(update={"training_sequence": "SEALED"})
    target: Path = tmp_path / "data/ua_detrac/tracking_subset"
    target.mkdir(parents=True)
    (target / "subset_manifest.json").write_text(
        json.dumps(
            {
                "dataset": "Synthetic metadata fixture",
                "evaluation_sequences": ["SEALED"],
                "tuning_sequences": ["MVI_40732"],
                "sequences": [],
            }
        )
    )
    with pytest.raises(ValueError, match="not an allowed tuning source"):
        prepare_image_inputs(tmp_path, tmp_path / "output", plan)
    assert not (tmp_path / "output").exists()
