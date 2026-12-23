from app.services import get_home_payload


def route_request(path: str) -> dict[str, str]:
    if path == "home":
        return get_home_payload()
    return {"status": "not-found"}
