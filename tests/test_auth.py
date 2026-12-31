import importlib, os, sys, tempfile
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp()
import app as app_module
import auth


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(auth, "APP_PASSWORD", "pw")
    monkeypatch.setattr(auth, "API_KEY", "key")
    auth._failures.clear()
    return app_module.app.test_client()


def test_every_route_is_closed_without_login(client):
    for rule in app_module.app.url_map.iter_rules():
        if rule.endpoint in auth.OPEN_ENDPOINTS:
            continue
        path = rule.rule
        for arg in rule.arguments:
            path = path.replace(f"<int:{arg}>", "1").replace(f"<{arg}>", "x")
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            res = client.open(path, method=method)
            assert res.status_code in (401, 302), (method, path, res.status_code)
            if res.status_code == 302:
                assert res.location.endswith("/login")


def test_password_and_key_open_it(client):
    assert client.get("/api/books", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/books", headers={"X-API-Key": "key"}).status_code == 200
    assert client.post("/login", data={"password": "no"}).status_code == 401
    assert client.post("/login", data={"password": "pw"}).status_code == 302
    assert client.get("/api/books").status_code == 200


def test_guessing_is_limited(client):
    for _ in range(auth.MAX_FAILURES):
        client.post("/login", data={"password": "no"})
    assert client.post("/login", data={"password": "pw"}).status_code == 429


def test_server_without_credentials_refuses(client, monkeypatch):
    monkeypatch.setattr(auth, "APP_PASSWORD", "")
    monkeypatch.setattr(auth, "API_KEY", "")
    monkeypatch.setattr(auth, "ON_SERVER", True)
    assert client.get("/api/books").status_code == 401
    assert client.get("/api/health").status_code == 200
