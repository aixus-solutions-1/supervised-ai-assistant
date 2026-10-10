from fastapi.testclient import TestClient

from app.main import app


def test_home_links_to_both_logins():
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'href="/login"' in resp.text
    assert 'href="/admin/login"' in resp.text
