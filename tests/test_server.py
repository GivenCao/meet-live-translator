from fastapi.testclient import TestClient

from meet_live_translator.config import Settings
from meet_live_translator.server import create_app


def test_server_endpoints_and_websocket():
    settings = Settings(GEMINI_API_KEY="", HOST="127.0.0.1", PORT=8765)
    app = create_app(settings)

    with TestClient(app) as client:
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert "Meet Live Translator" in r_index.text

        r_meta = client.get("/api/meta")
        assert r_meta.status_code == 200
        meta = r_meta.json()
        assert any(lang["code"] == "zh-Hans" for lang in meta["languages"])
        assert any(lang["code"] == "en" for lang in meta["languages"])

        r_state = client.get("/api/state")
        assert r_state.status_code == 200
        state = r_state.json()
        assert state["running"] is False
        assert state["config"]["has_api_key"] is False

        # Updating config without restarting
        r_cfg = client.post(
            "/api/config",
            json={
                "listen_target_lang": "ja",
                "listen_original_gain": 0.4,
                "speak_mode": "passthrough",
                "glossary": "ROS2 -> ROS2",
            },
        )
        assert r_cfg.status_code == 200
        updated = r_cfg.json()["config"]
        assert updated["listen_target_lang"] == "ja"
        assert updated["listen_original_gain"] == 0.4
        assert updated["speak_mode"] == "passthrough"
        assert updated["glossary"] == "ROS2 -> ROS2"

        # Starting without API key should fail gracefully with 400
        r_start = client.post("/api/start")
        assert r_start.status_code == 400
        assert "GEMINI_API_KEY" in r_start.json()["detail"]

        # Export markdown when empty
        r_exp = client.get("/api/transcripts/export")
        assert r_exp.status_code == 200
        assert "双语会议记录" in r_exp.text

        # WebSocket receives initial state snapshot
        with client.websocket_connect("/ws") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "state"
            assert msg["data"]["config"]["listen_target_lang"] == "ja"
