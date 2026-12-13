"""安全姿态回归：受信代理解析、未认证公网绑定告警、导入白名单复核。"""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.config import get_settings
from app.deps import get_session_manager
from app.main import _unauthenticated_public_bind, app
from app.rate_limit import _resolve_client_ip


@pytest.fixture(autouse=True)
def _reset_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _request(client: str = "127.0.0.1", headers: dict | None = None) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": (client, 12345),
    }
    return Request(scope)


class TestForwardedAllowIps:
    def test_xff_ignored_by_default(self) -> None:
        request = _request(client="10.0.0.1", headers={"X-Forwarded-For": "1.2.3.4"})
        assert _resolve_client_ip(request) == "10.0.0.1"

    def test_xff_first_hop_used_for_trusted_proxy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.0.0.1, 172.18.0.1 ")
        get_settings.cache_clear()
        request = _request(client="10.0.0.1", headers={"X-Forwarded-For": "1.2.3.4, 5.6.7.8"})
        assert _resolve_client_ip(request) == "1.2.3.4"

    def test_xff_forgery_from_untrusted_peer_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.18.0.1")
        get_settings.cache_clear()
        request = _request(client="203.0.113.9", headers={"X-Forwarded-For": "1.2.3.4"})
        assert _resolve_client_ip(request) == "203.0.113.9"

    def test_trusted_proxy_without_xff_falls_back_to_direct(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.0.0.1")
        get_settings.cache_clear()
        assert _resolve_client_ip(_request(client="10.0.0.1")) == "10.0.0.1"

    def test_blank_xff_first_hop_falls_back_to_direct(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.0.0.1")
        get_settings.cache_clear()
        request = _request(client="10.0.0.1", headers={"X-Forwarded-For": " , 5.6.7.8"})
        assert _resolve_client_ip(request) == "10.0.0.1"


class TestUnauthenticatedPublicBind:
    def test_public_bind_without_api_key_flagged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("API_KEY", raising=False)
        monkeypatch.setenv("APP_HOST", "0.0.0.0")
        get_settings.cache_clear()
        assert _unauthenticated_public_bind() is True

    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "[::1]", ""])
    def test_loopback_bind_not_flagged(self, monkeypatch: pytest.MonkeyPatch, host: str) -> None:
        monkeypatch.delenv("API_KEY", raising=False)
        monkeypatch.setenv("APP_HOST", host)
        get_settings.cache_clear()
        assert _unauthenticated_public_bind() is False

    def test_api_key_configured_not_flagged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("API_KEY", "secret")
        monkeypatch.setenv("APP_HOST", "0.0.0.0")
        get_settings.cache_clear()
        assert _unauthenticated_public_bind() is False

    def test_health_payload_includes_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("API_KEY", raising=False)
        monkeypatch.setenv("APP_HOST", "0.0.0.0")
        get_settings.cache_clear()
        client = TestClient(app)
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["unauthenticated_public_bind"] is True


class TestImportIssueUrlAllowlist:
    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.com/owner/repo/issues/1",
            "http://github.com/owner/repo/issues/1",
            "https://github.com/owner/repo/pull/1",
            "not-a-url",
        ],
    )
    def test_invalid_issue_url_rejected_before_persist(self, url: str) -> None:
        manager = AsyncMock()
        app.dependency_overrides[get_session_manager] = lambda: manager
        try:
            client = TestClient(app)
            response = client.post(
                "/session/import",
                json={
                    "format": "issue-agent-session",
                    "session": {"issue_url": url},
                },
            )
            assert response.status_code == 400
            assert "Invalid session.issue_url" in response.json()["detail"]
            manager.create.assert_not_called()
        finally:
            app.dependency_overrides.pop(get_session_manager, None)
