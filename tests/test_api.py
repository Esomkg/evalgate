from fastapi.testclient import TestClient

from evalgate.api import app


def test_health_and_ask(fake_env):
    with TestClient(app) as client:
        health = client.get("/health").json()
        assert health["status"] == "ok"
        assert health["prompt_version"] == "answer/v2"
        assert health["chunks"] == 3

        resp = client.post("/ask", json={"question": "How long does my landlord have to answer about a pet?"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["sources"][0]["url"] == "https://www.gov.uk/pets"
        assert body["model_id"] == "fake"
        assert body["answer"]


def test_ask_validates_input(fake_env):
    with TestClient(app) as client:
        assert client.post("/ask", json={"question": ""}).status_code == 422
        assert client.post("/ask", json={"question": "        "}).status_code == 422
