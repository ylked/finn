"""Health check for monitors such as Uptime Kuma."""

from app.config import get_settings


def test_health_reports_each_check_and_fails_with_503(client, monkeypatch, tmp_path):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json() == {
        "status": "ok", "checks": {"database": "ok", "schema": "ok", "uploads": "ok"}}
    assert client.head("/api/health").status_code == 200
    monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path / "missing"))
    r = client.get("/api/health")
    assert r.status_code == 503 and r.json() == {
        "status": "error", "checks": {"database": "ok", "schema": "ok", "uploads": "not writable"}}
