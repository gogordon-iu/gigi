#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
if [ -d "$SCRIPT_DIR/../../Resources/qwen3.5-0.8b-rk3588" ]; then
    BASE_DIR="$( cd "$SCRIPT_DIR/../.." && pwd )"
else
    BASE_DIR="${GIGI_BASE_DIR:-/home/orangepi/Code/gigi}"
fi

MODEL_DIR="$BASE_DIR/Resources/qwen3.5-0.8b-rk3588"
SERVER_DIR="$BASE_DIR/Setup/rkllm_vlm_server"
LIB_PATH="$SERVER_DIR/build/libgigi_vlm.so"

export LD_LIBRARY_PATH="$MODEL_DIR/lib:/usr/local/lib:${LD_LIBRARY_PATH:-}"

PYTHON_EXEC="python3"
if [ -x "$BASE_DIR/.venv/bin/python3" ]; then
    PYTHON_EXEC="$BASE_DIR/.venv/bin/python3"
elif [ -x "$BASE_DIR/venv/bin/python3" ]; then
    PYTHON_EXEC="$BASE_DIR/venv/bin/python3"
fi

# Keep max_context_len=2048 and max_new_tokens=256 to stay safely within 4 GB RAM.
exec "$PYTHON_EXEC" "$SERVER_DIR/vlm_flask_server.py" \
    --lib_path "$LIB_PATH" \
    --vision_model_path "$MODEL_DIR/qwen3.5-0.8b_vision_rk3588.rknn" \
    --rkllm_model_path "$MODEL_DIR/qwen3.5-0.8b_w8a8_rk3588.rkllm" \
    --host "${GIGI_LLM_HOST:-127.0.0.1}" \
    --port "${GIGI_LLM_PORT:-8080}" \
    --max_new_tokens "${GIGI_LLM_MAX_NEW_TOKENS:-256}" \
    --max_context_len "${GIGI_LLM_MAX_CONTEXT_LEN:-2048}"
