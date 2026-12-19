# n8n-resume

## Run Qwen3-VL with Ollama

The agent and benchmark default to `qwen3-vl:4b-instruct`. Start Ollama with
`ollama serve` if needed. In a second terminal, download the model and test
one synthetic screenshot without controlling the desktop.

```sh
ollama pull qwen3-vl:4b-instruct
python3 -m venv .venv
.venv/bin/python -m pip install 'pydantic>=2,<3' requests pillow
PYTHONPATH=. .venv/bin/python tests/ollama_check.py
```

The host client defaults to `http://127.0.0.1:11434`. Compose uses
`http://host.docker.internal:11434`. Set `OLLAMA_URL` to override the base URL.
Use a trusted endpoint because it receives screenshots and candidate data.

On native Linux, a loopback-only Ollama server is unreachable from the
desktop container. If you trust the containers on your Docker bridge, you
can forward the bridge port to local Ollama while running the agent.
On systems with systemd, run this in a separate terminal and stop it with
Ctrl+C when finished.

```sh
bridge_ip=$(ip -4 -o addr show docker0 | awk '{print $4}' | cut -d/ -f1)
test -n "$bridge_ip" && systemd-socket-activate -l "$bridge_ip:11434" \
  /usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:11434
```

Start the desktop and verify inference from inside the container.

```sh
docker compose up -d --build
docker compose exec desktop python3 /app/tests/ollama_check.py
```
