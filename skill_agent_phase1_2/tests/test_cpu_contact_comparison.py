from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from skill_agent_phase1_2.backend.cpu_contacts import router


def test_reject_same_contact_analysis_before_opening_transaction():
    async def unexpected_transaction(request, operation):
        raise AssertionError("A self-comparison reached study storage")

    app = FastAPI()
    app.include_router(router(None, unexpected_transaction))
    key = str(uuid4())
    with TestClient(app) as client:
        result = client.post(f"/api/v1/researches/{uuid4()}/cpu/contacts/compare",
                             json={"left_id": key.upper(), "right_id": key.lower()})
    assert result.status_code == 422
    assert result.json()["detail"] == "PLIP_DISTINCT_ANALYSES_REQUIRED"
