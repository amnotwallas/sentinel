from uuid import uuid4

import pytest

from sentinel.persistence.regression import (
    PersistenceValidationError,
    validate_selected_values,
)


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
