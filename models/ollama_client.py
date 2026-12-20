"""Thin Ollama /api/chat client with schema-constrained output. Only talks to a local Ollama."""
import base64
import os
import time

import requests

from agent.prompts import SYSTEM_PROMPT, user_prompt
from agent.schemas import action_json_schema, parse_action

DEFAULT_MODEL = "qwen3-vl:4b-instruct"

# Host-side default. From inside Docker set OLLAMA_URL=http://host.docker.internal:11434
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")


class OllamaVLM:
    def __init__(self, model: str = DEFAULT_MODEL, num_ctx: int = int(os.getenv("AGENT_CONTEXT", "8192")), think: bool = False, keep_alive: str = "10m"):
        self.model, self.num_ctx, self.think, self.keep_alive = model, num_ctx, think, keep_alive
        self.schema = action_json_schema()

    def check_model(self):
        """Fail before opening the job URL if Ollama cannot serve the requested model."""
        try:
            response = requests.post(f"{OLLAMA_URL}/api/show", json={"model": self.model}, timeout=10)
            if response.status_code == 404:
                raise RuntimeError(f"Ollama model missing. Run 'ollama pull {self.model}' on the Ollama host.")
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RuntimeError(f"Cannot check {self.model} at {OLLAMA_URL}. Check Ollama and OLLAMA_URL. {exc}") from exc

    def next_action(self, png_bytes: bytes, goal: str, profile: dict, width: int, height: int,
                    history: list[dict] | None = None) -> dict:
        """Returns {raw, action(Action|None), error, latency_s, tokens...}. Never raises on model errors."""
        body = {
            "model": self.model,
            "stream": False,
            "think": self.think,
            "format": self.schema,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "seed": 0, "num_ctx": self.num_ctx, "num_predict": 300},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt(goal, profile, width, height, history),
                 "images": [base64.b64encode(png_bytes).decode()]},
            ],
        }
        t0 = time.time()
        r = requests.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=300)
        if r.status_code == 400 and "think" in r.text.lower():   # model without thinking support
            body.pop("think"); r = requests.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=300)
        wall = time.time() - t0
        out = {"latency_s": wall, "raw": None, "action": None, "error": None}
        if r.status_code != 200:
            out["error"] = f"http {r.status_code}: {r.text[:200]}"
            return out
        j = r.json()
        out["raw"] = j["message"]["content"]
        out["tokens_prompt"] = j.get("prompt_eval_count")
        out["tokens_out"] = j.get("eval_count")
        out["load_s"] = (j.get("load_duration") or 0) / 1e9
        out["eval_s"] = (j.get("eval_duration") or 0) / 1e9
        try:
            out["action"] = parse_action(out["raw"])
        except Exception as e:  # schema/semantic violation
            out["error"] = f"validation: {str(e)[:160]}"
        return out
