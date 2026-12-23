from __future__ import annotations

import pytest

from nexo.input_validation import optional_bool, require_bool


@pytest.mark.parametrize("value", [True, False])
def test_require_bool_accepts_only_exact_bool(value: bool) -> None:
    assert require_bool(value, field="approved") is value


@pytest.mark.parametrize("value", ["false", "true", 1, 0, None, [], {}])
def test_require_bool_rejects_coercible_or_wrong_types(value: object) -> None:
    with pytest.raises(ValueError, match="approved debe ser booleano"):
        require_bool(value, field="approved")


def test_optional_bool_returns_default_only_when_absent() -> None:
    assert optional_bool({}, "approved", default=False) is False
    assert optional_bool({}, "approved", default=True) is True


def test_optional_bool_validates_present_values() -> None:
    assert optional_bool({"approved": True}, "approved") is True
    assert optional_bool({"approved": False}, "approved", default=True) is False
    with pytest.raises(ValueError, match="approved debe ser booleano"):
        optional_bool({"approved": "false"}, "approved")
