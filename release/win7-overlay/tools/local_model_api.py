"""本机模型协议适配：将现有调用交给两个真实的 llama.cpp CPU 推理服务。"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from flask import Flask, Response, jsonify, request, stream_with_context
from waitress import serve


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / "config/local-models.json").read_text(encoding="utf-8"))
MODELS = {row["name"]: row for row in SETTINGS["models"]}
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024


def payload() -> dict:
    value = request.get_json(force=True)
    if not isinstance(value, dict):
        raise ValueError("request body must be a JSON object")
    return value


def model_for(body: dict, embedding: bool = False) -> dict:
    name = str(body.get("model") or ("qwen3-embedding:0.6b" if embedding else "qwen3:1.7b"))
    model = MODELS.get(name)
    if model is None or bool(model["embedding"]) != embedding:
        raise ValueError("model is not available for this endpoint: " + name)
    return model


def backend_request(model: dict, path: str, body: dict, streaming: bool = False):
    timeout = float(os.environ.get("A2A_LOCAL_MODEL_TIMEOUT_SECONDS", "660")) # 为基础 CPU 推理设置可配置的非流式等待预算。
    return requests.post(model["url"] + path, json=body, stream=streaming,
                         headers={"Accept-Encoding": "identity"}, timeout=(5, timeout)) # 连接阶段仍快速失败，读取阶段等待真实模型结果。


def models_ready() -> bool:
    for model in MODELS.values():
        response = requests.get(model["url"] + "/health", timeout=5)
        if response.status_code != 200 or response.json().get("status") != "ok":
            return False
    return True


def tag_rows() -> list[dict]:
    return [{"name": model["name"], "model": model["name"], "size": model["size"],
             "digest": model["sha256"], "details": {"format": "gguf"}}
            for model in MODELS.values()]


@app.errorhandler(ValueError)
def invalid_input(error):
    return jsonify({"error": str(error)}), 400


@app.errorhandler(requests.RequestException)
def upstream_failure(error):
    return jsonify({"error": "local model service unavailable: " + str(error)}), 503


@app.get("/")
def root():
    return "A2A local llama.cpp protocol adapter is running.\n"


@app.get("/api/version")
def version():
    return jsonify({"version": "0.1.0", "implementation": "a2a-win7-llama-bridge"})


@app.get("/api/tags")
@app.get("/api/ps")
def tags():
    if not models_ready():
        return jsonify({"error": "local model backends are loading"}), 503
    return jsonify({"models": tag_rows()})


@app.get("/v1/models")
def openai_models():
    return jsonify({"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"}
                                                for name in MODELS]})


@app.post("/api/show")
def show():
    body = payload()
    name = str(body.get("model") or body.get("name") or "")
    model = MODELS.get(name)
    if model is None:
        raise ValueError("unknown local model: " + name)
    response = requests.get(model["url"] + "/props", timeout=10)
    response.raise_for_status()
    return jsonify({"details": {"format": "gguf"}, "model_info": response.json(),
                    "capabilities": ["embedding"] if model["embedding"] else ["completion", "tools"]})


def configure_chat(body: dict, model: dict) -> dict:
    result = dict(body)
    result["model"] = model["name"]
    if result.get("reasoning_effort") == "none":
        result.pop("reasoning_effort")
    template_options = dict(result.get("chat_template_kwargs") or {})
    template_options.setdefault("enable_thinking", False)
    result["chat_template_kwargs"] = template_options
    return result


def relay_response(response, streaming: bool):
    if streaming:
        @stream_with_context
        def chunks():
            try:
                yield from response.iter_content(chunk_size=8192)
            finally:
                response.close()
        return Response(chunks(), status=response.status_code,
                        content_type=response.headers.get("Content-Type", "text/event-stream"))
    try:
        return Response(response.content, status=response.status_code,
                        content_type=response.headers.get("Content-Type", "application/json"))
    finally:
        response.close()


@app.post("/v1/chat/completions")
def openai_chat():
    body = payload()
    model = model_for(body)
    body = configure_chat(body, model)
    streaming = bool(body.get("stream", False))
    return relay_response(backend_request(model, "/v1/chat/completions", body, streaming), streaming)


@app.post("/v1/completions")
def openai_completion():
    body = payload()
    model = model_for(body)
    body["model"] = model["name"]
    streaming = bool(body.get("stream", False))
    return relay_response(backend_request(model, "/v1/completions", body, streaming), streaming)


@app.post("/v1/embeddings")
def openai_embedding():
    body = payload()
    model = model_for(body, embedding=True)
    body["model"] = model["name"]
    return relay_response(backend_request(model, "/v1/embeddings", body), False)


def local_embedding(body: dict):
    model = model_for(body, embedding=True)
    data = body.get("input", body.get("prompt", ""))
    started = time.perf_counter_ns()
    response = backend_request(model, "/v1/embeddings", {"model": model["name"], "input": data,
                                                        "encoding_format": "float"})
    response.raise_for_status()
    result = response.json()
    embeddings = [row["embedding"] for row in sorted(result["data"], key=lambda row: row["index"])]
    return model, embeddings, result.get("usage") or {}, time.perf_counter_ns() - started


@app.post("/api/embed")
def ollama_embed():
    model, embeddings, usage, elapsed = local_embedding(payload())
    return jsonify({"model": model["name"], "embeddings": embeddings,
                    "total_duration": elapsed, "prompt_eval_count": usage.get("prompt_tokens", 0)})


@app.post("/api/embeddings")
def ollama_embedding():
    _, embeddings, _, _ = local_embedding(payload())
    return jsonify({"embedding": embeddings[0] if embeddings else []})


def convert_options(body: dict, messages: list[dict]) -> dict:
    options = body.get("options") or {}
    result = {"messages": messages, "stream": bool(body.get("stream", True))}
    for source, target in [("temperature", "temperature"), ("top_p", "top_p"), ("top_k", "top_k"),
                           ("seed", "seed"), ("num_predict", "max_tokens"),
                           ("repeat_penalty", "repeat_penalty"), ("stop", "stop")]:
        if source in options:
            result[target] = options[source]
    if "tools" in body:
        result["tools"] = body["tools"]
    if body.get("format") == "json":
        result["response_format"] = {"type": "json_object"}
    elif isinstance(body.get("format"), dict):
        result["response_format"] = {"type": "json_schema", "json_schema": {"name": "response", "schema": body["format"]}}
    return result


def ollama_result(model: dict, message: dict, generated: bool, done: bool, **extra) -> dict:
    result = {"model": model["name"], "created_at": datetime.now(timezone.utc).isoformat(), "done": done, **extra}
    if generated:
        result["response"] = message.get("content") or ""
    else:
        result["message"] = {"role": "assistant", **message}
    return result


def ollama_chat_request(body: dict, generated: bool = False):
    model = model_for(body)
    messages = body.get("messages") or []
    if generated:
        messages = ([{"role": "system", "content": body["system"]}] if body.get("system") else [])
        messages.append({"role": "user", "content": str(body.get("prompt") or "")})
    converted = configure_chat(convert_options(body, messages), model)
    started = time.perf_counter_ns()
    streaming = converted["stream"]
    response = backend_request(model, "/v1/chat/completions", converted, streaming)
    if response.status_code != 200:
        return relay_response(response, False)
    if not streaming:
        try:
            result = response.json()
            choice = result["choices"][0]
            usage = result.get("usage") or {}
            return jsonify(ollama_result(model, choice["message"], generated, True,
                                         done_reason=choice.get("finish_reason", "stop"),
                                         total_duration=time.perf_counter_ns() - started,
                                         prompt_eval_count=usage.get("prompt_tokens", 0),
                                         eval_count=usage.get("completion_tokens", 0)))
        finally:
            response.close()

    @stream_with_context
    def chunks():
        completed = False
        try:
            for line in response.iter_lines():
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    completed = True
                    break
                event = json.loads(data)
                if event.get("error"):
                    yield json.dumps({"error": event["error"]}, ensure_ascii=False) + "\n"
                    return
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta:
                        yield json.dumps(ollama_result(model, delta, generated, False), ensure_ascii=False) + "\n"
            if not completed:
                yield json.dumps({"error": "local inference stream ended before completion"}) + "\n"
                return
            yield json.dumps(ollama_result(model, {}, generated, True,
                                           total_duration=time.perf_counter_ns() - started), ensure_ascii=False) + "\n"
        finally:
            response.close()
    return Response(chunks(), content_type="application/x-ndjson")


@app.post("/api/chat")
def ollama_chat():
    return ollama_chat_request(payload())


@app.post("/api/generate")
def ollama_generate():
    return ollama_chat_request(payload(), generated=True)


if __name__ == "__main__":
    serve(app, host="127.0.0.1", port=int(os.environ.get("A2A_MODEL_API_PORT", "11434")), threads=12)
