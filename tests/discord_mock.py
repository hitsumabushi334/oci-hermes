"""Loopback Discord fixture. Run with `uv run python -m tests.discord_mock`."""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import json
from datetime import UTC, datetime
from itertools import count
from time import time_ns
from typing import Self
from urllib.parse import quote, unquote

from aiohttp import WSMsgType, web
from aiohttp.multipart import BodyPartReader, parse_content_disposition

DEFAULT_GUILD_ID = "100000000000000001"
DEFAULT_CHANNEL_ID = "100000000000000002"
DISCORD_EPOCH_MS = 1420070400000
BOT_USER = {"id": "100000000000000003", "username": "hermes", "discriminator": "0", "avatar": None, "bot": True}
DEBUG_USER = {"id": "100000000000000004", "username": "debug-user", "discriminator": "0", "avatar": None, "bot": False}


class DebugDiscordMock:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        bot_token: str | None = None,
        guild_id: str = DEFAULT_GUILD_ID,
        channel_ids: list[str] | None = None,
        heartbeat_interval: int = 1000,
    ):
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Discord mock must bind to a loopback host")
        self.host = host
        self.port = self._bind_port = port
        self.bot_token = bot_token
        self.guild_id = guild_id
        self.heartbeat_interval = heartbeat_interval
        self._channel_ids = list(channel_ids) if channel_ids is not None else [DEFAULT_CHANNEL_ID]
        self._channels: dict[str, dict] = {}
        self._commands: dict[str, dict] = {}
        self._messages: list[dict] = []
        self._requests: list[dict] = []
        self._files: dict[tuple[str, str, str], tuple[bytes, str]] = {}
        self._sockets: set[web.WebSocketResponse] = set()
        self._identified: set[web.WebSocketResponse] = set()
        self._gateway_lock = asyncio.Lock()
        self._snowflake_ms = -1
        self._snowflake_seq = 0
        self._seq = count(1)
        self._runner: web.AppRunner | None = None
        self._clear()

    @property
    def base_url(self) -> str:
        host = "[::1]" if self.host == "::1" else self.host
        return f"http://{host}:{self.port}"

    @property
    def api_base_url(self) -> str:
        return f"{self.base_url}/api/v10"

    @property
    def gateway_url(self) -> str:
        return self.base_url.replace("http://", "ws://", 1) + "/gateway"

    @property
    def cdn_base_url(self) -> str:
        return f"{self.base_url}/attachments"

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def start(self) -> None:
        if self._runner is not None:
            raise RuntimeError("Discord mock already started")
        app = web.Application(middlewares=[self._auth_and_log])
        app.add_routes([
            web.get("/gateway", self._gateway),
            web.get("/api/v10/gateway", self._gateway_info),
            web.get("/api/v10/gateway/bot", self._gateway_info),
            web.get("/api/v10/users/@me", self._current_user),
            web.get("/api/v10/oauth2/applications/@me", self._application_info),
            web.get("/api/v10/applications/{application_id}/commands", self._list_commands),
            web.post("/api/v10/applications/{application_id}/commands", self._upsert_command),
            web.put("/api/v10/applications/{application_id}/commands", self._overwrite_commands),
            web.patch("/api/v10/applications/{application_id}/commands/{command_id}", self._edit_command),
            web.delete("/api/v10/applications/{application_id}/commands/{command_id}", self._delete_command),
            web.get("/api/v10/guilds/{guild_id}", self._get_guild),
            web.get("/api/v10/guilds/{guild_id}/channels", self._guild_channels),
            web.get("/api/v10/channels/{channel_id}", self._get_channel),
            web.post("/api/v10/channels/{channel_id}/messages", self._post_message),
            web.get("/api/v10/channels/{channel_id}/messages", self._list_messages),
            web.get("/api/v10/channels/{channel_id}/messages/{message_id}", self._get_message),
            web.post("/api/v10/channels/{channel_id}/typing", self._no_content),
            web.put("/api/v10/channels/{channel_id}/messages/{message_id}/reactions/{emoji}/@me", self._no_content),
            web.post("/api/v10/channels/{channel_id}/threads", self._create_thread),
            web.post("/api/v10/channels/{channel_id}/messages/{message_id}/threads", self._create_thread),
            web.post("/api/v10/interactions/{interaction_id}/{interaction_token}/callback", self._interaction_callback),
            web.get("/attachments/{channel_id}/{attachment_id}/{filename}", self._get_attachment),
            web.post("/_debug/inject_message", self._debug_inject),
            web.get("/_debug/messages", self._debug_messages),
            web.get("/_debug/requests", self._debug_requests),
            web.post("/_debug/reset", self._debug_reset),
        ])
        app.on_shutdown.append(self._close_sockets)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            # Do not resolve even the allowed localhost name when binding.
            bind_host = "127.0.0.1" if self.host == "localhost" else self.host
            await web.TCPSite(runner, bind_host, self._bind_port).start()
        except BaseException:
            await runner.cleanup()
            raise
        self.port = runner.addresses[0][1]
        self._runner = runner

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def _new_id(self) -> str:
        elapsed_ms = time_ns() // 1_000_000 - DISCORD_EPOCH_MS
        if elapsed_ms > self._snowflake_ms:
            self._snowflake_ms = elapsed_ms
            self._snowflake_seq = 0
        elif self._snowflake_seq == 0xFFF:
            self._snowflake_ms += 1
            self._snowflake_seq = 0
        else:
            self._snowflake_seq += 1
        return str((self._snowflake_ms << 22) | self._snowflake_seq)

    def _clear(self) -> None:
        self._channels = {
            channel_id: {"id": channel_id, "guild_id": self.guild_id, "type": 0,
                         "name": f"debug-{index + 1}", "position": index}
            for index, channel_id in enumerate(self._channel_ids)
        }
        self._messages.clear()
        self._commands.clear()
        self._requests.clear()
        self._files.clear()

    @staticmethod
    def _json(data: object, status: int = 200) -> web.Response:
        # discord.py expects the media type without a charset parameter.
        return web.json_response(body=json.dumps(data).encode(), status=status)

    @classmethod
    def _error(cls, status: int, message: str, code: int = 0) -> web.Response:
        return cls._json({"message": message, "code": code}, status)

    @web.middleware
    async def _auth_and_log(self, request: web.Request, handler):
        debug = request.path.startswith("/_debug/")
        interaction = "interaction_token" in request.match_info
        if not debug:
            path = request.path
            if interaction:
                path = f"/api/v10/interactions/{request.match_info['interaction_id']}/[redacted]/callback"
            self._requests.append({"method": request.method, "path": path})
        if (request.path.startswith("/api/") and not interaction) or (debug and self.bot_token is not None):
            scheme, _, token = request.headers.get("Authorization", "").partition(" ")
            if scheme != "Bot" or not token or token.split() != [token] or (
                self.bot_token is not None and token != self.bot_token
            ):
                return self._error(401, "401: Unauthorized")
        return await handler(request)

    async def _gateway_info(self, request: web.Request) -> web.Response:
        data = {"url": self.gateway_url}
        if request.path.endswith("/bot"):
            data.update(shards=1, session_start_limit={
                "total": 1000, "remaining": 1000, "reset_after": 0, "max_concurrency": 1,
            })
        return self._json(data)

    async def _current_user(self, request: web.Request) -> web.Response:
        return self._json(BOT_USER)

    async def _application_info(self, request: web.Request) -> web.Response:
        return self._json({
            "id": BOT_USER["id"], "name": BOT_USER["username"], "description": "", "icon": None,
            "bot_public": False, "bot_require_code_grant": False, "owner": BOT_USER, "verify_key": "", "flags": 0,
        })

    async def _list_commands(self, request: web.Request) -> web.Response:
        if request.match_info["application_id"] != BOT_USER["id"]:
            return self._error(404, "Unknown Application", 10002)
        return self._json(list(self._commands.values()))

    async def _upsert_command(self, request: web.Request) -> web.Response:
        application_id = request.match_info["application_id"]
        if application_id != BOT_USER["id"]:
            return self._error(404, "Unknown Application", 10002)
        try:
            payload = self._command_payload(await request.json())
        except (TypeError, ValueError, KeyError):
            return self._error(400, "Expected a valid command name and type")
        command, existing_id = self._build_command(application_id, payload)
        self._commands[command["id"]] = command
        return self._json(command, status=200 if existing_id else 201)

    async def _overwrite_commands(self, request: web.Request) -> web.Response:
        application_id = request.match_info["application_id"]
        if application_id != BOT_USER["id"]:
            return self._error(404, "Unknown Application", 10002)
        try:
            data = await request.json()
            if not isinstance(data, list):
                raise TypeError
            payloads = [self._command_payload(item) for item in data]
        except (TypeError, ValueError, KeyError):
            return self._error(400, "Expected a list of valid commands")
        commands = [self._build_command(application_id, payload)[0] for payload in payloads]
        self._commands = {command["id"]: command for command in commands}
        return self._json(commands)

    def _command_payload(self, data: object) -> dict:
        payload = self._json_object(data)
        name = payload["name"]
        command_type = payload.get("type", 1)
        if not isinstance(name, str) or not name or command_type not in (1, 2, 3):
            raise ValueError
        return {**payload, "type": command_type}

    def _build_command(self, application_id: str, payload: dict) -> tuple[dict, str | None]:
        existing_id = next(
            (key for key, value in self._commands.items()
             if (value["type"], value["name"]) == (payload["type"], payload["name"])),
            None,
        )
        command = {**payload, "id": existing_id or self._new_id(), "application_id": application_id,
                   "version": self._new_id()}
        return command, existing_id

    async def _edit_command(self, request: web.Request) -> web.Response:
        if request.match_info["application_id"] != BOT_USER["id"]:
            return self._error(404, "Unknown Application", 10002)
        command = self._commands.get(request.match_info["command_id"])
        if command is None:
            return self._error(404, "Unknown Application Command", 10063)
        try:
            payload = self._json_object(await request.json())
        except (TypeError, ValueError):
            return self._error(400, "Expected a command object")
        command.update({key: payload[key] for key in ("name", "description", "options") if key in payload})
        command["version"] = self._new_id()
        return self._json(command)

    async def _delete_command(self, request: web.Request) -> web.Response:
        if request.match_info["application_id"] != BOT_USER["id"]:
            return self._error(404, "Unknown Application", 10002)
        if self._commands.pop(request.match_info["command_id"], None) is None:
            return self._error(404, "Unknown Application Command", 10063)
        return web.Response(status=204)

    def _guild(self) -> dict:
        return {"id": self.guild_id, "name": "Debug guild", "owner_id": BOT_USER["id"], "roles": [],
                "emojis": [], "features": []}

    async def _get_guild(self, request: web.Request) -> web.Response:
        if request.match_info["guild_id"] != self.guild_id:
            return self._error(404, "Unknown Guild", 10004)
        return self._json(self._guild())

    async def _guild_channels(self, request: web.Request) -> web.Response:
        if request.match_info["guild_id"] != self.guild_id:
            return self._error(404, "Unknown Guild", 10004)
        return self._json([channel for channel in self._channels.values() if channel["type"] == 0])

    async def _get_channel(self, request: web.Request) -> web.Response:
        channel = self._channels.get(request.match_info["channel_id"])
        if channel is None:
            return self._error(404, "Unknown Channel", 10003)
        return self._json(channel)

    @staticmethod
    def _json_object(data: object) -> dict:
        if not isinstance(data, dict):
            raise TypeError("Expected a JSON object")
        return data

    async def _post_message(self, request: web.Request) -> web.Response:
        channel_id = request.match_info["channel_id"]
        if channel_id not in self._channels:
            return self._error(404, "Unknown Channel", 10003)
        uploads = []
        try:
            if request.content_type == "multipart/form-data":
                payload = {}
                reader = await request.multipart()
                async for part in reader:
                    if not isinstance(part, BodyPartReader):
                        return self._error(400, "Expected a flat multipart form")
                    filename = part.filename
                    if not filename and part.name == "payload_json":
                        payload = self._json_object(json.loads(await part.text()))
                    elif filename and (
                        part.name == "file" or (part.name and part.name.startswith("files[") and part.name.endswith("]"))
                    ):
                        _, params = parse_content_disposition(part.headers.get("Content-Disposition"))
                        if "filename" in params and "filename*" not in params:
                            filename = unquote(filename)
                        uploads.append((filename, bytes(await part.read()), part.headers.get("Content-Type")))
            else:
                payload = self._json_object(await request.json())
            content = payload.get("content")
            if content is None:
                content = ""
            if not isinstance(content, str):
                raise TypeError("content must be a string")
        except (TypeError, ValueError, KeyError) as exc:
            return self._error(400, str(exc))
        attachments = [self._store_file(channel_id, *upload) for upload in uploads]
        message = await self._record_message(channel_id, content, BOT_USER, self.guild_id, attachments)
        return self._json(message)

    def _store_file(self, channel_id: str, filename: str, data: bytes, content_type: str | None) -> dict:
        attachment_id = self._new_id()
        content_type = content_type or "application/octet-stream"
        self._files[channel_id, attachment_id, filename] = (data, content_type)
        url = f"{self.cdn_base_url}/{channel_id}/{attachment_id}/{quote(filename, safe='')}"
        return {"id": attachment_id, "filename": filename, "content_type": content_type,
                "size": len(data), "url": url, "proxy_url": url}

    async def _get_attachment(self, request: web.Request) -> web.Response:
        key = tuple(request.match_info[name] for name in ("channel_id", "attachment_id", "filename"))
        file = self._files.get(key)
        if file is None:
            return self._error(404, "Unknown Attachment")
        data, content_type = file
        return web.Response(body=data, headers={"Content-Type": content_type})

    def _channel_messages(self, channel_id: str | None) -> list[dict]:
        return [message for message in reversed(self._messages) if channel_id is None or message["channel_id"] == channel_id]

    async def _list_messages(self, request: web.Request) -> web.Response:
        channel_id = request.match_info["channel_id"]
        if channel_id not in self._channels:
            return self._error(404, "Unknown Channel", 10003)
        try:
            limit = int(request.query.get("limit", "50"))
            if limit < 0:
                raise ValueError
        except ValueError:
            return self._error(400, "Invalid limit")
        try:
            before = int(request.query["before"]) if "before" in request.query else None
            after = int(request.query["after"]) if "after" in request.query else None
        except ValueError:
            return self._error(400, "Invalid message cursor")
        messages = self._channel_messages(channel_id)
        if before is not None:
            messages = [message for message in messages if int(message["id"]) < before]
        if after is not None:
            messages = [message for message in messages if int(message["id"]) > after]
            # Use the nearest page to the cursor, still ordered newest-first.
            messages = messages[max(len(messages) - limit, 0):]
        return self._json(messages[:limit])

    def _find_message(self, channel_id: str, message_id: str) -> dict | None:
        return next((message for message in self._messages
                     if message["channel_id"] == channel_id and message["id"] == message_id), None)

    async def _get_message(self, request: web.Request) -> web.Response:
        message = self._find_message(request.match_info["channel_id"], request.match_info["message_id"])
        if message is None:
            return self._error(404, "Unknown Message", 10008)
        return self._json(message)

    async def _no_content(self, request: web.Request) -> web.Response:
        return web.Response(status=204)

    async def _interaction_callback(self, request: web.Request) -> web.Response:
        if request.query.get("with_response", "").lower() not in {"true", "1"}:
            return web.Response(status=204)
        try:
            if request.can_read_body:
                self._json_object(await request.json())
        except (TypeError, ValueError) as exc:
            return self._error(400, str(exc))
        return self._json({"interaction": {"id": request.match_info["interaction_id"], "type": 2}})

    async def _create_thread(self, request: web.Request) -> web.Response:
        channel_id = request.match_info["channel_id"]
        if channel_id not in self._channels:
            return self._error(404, "Unknown Channel", 10003)
        message_id = request.match_info.get("message_id")
        if message_id is not None and self._find_message(channel_id, message_id) is None:
            return self._error(404, "Unknown Message", 10008)
        try:
            payload = self._json_object(await request.json())
            name = payload["name"]
            if not isinstance(name, str) or not name:
                raise ValueError
        except (TypeError, KeyError, ValueError):
            return self._error(400, "Expected a thread name")
        thread = {
            "id": message_id or self._new_id(), "guild_id": self.guild_id, "parent_id": channel_id,
            "owner_id": BOT_USER["id"], "name": name, "type": 11, "message_count": 0, "member_count": 1,
            "thread_metadata": {"archived": False, "auto_archive_duration": payload.get("auto_archive_duration", 60),
                                "archive_timestamp": datetime.now(UTC).isoformat(), "locked": False},
        }
        async with self._gateway_lock:
            self._channels[thread["id"]] = thread
            await self._broadcast("THREAD_CREATE", {**thread, "newly_created": True})
        return self._json(thread, status=201)

    async def _close_sockets(self, app: web.Application) -> None:
        await asyncio.gather(*(ws.close(code=1001) for ws in tuple(self._sockets)))

    async def _gateway(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._sockets.add(ws)
        try:
            await ws.send_json({"op": 10, "d": {"heartbeat_interval": self.heartbeat_interval}})
            async for incoming in ws:
                if incoming.type != WSMsgType.TEXT:
                    continue
                try:
                    frame = self._json_object(incoming.json())
                except (TypeError, ValueError):
                    await ws.close(code=4002)
                    break
                if frame.get("op") == 1:
                    await ws.send_json({"op": 11, "d": None})
                elif frame.get("op") == 2:
                    data = frame.get("d")
                    if self.bot_token is not None and (
                        not isinstance(data, dict) or data.get("token") != self.bot_token
                    ):
                        await ws.close(code=4004)
                        break
                    async with self._gateway_lock:
                        await ws.send_json(self._event("READY", {
                            "v": 10, "user": BOT_USER, "session_id": self._new_id(),
                            "guilds": [{
                                **self._guild(),
                                "channels": [channel for channel in self._channels.values() if channel["type"] == 0],
                                "threads": [channel for channel in self._channels.values() if channel["type"] == 11],
                            }],
                            "resume_gateway_url": self.gateway_url,
                            "application": {"id": BOT_USER["id"], "flags": 0},
                        }))
                        self._identified.add(ws)
        finally:
            self._identified.discard(ws)
            self._sockets.discard(ws)
        return ws

    def _event(self, name: str, data: dict) -> dict:
        return {"op": 0, "t": name, "s": next(self._seq), "d": data}

    async def _broadcast(self, name: str, data: dict) -> None:
        frame = self._event(name, data)
        for ws in tuple(self._identified):
            try:
                await ws.send_json(frame)
            except ConnectionError:
                self._identified.discard(ws)

    async def _record_message(
        self, channel_id: str, content: str, author: dict, guild_id: str, attachments: list[dict],
    ) -> dict:
        async with self._gateway_lock:
            message = {
                "id": self._new_id(), "channel_id": channel_id, "guild_id": guild_id,
                "content": content, "author": author, "attachments": attachments, "type": 0,
                "timestamp": datetime.now(UTC).isoformat(), "edited_timestamp": None,
                "tts": False, "mention_everyone": False, "mentions": [], "mention_roles": [],
                "embeds": [], "pinned": False,
            }
            self._messages.append(message)
            await self._broadcast("MESSAGE_CREATE", message)
            return message

    async def inject_message(
        self, channel_id: str, content: str, *, author: dict | None = None,
        guild_id: str | None = None, attachments: list[dict] | None = None,
    ) -> dict:
        """Inject inbound text and optional Discord metadata or base64 file data."""
        if not isinstance(channel_id, str) or channel_id not in self._channels:
            raise ValueError("Unknown Channel")
        if not isinstance(content, str) or (author is not None and not isinstance(author, dict)):
            raise ValueError("Expected string content and optional author object")
        if guild_id is not None and not isinstance(guild_id, str):
            raise ValueError("guild_id must be a string")
        if attachments is not None and not isinstance(attachments, list):
            raise ValueError("attachments must be a list")
        prepared = []
        for item in attachments or []:
            attachment = self._json_object(item).copy()
            data = None
            if "data_base64" in attachment:
                filename = attachment.get("filename")
                content_type = attachment.get("content_type")
                if not isinstance(filename, str) or not filename or (
                    content_type is not None and not isinstance(content_type, str)
                ):
                    raise ValueError("Expected an attachment filename and optional content type")
                try:
                    data = base64.b64decode(attachment.pop("data_base64"), validate=True)
                except (TypeError, binascii.Error) as exc:
                    raise ValueError("Invalid base64 attachment data") from exc
            prepared.append((attachment, data))
        files = [
            metadata if data is None
            else {**metadata, **self._store_file(channel_id, metadata["filename"], data, metadata.get("content_type"))}
            for metadata, data in prepared
        ]
        return await self._record_message(channel_id, content, {**DEBUG_USER, **(author or {})},
                                          guild_id if guild_id is not None else self.guild_id, files)

    async def _debug_inject(self, request: web.Request) -> web.Response:
        try:
            payload = self._json_object(await request.json())
            message = await self.inject_message(
                payload["channel_id"], payload["content"], author=payload.get("author"),
                guild_id=payload.get("guild_id"), attachments=payload.get("attachments"),
            )
        except (TypeError, ValueError, KeyError) as exc:
            return self._error(400, str(exc))
        return self._json(message)

    async def _debug_messages(self, request: web.Request) -> web.Response:
        return self._json(self._channel_messages(request.query.get("channel_id")))

    async def _debug_requests(self, request: web.Request) -> web.Response:
        return self._json(self._requests)

    async def _debug_reset(self, request: web.Request) -> web.Response:
        async with self._gateway_lock:
            self._clear()
        return web.Response(status=204)


async def _run(args: argparse.Namespace) -> None:
    async with DebugDiscordMock(
        args.host, args.port, bot_token=args.token, guild_id=args.guild_id, channel_ids=args.channel_id,
    ) as mock:
        print(json.dumps({
            "base_url": mock.base_url, "api_base_url": mock.api_base_url, "gateway_url": mock.gateway_url,
        }), flush=True)
        await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--token")
    parser.add_argument("--guild-id", default=DEFAULT_GUILD_ID)
    parser.add_argument("--channel-id", action="append")
    try:
        asyncio.run(_run(parser.parse_args()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
