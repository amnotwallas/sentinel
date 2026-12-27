from uuid import uuid4

import pytest

from sentinel.persistence.regression import (
    PersistenceValidationError,
    validate_selected_values,
)
from sentinel.regression.policy import reason_is_valid


def test_selected_values_require_unique_canonical_rule_ids_and_bounded_values() -> None:
    rule_id = str(uuid4())
    validate_selected_values({"schema_version": 1, "values": [{"rule_id": rule_id, "value": 1}]})
    with pytest.raises(PersistenceValidationError):
        validate_selected_values(
            {
                "schema_version": 1,
                "values": [
                    {"rule_id": rule_id, "value": 1},
                    {"rule_id": rule_id, "value": 2},
                ],
            }
        )
    with pytest.raises(PersistenceValidationError):
        validate_selected_values(
            {"schema_version": 1, "values": [{"rule_id": rule_id, "value": "x" * 4097}]}
        )


@pytest.mark.parametrize(
    ("reason", "valid"),
    [
        (None, True),
        ("a", True),
        ("é" * 250, True),
        ("", False),
        ("é" * 251, False),
        ("line\nbreak", False),
        ("delete\x7f", False),
    ],
)
def test_reason_is_bounded_printable_text(reason: str | None, valid: bool) -> None:
    assert reason_is_valid(reason) is valid
