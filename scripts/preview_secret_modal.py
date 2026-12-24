"""Render the real `/secret` modal payloads as a Discord-style HTML preview.

Usage: uv run --python 3.13 python scripts/preview_secret_modal.py out.html
The page is built from `SecretValueModal.to_dict()`, so it shows what Discord receives.
"""

from __future__ import annotations

import asyncio
import html
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime.secret_discord import build_secret_command
from runtime.secret_inbox import SecretService, load_secret_policy

_USER = "1"
_POLICY = {"schema_version": 2, "allowed_user_ids": [_USER], "profiles": ["researcher", "general"]}
_EXISTING = [("researcher", "X_BEARER_TOKEN"), ("researcher", "REDDIT_TOKEN"), ("general", "NOTION_TOKEN")]
_CASES = [
    ("set", {}, "Profile を選び、名前と値を入力", "researcher の MY_API_KEY を登録しました。"),
    ("update", {}, "登録済みから選び、新しい値を入力", "researcher の X_BEARER_TOKEN を更新しました。"),
    ("unset", {}, "登録済みから選んで削除", "researcher の REDDIT_TOKEN を削除しました。"),
    (
        "update",
        {"profile": "researcher", "name": "X_BEARER_TOKEN"},
        "名前をコマンドで指定（値だけ入力）",
        "researcher の X_BEARER_TOKEN を更新しました。",
    ),
]


class _Response:
    modal = None

    async def send_modal(self, modal) -> None:
        self.modal = modal

    async def send_message(self, content, *, ephemeral=False) -> None:
        raise RuntimeError(content)


class _Interaction:
    def __init__(self) -> None:
        self.user = type("User", (), {"id": int(_USER)})()
        self.response = _Response()

_CSS = """
body{margin:0}
.stage{background:#313338;border-radius:8px;padding:24px;font-family:"gg sans","Noto Sans JP",system-ui,sans-serif;color:#dbdee1}
h1{font-size:18px;color:#f2f3f5;margin:0 0 4px}
p.note{margin:0 0 24px;color:#b5bac1;font-size:13px}
.row{display:flex;gap:24px;flex-wrap:wrap;align-items:flex-start}
.case{flex:1 1 300px;min-width:0}
.cmd{font-family:Consolas,monospace;font-size:13px;background:#1e1f22;border-radius:4px;padding:8px 10px;margin-bottom:6px;color:#f2f3f5}
.cap{font-size:12px;color:#b5bac1;margin-bottom:12px}
.modal{background:#313338;border:1px solid #1e1f22;border-radius:8px;box-shadow:0 8px 24px rgba(0,0,0,.5);overflow:hidden}
.head{display:flex;align-items:center;gap:10px;padding:16px 16px 8px}
.avatar{width:24px;height:24px;border-radius:50%;background:#5865f2}
.title{font-size:20px;font-weight:600;color:#f2f3f5}
.body{padding:8px 16px 16px}
label{display:block;font-size:12px;font-weight:700;text-transform:uppercase;color:#b5bac1;margin:12px 0 8px}
label .req{color:#f23f43;margin-left:2px}
.input,.select{background:#1e1f22;border-radius:4px;height:40px;display:flex;align-items:center;padding:0 10px;color:#87898c;font-size:15px}
.select{justify-content:space-between}
.chev{color:#b5bac1}
.text{font-size:14px;color:#dbdee1;margin:8px 0 4px}
code{font-family:Consolas,monospace;background:#1e1f22;border-radius:3px;padding:1px 4px;font-size:13px}
.list{font-size:14px}.list li{margin:2px 0 2px 18px}.list b{color:#f2f3f5}
.reply.list{margin-top:0}
.options{background:#2b2d31;border:1px solid #1e1f22;border-radius:4px;margin-top:4px}
.opt{padding:8px 10px;font-size:14px;color:#dbdee1}
.opt+.opt{border-top:1px solid #1e1f22}
.foot{background:#2b2d31;padding:16px;display:flex;justify-content:flex-end;gap:12px}
.btn{border-radius:3px;padding:8px 16px;font-size:14px}
.cancel{color:#f2f3f5}
.submit{background:#5865f2;color:#fff}
.reply{margin-top:12px;font-size:13px;background:#2b2d31;border-left:3px solid #5865f2;border-radius:4px;padding:8px 10px}
.reply small{display:block;color:#949ba4;font-size:11px;margin-top:4px}
"""


def _component(component: dict) -> str:
    label = html.escape(component["label"])
    inner = component["component"]
    req = '<span class="req">*</span>' if inner.get("required") else ""
    placeholder = html.escape(inner.get("placeholder") or "")
    if inner["type"] == 3:
        options = "".join(f'<div class="opt">{html.escape(o["label"])}</div>' for o in inner["options"])
        field = f'<div class="select">{placeholder}<span class="chev">⌄</span></div><div class="options">{options}</div>'
    else:
        field = f'<div class="input">{placeholder}</div>'
    return f"<label>{label}{req}</label>{field}"


def _markdown(text: str) -> str:
    """The two Discord Markdown forms /secret sends: **bold** and `code`, plus "- " bullets."""
    out = []
    for line in html.escape(text).split("\n"):
        line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        line = re.sub(r"`(.+?)`", r"<code>\1</code>", line)
        out.append(f"<li>{line[2:]}</li>" if line.startswith("- ") else f"<div>{line}</div>")
    return "".join(out)


def _modal(payload: dict) -> str:
    body = "".join(
        f'<div class="text">{_markdown(c["content"])}</div>' if c["type"] == 10 else _component(c)
        for c in payload["components"]
    )
    return (
        '<div class="modal"><div class="head"><div class="avatar"></div>'
        f'<div class="title">{html.escape(payload["title"])}</div></div>'
        f'<div class="body">{body}</div>'
        '<div class="foot"><span class="btn cancel">キャンセル</span><span class="btn submit">送信</span></div></div>'
    )


async def _render(home: Path) -> str:
    for profile, name in _EXISTING:
        env = (home if profile == "general" else home / "profiles" / profile) / ".env"
        env.parent.mkdir(parents=True, exist_ok=True)
        with env.open("a", encoding="utf-8") as handle:
            handle.write(f"{name}=example\n")
    service = SecretService(load_secret_policy(_POLICY), home)
    command = build_secret_command(service)
    cases = []
    for action, args, caption, reply in _CASES:
        interaction = _Interaction()
        await command.callback(interaction, action=action, **args)
        payload = interaction.response.modal.to_dict()
        typed = " ".join([f"action:{action}", *(f"{k}:{v}" for k, v in args.items())])
        cases.append(
            f'<div class="case"><div class="cmd">/secret {html.escape(typed)}</div><div class="cap">{caption}</div>'
            f"{_modal(payload)}"
            f'<div class="reply">{html.escape(reply)}<small>これはあなただけに表示されています</small></div></div>'
        )
    listing = "".join(f'<div class="reply list">{_markdown(chunk)}</div>' for chunk in service.list(_USER))
    cases.append(
        '<div class="case"><div class="cmd">/secret action:list</div><div class="cap">登録済みの名前をリストで送る（値は出さない）</div>'
        f'{listing}<div class="reply"><small>これはあなただけに表示されています</small></div></div>'
    )
    return (
        f'<!doctype html><html lang="ja"><meta charset="utf-8"><title>/secret 入力欄</title><style>{_CSS}</style>'
        '<div class="stage"><h1>/secret の入力欄（Discord 上の見た目のイメージ）</h1>'
        '<p class="note">実際の /secret コマンドが開くモーダルの payload（to_dict）から描画。登録済みは例。選択肢は開いた状態で表示。</p>'
        f'<div class="row">{"".join(cases)}</div></div></html>'
    )


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "secret-modal-preview.html")
    with tempfile.TemporaryDirectory() as home:
        out.write_text(asyncio.run(_render(Path(home))), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
