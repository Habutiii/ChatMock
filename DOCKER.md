# Docker Deployment

## Quick Start
1) Setup env:
   cp .env.example .env

2) Login:
   docker compose run --rm --service-ports chatmock-login login

   - The command prints an auth URL, copy paste it into your browser.
   - If your browser cannot reach the container's localhost callback, copy the full redirect URL from the browser address bar and paste it back into the terminal when prompted.
   - Server should stop automatically once it receives the tokens and they are saved.

3) Start the server:
   docker compose up -d --build chatmock

   - Compose publishes the same host port as `PORT` from `.env`, so changing `PORT` changes the URL you should use.
   - Published ports bind to localhost by default. Set `CHATMOCK_PUBLISH_HOST=0.0.0.0` only when the service must accept remote connections.

4) Free to use it in whichever chat app you like!

## Configuration
Set options in `.env` or pass environment variables:
- `PORT`: Container listening port and published host port for the `chatmock` service (default 9099)
- `CHATMOCK_PUBLISH_HOST`: Host interface used for published ports (default `127.0.0.1`; use `0.0.0.0` for remote access)
- `CHATMOCK_API_KEY_FILE`: file containing one valid bearer token per line; re-read on each request so you can update it ad hoc. If unset, ChatMock defaults to `/app/data/security/api_tokens.txt`.
- `CHATMOCK_AUTH_BLACKLIST_ATTEMPTS`: failed auth attempts in the rolling window before the client IP is blacklisted on disk
- `CHATMOCK_AUTH_WINDOW_SECONDS`: rolling window used for failed auth tracking
- `CHATMOCK_AUTH_BLACKLIST_PATH`: blacklist file path inside the container, default `/app/data/security/ip_blacklist.json`
- `VERBOSE`: `true|false` to enable diagnostic metadata
- `CHATGPT_LOCAL_REASONING_EFFORT`: minimal|low|medium|high|xhigh|max
- `CHATGPT_LOCAL_REASONING_SUMMARY`: auto|concise|detailed|none
- `CHATGPT_LOCAL_REASONING_COMPAT`: legacy|o3|think-tags|current
- `CHATGPT_LOCAL_FAST_MODE`: `true|false` to enable fast mode by default for supported models
- `CHATGPT_LOCAL_CLIENT_ID`: OAuth client id override (rarely needed)
- `CHATGPT_LOCAL_EXPOSE_REASONING_MODELS`: `true|false` to add reasoning model variants to `/v1/models`
- `CHATGPT_LOCAL_ENABLE_WEB_SEARCH`: `true|false` to enable default web search tool

## Logs
Set `VERBOSE=true` to include request and response metadata. ChatMock omits prompt, response and attachment bodies from diagnostic logs.

## Cloudflare Tunnel

1. Keep the origin private. For host `cloudflared` with the Docker service, retain `CHATMOCK_PUBLISH_HOST=127.0.0.1` and point the Tunnel at the loopback port. If both services run in Docker, use a dedicated private network with a fixed connector address and omit the ChatMock API port publication.
2. Set `CHATMOCK_CF_TUNNEL_PEERS` to the immediate connector IP as seen by ChatMock. Use comma-separated literal addresses if there are several connectors. For a host connector reaching a bridge-mode container through a loopback-published port, verify the peer in the ChatMock access log. It can be the Docker bridge gateway rather than `127.0.0.1`. Trust that gateway only if the origin is private and access from the host is controlled. A connector reaching a host process directly can use `127.0.0.1`.
3. Keep Cloudflare's `CF-Connecting-IP` header enabled and disable Pseudo IPv4 overwrite if you want native IPv6 addresses in the blacklist. Use a random bearer token with at least 32 bytes of entropy. Keep the token file and blacklist on the persistent data mount.
4. After deploying, verify normal authenticated access through the Tunnel. Validate the failure threshold from a separate test IP and confirm a second client still works. Use Cloudflare Access or a supported Cloudflare rate-limiting rule at the edge for attempts distributed across many IPs.

Tunnel mode rejects API requests from unlisted peers, requests with missing or invalid visitor IPs, and requests whose visitor connection is HTTP. Authentication failures count against the visitor IP, including for WebSocket handshakes. The local Docker health check remains available. Use `CHATMOCK_MAX_REQUEST_BYTES` to tune the 32 MiB HTTP and WebSocket limit.

For authenticated Responses requests, `previous_response_id` can reference responses issued to that bearer by the current process. Send the full conversation if the service has restarted or no longer remembers the response. Run one ChatMock process per persistent blacklist file.

## API Key Example

With `data/security/api_tokens.txt` populated, clients must send:

```
curl -s http://127.0.0.1:9099/v1/models \
  -H 'Authorization: Bearer replace-me'
```

For Docker or `docker compose`, use a file such as `data/security/api_tokens.txt` in the repo root:

```text
# one token per line
replace-me
another-token
```

The token file is re-read on each request, so adding or removing tokens takes effect without restarting the container. You only need `CHATMOCK_API_KEY_FILE` if you want a non-default location.

The `data/` folder is bind-mounted into the container at `/app/data`, so both the token file and the blacklist persist across container restarts by default.

## Test

```bash
curl -s "http://localhost:${PORT:-9099}/v1/chat/completions" \
   -H 'Content-Type: application/json' \
   -d '{"model":"gpt-6-luna","messages":[{"role":"user","content":"Hello world!"}]}' | jq .
```

Replace `9099` with the `PORT` value configured in `.env` when using a custom port.
