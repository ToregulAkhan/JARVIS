import asyncio
import pytest
from app import voice_assistant as voice


@pytest.mark.asyncio
async def test_same_session_serializes_whole_requests(monkeypatch):
    voice._sessions.clear()
    active = 0
    maximum = 0
    @voice._serialize_voice
    async def request(session_id):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0.02)
        active -= 1
    await asyncio.gather(request("owner:one"), request("owner:one"))
    assert maximum == 1
    assert voice._sessions["owner:one"]["active"] == 0


def test_session_ttl_and_single_oversized_turn(monkeypatch):
    voice._sessions.clear()
    _, old = voice._get_session("old")
    old["last_used"] -= voice._SESSION_TTL + 1
    _, current = voice._get_session("current")
    assert "old" not in voice._sessions
    voice._append_turn(current, [{"role": "user", "content": "x" * 100000}])
    assert current["history"] == []
