from app.storage import load_record


def test_load_record() -> None:
    assert load_record("home")["status"] == "ok"
