import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path


STORE = Path("/etc/credstore.encrypted/hermes-secretary")
ROOT_UID = 0
GATEWAY_DIRECTORY = Path("/run/hermes-secretary-credentials")
GATEWAY_KEYS = {
    "API_SERVER_KEY", "DISCORD_BOT_TOKEN", "GEMINI_API_KEY",
    "GOOGLE_CALENDAR_ID", "GOOGLE_SERVICE_ACCOUNT_JSON", "HERMES_OPENCODEX_KEY",
}
OPENCODEX_KEYS = {"OPENCODE_API_KEY"}
RESEARCH_KEYS = {"TAVILY_API_KEY", "PARALLEL_API_KEY"}
PROFILE_CREDENTIALS = {
    "calendar": "calendar.env",
    "researcher": "researcher.env",
}


def read_values(stream, keys, *, optional_keys=frozenset()):
    try:
        values = json.load(stream)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid credential JSON") from exc
    if not isinstance(values, dict) or not keys <= values.keys() <= keys | optional_keys:
        raise ValueError("Unexpected credential keys")
    if any(not isinstance(v, str) or not v.strip() or "\0" in v for v in values.values()):
        raise ValueError("Invalid credential value")
    if any("\n" in v or "\r" in v for k, v in values.items() if k != "GOOGLE_SERVICE_ACCOUNT_JSON"):
        raise ValueError("Invalid newline in credential")
    return values


def dotenv(values):
    return "".join(
        "{}='{}'\n".format(key, value.replace("\\", "\\\\").replace("'", "\\'"))
        for key, value in sorted(values.items())
    )


def pack(values):
    research = RESEARCH_KEYS & values.keys()
    if not research:
        raise ValueError("Provide TAVILY_API_KEY or PARALLEL_API_KEY")
    try:
        google = json.loads(values["GOOGLE_SERVICE_ACCOUNT_JSON"])
    except ValueError as exc:
        raise ValueError("Invalid Google service account JSON") from exc
    if not isinstance(google, dict) or google.get("type") != "service_account":
        raise ValueError("Expected a Google service account")
    values = {
        **values,
        "GOOGLE_SERVICE_ACCOUNT_JSON": json.dumps(google, separators=(",", ":")),
        "API_SERVER_KEY": secrets.token_urlsafe(32),
        "HERMES_OPENCODEX_KEY": secrets.token_urlsafe(32),
    }
    profile = {"HERMES_OPENCODEX_KEY": values["HERMES_OPENCODEX_KEY"]}
    return {
        "gateway.json": json.dumps({key: values[key] for key in sorted(GATEWAY_KEYS)}),
        "opencodex.json": json.dumps({key: values[key] for key in sorted(OPENCODEX_KEYS)}),
        "profile.env": dotenv(profile),
        "calendar.env": dotenv({
            **profile,
            "GOOGLE_CALENDAR_ID": values["GOOGLE_CALENDAR_ID"],
            "GOOGLE_SERVICE_ACCOUNT_JSON": values["GOOGLE_SERVICE_ACCOUNT_JSON"],
        }),
        "researcher.env": dotenv({**profile, **{key: values[key] for key in research}}),
    }


def encrypt(stream):
    required = GATEWAY_KEYS - {"API_SERVER_KEY", "HERMES_OPENCODEX_KEY"} | OPENCODEX_KEYS
    bundles = pack(read_values(stream, required, optional_keys=RESEARCH_KEYS))
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STORE.is_symlink() or STORE.stat().st_uid != ROOT_UID or STORE.stat().st_mode & 0o077:
        raise ValueError("Credential store must be root-owned and private")
    with tempfile.TemporaryDirectory(dir=STORE) as staging:
        for name, payload in bundles.items():
            output = Path(staging) / name
            subprocess.run(
                ["systemd-creds", "encrypt", "--with-key=host", f"--name={name}", "-", str(output)],
                input=payload,
                text=True,
                check=True,
            )
            output.chmod(0o600)
        for name in bundles:
            (Path(staging) / name).replace(STORE / name)


def link_profiles(home, directory=GATEWAY_DIRECTORY):
    links = [
        (config.parent / ".env", directory / PROFILE_CREDENTIALS.get(config.parent.name, "profile.env"))
        for config in sorted((home / "profiles").glob("*/config.yaml"))
    ]
    for path, target in links:
        if path.is_symlink():
            if path.readlink() != target:
                raise ValueError(f"Refusing to replace an unmanaged profile link: {path.parent.name}")
        elif path.exists() and (not path.is_file() or path.stat().st_size):
            raise ValueError(f"Refusing to replace existing profile credentials: {path.parent.name}")
    for path, target in links:
        if not path.is_symlink():
            path.unlink(missing_ok=True)
            path.symlink_to(target)


def materialize(directory, runtime, names):
    for name in names:
        with tempfile.NamedTemporaryFile(dir=runtime, delete=False) as output:
            temp = Path(output.name)
            try:
                output.write((directory / name).read_bytes())
                output.close()
                temp.replace(runtime / name)
            finally:
                temp.unlink(missing_ok=True)


def execute(purpose, command):
    if purpose == "preflight":
        values = read_values(sys.stdin, GATEWAY_KEYS)
    else:
        directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
        name = "opencodex.json" if purpose == "opencodex" else "gateway.json"
        keys = OPENCODEX_KEYS if purpose == "opencodex" else GATEWAY_KEYS
        if purpose in {"gateway", "opencodex"}:
            runtime = Path(os.environ["RUNTIME_DIRECTORY"])
            names = (name, "profile.env", *PROFILE_CREDENTIALS.values()) if purpose == "gateway" else (name,)
            materialize(directory, runtime, names)
            directory = runtime
            if purpose == "gateway":
                link_profiles(Path(os.environ["HERMES_HOME"]), runtime)
        with (directory / name).open(encoding="utf-8") as stream:
            values = read_values(stream, keys)
        if purpose == "registry":
            values.pop("HERMES_OPENCODEX_KEY")
    os.execvpe(command[0], command, {**os.environ, **values})


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("encrypt")
    sub.add_parser("link").add_argument("home", type=Path)
    for action in ("gateway", "opencodex", "registry", "preflight"):
        sub.add_parser(action).add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        if args.action == "encrypt":
            encrypt(sys.stdin)
        elif args.action == "link":
            link_profiles(args.home)
        elif args.command:
            execute(args.action, args.command)
        else:
            parser.error("missing command")
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"OCI credential setup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
