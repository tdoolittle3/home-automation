#!/bin/bash
# Dory 2.0 4B at one loop count, on its own port so the live llama-swap config
# is untouched and the resident model stays loaded (Dory fits beside it).
#   run_dory.sh <loops 1-4> <fit|full|serve> [ctx] [per_loop|last_loop]
# fit = load, report VRAM, time prefill/decode at ~3.6k and ~15k tokens (Hermes
# sends ~15k). full = both quality suites. Runs in the foreground; the server
# is stopped on exit. serve = just stay up (for a Hermes run) until killed.
# EXTRA="..." adds server flags (e.g. -ngl 48 -ub 256).
K=$1; MODE=$2; CTX=${3:-32768}; KV=${4:-per_loop}; PORT=9931
cd ~/bench && mkdir -p dory || exit 1
export LLAMA_BASE=http://127.0.0.1:$PORT LLAMA_API_KEY=local
curl -s -m 2 $LLAMA_BASE/health >/dev/null && { echo "port $PORT is in use"; exit 1; }
# vlm-8b (captioner) fills whatever VRAM is free; a request to the resident big
# model makes llama-swap unload it, which leaves room for Dory.
RKEY=$(sudo -n grep ^LLAMA_API_KEY= /etc/llama/llama.env | cut -d= -f2- | tr -d '"')
curl -s -m 200 -o /dev/null http://127.0.0.1:9292/v1/chat/completions -H "Authorization: Bearer $RKEY" \
  -d '{"model":"qwen4-35b","max_tokens":1,"messages":[{"role":"user","content":"hi"}]}'
# SOLO=1: also unload the resident model (Dory needs ~4.5 GB for the 64k context
# Hermes insists on). Live chats fail until this script ends; the next request reloads it.
[ -n "$SOLO" ] && curl -s -m 60 -o /dev/null -w "unload qwen4: HTTP %{http_code}\n" -X POST http://127.0.0.1:9292/api/models/unload/qwen4-35b -H "Authorization: Bearer $RKEY"
CUDA_VISIBLE_DEVICES=0 /opt/llama.cpp-dory/build-cuda/bin/llama-server --port $PORT --host 127.0.0.1 \
  -m /opt/models/Nemotron-Labs-Dory2.0-4B-Q6_K.gguf --alias dory-k$K -ngl 99 -t 4 -c $CTX -np 1 \
  -ctk q8_0 -ctv q8_0 -fa on $EXTRA --jinja --reasoning on --no-context-shift --temp ${TEMP:-1.0} --top-p 0.95 \
  --override-kv "dory2.num_loops=int:$K,dory2.recurrent_kv_cache_mode=str:$KV" > dory/server-k$K.log 2>&1 &
S=$!; trap 'kill $S; wait $S 2>/dev/null' EXIT; trap exit HUP INT TERM
for i in $(seq 90); do curl -sf -m 2 $LLAMA_BASE/health >/dev/null && break
  kill -0 $S 2>/dev/null || { echo "server died (k=$K ctx=$CTX)"; grep -iE "error|memory|failed" dory/server-k$K.log | tail -8; exit 1; }; sleep 1; done
echo "k=$K ctx=$CTX kv=$KV"; nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader | grep "^$S,"
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader | head -1
if [ "$MODE" = fit ]; then
python3 - <<'P'
import os, types, compare_models as cm
a = types.SimpleNamespace(base_url=os.environ["LLAMA_BASE"], key="local", request_timeout=600)
for mult in (1, 4):
    p = "\n".join([cm.LONG_PROMPT] * mult)
    for _ in range(2):
        t = cm.chat(a, "dory", [{"role": "user", "content": p}], 256, temperature=0.7, cache=False)["timings"]
        print(f"  prefill {t['prompt_n']} tok @ {t['prompt_per_second']:.0f} t/s, decode {t['predicted_per_second']:.1f} t/s", flush=True)
P
elif [ "$MODE" = serve ]; then
  echo READY; wait $S
else
  python3 hard_probe.py dory-k$K --out dory/hard-k$K.json 2>&1 | tee dory/hard-k$K.log
  python3 compare_models.py dory-k$K --only speed,quality --vision none --max-tokens 12000 --out dory/compare-k$K.json 2>&1 | tee dory/compare-k$K.log
fi
nvidia-smi --query-gpu=temperature.gpu,power.draw --format=csv,noheader | head -1
