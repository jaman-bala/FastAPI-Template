import pytest

from app.domain.phone import normalize_phone


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("+996700000001", "+996700000001"),
        ("+996 700 000 001", "+996700000001"),
        ("+996 (700) 00-00-01", "+996700000001"),
        ("+7 999 123-45-67", "+79991234567"),
        ("+1 202 555 0123", "+12025550123"),
    ],
)
def test_normalizes_to_e164(value: str, expected: str) -> None:
    assert normalize_phone(value) == expected


@pytest.mark.parametrize(
    "value",
    ["996700000001", "0700000001", "+99670", "+996700000001234567", "abc", ""],
)
def test_rejects_without_echoing_number(value: str) -> None:
    with pytest.raises(ValueError, match="international format") as exc_info:
        normalize_phone(value)
    if value:
        assert value not in str(exc_info.value)
