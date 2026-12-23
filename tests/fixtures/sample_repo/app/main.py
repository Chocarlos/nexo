from app.router import route_request


def main() -> dict[str, str]:
    return route_request("home")
