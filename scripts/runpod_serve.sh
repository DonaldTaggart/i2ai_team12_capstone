#!/usr/bin/env bash
# Serve one open model with vLLM on a RunPod pod, for eval_live_extended.py.
#   MODEL=Qwen/Qwen3-4B-Instruct-2507 bash runpod_serve.sh
#
# Pod: any PyTorch/CUDA template, HTTP port 8000 exposed, volume at /workspace.
# Set a RunPod secret for the endpoint token and pass it as an env var:
#   VLLM_API_KEY={{ RUNPOD_SECRET_vllm_key }}
# Weights are cached under /workspace/hf, so a pod restart does not re-download.
# Endpoint from Windows: https://<pod-id>-8000.proxy.runpod.net/v1
set -euo pipefail

MODEL=${MODEL:?set MODEL, e.g. Qwen/Qwen3-4B-Instruct-2507}
MAX_LEN=${MAX_LEN:-65536}      # the LLM-only arm resends long tool outputs
PORT=${PORT:-8000}
export HF_HOME=${HF_HOME:-/workspace/hf}
export HF_HUB_ENABLE_HF_TRANSFER=0
mkdir -p "$HF_HOME"

if [ -z "${VLLM_API_KEY:-}" ]; then
  echo "VLLM_API_KEY not set; the endpoint would be open to anyone with the URL" >&2
  exit 1
fi

if ! command -v vllm >/dev/null 2>&1; then
  pip install --quiet vllm
fi

nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || true
echo "[serve] $MODEL on :$PORT (max_model_len=$MAX_LEN)"

# hermes is the tool-call parser for Qwen instruct models.
exec vllm serve "$MODEL" \
  --host 0.0.0.0 --port "$PORT" \
  --api-key "$VLLM_API_KEY" \
  --enable-auto-tool-choice --tool-call-parser hermes \
  --max-model-len "$MAX_LEN" \
  --gpu-memory-utilization 0.92
