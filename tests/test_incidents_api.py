from httpx import AsyncClient
from sqlalchemy import text

from src.db.session import SessionFactory


async def test_healthz(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_create_and_get_incident(client: AsyncClient, created_incidents: list) -> None:
    resp = await client.post(
        "/api/v1/incidents",
        json={"title": "DB 连接池耗尽导致 API 5xx", "severity": 1, "source": "manual"},
    )
    assert resp.status_code == 201
    body = resp.json()
    created_incidents.append(body["id"])
    assert body["status"] == "open"
    assert body["severity"] == 1
    assert body["resolved_at"] is None

    detail = await client.get(f"/api/v1/incidents/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["title"] == "DB 连接池耗尽导致 API 5xx"


async def test_get_unknown_incident_returns_404(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/incidents/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


async def test_invalid_severity_rejected(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/incidents", json={"title": "x", "severity": 9})
    assert resp.status_code == 422


async def test_webhook_creates_incident(client: AsyncClient, created_incidents: list) -> None:
    resp = await client.post(
        "/api/v1/webhooks/alerts",
        json={"summary": "api 5xx 率突增", "severity": "critical", "service": "api"},
    )
    assert resp.status_code == 201
    body = resp.json()
    created_incidents.append(body["id"])
    assert body["severity"] == 1
    assert body["source"] == "webhook"
    assert body["title"] == "api 5xx 率突增"


async def test_incident_creation_is_audited(client: AsyncClient, created_incidents: list) -> None:
    created = await client.post("/api/v1/incidents", json={"title": "审计用例", "severity": 2})
    incident_id = created.json()["id"]
    created_incidents.append(incident_id)

    async with SessionFactory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT event_type FROM audit_log WHERE incident_id = :iid "
                    "ORDER BY id DESC LIMIT 1"
                ),
                {"iid": incident_id},
            )
        ).all()
    assert rows and rows[0][0] == "incident.created"
