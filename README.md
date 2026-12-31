<div align="center">

# ChatMock

**Allows Codex to work in your favourite chat apps and coding tools.**

[![PyPI](https://img.shields.io/pypi/v/chatmock?color=blue&label=pypi)](https://pypi.org/project/chatmock/)
[![Python](https://img.shields.io/pypi/pyversions/chatmock)](https://pypi.org/project/chatmock/)
[![License](https://img.shields.io/github/license/RayBytes/ChatMock)](LICENSE)
[![Stars](https://img.shields.io/github/stars/RayBytes/ChatMock?style=flat)](https://github.com/RayBytes/ChatMock/stargazers)
[![Last Commit](https://img.shields.io/github/last-commit/RayBytes/ChatMock)](https://github.com/RayBytes/ChatMock/commits/main)
[![Issues](https://img.shields.io/github/issues/RayBytes/ChatMock)](https://github.com/RayBytes/ChatMock/issues)

<br>


</div>

<br>

## Install

#### Homebrew
```bash
brew tap RayBytes/chatmock
brew install chatmock
```

#### pipx / pip
```bash
pipx install chatmock
```

#### GUI
Download from [releases](https://github.com/RayBytes/ChatMock/releases) (macOS & Windows)

#### Docker
See [DOCKER.md](DOCKER.md)

<br>

## Getting Started

```bash
# 1. Sign in with your ChatGPT account
# If you are running this on a headless server, append --headless
chatmock login

# 2. Start the server
chatmock serve
```


The local server listens on `http://127.0.0.1:9099` by default. For any networked deployment, put ChatMock behind TLS and use an `https://.../v1` base URL for OpenAI-compatible apps.

If you want ChatMock itself to reject plaintext requests, enable:

```bash
CHATMOCK_REQUIRE_HTTPS=true
```

When this is enabled, plain HTTP requests return `426 Upgrade Required`. For Cloudflare Tunnel, see [Tunnel setup](DOCKER.md#cloudflare-tunnel) to trust HTTPS metadata and apply brute-force blocking to each visitor.

<br>

## Example usage

<details>
<summary><strong>Raycast Integration</strong></summary>

1. **Configure the Host URL**  
   Open your Raycast Extensions preferences, navigate to the **Ollama** settings section, and input the host URL (default is `127.0.0.1:9099`).  
   <img width="587" height="211" alt="Raycast Ollama Host URL configuration" src="https://github.com/user-attachments/assets/012c576b-189a-4b96-832d-bb054d484f2b" />

2. **Sync Your Models**  
   Click the **Sync Models** button, which will register all available models.

3. **Start Chatting**  
   Open the Raycast AI Chat interface. You will now see model slugs which you can chat with. 
</details>

<details>
<summary><strong>Terax (Agentic Terminal) Integration</strong></summary>

1. **Configure the provider settings**  
   Open your Terax settings, and switch to the **Models** tab, add a new provider (**OpenAI Compatible**), and input the host URL (default is `http://127.0.0.1:9099/v1`), along with the model IDs you wish to use. If inbound auth is enabled, use any configured bearer token as the API key value in the client.  
   <img width="700" height="337" alt="image" src="https://github.com/user-attachments/assets/d1faf4e2-1969-417d-881e-5fb72f9aa252" />

2. **Favourite, and start using it!** <br>
   Go back to your main chat window, select the model by going to the OpenAI Compatible icon, and clicking the model there (you may favourite it here to quickly select it the next time if you switch between models)
   <img width="456" height="465" alt="image" src="https://github.com/user-attachments/assets/b9d2ba22-5747-4335-b095-8ec0fb2bb30c" />
</details>

<br>

## Supported Models

Use `GET /v1/models` to list the model IDs exposed by your ChatMock server, including any enabled reasoning variants:

```sh
curl -fsS http://127.0.0.1:9099/v1/models
```

If inbound auth is enabled, add `-H "Authorization: Bearer $CHATMOCK_API_KEY"` with `CHATMOCK_API_KEY` set to your ChatMock bearer token. Ollama clients can use `GET /api/tags`. These endpoints list the local registry. ChatMock rejects model IDs outside this registry. Upstream account access is determined when you send a model request.

- `gpt-6-luna` (default)
- `gpt-6.1-terra`
- `gpt-6.2-sol`

### Upstream fixes from v1.41

This fork includes the chat request and usage fixes from [upstream #120](https://github.com/RayBytes/ChatMock/pull/120) and the non-streaming Responses output ordering fix from [upstream #121](https://github.com/RayBytes/ChatMock/pull/121). The model list above is maintained by this fork.

<br>

## Features

- Tool / function calling
- Vision / image input
- Native PDF input (OpenAI-compatible file content parts)
- Thinking summaries (via think tags)
- Configurable thinking effort
- Fast mode for supported models
- Web search tool
- OpenAI-compatible `/v1/responses` (HTTP + WebSocket)
- Ollama-compatible endpoints
- Reasoning effort exposed as separate models (optional)

<br>

## Configuration

All flags go after `chatmock serve`. These can also be set as environment variables.

| Flag | Env var | Options | Default | Description |
|------|---------|---------|---------|-------------|
| `--reasoning-effort` | `CHATGPT_LOCAL_REASONING_EFFORT` | none, minimal, low, medium, high, xhigh, max | medium | How hard the model thinks |
| `--reasoning-summary` | `CHATGPT_LOCAL_REASONING_SUMMARY` | auto, concise, detailed, none | auto | Thinking summary verbosity |
| `--reasoning-compat` | `CHATGPT_LOCAL_REASONING_COMPAT` | legacy, o3, think-tags | think-tags | How reasoning is returned to the client |
| `--fast-mode` | `CHATGPT_LOCAL_FAST_MODE` | true/false | false | Priority processing for supported models |
| `--enable-web-search` | `CHATGPT_LOCAL_ENABLE_WEB_SEARCH` | true/false | false | Allow the model to search the web |
| `--expose-reasoning-models` | `CHATGPT_LOCAL_EXPOSE_REASONING_MODELS` | true/false | false | List each reasoning level as its own model |

Inbound auth is optional. When enabled, ChatMock accepts `Authorization: Bearer <token>` on all non-health routes.

- `CHATMOCK_API_KEY_FILE`
  Path to a file with one bearer token per line. This file is re-read on each request. If unset, ChatMock uses `data/security/api_tokens.txt` by default, or `CHATGPT_LOCAL_HOME/security/api_tokens.txt` when `CHATGPT_LOCAL_HOME` is set.

## Install Notes

On Debian or Ubuntu systems with an externally managed Python environment, `python -m pip install -e .` may fail. Use a virtual environment instead:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

<details>
<summary><b>Web search in a request</b></summary>

```json
{
  "model": "gpt-6-luna",
  "messages": [{"role": "user", "content": "latest news on ..."}],
  "responses_tools": [{"type": "web_search"}],
  "responses_tool_choice": "auto"
}
```

</details>

<details>
<summary><b>PDF input</b></summary>

ChatMock forwards PDFs to the upstream Responses API without converting pages to images. Use the standard OpenAI request shape:

```json
{
  "model": "gpt-6-luna",
  "input": [{
    "role": "user",
    "content": [
      {
        "type": "input_file",
        "filename": "report.pdf",
        "file_data": "data:application/pdf;base64,..."
      },
      {"type": "input_text", "text": "Summarize this report."}
    ]
  }]
}
```

For `/v1/chat/completions`, use `{"type":"file","file":{...}}` in a user message; ChatMock converts it to `input_file` for the upstream Responses API.

</details>

<br>

## Important notice

Use responsibly and at your own risk. This project is not affiliated with OpenAI.

<br>

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=RayBytes/ChatMock&type=Timeline)](https://www.star-history.com/#RayBytes/ChatMock&Timeline)
