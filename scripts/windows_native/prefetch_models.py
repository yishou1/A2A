"""Online build helper: fetch Ollama models in an isolated temporary server.

Run using Windows Python (3.9+ suffices). Never attach to/stop a personal Ollama
server or overwrite its model directory. The resulting model store is portable.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ollama", type=Path, required=True)
    parser.add_argument("--models-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=11439)
    args = parser.parse_args()
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", args.port)) == 0:
            raise RuntimeError(f"Build-only port {args.port} is occupied; choose another port.")
    args.models_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(OLLAMA_HOST=f"127.0.0.1:{args.port}", OLLAMA_MODELS=str(args.models_dir.resolve()),
               CUDA_VISIBLE_DEVICES="-1", ROCR_VISIBLE_DEVICES="-1", OLLAMA_KEEP_ALIVE="0")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    log_path = args.models_dir.parent / "ollama-prefetch.log"
    with log_path.open("ab") as log:
        child = subprocess.Popen([str(args.ollama), "serve"], env=env,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        base = f"http://127.0.0.1:{args.port}"
        deadline = time.monotonic() + 120
        while True:
            if child.poll() is not None:
                raise RuntimeError(f"Build-only Ollama exited; see {log_path}")
            try:
                with opener.open(base + "/api/tags", timeout=2):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"Build-only Ollama did not start; see {log_path}")
                time.sleep(1)
        for model in ("qwen3:1.7b", "qwen3-embedding:0.6b"):
            print(f"[prefetch] {model}", flush=True)
            req = urllib.request.Request(base + "/api/pull",
                                         data=json.dumps({"model": model, "stream": True}).encode(),
                                         headers={"Content-Type": "application/json"})
            last = 0
            with opener.open(req, timeout=180) as response:
                for line in response:
                    item = json.loads(line)
                    if item.get("error"):
                        raise RuntimeError(item["error"])
                    if time.monotonic() - last > 15 or item.get("status") == "success":
                        print(json.dumps(item), flush=True)
                        last = time.monotonic()
        print(f"[OK] Isolated model store: {args.models_dir}", flush=True)
    finally:
        child.terminate()
        try:
            child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


if __name__ == "__main__":
    main()
