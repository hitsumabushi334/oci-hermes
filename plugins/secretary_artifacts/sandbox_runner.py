"""Trusted entrypoint passed to isolated Docker; not imported into the gateway."""

import base64
import ctypes
import json
import os
import selectors
import stat
import subprocess
import sys
import tempfile


def capture(proc, limit):
    buffers = [bytearray(), bytearray()]
    truncated = [False, False]
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ, 0)
        selector.register(proc.stderr, selectors.EVENT_READ, 1)
        while selector.get_map():
            for key, _ in selector.select():
                chunk = os.read(key.fd, 16384)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                index = key.data
                room = limit - len(buffers[index])
                buffers[index].extend(chunk[:room])
                truncated[index] |= len(chunk) > room
    return [
        "[TRUNCATED]" if clipped else data.decode("utf-8", errors="replace")
        for data, clipped in zip(buffers, truncated, strict=True)
    ]


def outputs(max_files, max_file, max_total):
    files = []
    total = 0
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open("/workspace/out", flags | os.O_DIRECTORY)
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if len(files) >= max_files:
                    raise ValueError("sandbox_output_limit")
                info = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("sandbox_output_invalid")
                with os.fdopen(os.open(entry.name, flags, dir_fd=directory), "rb") as stream:
                    before = os.fstat(stream.fileno())
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                        raise ValueError("sandbox_output_invalid")
                    if before.st_size > max_file or total + before.st_size > max_total:
                        raise ValueError("sandbox_output_limit")
                    data = stream.read(before.st_size + 1)
                    after = os.fstat(stream.fileno())
                    if (
                        len(data) != before.st_size or after.st_nlink != 1
                        or before.st_ctime_ns != after.st_ctime_ns
                    ):
                        raise ValueError("sandbox_output_invalid")
                total += len(data)
                files.append({"name": entry.name, "content_b64": base64.b64encode(data).decode("ascii")})
    finally:
        os.close(directory)
    return sorted(files, key=lambda item: item["name"])


def main():
    if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        raise RuntimeError("cannot protect runner descriptors")
    max_files, max_file, max_total, max_stream = map(int, sys.argv[1:])
    code = json.load(sys.stdin)["code"]
    with tempfile.TemporaryFile() as script:
        script.write(code.encode("utf-8"))
        script.seek(0)
        with subprocess.Popen(
            [sys.executable, "-I", "-"], stdin=script, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd="/workspace/out",
        ) as proc:
            stdout, stderr = capture(proc, max_stream)
            exit_code = proc.wait()
    result = {"exit_code": exit_code, "stdout": stdout, "stderr": stderr, "files": []}
    if not exit_code:
        try:
            result["files"] = outputs(max_files, max_file, max_total)
        except ValueError as exc:
            result["error"] = str(exc)
        except OSError:
            result["error"] = "sandbox_output_invalid"
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
