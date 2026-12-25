import asyncio
import time
from types import SimpleNamespace

from astrbot.api import AstrBotConfig
from astrbot_plugin_environment_awareness.main import EnvironmentAwarenessPlugin
from astrbot_plugin_environment_awareness.core.opportunity import select_opportunity
from astrbot_plugin_environment_awareness.core.models import CacheResult
from astrbot_plugin_environment_awareness.core.formatters import format_alerts
from test_main_entry import FakeContext
from test_opportunity import _alerts, _air, _weather
from test_service import _service, FakeProvider, _quake

def test_fresh_warning_survives_unrelated_stale_earthquake():
    alerts = _alerts(warning_level="橙色")
    alerts.update(stale=True, source_states={"nmc-weather-warning": "fresh",
        "usgs-earthquake": "stale", "open-meteo-weather": "fresh"})
    assert select_opportunity(alerts, _air(), _weather())["kind"] == "official_weather_warning"

def test_service_exposes_source_specific_freshness_and_format_handles_stale_empty():
    async def scenario():
        service = _service({"default_location": "杭州"}, FakeProvider())
        async def stale_quakes(hours):
            return CacheResult({"features": []}, True, time.monotonic() - 2)
        service._earthquake_result = stale_quakes
        snapshot = await service.alerts_snapshot()
        assert snapshot["source_states"]["usgs-earthquake"] == "stale"
        assert snapshot["source_states"]["open-meteo-weather"] == "fresh"
        assert "旧缓存" in format_alerts(snapshot)
    asyncio.run(scenario())

def test_escalation_reaches_reply_once_and_cache_switch_is_real():
    class Flow:
        calls = 0
        def proactive_delivery_contract(self):
            return {"name":"conversation.proactive_delivery","version":"1.0"}
        async def prepare_environment_reply_context(self, candidate, person, recipient):
            self.calls += 1
            return {"allowed":True,"prompt_fragment":"[境·环境关心候选] fixture"}
    class Event:
        unified_msg_origin = "platform:FriendMessage:fake"
        def get_message_str(self): return "hello"
    cfg = AstrBotConfig({"care_person_id":"fake","care_recipient_umo":Event.unified_msg_origin})
    flow = Flow()
    plugin = EnvironmentAwarenessPlugin(FakeContext({"astrbot_plugin_conversation_flow":flow}), cfg)
    plugin._ensure_background_task = lambda: None
    async def run():
        plugin._opportunity_cached_at = time.monotonic()
        for severity, expected in (("high", True), ("high", False), ("critical", True), ("medium",False)):
            plugin._cached_opportunity = {"event_key":"same", "severity":severity, "stale":False}
            req = SimpleNamespace(system_prompt="base")
            await plugin.on_llm_request(Event(), req)
            assert ("fixture" in req.system_prompt) is expected
        assert flow.calls == 2
        cfg["opportunity_cache_enabled"] = False
        cfg["proactive_enabled"] = True
        plugin._cached_opportunity = {"event_key":"other", "severity":"critical", "stale":False}
        req = SimpleNamespace(system_prompt="base")
        await plugin.on_llm_request(Event(), req)
        assert "fixture" not in req.system_prompt
        assert flow.calls == 2
        await plugin.terminate()
    asyncio.run(run())

def test_failed_preferred_provider_preserves_previous_until_expiry():
    cfg = AstrBotConfig({"default_location":"杭州"})
    plugin = EnvironmentAwarenessPlugin(FakeContext(), cfg)
    old = select_opportunity(_alerts(warning_level="红色"), _air(), _weather())
    plugin._cached_opportunity = old
    plugin._opportunity_cached_at = time.monotonic()
    plugin._opportunity_location_setting = "杭州"
    async def run():
        async def alerts(*args):
            return {"location": old["location"], "official_weather_warnings": [],
                "source_states":{"nmc-weather-warning":"unavailable","usgs-earthquake":"fresh","open-meteo-weather":"fresh"},
                "provider_errors":{"nmc-weather-warning":"offline"},"stale":False}
        async def air(*args): return _air()
        async def weather(*args): return _weather()
        plugin.service.alerts_snapshot=alerts
        plugin.service.air_quality_snapshot=air
        plugin.service.weather_snapshot=weather
        assert await plugin._refresh_opportunity() == old
        await plugin.terminate()
    asyncio.run(run())

def test_absolute_candidate_expiry_and_disabled_cache_do_not_reintroduce_old_fact():
    from datetime import UTC, datetime, timedelta
    cfg = AstrBotConfig({"default_location":"杭州"})
    plugin = EnvironmentAwarenessPlugin(FakeContext(), cfg)
    plugin._cached_opportunity = {
        "event_key":"expired", "severity":"high", "stale":False,
        "valid_until": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
    }
    plugin._opportunity_cached_at = time.monotonic()
    assert plugin.get_cached_opportunity(allow_stale=False) is None
    assert plugin.get_cached_opportunity(allow_stale=True)["stale"] is True
    cfg["opportunity_cache_enabled"] = False
    assert plugin.get_cached_opportunity(allow_stale=True) is None
    asyncio.run(plugin.terminate())
