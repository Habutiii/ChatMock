from __future__ import annotations

import hmac
import secrets

from flask import Flask, g, jsonify, request as flask_request
from flask_sock import Sock

from .config import (
    get_auth_blacklist_attempts,
    get_auth_blacklist_path,
    get_auth_window_seconds,
    get_cloudflare_tunnel_peers,
    get_request_size_limit,
    get_require_https,
    get_server_api_key_file,
)
from .http import build_cors_headers, json_error
from .model_registry import UnsupportedModelError
from .routes_openai import openai_bp
from .routes_ollama import ollama_bp
from .security import ApiSecurityManager, canonical_ip, get_bearer_token
from .websocket_routes import register_websocket_routes


def create_app(
    verbose: bool = False,
    verbose_obfuscation: bool = False,
    reasoning_effort: str = "medium",
    reasoning_summary: str = "auto",
    reasoning_compat: str = "think-tags",
    fast_mode: bool = False,
    debug_model: str | None = None,
    expose_reasoning_models: bool = False,
    default_web_search: bool = False,
) -> Flask:
    app = Flask(__name__)
    tunnel_peers = get_cloudflare_tunnel_peers()
    request_size_limit = get_request_size_limit()
    session_secret = secrets.token_bytes(32)

    app.config.update(
        VERBOSE=bool(verbose),
        VERBOSE_OBFUSCATION=bool(verbose_obfuscation),
        REASONING_EFFORT=reasoning_effort,
        REASONING_SUMMARY=reasoning_summary,
        REASONING_COMPAT=reasoning_compat,
        FAST_MODE=bool(fast_mode),
        DEBUG_MODEL=debug_model,
        EXPOSE_REASONING_MODELS=bool(expose_reasoning_models),
        DEFAULT_WEB_SEARCH=bool(default_web_search),
        MAX_CONTENT_LENGTH=request_size_limit,
        SOCK_SERVER_OPTIONS={"max_message_size": request_size_limit, "ping_interval": 25},
    )
    app.config["API_SECURITY"] = ApiSecurityManager(
        (),
        api_key_file=get_server_api_key_file(),
        blacklist_attempts=get_auth_blacklist_attempts(),
        window_seconds=get_auth_window_seconds(),
        blacklist_path=get_auth_blacklist_path(),
    )
    app.config["REQUIRE_HTTPS"] = get_require_https()
    if tunnel_peers and not app.config["API_SECURITY"].enabled:
        raise ValueError("Cloudflare Tunnel mode requires bearer authentication")

    @app.get("/")
    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.errorhandler(UnsupportedModelError)
    def _unsupported_model(error):
        if flask_request.blueprint == ollama_bp.name:
            return jsonify({"error": str(error)}), 404
        return jsonify({"error": {"message": str(error), "code": "model_not_found"}}), 404

    @app.errorhandler(413)
    def _request_too_large(_error):
        return json_error("Request body is too large.", status=413)

    @app.before_request
    def _enforce_api_key():
        peer = canonical_ip(flask_request.remote_addr)
        health_probe = flask_request.method in ("GET", "HEAD") and flask_request.path in ("/", "/health")
        if tunnel_peers:
            if health_probe and peer in ("127.0.0.1", "::1") and not flask_request.headers.get("CF-Connecting-IP"):
                return None
            if peer not in tunnel_peers:
                return json_error("Request must arrive through the configured Cloudflare Tunnel.", status=403)
            client_ip = canonical_ip(flask_request.headers.get("CF-Connecting-IP"))
            if client_ip is None:
                return json_error("Cloudflare client IP is missing or invalid.", status=403)
            if flask_request.headers.get("X-Forwarded-Proto", "").strip().lower() != "https":
                return json_error("HTTPS is required. Retry over https://.", status=426)
        else:
            client_ip = peer
            if not health_probe and flask_request.headers.get("CF-Connecting-IP") is not None:
                return json_error("Cloudflare Tunnel trust is not configured.", status=403)
            if app.config["REQUIRE_HTTPS"] and not flask_request.is_secure:
                return json_error("HTTPS is required. Retry over https://.", status=426)

        g.client_ip = client_ip
        g.allow_local_auth_exemption = not tunnel_peers
        if flask_request.method == "OPTIONS":
            return None
        if health_probe:
            return None
        security = app.config["API_SECURITY"]
        bearer_token = get_bearer_token(flask_request.headers)
        decision = security.authorize(
            bearer_token, client_ip,
            allow_local_exemption=g.allow_local_auth_exemption,
        )
        if decision.allowed:
            if security.enabled and bearer_token:
                g.auth_session_scope = hmac.digest(session_secret, bearer_token.encode("utf-8"), "sha256")
            return None
        return json_error(decision.message, status=decision.status_code)

    @app.after_request
    def _cors(resp):
        for k, v in build_cors_headers().items():
            resp.headers.setdefault(k, v)
        return resp

    app.register_blueprint(openai_bp)
    app.register_blueprint(ollama_bp)
    sock = Sock(app)
    register_websocket_routes(sock)

    return app
