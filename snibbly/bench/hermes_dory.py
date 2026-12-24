#!/usr/bin/env python3
"""Run the live Hermes eval with the agent on a model served outside
llama-swap (Dory 2.0, run_dory.sh serve). Same script, questions, truth and
judge as the nightly run; only the agent's endpoint differs, so the judge
still goes through litellm. Run inside the hermes container:
  REPORT_DIR=... EVAL_MODEL=dory-k2 AGENT_BASE_URL=http://127.0.0.1:9931/v1 python3 hermes_dory.py
"""
import os
import sys
import time
import urllib.request

sys.path.insert(0, "/opt/data/scripts")
import hermes_eval as he  # noqa: E402  (reads the litellm URL/key for the judge at import)

URL = os.environ["AGENT_BASE_URL"]


def hermes_cmd(prompt):
    return ["hermes", "chat", "-q", prompt, "--format", "stream-json", "--provider", "custom",
            "--base-url", URL, "--api-key", "local", "-m", he.AGENT_MODEL,
            "--reasoning", he.AGENT_REASONING or "low"]


def judge_llm(prompt, _real=he._llm):
    """The judge (coder-30b) doesn't fit beside Dory: at the first judge call
    leave a marker, then wait for whoever runs Dory to stop it."""
    os.makedirs(he.REPORT_DIR, exist_ok=True)
    open(os.path.join(he.REPORT_DIR, "ASKED"), "w").close()
    for _ in range(180):
        try:
            urllib.request.urlopen(URL.rsplit("/v1", 1)[0] + "/health", timeout=5).close()
        except OSError:
            break
        time.sleep(5)
    return _real(prompt)


he.hermes_cmd = hermes_cmd
if os.environ.get("WAIT_FOR_STOP"):
    he._llm = judge_llm
if __name__ == "__main__":
    sys.exit(he.main())
