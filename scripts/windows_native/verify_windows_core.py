"""Isolated Windows AlgoLib/real-ONNX smoke check, without the demo/Python APIs."""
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
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18088)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Run this check with Windows Python.")
    if args.report_dir.exists():
        parser.error("Use a fresh report directory; existing reports are never removed.")
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", args.port)) == 0:
            raise RuntimeError(f"Test port {args.port} is already occupied.")
    args.report_dir.mkdir(parents=True)
    root = args.bundle.resolve()
    env = dict(os.environ, ALGOLIB_REGISTRY_PATH=str(args.report_dir / "registry.json"),
               ALGOLIB_EXECUTION_LOG_PATH=str(args.report_dir / "executions.jsonl"))
    key = ["intent_gaussian_naive_bayes_onnx", "1.0.0", "onnx"]
    cli = str(root / "runtime/algolib/algolib.exe")
    for command in (["register", str(root / "app/algorithmrepo/examples" / key[0] / key[1] / "algorithm_card.yaml")],
                    ["validate", *key], ["activate", *key]):
        result = subprocess.run([cli, *command], env=env, cwd=args.report_dir,
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    log = (args.report_dir / "server.log").open("wb")
    process = subprocess.Popen([str(root / "runtime/algolib/algolib_server.exe"), "--host", "127.0.0.1",
                                "--port", str(args.port), "--registry", env["ALGOLIB_REGISTRY_PATH"]],
                               cwd=args.report_dir, env=env, stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 60
        while True:
            if process.poll() is not None:
                raise RuntimeError(f"Server exited: {process.returncode}; see {args.report_dir / 'server.log'}")
            try:
                with opener.open(f"http://127.0.0.1:{args.port}/health", timeout=2):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeError("Isolated AlgoLib did not become ready.")
                time.sleep(0.25)
        body = {"algorithm_id": key[0], "version": key[1], "backend_type": key[2],
                "inputs": {"features": [[0.2, 0.3, 0.8, 0.1, 0.4]]}}
        req = urllib.request.Request(f"http://127.0.0.1:{args.port}/run", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with opener.open(req, timeout=30) as response:
            output = json.load(response)
        assert output["ok"] is True, output
        assert output["usage"]["session_backend"] == "onnxruntime", output
        assert output["outputs"]["predicted_class_indices"] == [0], output
        assert abs(sum(output["outputs"]["class_probabilities"][0]) - 1.0) < 1e-4, output
        report = {"ok": True, "platform": "Windows", "scope": "isolated native AlgoLib + real ONNX",
                  "request": body, "response": output}
        (args.report_dir / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()


if __name__ == "__main__":
    main()
