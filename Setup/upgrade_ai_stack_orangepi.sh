#!/usr/bin/env bash
# ==============================================================================
# Gigi Robot Platform - Orange Pi 5 Pro AI Stack Upgrade (English-Only, VLM)
# Installs:
#   - TTS: KittenTTS (kitten-tts-nano-0.8-int8, offline ONNX, no PyTorch)
#   - STT: Moonshine v2 (English Small Streaming, offline ONNX)
#   - Unified LLM+VLM: Qwen3.5-0.8B (RK3588 W8A8 RKLLM v1.3.0 + FP16 RKNN)
#   - Power-safe dynamic CPU frequency scaling (schedutil/ondemand)
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
BASE_DIR="$( dirname "$SCRIPT_DIR" )"
MODEL_DIR="$BASE_DIR/Resources/qwen3.5-0.8b-rk3588"
SERVER_DIR="$BASE_DIR/Setup/rkllm_vlm_server"

echo "============================================================"
echo "  Gigi AI Stack Upgrade (KittenTTS + Moonshine v2 + Qwen3.5)"
echo "============================================================"
echo "Base dir: $BASE_DIR"

# 1. Check RKNPU kernel driver version
echo "[1/6] Checking RKNPU kernel driver version..."
RKNPU_VER="unknown"
if [ -r /sys/kernel/debug/rknpu/version ]; then
    RKNPU_VER="$(cat /sys/kernel/debug/rknpu/version 2>/dev/null || echo unknown)"
elif command -v dmesg >/dev/null 2>&1; then
    RKNPU_VER="$(dmesg 2>/dev/null | grep -i 'Initialized rknpu' | tail -n 1 || echo unknown)"
fi
echo "    Detected RKNPU driver: $RKNPU_VER"
if ! echo "$RKNPU_VER" | grep -Eq '0\.9\.(8|9)|1\.[0-9]'; then
    echo "    [WARNING] Qwen3.5-0.8B with RKLLM v1.3.0 recommends RKNPU kernel driver >= 0.9.8."
    echo "              If RKLLM initialization fails, update the Rockchip kernel/rknpu driver first."
fi

# 2. Verify staged offline models exist
echo "[2/6] Verifying staged offline models..."
REQUIRED_FILES=(
    "$BASE_DIR/Resources/kittentts/kitten-tts-nano-0.8-int8/config.json"
    "$BASE_DIR/Resources/kittentts/kitten-tts-nano-0.8-int8/kitten_tts_nano_v0_8.onnx"
    "$BASE_DIR/Resources/kittentts/kitten-tts-nano-0.8-int8/voices.npz"
    "$BASE_DIR/Resources/moonshine/en-small-streaming/encoder.ort"
    "$BASE_DIR/Resources/moonshine/en-small-streaming/decoder_kv.ort"
    "$MODEL_DIR/qwen3.5-0.8b_w8a8_rk3588.rkllm"
    "$MODEL_DIR/qwen3.5-0.8b_vision_rk3588.rknn"
    "$MODEL_DIR/lib/librkllmrt.so"
    "$MODEL_DIR/lib/librknnrt.so"
)
for f in "${REQUIRED_FILES[@]}"; do
    if [ ! -s "$f" ]; then
        echo "[ERROR] Missing required staged artifact: $f"
        exit 1
    fi
done
echo "    All staged models and libraries verified!"

# 3. Install lightweight Python dependencies into robot venv (NO PyTorch bloat)
echo "[3/6] Installing Python packages (moonshine-voice, onnxruntime, espeakng-loader, phonemizer)..."
VENV_DIR="$BASE_DIR/.venv"
if [ ! -d "$VENV_DIR" ] && [ -d "$BASE_DIR/venv" ]; then
    VENV_DIR="$BASE_DIR/venv"
fi
PIP_BIN="$VENV_DIR/bin/pip"
PY_BIN="$VENV_DIR/bin/python3"

"$PIP_BIN" install --upgrade moonshine-voice onnxruntime espeakng-loader "phonemizer>=3.3.0" soundfile huggingface-hub
KITTEN_WHL="$BASE_DIR/Resources/kittentts/wheels/kittentts-0.8.1-py3-none-any.whl"
if [ -f "$KITTEN_WHL" ]; then
    "$PIP_BIN" install --no-deps --force-reinstall "$KITTEN_WHL"
fi

# 4. Install RKLLM v1.3.0 / RKNN runtime libraries & build libgigi_vlm.so
echo "[4/6] Building libgigi_vlm.so for RK3588..."
if ! command -v cmake >/dev/null 2>&1 || ! pkg-config --exists opencv4 2>/dev/null; then
    echo "    Installing build dependencies (cmake, g++, pkg-config, libopencv-dev)..."
    sudo apt-get update -y
    sudo apt-get install -y cmake g++ pkg-config libopencv-dev
fi

sudo mkdir -p /usr/local/lib/gigi_rkllm_backup
[ -f /usr/local/lib/librkllmrt.so ] && sudo cp -f /usr/local/lib/librkllmrt.so /usr/local/lib/gigi_rkllm_backup/ || true
[ -f /usr/local/lib/librknnrt.so ] && sudo cp -f /usr/local/lib/librknnrt.so /usr/local/lib/gigi_rkllm_backup/ || true
sudo cp -f "$MODEL_DIR/lib/librkllmrt.so" /usr/local/lib/librkllmrt.so
sudo cp -f "$MODEL_DIR/lib/librknnrt.so" /usr/local/lib/librknnrt.so
sudo ldconfig

mkdir -p "$SERVER_DIR/build"
cmake -S "$SERVER_DIR" -B "$SERVER_DIR/build" \
    -DMODEL_STAGE_DIR="$MODEL_DIR" \
    -DRK_LIB_PATH="$MODEL_DIR/lib" \
    -DRK_INC_PATH="$MODEL_DIR/include"
cmake --build "$SERVER_DIR/build" -j4

chmod +x "$SERVER_DIR/llm_server.sh" "$SERVER_DIR/vlm_flask_server.py"
cp -f "$SERVER_DIR/llm_server.sh" "$BASE_DIR/llm_server.sh"
chmod +x "$BASE_DIR/llm_server.sh"

# 5. Restart Gigi Bluetooth & VLM server service
echo "[5/6] Restarting gigi-bluetooth.service..."
sudo pkill -f "vlm_flask_server.py" 2>/dev/null || true
sudo pkill -f "flask_server.py" 2>/dev/null || true
sudo systemctl restart gigi-bluetooth.service || true

echo "    Waiting for VLM server health check on http://127.0.0.1:8080/health..."
for i in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:8080/health >/dev/null 2>&1; then
        echo "    -> VLM server healthy: $(curl -fsS http://127.0.0.1:8080/health)"
        break
    fi
    sleep 1
done

# 6. Local offline Python smoke test on robot (KittenTTS -> Moonshine v2)
echo "[6/6] Running KittenTTS -> Moonshine v2 smoke test on Orange Pi..."
PYTHONPATH="$BASE_DIR/src" "$PY_BIN" - << 'PYEOF'
import numpy as np
from scipy import signal
from gigi.expression.speech import KittenTTSWrapper
from gigi.perception.hearing import MoonshineTranscriber

tts = KittenTTSWrapper()
wav24 = tts.synthesize("Hello Gigi, I am ready to play!", voice="Bella")
assert wav24.size > 1000, "KittenTTS generated empty audio"
wav16 = signal.resample_poly(wav24, 2, 3).astype(np.float32)

stt = MoonshineTranscriber()
try:
    text = stt.transcribe(wav16)
finally:
    stt.close()

print(f"[Smoke Test] TTS dur={len(wav24)/24000:.2f}s | STT='{text}'")
assert text, "Moonshine returned empty transcript"
PYEOF

echo "============================================================"
echo "  SUCCESS: Gigi AI stack upgraded!"
echo "============================================================"
