from app.router import route_request


def test_home_route() -> None:
    assert route_request("home")["status"] == "ok"
