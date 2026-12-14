import asyncio
import base64
import importlib
import io
import logging
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image
from src.plugin_runtime.runner.plugin_loader import PluginLoader
from sl import plugin as sl_plugin
from sl.codecs.inbound.message_codec import QQInboundCodec
from sl.profile import ProfileState, SNOWLUMA_PROFILE
from sl.services.action_service import QQActionService
from sl.services.query_service import QQQueryService

ROOT = Path(os.environ.get("TEST_PLUGIN_ROOT", Path(__file__).resolve().parents[1]))
loader = PluginLoader("1.4.11")
pid, candidate = loader._discover_single_candidate(ROOT)
meta = loader._load_single_plugin(pid, *candidate)
plugin = importlib.import_module(meta.module_name)
logs = importlib.import_module(meta.module_name + ".fflogs")
core = importlib.import_module(meta.module_name + ".commands")
draw = importlib.import_module(meta.module_name + ".render")

BOT, GROUP, A, B = "111111", "222222", "333333", "444444"
LOGGER = logging.getLogger("offline")
SAMPLES = {
    101: (99, "Samurai", 32186, 18), 102: (97, "Viper", 31492, 16),
    103: (96, "Samurai", 32507, 12), 104: (94, "Dragoon", 30824, 10),
    105: (92, "Samurai", 29917, 8), 1079: (93, "Viper", 26342, 6),
    1077: (98, "Samurai", 15438, 14), 1076: (87, "Dragoon", 10921, 9),
    1075: (74, "DarkKnight", 5283, 22), 1074: (96, "Bard", 4087, 13),
    9000: (99, "Samurai", 4579, 26)
}


class Response:
    def __init__(self, data, status=200):
        self.data, self.status = data, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def json(self, **kwargs):
        return self.data


class PublicLogs:
    def __init__(self):
        self.queries = []
        self.auth_count = 0
        self.status = 200
        self.hidden = False

    def post(self, url, **options):
        if url == logs.Client.TOKEN:
            self.auth_count += 1
            assert options["data"] == {"grant_type": "client_credentials"}
            return Response({"access_token": "dummy", "expires_in": 86400})
        assert url == logs.Client.ENDPOINT
        if self.status != 200:
            status, self.status = self.status, 200
            return Response({}, status)
        payload = options["json"]
        query = payload["query"]
        self.queries.append(query)
        if "worldData" in query:
            zone = {"name": "Ultimates", "encounters": [{"id": 9000, "name": "The Unending Coil of Bahamut"}]}
            return Response({"data": {"worldData": {"expansions": [{"zones": [zone]}]}}})
        name = payload["variables"]["player"]
        assert name not in query and set(payload["variables"]) == {"player", "server"}
        char = {"name": name, "id": 888, "hidden": self.hidden}
        for raw in re.findall(r"e([0-9]+):encounterRankings", query):
            i = int(raw)
            ranks, count = [], 0
            if i in SAMPLES:
                n, spec, dps, count = SAMPLES[i]
                ranks = [{"rankPercent": n, "spec": spec, "rDPS": dps},
                         {"rankPercent": 51, "spec": "Monk", "rDPS": dps + 100}]
            char["e" + raw] = {"ranks": ranks, "totalKills": count}
        return Response({"data": {"characterData": {"character": None if name == "Missing" else char}}})


class Adapter:
    """Use upstream SnowLuma methods. Only the transport and Host IPC are doubles."""
    def __init__(self):
        self.sl = sl_plugin.create_plugin()
        self.handlers = {e["name"]: e["metadata"]["handler_name"] for e in self.sl.get_components()
                         if e["type"] == "API" and e["metadata"].get("public")}
        self.sl._ensure_runtime_components = lambda: None
        state = ProfileState(SNOWLUMA_PROFILE)
        self.sl._action_service = QQActionService(LOGGER, self, state)
        self.sl._query_service = QQQueryService(self.sl._action_service, LOGGER)
        self.codec = QQInboundCodec(LOGGER, self.sl._query_service, state, lambda: self.sl.config)
        self.sent = []
        self.login = BOT
        self.early = None

    async def call(self, api_name, version="", **kwargs):
        assert version == "1" and api_name.startswith("maibot-team.snowluma-adapter.")
        name = api_name.removeprefix("maibot-team.snowluma-adapter.")
        handler = getattr(self.sl, self.handlers[name])
        return await handler(**kwargs)

    async def call_action(self, action, params):
        if action == "get_login_info":
            data = {"user_id": self.login}
        elif action == "send_msg":
            self.sent.append(params)
            data = {"message_id": 5000 + len(self.sent)}
            if self.early:
                await self.early()
        elif action == "get_msg":
            data = {**params, "group_id": GROUP, "message_type": "group", "message_seq": 15}
        elif action in ("get_group_member_info", "get_stranger_info"):
            data = {"nickname": "test"}
        else:
            raise AssertionError(action)
        return {"status": "ok", "retcode": 0, "data": data}


class Cases(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = plugin.create_plugin()
        self.adapter = Adapter()
        self.p._set_context(NS(api=self.adapter, paths=NS(data_dir=Path(self.tmp.name)), logger=LOGGER))
        cfg = self.p.build_default_config()
        cfg["plugin"]["cooldown"] = 0
        cfg["fflogs"].update(client_id="demo", client_secret="dummy")
        self.p.set_plugin_config(cfg)
        await self.p.on_load()
        self.addAsyncCleanup(self.p.on_unload)
        self.http = PublicLogs()
        self.client = self.p.commands.client
        self.client.session = self.http
        self.seq = 0

    async def message(self, text="/logs", sender=A, group=GROUP, at=None):
        self.seq += 1
        segments = [{"type": "text", "data": {"text": text}}]
        if at:
            segments.append({"type": "at", "data": {"qq": at}})
        event = {"message_id": self.seq, "sender": {"nickname": "测试"}, "group_name": "test",
                 "message_type": "group" if group else "private", "message": segments}
        if group:
            event["group_id"] = group
        return await self.adapter.codec.build_message_dict(event, BOT, sender, event["sender"])

    async def invoke(self, *args, **kwargs):
        before = len(self.adapter.sent)
        msg = await self.message(*args, **kwargs)
        self.assertEqual((await self.p.inbound(msg))["action"], "abort")
        await asyncio.gather(*self.p.tasks)
        self.assertEqual(len(self.adapter.sent), before + 1)
        return self.adapter.sent[-1]["message"][0]["data"]

    async def test_all_commands_and_isolation(self):
        self.assertEqual(meta.capabilities_required, ["api.call"])
        self.assertIn("插插你的罗格斯", (await self.invoke("/logs 帮助"))["text"])
        self.assertIn("已绑定", (await self.invoke("/logs 绑定 示例角色 银泪湖"))["text"])
        db = core.Bindings(Path(self.tmp.name))
        self.assertEqual(db.get(A), ("示例角色", "银泪湖"))
        mine = await self.invoke(group=None)
        self.assertEqual(self.adapter.sent[-1]["user_id"], A)
        other = await self.invoke("/logs ", B, at=A)
        self.assertEqual(self.adapter.sent[-1]["group_id"], GROUP)
        self.assertEqual(mine, other)
        data = base64.b64decode(other["file"].removeprefix("base64://"), validate=True)
        self.assertEqual(Image.open(io.BytesIO(data)).size, (1000, 1353))
        self.assertIn("用法", (await self.invoke("/logs 解绑 ", B, at=A))["text"])
        self.assertIn("用法", (await self.invoke("/logs @333333", B))["text"])
        self.assertIn("未找到", (await self.invoke("/logs 绑定 Missing 银泪湖"))["text"])
        self.assertEqual(db.get(A), ("示例角色", "银泪湖"))
        await self.invoke("/logs 解绑")
        self.assertIsNone(db.get(A))
        self.assertIn("对方", (await self.invoke("/logs ", B, at=A))["text"])

    async def assert_blocked(self, *args, **kwargs):
        before = len(self.adapter.sent)
        msg = await self.message(*args, **kwargs)
        self.assertEqual(await self.p.inbound(msg), plugin.STOP)
        self.assertFalse(self.p.tasks)
        self.assertEqual(len(self.adapter.sent), before)

    async def test_group_and_private_lists_are_independent(self):
        settings = self.p.config.plugin
        settings.groups = [GROUP]
        settings.private_users = [A]
        await self.invoke("/logs 帮助", B, "555555")
        await self.invoke("/logs 帮助", B, None)
        settings.all_groups = False
        await self.assert_blocked("/logs 帮助", A, "555555")
        await self.invoke("/logs 帮助", B, GROUP)
        await self.invoke("/logs 帮助", B, None)
        settings.private = False
        await self.assert_blocked("/logs 绑定 示例角色 银泪湖", B, None)
        await self.invoke("/logs 绑定 示例角色 银泪湖", A, None)
        await self.invoke("/logs ", B, GROUP, at=A)
        await self.assert_blocked("/logs 解绑", A, "555555")
        self.assertEqual(core.Bindings(Path(self.tmp.name)).get(A), ("示例角色", "银泪湖"))
        settings.all_groups = True
        await self.invoke("/logs 帮助", A, "555555")
        await self.assert_blocked("/logs 帮助", B, None)
        settings.private = True
        await self.invoke("/logs 帮助", B, None)
        self.assertEqual((settings.groups, settings.private_users), ([GROUP], [A]))

    async def test_closed_empty_lists_after_config_reload(self):
        cfg = self.p.config.model_dump()
        cfg["plugin"].update(all_groups=False, private=False)
        self.p.set_plugin_config(cfg)
        await self.p.on_config_update("self", cfg, "1.1.0")
        for group in (GROUP, None):
            for text in ("/logs", "/logs 帮助", "/logs 绑定 示例角色 银泪湖", "/logs 解绑"):
                await self.assert_blocked(text, A, group)
        self.assertFalse(self.p.cooldowns)
        self.assertEqual(await self.p.inbound(await self.message("正常聊天")), plugin.PASS)
        cfg["plugin"]["private_users"] = [B]
        self.p.set_plugin_config(cfg)
        await self.p.on_config_update("self", cfg, "1.1.0")
        msg = await self.message("/logs 帮助", B, None)
        msg["message_info"].setdefault("additional_config", {})["identity_original_user_id"] = A
        self.assertEqual(await self.p.inbound(msg), plugin.STOP)
        self.assertFalse(self.p.tasks)
        await self.invoke("/logs 帮助", B, None)

    def test_old_config_preserves_scope(self):
        from src.plugin_runtime.runner.runner_main import PluginRunner
        runner = PluginRunner.__new__(PluginRunner)
        for groups in ([], [GROUP]):
            for private in (False, True):
                old = {"plugin": {"config_version": "1.0.0", "groups": groups, "private": private,
                                  "cooldown": 17}, "fflogs": {"client_id": "example", "client_secret": "dummy"}}
                result = runner._normalize_plugin_config(
                    self.p, old, default_config=self.p.build_default_config(), suppress_errors=False)
                self.assertTrue(result.should_persist)
                new = result.normalized_config
                self.assertEqual(new["fflogs"]["client_secret"], "dummy")
                opts = new["plugin"]
                self.assertEqual(opts["config_version"], "1.1.1")
                self.assertEqual(opts["cooldown"], 17)
                self.assertEqual((opts["all_groups"], opts["groups"]), (not groups, groups))
                self.assertEqual((opts["private"], opts["private_users"]), (private, []))
                opts["all_groups"] = True
                self.assertEqual(self.p.normalize_plugin_config(new), (new, False))

    def test_settings_page(self):
        sections = self.p.build_config_schema()["sections"]
        for section in sections.values():
            self.assertRegex(section["title"], "[一-龥]")
            for field in section["fields"].values():
                self.assertRegex(field["label"], "[一-龥]")
                for key in ("label", "hint", "description"):
                    self.assertNotRegex((field[key] or "").replace("QQ", ""), "[a-zA-Z_]")
        fields = sections["plugin"]["fields"]
        for key, label in (("all_groups", "开放所有群聊"), ("private", "开放所有私聊")):
            self.assertEqual(fields[key]["label"], label)
            self.assertEqual(fields[key]["ui_type"], "switch")
            self.assertTrue(fields[key]["default"])
        for key in ("groups", "private_users"):
            self.assertEqual(fields[key]["default"], [])
            self.assertEqual(fields[key]["item_type"], "string")
        self.assertEqual(sections["fflogs"]["fields"]["client_secret"]["ui_type"], "password")

    async def test_direct_echo_and_duplicate(self):
        echo = await self.message("", BOT)
        echo["raw_message"] = [{"type": "image", "data": ""}]
        echo["message_id"] = "5001"
        observed = []
        async def early():
            observed.append(await self.p.inbound(echo))
        self.adapter.early = early
        result = await self.invoke("/logs 示例角色 银泪湖")
        self.assertTrue(result["file"].startswith("base64://"))
        self.assertEqual(observed, [plugin.STOP])
        self.assertEqual(await self.p.inbound(echo), plugin.STOP)
        echo["message_id"] = "unrelated"
        self.assertEqual(await self.p.inbound(echo), plugin.PASS)
        msg = await self.message("/logs 帮助")
        await self.p.inbound(msg)
        await self.p.inbound(msg)
        await asyncio.gather(*self.p.tasks)
        self.assertEqual(len(self.adapter.sent), 2)

    async def test_host_stops_before_preprocessing(self):
        from src.chat.message_receive.bot import ChatBot
        from src.plugin_runtime.host.hook_dispatcher import HookDispatchResult
        from src.plugin_runtime.host.message_utils import PluginMessageUtils

        hooks = []
        async def invoke_hook(name, **kwargs):
            hooks.append(name)
            action = await self.p.inbound(**kwargs)
            return HookDispatchResult(hook_name=name, kwargs=kwargs,
                                      aborted=action["action"] == "abort", stopped_by="logs_inbound")
        bot = ChatBot.__new__(ChatBot)
        bot._get_runtime_manager = lambda: NS(invoke_hook=invoke_hook)
        event = await self.message("/logs 示例角色 银泪湖")
        message = PluginMessageUtils._build_session_message_from_dict(event)
        with patch.object(type(message), "process", new_callable=AsyncMock) as process:
            await bot._receive_message(message)
            await asyncio.gather(*self.p.tasks)
            process.assert_not_awaited()
        self.assertEqual(hooks, ["chat.receive.before_process"])
        self.assertEqual(self.adapter.sent[0]["message"][0]["type"], "image")

    async def test_noncommands_and_cooldown(self):
        for text in ("测试", "/logsx", "有人用 /logs 吗"):
            self.assertEqual(await self.p.inbound(await self.message(text)), plugin.PASS)
        msg = await self.message()
        msg["platform"] = "other"
        self.assertEqual(await self.p.inbound(msg), plugin.PASS)
        self.p.config.plugin.cooldown = 10
        await self.invoke("/logs 帮助")
        self.assertEqual(await self.p.inbound(await self.message("/logs 帮助")), plugin.STOP)
        self.assertFalse(self.p.tasks)
        self.adapter.login = B
        with self.assertRaises(RuntimeError):
            await self.p._send(core.parse(await self.message()), "bad route")

    async def test_cross_expansion_and_mock_card(self):
        card = await self.client.fetch("示例角色", "银泪湖")
        self.assertFalse(card.incomplete)
        self.assertEqual(len(card.ultimate), 7)
        self.assertEqual(card.ultimate[-1].score, 99)
        self.assertEqual(card.savage[0].rdps, 32186)
        self.assertEqual(card.savage[0].job, "Samurai")
        query = "\n".join(self.http.queries)
        self.assertIn("encounterID:9000,difficulty:100,metric:rdps,timeframe:Historical, partition:-1", query)
        self.assertIn("encounterID:101,difficulty:101,metric:rdps,timeframe:Historical)", query)
        if os.getenv("WRITE_SAMPLE"):
            Path(os.environ["WRITE_SAMPLE"]).write_bytes(draw.render(card, sample=True))

    async def test_source_on_complete_and_partial_cards(self):
        self.assertEqual(draw.REPOSITORY, "neal240/chacha-fflogs")
        card = await self.client.fetch("示例角色", "银泪湖")
        first = logs.replace(card.savage[0], partial=True)
        partial = logs.replace(card, savage=(first, *card.savage[1:]))
        for item in (card, partial):
            with patch.object(draw.ImageDraw.ImageDraw, "text", autospec=True) as output:
                draw.render(item)
            calls = [call.args for call in output.call_args_list if draw.REPOSITORY in call.args[2]]
            self.assertEqual(len(calls), 1)
            self.assertGreater(calls[0][1][0], 590)
            self.assertGreater(calls[0][1][1], 1270)

    async def test_singleflight_and_cache(self):
        async def query():
            return await self.p.commands.picture("示例角色", "银泪湖")
        a, b = await asyncio.gather(query(), query())
        self.assertIs(a, b)
        self.assertIs(a, await query())
        self.assertEqual(len(self.http.queries), 3)
        self.assertEqual(self.http.auth_count, 1)

    def test_five_minute_limit_and_upgrade(self):
        fields = self.p.build_config_schema()["sections"]["plugin"]["fields"]
        self.assertEqual(fields["cache_seconds"]["max"], 300)
        self.assertEqual(fields["cache_seconds"]["default"], 300)
        for old, expected in ((0, 0), (30, 30), (300, 300), (1800, 300)):
            raw = {"plugin": {"config_version": "1.1.0", "cache_seconds": old,
                              "all_groups": False, "private": False, "private_users": [A]}}
            new, _ = self.p.normalize_plugin_config(raw)
            self.assertEqual(new["plugin"]["cache_seconds"], expected)
            self.assertFalse(new["plugin"]["all_groups"])
            self.assertEqual(new["plugin"]["private_users"], [A])
            self.assertEqual(core.Commands(None, None, old).ttl, expected)

    async def test_idle_expiry_without_another_query(self):
        commands = self.p.commands
        commands.ttl = 0.05
        with patch.object(self.client, "fetch", return_value=NS(incomplete=False)) as fetch, \
                patch.object(core, "render", return_value=b"png"):
            await commands.picture("A", "银泪湖")
            timer, _ = next(iter(commands.cache.values()))
            await commands.picture("A", "银泪湖")
            self.assertIs(timer, next(iter(commands.cache.values()))[0])
            self.assertEqual(fetch.await_count, 1)
            await asyncio.sleep(0.12)
            self.assertFalse(commands.cache)
            commands.ttl = 0
            await commands.picture("A", "银泪湖")
            self.assertEqual(fetch.await_count, 2)
            self.assertFalse(commands.cache)

    async def test_eviction_and_unload_cancel_timers(self):
        commands = self.p.commands
        with patch.object(self.client, "fetch", return_value=NS(incomplete=False)), \
                patch.object(core, "render", return_value=b"png"):
            await commands.picture("A", "银泪湖")
            timer, _ = next(iter(commands.cache.values()))
            self.assertLessEqual(timer.when() - asyncio.get_running_loop().time(), 300)
            for i in range(48):
                await commands.picture(str(i), "银泪湖")
            self.assertEqual(len(commands.cache), 48)
            self.assertTrue(timer.cancelled())
            remaining = [handle for handle, _ in commands.cache.values()]
            await commands.close()
            self.assertFalse(commands.cache)
            self.assertTrue(all(handle.cancelled() for handle in remaining))

    async def test_hidden_missing_unauthorized_rate_limit(self):
        self.http.status = 401
        self.http.hidden = True
        self.assertIn("隐藏", (await self.invoke("/logs 绑定 示例角色 银泪湖"))["text"])
        self.assertEqual(self.http.auth_count, 2)
        self.assertIsNone(self.p.commands.bindings.get(A))
        self.http.hidden = False
        self.assertIn("银泪湖", (await self.invoke("/logs Missing 银泪胡"))["text"])
        self.http.status = 429
        self.assertIn("限流", (await self.invoke("/logs 示例角色 银泪湖"))["text"])
        self.client.client_id = ""
        with self.assertRaisesRegex(logs.QueryError, "尚未配置"):
            await self.client._token()

    def test_incomplete_and_zero(self):
        duty = self.client.ultimate[-1]
        r = logs.best_record(duty, {"e1073": {"ranks": [{"rankPercent": 0, "spec": "Samurai", "rDPS": 0}]}})
        self.assertTrue(r.partial)
        self.assertEqual(r.score, 0)
        self.assertIsNone(r.kills)
        for job_id, label in draw.JOBS.values():
            self.assertIsNotNone(draw.tile(62000 + job_id, False), label)
        for d in self.client.savage + self.client.ultimate:
            self.assertIsNotNone(draw.tile(d.image, True))
