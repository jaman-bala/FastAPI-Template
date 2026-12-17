import pytest
from starlette.requests import Request

from app.api.dependencies import get_client_ip


def _request(client: tuple[str, int] | None) -> Request:
    return Request({"type": "http", "client": client, "headers": []})


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("203.0.113.5", "203.0.113.5"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::1", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.5", "203.0.113.5"),
        ("testclient", "testclient"),
    ],
)
def test_client_ip(host: str, expected: str) -> None:
    assert get_client_ip(_request((host, 1234))) == expected


def test_no_client_is_unknown() -> None:
    assert get_client_ip(_request(None)) == "unknown"


def test_forwarded_header_is_ignored() -> None:
    request = Request(
        {
            "type": "http",
            "client": ("203.0.113.5", 1),
            "headers": [(b"x-forwarded-for", b"1.2.3.4")],
        }
    )
    assert get_client_ip(request) == "203.0.113.5"
