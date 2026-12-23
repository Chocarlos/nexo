from app.config import DEFAULT_STATUS


def load_record(key: str) -> dict[str, str]:
    return {"key": key, "status": DEFAULT_STATUS}
