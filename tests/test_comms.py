"""W5 Comms 单测:通告草稿结构、幂等、不发送(conftest 强制 LLM off)。"""

from src.agents.comms import draft_comms

INCIDENT_ID = "00000000-0000-0000-0000-000000000002"


def _state(**overrides) -> dict:
    base: dict = {
        "incident_id": INCIDENT_ID,
        "phase": "investigating",
        "summary": "事故摘要",
        "triage": {"recommended_severity": 1},
        "proposed_actions": [{"tool": "scale_db_pool"}],
        "comms": [],
    }
    base.update(overrides)
    return base


async def test_drafts_structure_and_channel_mock() -> None:
    out = await draft_comms(_state())
    drafts = out["comms"]
    assert drafts
    for draft in drafts:
        assert draft["channel"] == "mock"
        assert draft["status"] == "draft"
        assert draft["audience"] in {"internal", "external"}
        assert draft["subject"]
        assert draft["body"]
    audiences = {d["audience"] for d in drafts}
    assert audiences == {"internal", "external"}


async def test_idempotent_when_comms_already_exist() -> None:
    existing = [
        {"channel": "mock", "audience": "internal", "subject": "s", "body": "b", "status": "draft"}
    ]
    out = await draft_comms(_state(comms=existing))
    assert out["comms"] == []
