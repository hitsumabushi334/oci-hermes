from __future__ import annotations

import asyncio
import base64
import io
import json
import sys
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import discord
import pytest
from aiohttp import ClientSession, ClientTimeout, FormData, WSMsgType
from discord.gateway import DiscordWebSocket
from discord.http import Route
from discord.webhook.async_ import AsyncWebhookAdapter, interaction_response_params
from yarl import URL

from runtime.secret_discord import build_secret_command, ensure_command_synced
from runtime.secret_inbox import SecretPolicy, SecretService
from tests.discord_mock import (
    BOT_USER,
    DEFAULT_CHANNEL_ID,
    DEFAULT_GUILD_ID,
    DebugDiscordMock,
)

CHANNEL = DEFAULT_CHANNEL_ID
GUILD = DEFAULT_GUILD_ID
TOKEN = "mock-token"
AUTH = {"Authorization": f"Bot {TOKEN}"}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aAgsAAAAASUVORK5CYII="
)


def session() -> ClientSession:
    return ClientSession(timeout=ClientTimeout(total=5))


async def request(client, method, url, status=200, *, auth=AUTH, **kwargs):
    async with client.request(method, url, headers=auth, **kwargs) as response:
        assert response.status == status, await response.text()
        if response.content_type == "application/json":
            return await response.json()
        return await response.read()


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.1", "::", "example.com", "127.0.0.2"])
def test_reject_non_loopback_host(host):
    with pytest.raises(ValueError, match="loopback"):
        DebugDiscordMock(host)


def test_loopback_urls():
    async def scenario():
        async with DebugDiscordMock("localhost") as mock:
            assert mock.host == "localhost"
            assert mock.port != 0
            assert mock.base_url == f"http://localhost:{mock.port}"
            assert mock.api_base_url == f"{mock.base_url}/api/v10"
            assert mock.gateway_url == f"ws://localhost:{mock.port}/gateway"
            assert mock.cdn_base_url == f"{mock.base_url}/attachments"
            async with session() as client:
                assert await request(client, "GET", f"{mock.api_base_url}/users/@me") == BOT_USER

    asyncio.run(scenario())
    assert DebugDiscordMock("::1", 1234).base_url == "http://[::1]:1234"


@pytest.mark.parametrize("token", [TOKEN, None])
def test_rest_auth(token):
    async def scenario():
        async with DebugDiscordMock(bot_token=token) as mock, session() as client:
            url = f"{mock.api_base_url}/users/@me"
            rejected = [None, {"Authorization": "Bearer good"}, {"Authorization": "Bot"}]
            if token is not None:
                rejected.append({"Authorization": "Bot wrong"})
            else:
                assert await request(client, "GET", url, auth={"Authorization": "Bot another"}) == BOT_USER
            for headers in rejected:
                assert (await request(client, "GET", url, 401, auth=headers))["message"] == "401: Unauthorized"
            assert await request(client, "GET", url) == BOT_USER

    asyncio.run(scenario())


def test_debug_controls_require_configured_bot_token():
    async def scenario():
        async with DebugDiscordMock(bot_token=TOKEN) as mock, session() as client:
            debug = f"{mock.base_url}/_debug"
            for method, path in [
                ("GET", "messages"), ("GET", "requests"), ("POST", "inject_message"), ("POST", "reset"),
            ]:
                for headers in (None, {"Authorization": "Bot wrong"}):
                    error = await request(client, method, f"{debug}/{path}", 401, auth=headers)
                    assert error["message"] == "401: Unauthorized"
            assert await request(client, "GET", f"{debug}/messages") == []
            assert await request(client, "GET", f"{debug}/requests") == []
            message = await request(client, "POST", f"{debug}/inject_message", json={
                "channel_id": CHANNEL, "content": "authorized",
            })
            assert message["content"] == "authorized"
            await request(client, "POST", f"{debug}/reset", 204)

    asyncio.run(scenario())


def test_rest_discovery_and_message_history():
    async def scenario():
        async with DebugDiscordMock(bot_token=TOKEN) as mock, session() as client:
            api = mock.api_base_url
            assert await request(client, "GET", f"{api}/gateway") == {"url": mock.gateway_url}
            metadata = await request(client, "GET", f"{api}/gateway/bot")
            assert metadata["url"] == mock.gateway_url and metadata["shards"] == 1
            assert metadata["session_start_limit"]["max_concurrency"] == 1
            assert (await request(client, "GET", f"{api}/guilds/{GUILD}"))["id"] == GUILD
            assert (await request(client, "GET", f"{api}/guilds/missing", 404))["code"] == 10004
            channel = await request(client, "GET", f"{api}/channels/{CHANNEL}")
            assert channel["id"] == CHANNEL and channel["guild_id"] == GUILD and channel["type"] == 0
            assert await request(client, "GET", f"{api}/guilds/{GUILD}/channels") == [channel]
            assert (await request(client, "GET", f"{api}/channels/missing", 404))["code"] == 10003
            url = f"{api}/channels/{CHANNEL}/messages"
            assert await request(client, "GET", url) == []
            await request(client, "POST", url, 400, json=[])
            first = await request(client, "POST", url, json={"content": "first"})
            second = await request(client, "POST", url, json={"content": "second"})
            assert first["content"] == "first" and first["attachments"] == [] and first["author"] == BOT_USER
            assert second["content"] == "second" and second["id"] != first["id"]
            assert await request(client, "GET", url) == [second, first]
            assert await request(client, "GET", f"{url}?limit=1") == [second]
            assert await request(client, "GET", f"{url}?limit=0") == []
            await request(client, "GET", f"{url}?limit=-1", 400)
            assert await request(client, "GET", f"{url}/{first['id']}") == first
            assert (await request(client, "GET", f"{url}/missing", 404))["code"] == 10008

    asyncio.run(scenario())


def test_message_history_applies_cursors_before_the_limit():
    async def scenario():
        async with DebugDiscordMock() as mock, session() as client:
            url = f"{mock.api_base_url}/channels/{CHANNEL}/messages"
            first, second, third, fourth = [
                await mock.inject_message(CHANNEL, text) for text in ("one", "two", "three", "four")
            ]
            assert await request(client, "GET", url, params={"before": fourth["id"], "limit": 2}) == [third, second]
            assert await request(client, "GET", url, params={"after": first["id"], "limit": 2}) == [third, second]
            assert await request(client, "GET", url, params={"after": fourth["id"], "limit": 2}) == []
            assert await request(client, "GET", url, params={"after": first["id"], "limit": 0}) == []
            for cursor in ("before", "after"):
                await request(client, "GET", url, 400, params={cursor: "invalid"})

    asyncio.run(scenario())


def test_snowflakes_remain_monotonic_when_a_millisecond_fills(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr("tests.discord_mock.time_ns", lambda: int(now.timestamp()) * 1_000_000_000)
    mock = DebugDiscordMock()
    ids = [int(mock._new_id()) for _ in range(4097)]
    assert all(first < second for first, second in pairwise(ids))
    assert discord.utils.snowflake_time(ids[0]) == now
    assert discord.utils.snowflake_time(ids[-1]) == now + timedelta(milliseconds=1)


def test_multipart_attachment_round_trip():
    async def scenario():
        async with DebugDiscordMock() as mock, session() as client:
            url = f"{mock.api_base_url}/channels/{CHANNEL}/messages"
            invalid = FormData()
            invalid.add_field("payload_json", "{", content_type="application/json")
            await request(client, "POST", url, 400, data=invalid)
            form = FormData()
            form.add_field("payload_json", json.dumps({"content": "two files"}))
            form.add_field("files[0]", PNG, filename="図 #1.png", content_type="image/png")
            form.add_field("file", b"", filename="empty.txt", content_type="text/plain")
            message = await request(client, "POST", url, data=form)
            assert message["content"] == "two files"
            first, second = message["attachments"]
            assert first["id"] != second["id"]
            for attachment, data, filename, content_type in [
                (first, PNG, "図 #1.png", "image/png"), (second, b"", "empty.txt", "text/plain"),
            ]:
                assert attachment["filename"] == filename
                assert attachment["content_type"] == content_type and attachment["size"] == len(data)
                assert attachment["url"] == attachment["proxy_url"]
                assert attachment["url"].startswith(f"{mock.cdn_base_url}/{CHANNEL}/{attachment['id']}/")
                async with client.get(attachment["url"]) as response:
                    assert response.status == 200
                    assert response.headers["Content-Type"] == content_type
                    assert await response.read() == data
            await request(client, "GET", f"{mock.cdn_base_url}/{CHANNEL}/{first['id']}/wrong.png", 404, auth=None)

    asyncio.run(scenario())


def test_multipart_image_with_null_content():
    async def scenario():
        async with DebugDiscordMock() as mock, session() as client:
            url = f"{mock.api_base_url}/channels/{CHANNEL}/messages"
            form = FormData()
            form.add_field("payload_json", json.dumps({"content": None}))
            form.add_field("files[0]", PNG, filename="image.png", content_type="image/png")
            message = await request(client, "POST", url, data=form)
            assert message["content"] == ""
            assert await request(client, "GET", message["attachments"][0]["url"], auth=None) == PNG
            await request(client, "POST", url, 400, json={"content": 0})

    asyncio.run(scenario())


def test_threads_typing_reactions_and_interaction_callback():
    async def scenario():
        async with DebugDiscordMock() as mock, session() as client:
            api = mock.api_base_url
            channel_url = f"{api}/channels/{CHANNEL}"
            message = await request(client, "POST", f"{channel_url}/messages", json={"content": "parent"})
            message_url = f"{channel_url}/messages/{message['id']}"
            await request(client, "POST", f"{channel_url}/typing", 204)
            await request(client, "PUT", f"{message_url}/reactions/%F0%9F%91%8D/@me", 204)
            callback = f"{api}/interactions/123/fixture-interaction-token/callback"
            await request(client, "POST", callback, 204, json={"type": 5})
            await request(client, "POST", f"{channel_url}/threads", 400, json={})
            await request(client, "POST", f"{channel_url}/messages/missing/threads", 404, json={"name": "test"})
            for url in [f"{channel_url}/threads", f"{message_url}/threads"]:
                thread = await request(client, "POST", url, 201, json={"name": "example"})
                assert thread["type"] == 11 and thread["name"] == "example" and thread["parent_id"] == CHANNEL
                assert await request(client, "GET", f"{api}/channels/{thread['id']}") == thread
                assert await request(client, "GET", f"{api}/channels/{thread['id']}/messages") == []
            assert thread["id"] == message["id"]
            log = await request(client, "GET", f"{mock.base_url}/_debug/requests", auth=None)
            assert {"method": "POST", "path": "/api/v10/interactions/123/[redacted]/callback"} in log

    asyncio.run(scenario())


def test_discord_py_can_sync_global_application_commands(monkeypatch):
    async def scenario():
        async with DebugDiscordMock(bot_token=TOKEN) as mock, discord.Client(intents=discord.Intents.none()) as client:
            monkeypatch.setattr(Route, "BASE", mock.api_base_url)
            await client.login(TOKEN)
            app_id = int(BOT_USER["id"])
            assert await client.http.get_global_commands(app_id) == []

            payload = {"name": "lookup", "description": "Look up an item", "type": 1}
            created = await client.http.upsert_global_command(app_id, payload)
            assert created["application_id"] == BOT_USER["id"]
            assert (await client.http.upsert_global_command(app_id, payload))["id"] == created["id"]
            command_id = int(created["id"])
            updated = await client.http.edit_global_command(app_id, command_id, {"description": "Look up a record"})
            assert updated["description"] == "Look up a record"
            assert updated["name"] == "lookup"
            assert updated["version"] != created["version"]
            assert await client.http.get_global_commands(app_id) == [updated]
            await client.http.delete_global_command(app_id, command_id)
            assert await client.http.get_global_commands(app_id) == []

    asyncio.run(scenario())


def test_secret_command_sync_replaces_stale_global_commands(monkeypatch, tmp_path):
    async def scenario():
        async with DebugDiscordMock(bot_token=TOKEN) as mock, discord.Client(intents=discord.Intents.none()) as client:
            monkeypatch.setattr(Route, "BASE", mock.api_base_url)
            tree = discord.app_commands.CommandTree(client)
            await client.login(TOKEN)
            app_id = int(BOT_USER["id"])
            await client.http.upsert_global_command(app_id, {"name": "stale", "description": "Old command"})
            tree.add_command(build_secret_command(SecretService(SecretPolicy(), tmp_path)))

            await ensure_command_synced(tree)

            assert [command.name for command in await tree.fetch_commands()] == ["secret"]

    asyncio.run(scenario())


def test_interaction_callback_uses_url_token_and_optional_response():
    async def scenario():
        async with DebugDiscordMock(bot_token=TOKEN) as mock, session() as client:
            callback = f"{mock.api_base_url}/interactions/123/fixture-interaction-token/callback"
            await request(client, "POST", callback, 204, auth=None, json={"type": 5})
            assert await request(client, "POST", f"{callback}?with_response=true", auth=None, json={"type": 5}) == {
                "interaction": {"id": "123", "type": 2},
            }
            assert await request(client, "POST", f"{callback}?with_response=TrUe", auth=None, json={}) == {
                "interaction": {"id": "123", "type": 2},
            }
            await request(client, "POST", f"{callback}?with_response=true", 400, auth=None, json=[])
            await request(client, "POST", f"{callback}?with_response=false", 204, auth=None, json={"type": 5})

    asyncio.run(scenario())


def test_discord_py_adapter_can_receive_interaction_callback_response(monkeypatch):
    async def scenario():
        async with DebugDiscordMock(bot_token=TOKEN) as mock, session() as client:
            monkeypatch.setattr(Route, "BASE", mock.api_base_url)
            result = await AsyncWebhookAdapter().create_interaction_response(
                123, "fixture-interaction-token", session=client, params=interaction_response_params(type=5),
            )
            assert result == {"interaction": {"id": "123", "type": 2}}

    asyncio.run(scenario())


async def identify(ws, token=TOKEN, interval=1000):
    assert await ws.receive_json(timeout=2) == {"op": 10, "d": {"heartbeat_interval": interval}}
    await ws.send_json({"op": 2, "d": {"token": token}})


def test_gateway_broadcasts_new_threads():
    async def scenario():
        async with (
            DebugDiscordMock(bot_token=TOKEN) as mock,
            session() as client,
            client.ws_connect(mock.gateway_url) as ws,
        ):
            parent = await mock.inject_message(CHANNEL, "parent")
            await identify(ws)
            ready = await ws.receive_json(timeout=2)
            assert ready["t"] == "READY"
            channel_url = f"{mock.api_base_url}/channels/{CHANNEL}"
            await request(client, "POST", f"{channel_url}/messages/missing/threads", 404, json={"name": "bad"})
            previous_sequence = ready["s"]
            for path in ("threads", f"messages/{parent['id']}/threads"):
                thread = await request(client, "POST", f"{channel_url}/{path}", 201, json={"name": "new thread"})
                event = await ws.receive_json(timeout=2)
                assert event == {
                    "op": 0, "t": "THREAD_CREATE", "s": previous_sequence + 1, "d": {**thread, "newly_created": True},
                }
                assert event["d"]["id"] == thread["id"] and event["d"]["parent_id"] == CHANNEL
                previous_sequence = event["s"]

    asyncio.run(scenario())


def test_gateway_handshake_heartbeat_and_message_broadcast():
    async def scenario():
        async with (
            DebugDiscordMock(bot_token=TOKEN, heartbeat_interval=3456) as mock,
            session() as client,
            client.ws_connect(mock.gateway_url) as first,
            client.ws_connect(mock.gateway_url) as second,
        ):
            ready = []
            for ws in [first, second]:
                await identify(ws, interval=3456)
                event = await ws.receive_json(timeout=2)
                assert event["op"] == 0 and event["t"] == "READY"
                data = event["d"]
                assert data["v"] == 10 and data["user"] == BOT_USER and data["guilds"][0]["id"] == GUILD
                assert data["resume_gateway_url"] == mock.gateway_url and data["session_id"]
                ready.append(event)
            assert ready[0]["d"]["session_id"] != ready[1]["d"]["session_id"]
            await first.send_json({"op": 1, "d": ready[0]["s"]})
            assert await first.receive_json(timeout=2) == {"op": 11, "d": None}
            inbound = await mock.inject_message(CHANNEL, "inbound")
            outbound = await request(
                client, "POST", f"{mock.api_base_url}/channels/{CHANNEL}/messages", json={"content": "outbound"},
            )
            assert not inbound["author"]["bot"] and inbound["attachments"] == []
            for ws, initial in zip([first, second], ready, strict=True):
                for payload in [inbound, outbound]:
                    event = await ws.receive_json(timeout=2)
                    assert event["op"] == 0 and event["t"] == "MESSAGE_CREATE" and event["d"] == payload
                    assert event["s"] > initial["s"]
                    initial = event

    asyncio.run(scenario())


def test_gateway_rejects_wrong_token():
    async def scenario():
        async with (
            DebugDiscordMock(bot_token=TOKEN) as mock,
            session() as client,
            client.ws_connect(mock.gateway_url) as ws,
        ):
            await identify(ws, token="wrong")
            assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
            assert ws.close_code == 4004

    asyncio.run(scenario())


def test_debug_controls_and_injected_attachments():
    async def scenario():
        other = "100000000000000010"
        async with DebugDiscordMock(channel_ids=[CHANNEL, other]) as mock, session() as client:
            debug = f"{mock.base_url}/_debug"
            assert await request(client, "GET", f"{debug}/requests", auth=None) == []
            assert await request(client, "GET", f"{debug}/messages", auth=None) == []
            inject = f"{debug}/inject_message"
            payload = {"channel_id": CHANNEL, "guild_id": GUILD, "content": "image", "author": {"username": "tester"}}
            await request(client, "POST", inject, 400, auth=None, json={**payload, "channel_id": "unknown"})
            file = {"filename": "sample.png", "content_type": "image/png"}
            await request(client, "POST", inject, 400, auth=None, json={
                **payload, "attachments": [{**file, "data_base64": "?"}],
            })
            metadata = {"id": "123", "filename": "metadata.txt", "size": 0, "url": f"{mock.cdn_base_url}/metadata"}
            async with client.ws_connect(mock.gateway_url) as ws:
                await identify(ws)
                assert (await ws.receive_json(timeout=2))["t"] == "READY"
                result = await request(client, "POST", inject, auth=None, json={
                    **payload, "attachments": [{**file, "data_base64": base64.b64encode(PNG).decode()}, metadata],
                })
                assert (await ws.receive_json(timeout=2))["d"] == result
            assert result["author"]["username"] == "tester" and not result["author"]["bot"]
            assert result["guild_id"] == GUILD and result["content"] == "image"
            attachment, raw_metadata = result["attachments"]
            assert raw_metadata == metadata and "data_base64" not in attachment
            assert await request(client, "GET", attachment["url"], auth=None) == PNG
            other_message = await mock.inject_message(other, "")
            assert await request(client, "GET", f"{debug}/messages", auth=None) == [other_message, result]
            assert await request(client, "GET", f"{debug}/messages?channel_id={CHANNEL}", auth=None) == [result]
            users_path = "/api/v10/users/@me"
            await request(client, "GET", f"{mock.base_url}{users_path}")
            assert {"method": "GET", "path": users_path} in await request(
                client, "GET", f"{debug}/requests", auth=None,
            )
            await request(client, "POST", f"{debug}/reset", 204, auth=None)
            assert await request(client, "GET", f"{debug}/requests", auth=None) == []
            assert await request(client, "GET", f"{debug}/messages", auth=None) == []
            await request(client, "GET", attachment["url"], 404, auth=None)
            assert (await request(client, "GET", f"{mock.api_base_url}/channels/{other}"))["id"] == other

    asyncio.run(scenario())


def test_discord_py_client_can_receive_and_send_image(monkeypatch):
    async def scenario():
        async with DebugDiscordMock(bot_token=TOKEN) as mock:
            monkeypatch.setattr(Route, "BASE", mock.api_base_url)
            monkeypatch.setattr(DiscordWebSocket, "DEFAULT_GATEWAY", URL(mock.gateway_url))
            intents = discord.Intents.default()
            intents.message_content = True
            async with discord.Client(intents=intents, guild_ready_timeout=0.05) as client:
                inbound: asyncio.Queue[discord.Message] = asyncio.Queue()

                @client.event
                async def on_message(message):
                    if not message.author.bot:
                        inbound.put_nowait(message)

                await client.login(TOKEN)
                runner = asyncio.create_task(client.connect(reconnect=False))
                try:
                    await asyncio.wait_for(client.wait_until_ready(), timeout=3)
                    cutoff = datetime.now(UTC) - timedelta(seconds=1)
                    await mock.inject_message(CHANNEL, "show an image")
                    message = await asyncio.wait_for(inbound.get(), timeout=2)
                    assert message.content == "show an image"
                    assert str(message.channel.id) == CHANNEL
                    assert isinstance(message.channel, discord.TextChannel)
                    reply = await message.channel.send(content="image reply", file=discord.File(io.BytesIO(PNG), "a.png"))
                    assert reply.content == "image reply"
                    assert len(reply.attachments) == 1
                    assert reply.attachments[0].filename == "a.png"
                    assert await reply.attachments[0].read() == PNG
                    assert cutoff < discord.utils.snowflake_time(message.id) <= datetime.now(UTC)
                    history = [item.id async for item in message.channel.history(after=cutoff, limit=2)]
                    assert history == [message.id, reply.id]
                finally:
                    await client.close()
                    runner.cancel()
                    with suppress(asyncio.CancelledError):
                        await runner

    asyncio.run(scenario())


def test_cli_emits_endpoints_and_applies_configuration():
    async def scenario():
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "tests.discord_mock", "--host", "127.0.0.1", "--port", "0",
            "--token", TOKEN, "--guild-id", "111", "--channel-id", "222", "--channel-id", "333",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert process.stdout is not None
            metadata = json.loads(await asyncio.wait_for(process.stdout.readline(), timeout=5))
            base_url = metadata["base_url"]
            assert base_url.startswith("http://127.0.0.1:")
            assert metadata["api_base_url"] == f"{base_url}/api/v10"
            assert metadata["gateway_url"] == base_url.replace("http://", "ws://") + "/gateway"
            async with session() as client:
                url = f"{metadata['api_base_url']}/guilds/111/channels"
                await request(client, "GET", url, 401, auth=None)
                assert [channel["id"] for channel in await request(client, "GET", url)] == ["222", "333"]
        finally:
            if process.returncode is None:
                process.terminate()
            await asyncio.wait_for(process.wait(), timeout=5)

    asyncio.run(scenario())
