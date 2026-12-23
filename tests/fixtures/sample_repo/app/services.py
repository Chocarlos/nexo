from app.storage import load_record


def get_home_payload() -> dict[str, str]:
    return load_record("home")
