import os

import pytest

# Tests never call Gemini: an empty key wins over api/.env (load_dotenv doesn't override), so parsing uses rules.
os.environ["GEMINI_API_KEY"] = ""
os.environ["HEALTHBUDDY_COOKIE_INSECURE"] = "1"  # TestClient talks plain http


@pytest.fixture(autouse=True, scope="session")
def foods_db():
    from healthbuddy import foods, foods_build
    if not foods.FOODS_JSON.exists():
        foods_build.build()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTHBUDDY_DB", str(tmp_path / "test.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from fastapi.testclient import TestClient

    from healthbuddy import auth, db
    from healthbuddy.api import app
    if url := os.environ.get("TEST_DATABASE_URL"):  # run the suite on Postgres too: a throwaway database only
        monkeypatch.setenv("DATABASE_URL", url)
        db.init()
        with db.connect() as conn:
            conn.execute("TRUNCATE users, barcode_cache RESTART IDENTITY CASCADE")
    auth._failures.clear()
    with TestClient(app) as c:
        yield c


def signup(client, email="asha@example.com", password="correct-horse-1", **kw):
    body = {"email": email, "password": password, "name": "Asha", "consent": True, **kw}
    r = client.post("/auth/signup", json=body)
    assert r.status_code == 201, r.text
    return r
