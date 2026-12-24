#!/usr/bin/env python3
"""OpenAI-compatible unified LLM + VLM HTTP server for Gigi on RK3588.

Loads ``libgigi_vlm.so`` (Qwen3.5-0.8B W8A8 RKLLM + FP16 RKNN vision encoder)
via ctypes and serves:
  - GET  /health
  - POST /rkllm_chat
  - POST /v1/chat/completions
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import threading
import time
from typing import Any

from flask import Flask, Response, jsonify, request

DEFAULT_OUTPUT_BUF_BYTES = 16384


def strip_thinking(text: str) -> str:
    """Strip any stray <think>...</think> blocks before returning text."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<think>.*$", "", text, flags=re.DOTALL | re.IGNORECASE)
    return text.strip()


def extract_prompt_and_image(
    messages: list[dict[str, Any]],
) -> tuple[str, str, bytes | None]:
    """Flatten OpenAI-style chat messages into (system_prompt, user_prompt, image_bytes)."""
    system_parts: list[str] = []
    history_lines: list[str] = []
    image_bytes: bytes | None = None

    for msg in messages:
        role = str(msg.get("role", "user")).strip().lower()
        content = msg.get("content", "")

        text_parts: list[str] = []
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "text":
                    text_parts.append(str(part.get("text", "")))
                elif ptype == "image_url" and image_bytes is None:
                    img_obj = part.get("image_url", {})
                    url = img_obj.get("url", "") if isinstance(img_obj, dict) else str(img_obj)
                    if url.startswith("data:") and "," in url:
                        _, b64_data = url.split(",", 1)
                        image_bytes = base64.b64decode(b64_data)

        joined_text = "\n".join(t for t in text_parts if t).strip()
        if not joined_text:
            continue

        if role == "system":
            system_parts.append(joined_text)
        elif len(messages) == 1 or (role == "user" and msg is messages[-1]):
            history_lines.append(joined_text)
        else:
            label = "Assistant" if role == "assistant" else "User"
            history_lines.append(f"{label}: {joined_text}")

    system_prompt = "\n".join(system_parts).strip()
    if not system_prompt:
        system_prompt = "You are Gigi, a friendly English-speaking social robot."

    user_prompt = "\n".join(history_lines).strip()
    return system_prompt, user_prompt, image_bytes


class VLMBridge:
    """Thread-safe ctypes wrapper around ``libgigi_vlm.so``."""

    def __init__(
        self,
        lib_path: str,
        vision_rknn_path: str,
        llm_rkllm_path: str,
        max_new_tokens: int = 256,
        max_context_len: int = 2048,
    ) -> None:
        self._lock = threading.Lock()
        self.lib = ctypes.CDLL(lib_path)

        self.lib.gigi_vlm_init.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
        ]
        self.lib.gigi_vlm_init.restype = ctypes.c_int

        self.lib.gigi_vlm_infer_text.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        self.lib.gigi_vlm_infer_text.restype = ctypes.c_int

        self.lib.gigi_vlm_infer_image.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        self.lib.gigi_vlm_infer_image.restype = ctypes.c_int

        self.lib.gigi_vlm_destroy.argtypes = []
        self.lib.gigi_vlm_destroy.restype = None

        rc = self.lib.gigi_vlm_init(
            vision_rknn_path.encode("utf-8"),
            llm_rkllm_path.encode("utf-8"),
            int(max_new_tokens),
            int(max_context_len),
        )
        if rc != 0:
            raise RuntimeError(f"gigi_vlm_init failed with code {rc}")

    def infer(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes | None = None,
    ) -> str:
        out_buf = ctypes.create_string_buffer(DEFAULT_OUTPUT_BUF_BYTES)
        with self._lock:
            if image_bytes is not None:
                rc = self.lib.gigi_vlm_infer_image(
                    system_prompt.encode("utf-8"),
                    user_prompt.encode("utf-8"),
                    image_bytes,
                    len(image_bytes),
                    out_buf,
                    DEFAULT_OUTPUT_BUF_BYTES,
                )
            else:
                rc = self.lib.gigi_vlm_infer_text(
                    system_prompt.encode("utf-8"),
                    user_prompt.encode("utf-8"),
                    out_buf,
                    DEFAULT_OUTPUT_BUF_BYTES,
                )
        if rc != 0:
            raise RuntimeError(f"gigi_vlm inference failed with code {rc}")
        return strip_thinking(out_buf.value.decode("utf-8", errors="replace"))

    def close(self) -> None:
        with self._lock:
            self.lib.gigi_vlm_destroy()


def create_app(bridge: Any, model_name: str = "qwen3.5-0.8b") -> Flask:
    """Create the Flask app exposing OpenAI-compatible text + vision endpoints."""
    app = Flask(__name__)

    @app.route("/health", methods=["GET"])
    def health() -> Any:
        return jsonify({
            "status": "ok",
            "model": model_name,
            "multimodal": True,
            "backend": "rkllm-1.3.0+rknn",
        })

    @app.route("/rkllm_chat", methods=["POST"])
    @app.route("/v1/chat/completions", methods=["POST"])
    def chat_completions() -> Any:
        payload = request.get_json(silent=True) or {}
        messages = payload.get("messages") or []
        if not isinstance(messages, list) or not messages:
            return jsonify({"error": "Missing or empty 'messages' list."}), 400

        stream = bool(payload.get("stream", False))
        system_prompt, user_prompt, image_bytes = extract_prompt_and_image(messages)
        if not user_prompt and image_bytes is None:
            return jsonify({"error": "No prompt text or image provided."}), 400

        try:
            text = bridge.infer(system_prompt, user_prompt or "Describe this image.", image_bytes)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

        created = int(time.time())
        if stream:
            def _sse() -> Any:
                chunk = {
                    "id": f"chatcmpl-{created}",
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model_name,
                    "choices": [{
                        "index": 0,
                        "delta": {"role": "assistant", "content": text},
                        "finish_reason": "stop",
                    }],
                }
                yield f"data: {json.dumps(chunk)}\n\n"
                yield "data: [DONE]\n\n"

            return Response(_sse(), mimetype="text/event-stream")

        return jsonify({
            "id": f"chatcmpl-{created}",
            "object": "chat.completion",
            "created": created,
            "model": model_name,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }],
        })

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Gigi RK3588 Qwen3.5-0.8B VLM/LLM Server")
    parser.add_argument("--lib_path", required=True, help="Path to libgigi_vlm.so")
    parser.add_argument("--vision_model_path", required=True, help="Path to vision .rknn model")
    parser.add_argument("--rkllm_model_path", required=True, help="Path to LLM .rkllm model")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--max_new_tokens", type=int, default=256)
    parser.add_argument("--max_context_len", type=int, default=2048)
    args = parser.parse_args()

    bridge = VLMBridge(
        lib_path=args.lib_path,
        vision_rknn_path=args.vision_model_path,
        llm_rkllm_path=args.rkllm_model_path,
        max_new_tokens=args.max_new_tokens,
        max_context_len=args.max_context_len,
    )
    app = create_app(bridge, model_name=os.environ.get("GIGI_LLM_MODEL", "qwen3.5-0.8b"))
    try:
        app.run(host=args.host, port=args.port, threaded=False)
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
