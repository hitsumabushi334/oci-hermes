"""Drive the Calendar profile end to end inside the demo container.

Real: Hermes at the pinned commit, the rendered profile config, plugin loading,
schema sanitizing, tool dispatch and the Calendar provider. Scripted: the model.
It answers on the OpenCodex port and fills arguments only from the schema that
Hermes sent. A tool that arrives without parameters gets guessed names, as a
real model would do.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path("/repo")
PREFIX = Path("/opt/hermes-secretary")
HERMES_HOME = Path("/var/lib/hermes")
START = (datetime.now(timezone(timedelta(hours=9))) + timedelta(days=14)).replace(
    hour=14, minute=0, second=0, microsecond=0
)
GUESSED_NAMES = {
    "summary": "title",
    "start_at": "start",
    "end_at": "end",
    "external_event_id": "event_id",
    "reference_id": "event_id",
}


class ScriptedModel:
    """Plays one fixed conversation and records what each tool call saw."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.listed_id: str | None = None
        self.created: dict = {}

    def _script(self) -> list[tuple[str, dict]]:
        reference = self.created.get("reference_id")
        return [
            ("calendar_list_events", {}),
            ("calendar_create_event", {
                "calendar_id": "primary",
                "summary": "【デモ】新年会",
                "start_at": START.isoformat(),
                "end_at": (START + timedelta(hours=1)).isoformat(),
                "timezone": "Asia/Tokyo",
            }),
            ("calendar_get_event", {
                "external_event_id": self.listed_id or self.created.get("external_event_id"),
            }),
            ("calendar_get_event", {"external_event_id": self.created.get("external_event_id")}),
            ("calendar_get_event", {"reference_id": reference}),
            ("calendar_update_event", {
                "reference_id": reference,
                "patch": {
                    "summary": "【デモ】新年会（変更後）",
                    "start_at": (START + timedelta(hours=1)).isoformat(),
                    "end_at": (START + timedelta(hours=2)).isoformat(),
                },
            }),
            ("calendar_get_event", {"reference_id": reference}),
            ("calendar_delete_event", {"reference_id": reference}),
        ]

    def respond(self, body: dict) -> dict:
        schemas = {tool.get("name"): tool.get("parameters") or {} for tool in body.get("tools") or []}
        if "calendar_list_events" not in schemas:
            return _message("ok")
        outputs = {
            item["call_id"]: item["output"]
            for item in body["input"]
            if isinstance(item, dict) and item.get("type") == "function_call_output"
        }
        for call in self.calls:
            if call["result"] is None and call["call_id"] in outputs:
                self._record(call, outputs[call["call_id"]])
        script = self._script()
        if len(self.calls) >= len(script):
            return _message("デモを終了しました。")
        name, wanted = script[len(self.calls)]
        known = schemas[name].get("properties") or {}
        arguments = {
            key if known else GUESSED_NAMES.get(key, key): value
            for key, value in wanted.items()
            if not known or key in known
        }
        call = {
            "call_id": f"call_{len(self.calls)}", "name": name,
            "schema": sorted(known), "arguments": arguments, "result": None,
        }
        self.calls.append(call)
        return {
            "type": "function_call", "id": f"fc_{call['call_id']}", "call_id": call["call_id"],
            "name": name, "arguments": json.dumps(arguments, ensure_ascii=False), "status": "completed",
        }

    def _record(self, call: dict, output: object) -> None:
        text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
        try:
            call["result"] = json.loads(text)
        except ValueError:
            call["result"] = {"error": text}
        if call["name"] == "calendar_list_events" and call["result"].get("items"):
            self.listed_id = call["result"]["items"][0]["external_event_id"]
        if call["name"] == "calendar_create_event" and call["result"].get("status") == "completed":
            self.created = call["result"]


def _message(text: str) -> dict:
    return {
        "type": "message", "id": "msg_demo", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def serve(model: ScriptedModel) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self._send("application/json", b'{"object": "list", "data": []}')

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            item = model.respond(body)
            response = {
                "id": "resp_demo", "object": "response", "created_at": 0, "status": "completed",
                "model": body.get("model"), "output": [item],
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            }
            events = [
                {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                {"type": "response.output_item.added", "output_index": 0, "item": item},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed", "response": response},
            ]
            if body.get("stream"):
                data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
                self._send("text/event-stream", data.encode())
            else:
                self._send("application/json", json.dumps(response).encode())

        def _send(self, content_type: str, data: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 10100), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def install() -> dict[str, str]:
    """Lay the checkout out the way deployment/oci/install.sh does."""
    for name in ("runtime", "config", "policy", "profiles", "services", "schemas", "router_layer"):
        shutil.copytree(REPO / name, PREFIX / name)
    for source in ("Calendar-agent", "Mail-agent"):
        for package in (REPO / "tools" / source).iterdir():
            if (package / "__init__.py").is_file():
                shutil.copytree(package, PREFIX / "lib" / package.name)
    shutil.copy(REPO / "versions.lock.yml", PREFIX)
    shutil.copytree(REPO / "plugins", HERMES_HOME / "plugins")
    shutil.copytree(
        REPO / "opencodex/provider-plugin/opencodex", HERMES_HOME / "plugins/model-providers/opencodex"
    )
    env = {
        **os.environ,
        "HERMES_HOME": str(HERMES_HOME),
        "PYTHONPATH": f"{PREFIX}:{PREFIX}/runtime:{PREFIX}/lib",
        "HERMES_OPENCODEX_KEY": "demo-placeholder",
        "HERMES_TIMEZONE": "Asia/Tokyo",
        "DISCORD_GUILD_ID": "1",
        "DISCORD_GENERAL_CHANNEL_ID": "2",
        "DISCORD_CALENDAR_CHANNEL_ID": "3",
        "CALENDAR_OWNER_ID": "demo-owner",
        "CALENDAR_REFERENCE_DB": "/var/lib/hermes-secretary/calendar/references.db",
    }
    if env["CALENDAR_PROVIDER"] == "fake":
        env["CALENDAR_FAKE_FIXTURE_PATH"] = str(REPO / "deployment/demo/calendar-fixture.json")
    subprocess.run(
        [sys.executable, "-m", "runtime.config", "--output", str(HERMES_HOME)],
        cwd=PREFIX, env=env, check=True,
    )
    return env


def main() -> int:
    env = install()
    model = ScriptedModel()
    serve(model)
    run = subprocess.run(
        ["hermes", "-p", "calendar", "chat", "-Q", "-q", "新年会の予定を登録して"],
        cwd=HERMES_HOME, env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    failed = len(model.calls) != len(model._script())
    for call in model.calls:
        result = call["result"] or {"error": "no result reached the model"}
        ok = result.get("status") == "completed"
        failed |= not ok
        print(f"{'PASS' if ok else 'FAIL'} {call['name']}")
        print(f"     schema seen by model: {call['schema'] or 'EMPTY'}")
        print(f"     arguments: {json.dumps(call['arguments'], ensure_ascii=False)}")
        print(f"     result: {result.get('error') or result.get('summary_ja')}")
        if call["name"] == "calendar_get_event" and result.get("items"):
            print(f"     event: {result['items'][0]['start_at']} {result['items'][0]['summary']}")
    if run.returncode or not model.calls:
        failed = True
        print(f"hermes exited {run.returncode}\n{run.stdout[-3000:]}\n{run.stderr[-3000:]}")
    print("DEMO FAILED" if failed else "DEMO PASSED")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
