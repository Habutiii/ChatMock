from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from chatmock.app import create_app
from chatmock.session import reset_session_state
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect as ws_connect


class FakeUpstream:
    def __init__(
        self,
        events: list[dict[str, object]] | None = None,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        content: bytes | None = None,
        text: str = "",
    ) -> None:
        self._events = events
        self.status_code = status_code
        self.headers = headers or {}
        self.content = content or b""
        self.text = text

    def iter_lines(self, decode_unicode: bool = False):
        for event in self._events or []:
            payload = f"data: {json.dumps(event)}"
            yield payload if decode_unicode else payload.encode("utf-8")

    def iter_content(self, chunk_size=None):
        if self.content:
            yield self.content
            return
        for event in self._events or []:
            payload = f"data: {json.dumps(event)}\n\n".encode("utf-8")
            yield payload

    def json(self):
        return json.loads(self.content.decode("utf-8"))

    def close(self) -> None:
        return None


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_session_state()
        self.app = self._create_app_without_auth()
        self.client = self.app.test_client()

    def _create_app_without_auth(self, **kwargs):
        with patch("chatmock.app.get_server_api_key_file", return_value=None):
            return create_app(**kwargs)

    def _write_token_file(self, temp_dir: str, *tokens: str) -> str:
        token_file = os.path.join(temp_dir, "security", "api_tokens.txt")
        os.makedirs(os.path.dirname(token_file), exist_ok=True)
        with open(token_file, "w", encoding="utf-8") as fh:
            for token in tokens:
                fh.write(f"{token}\n")
        return token_file

    def test_openai_models_list(self) -> None:
        response = self.client.get("/v1/models")
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        model_ids = [item["id"] for item in body["data"]]
        self.assertCountEqual(model_ids, ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"])

    def test_ollama_tags_list(self) -> None:
        response = self.client.get("/api/tags")
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        model_names = [item["name"] for item in body["models"]]
        self.assertCountEqual(model_names, ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"])

    def test_health_remains_open_when_auth_is_configured(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "secret")
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_PATH": f"{temp_dir}/ip_blacklist.json",
                },
                clear=False,
            ):
                client = create_app().test_client()
                response = client.get("/health")
        self.assertEqual(response.status_code, 200)

    def test_https_requests_are_accepted_when_required(self) -> None:
        with patch.dict(os.environ, {"CHATMOCK_REQUIRE_HTTPS": "true"}, clear=False):
            client = create_app().test_client()
            response = client.get("/health", environ_overrides={"wsgi.url_scheme": "https"})
        self.assertEqual(response.status_code, 200)

    def test_http_requests_are_rejected_when_https_is_required(self) -> None:
        with patch.dict(os.environ, {"CHATMOCK_REQUIRE_HTTPS": "true"}, clear=False):
            client = create_app().test_client()
            response = client.get("/health")
        self.assertEqual(response.status_code, 426)
        self.assertIn("HTTPS is required", response.get_json()["error"]["message"])

    def test_untrusted_forwarded_https_header_does_not_satisfy_https(self) -> None:
        with patch.dict(os.environ, {"CHATMOCK_REQUIRE_HTTPS": "true"}, clear=False):
            client = create_app().test_client()
            response = client.get("/health", headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(response.status_code, 426)

    def test_tunnel_blocks_visitor_without_blocking_other_visitors(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
            os.environ,
            {
                "CHATGPT_LOCAL_HOME": temp_dir,
                "CHATMOCK_CF_TUNNEL_PEERS": "127.0.0.1",
                "CHATMOCK_AUTH_BLACKLIST_ATTEMPTS": "2",
                "CHATMOCK_AUTH_BLACKLIST_PATH": f"{temp_dir}/blacklist.json",
            },
        ):
            self._write_token_file(temp_dir, "secret")
            client = create_app().test_client()
            headers = {
                "CF-Connecting-IP": "2001:db8::1",
                "X-Forwarded-Proto": "https",
                "Authorization": "Bearer wrong",
            }

            self.assertEqual(client.get("/v1/models", headers=headers,
                                        environ_overrides={"REMOTE_ADDR": "192.0.2.20"}).status_code, 403)
            self.assertEqual(client.get("/v1/models", headers={"X-Forwarded-Proto": "https"}).status_code, 403)
            self.assertEqual(client.get("/v1/models", headers=headers | {"CF-Connecting-IP": "192.0.2.1, 192.0.2.2"}).status_code, 403)
            self.assertEqual(client.get("/v1/models", headers=headers | {"X-Forwarded-Proto": "http"}).status_code, 426)
            self.assertEqual(client.get("/v1/models", headers=headers).status_code, 401)
            self.assertEqual(client.get("/v1/models", headers=headers | {"Authorization": "Bearer secret"}).status_code, 200)
            self.assertEqual(client.get("/v1/models", headers=headers | {
                "CF-Connecting-IP": "2001:0db8:0:0:0:0:0:1", "X-Forwarded-For": "192.0.2.10",
            }).status_code, 403)
            after_restart = create_app().test_client()
            valid = headers | {"Authorization": "Bearer secret"}
            self.assertEqual(after_restart.get("/v1/models", headers=valid).status_code, 403)
            self.assertEqual(after_restart.get("/v1/models", headers=valid | {"CF-Connecting-IP": "2001:db8::2"}).status_code, 200)
            self.assertEqual(after_restart.get("/health").status_code, 200)

    def test_oversized_request_is_rejected_for_http_routes(self) -> None:
        with patch.dict(os.environ, {"CHATMOCK_MAX_REQUEST_BYTES": "1024"}):
            app = self._create_app_without_auth()
        self.assertEqual(app.config["SOCK_SERVER_OPTIONS"]["max_message_size"], 1024)
        for route in ("/v1/chat/completions", "/api/chat", "/v1/responses"):
            with self.subTest(route=route):
                response = app.test_client().post(route, json={"input": "x" * 1500})
                self.assertEqual(response.status_code, 413)

    def test_tunnel_websocket_handshakes_share_the_http_blacklist(self) -> None:
        from werkzeug.serving import make_server

        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(os.environ, {
            "CHATGPT_LOCAL_HOME": temp_dir,
            "CHATMOCK_CF_TUNNEL_PEERS": "127.0.0.1",
            "CHATMOCK_AUTH_BLACKLIST_ATTEMPTS": "2",
        }):
            self._write_token_file(temp_dir, "secret")
            app = create_app()
            server = make_server("127.0.0.1", 0, app, threaded=True)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            url = f"ws://127.0.0.1:{server.server_port}/v1/responses"
            headers = {
                "CF-Connecting-IP": "192.0.2.30", "X-Forwarded-Proto": "https",
                "Authorization": "Bearer wrong",
            }
            try:
                self.assertEqual(app.test_client().get("/v1/models", headers=headers).status_code, 401)
                with self.assertRaises(InvalidStatus) as blocked:
                    ws_connect(url, additional_headers=headers, open_timeout=2)
                self.assertEqual(blocked.exception.response.status_code, 403)
                valid = headers | {"Authorization": "Bearer secret"}
                self.assertEqual(app.test_client().get("/v1/models", headers=valid).status_code, 403)
                with ws_connect(url, additional_headers=valid | {"CF-Connecting-IP": "192.0.2.31"}, open_timeout=2):
                    pass
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=2)

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_previous_response_id_is_isolated_by_bearer(self, mock_start) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(os.environ, {"CHATGPT_LOCAL_HOME": temp_dir}):
            self._write_token_file(temp_dir, "first-token", "second-token")
            client = create_app().test_client()

            def post(token, **payload):
                return client.post("/v1/responses", json=payload, headers={
                    "Authorization": f"Bearer {token}", "X-Session-Id": "shared-name",
                })

            mock_start.return_value = (
                FakeUpstream(
                    [{"type": "response.completed", "response": {"id": "resp_owner", "status": "completed"}}],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            )
            self.assertEqual(post("first-token", input="hello").status_code, 200)
            session_first = mock_start.call_args.kwargs["session_id"]
            self.assertEqual(post("second-token", input="next", previous_response_id="resp_owner").status_code, 404)
            self.assertEqual(mock_start.call_count, 1)
            self.assertEqual(post("first-token", input="next", previous_response_id="resp_owner").status_code, 200)
            self.assertEqual(post("second-token", input="hello").status_code, 200)
            self.assertNotEqual(mock_start.call_args.kwargs["session_id"], session_first)

    def test_bearer_token_is_required_when_configured(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "secret")
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_PATH": f"{temp_dir}/ip_blacklist.json",
                },
                clear=False,
            ):
                client = create_app().test_client()
                response = client.get("/v1/models")
        self.assertEqual(response.status_code, 401)
        self.assertIn("Authorization", response.get_json()["error"]["message"])

    def test_empty_token_file_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir)
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_PATH": f"{temp_dir}/ip_blacklist.json",
                },
                clear=False,
            ):
                client = create_app().test_client()
                response = client.get("/v1/models")
        self.assertEqual(response.status_code, 503)
        self.assertIn("missing or empty", response.get_json()["error"]["message"])

    def test_bearer_token_allows_request_when_correct(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "secret")
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_PATH": f"{temp_dir}/ip_blacklist.json",
                },
                clear=False,
            ):
                client = create_app().test_client()
                response = client.get("/v1/models", headers={"Authorization": "Bearer secret"})
        self.assertEqual(response.status_code, 200)

    def test_any_bearer_token_from_file_allows_request(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "alpha-token", "beta-token", "gamma-token")
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_PATH": f"{temp_dir}/ip_blacklist.json",
                },
                clear=False,
            ):
                client = create_app().test_client()
                first = client.get("/v1/models", headers={"Authorization": "Bearer beta-token"})
                second = client.get("/v1/models", headers={"Authorization": "Bearer gamma-token"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)

    def test_failed_auth_is_blacklisted_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "secret")
            blacklist_path = f"{temp_dir}/ip_blacklist.json"
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_ATTEMPTS": "2",
                    "CHATMOCK_AUTH_WINDOW_SECONDS": "300",
                    "CHATMOCK_AUTH_BLACKLIST_PATH": blacklist_path,
                },
                clear=False,
            ):
                client = create_app().test_client()
                first = client.get("/v1/models", headers={"Authorization": "Bearer wrong"}, environ_overrides={"REMOTE_ADDR": "1.2.3.4"})
                second = client.get("/v1/models", headers={"Authorization": "Bearer wrong"}, environ_overrides={"REMOTE_ADDR": "1.2.3.4"})
                after_blacklist = client.get("/v1/models", headers={"Authorization": "Bearer secret"}, environ_overrides={"REMOTE_ADDR": "1.2.3.4"})
                reloaded_client = create_app().test_client()
                after_restart = reloaded_client.get("/v1/models", headers={"Authorization": "Bearer secret"}, environ_overrides={"REMOTE_ADDR": "1.2.3.4"})

            with open(blacklist_path, "r", encoding="utf-8") as fh:
                blacklist_payload = json.load(fh)

        self.assertEqual(first.status_code, 401)
        self.assertEqual(second.status_code, 403)
        self.assertEqual(after_blacklist.status_code, 403)
        self.assertEqual(after_restart.status_code, 403)
        self.assertIn("1.2.3.4", blacklist_payload["ips"])

    def test_api_key_file_supports_multiple_tokens_and_hot_reload(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            token_file = os.path.join(temp_dir, "security", "api_tokens.txt")
            os.makedirs(os.path.dirname(token_file), exist_ok=True)
            with open(token_file, "w", encoding="utf-8") as fh:
                fh.write("# one token per line\nalpha-token\nbeta-token\n")

            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_PATH": f"{temp_dir}/ip_blacklist.json",
                },
                clear=False,
            ):
                client = create_app().test_client()
                first = client.get("/v1/models", headers={"Authorization": "Bearer alpha-token"})
                second = client.get("/v1/models", headers={"Authorization": "Bearer beta-token"})

                with open(token_file, "w", encoding="utf-8") as fh:
                    fh.write("gamma-token\n")

                third = client.get("/v1/models", headers={"Authorization": "Bearer beta-token"})
                fourth = client.get("/v1/models", headers={"Authorization": "Bearer gamma-token"})

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(third.status_code, 401)
        self.assertEqual(fourth.status_code, 200)

    def test_remote_addr_is_used_instead_of_x_forwarded_for(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "secret")
            blacklist_path = f"{temp_dir}/ip_blacklist.json"
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_ATTEMPTS": "1",
                    "CHATMOCK_AUTH_WINDOW_SECONDS": "300",
                    "CHATMOCK_AUTH_BLACKLIST_PATH": blacklist_path,
                },
                clear=False,
            ):
                client = create_app().test_client()
                response = client.get(
                    "/v1/models",
                    headers={"Authorization": "Bearer wrong", "X-Forwarded-For": "8.8.8.8"},
                    environ_overrides={"REMOTE_ADDR": "192.0.2.1"},
                )

            with open(blacklist_path, "r", encoding="utf-8") as fh:
                blacklist_payload = json.load(fh)

        self.assertEqual(response.status_code, 403)
        self.assertIn("192.0.2.1", blacklist_payload["ips"])
        self.assertNotIn("8.8.8.8", blacklist_payload["ips"])

    def test_loopback_ip_is_never_blacklisted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "secret")
            blacklist_path = f"{temp_dir}/ip_blacklist.json"
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_ATTEMPTS": "1",
                    "CHATMOCK_AUTH_BLACKLIST_PATH": blacklist_path,
                },
                clear=False,
            ):
                client = create_app().test_client()
                rejected = client.get("/v1/models", headers={"Authorization": "Bearer wrong"}, environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
                accepted = client.get("/v1/models", headers={"Authorization": "Bearer secret"}, environ_overrides={"REMOTE_ADDR": "127.0.0.1"})

            self.assertFalse(os.path.exists(blacklist_path))

        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(accepted.status_code, 200)

    def test_container_default_gateway_is_never_blacklisted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self._write_token_file(temp_dir, "secret")
            blacklist_path = f"{temp_dir}/ip_blacklist.json"
            with patch.dict(
                os.environ,
                {
                    "CHATGPT_LOCAL_HOME": temp_dir,
                    "CHATMOCK_AUTH_BLACKLIST_ATTEMPTS": "1",
                    "CHATMOCK_AUTH_BLACKLIST_PATH": blacklist_path,
                },
                clear=False,
            ), patch("chatmock.security._docker_default_gateway_ips", return_value=frozenset({"172.21.0.1"})):
                client = create_app().test_client()
                rejected = client.get("/v1/models", headers={"Authorization": "Bearer wrong"}, environ_overrides={"REMOTE_ADDR": "172.21.0.1"})
                accepted = client.get("/v1/models", headers={"Authorization": "Bearer secret"}, environ_overrides={"REMOTE_ADDR": "172.21.0.1"})

            self.assertFalse(os.path.exists(blacklist_path))

        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(accepted.status_code, 200)

    @patch("chatmock.routes_openai.start_upstream_request")
    def test_chat_completions(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.delta", "delta": "hello"},
                    {"type": "response.completed", "response": {"id": "resp-openai"}},
                ]
            ),
            None,
        )
        response = self.client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-6.2-sol",
                "messages": [
                    {"role": "system", "content": "Answer briefly."},
                    {"role": "user", "content": "hi"},
                ],
                "tools": [{"type": "function", "function": {"name": "lookup"}}],
                "tool_choice": {"type": "function", "function": {"name": "lookup"}},
                "verbosity": "low",
            },
        )
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["choices"][0]["message"]["content"], "hello")
        self.assertEqual(body["model"], "gpt-6.2-sol")
        self.assertEqual(mock_start.call_args.args[1], [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        ])
        self.assertEqual(mock_start.call_args.kwargs["instructions"], "Answer briefly.")
        self.assertEqual(mock_start.call_args.kwargs["tool_choice"], {"type": "function", "name": "lookup"})
        self.assertEqual(mock_start.call_args.kwargs["text_verbosity"], "low")

    @patch("chatmock.routes_openai.start_upstream_request")
    def test_luna_keeps_existing_system_prompt_conversion(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream([
                {"type": "response.output_text.delta", "delta": "hello"},
                {"type": "response.completed", "response": {"id": "resp-openai"}},
            ]),
            None,
        )
        response = self.client.post("/v1/chat/completions", json={
            "model": "gpt-6-luna",
            "messages": [
                {"role": "system", "content": "Answer briefly."},
                {"role": "user", "content": "hi"},
            ],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_start.call_args.args[1][0], {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Answer briefly."}],
        })
        self.assertIsNone(mock_start.call_args.kwargs["instructions"])

    @patch("chatmock.routes_openai.start_upstream_request")
    def test_chat_completions_forwards_pdf_as_native_input_file(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.delta", "delta": "hello"},
                    {"type": "response.completed", "response": {"id": "resp-openai"}},
                ]
            ),
            None,
        )
        response = self.client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-6-luna",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "file",
                                "file": {
                                    "filename": "report.pdf",
                                    "file_data": "data:application/pdf;base64,JVBERi0=",
                                },
                            },
                            {"type": "text", "text": "Summarize this report."},
                        ],
                    }
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            mock_start.call_args.args[1],
            [
                {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_file",
                            "filename": "report.pdf",
                            "file_data": "data:application/pdf;base64,JVBERi0=",
                        },
                        {"type": "input_text", "text": "Summarize this report."},
                    ],
                }
            ],
        )

    @patch("chatmock.routes_openai.start_upstream_request")
    def test_chat_completions_honors_debug_model_override(self, mock_start) -> None:
        app = self._create_app_without_auth(debug_model="gpt-6.1-terra")
        client = app.test_client()
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.delta", "delta": "hello"},
                    {"type": "response.completed", "response": {"id": "resp-openai"}},
                ]
            ),
            None,
        )
        response = client.post(
            "/v1/chat/completions",
            json={"model": "gpt-6-luna", "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_start.call_args.args[0], "gpt-6.1-terra")

    @patch("chatmock.routes_ollama.start_upstream_request")
    def test_ollama_chat(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.delta", "delta": "hello"},
                    {"type": "response.completed"},
                ]
            ),
            None,
        )
        response = self.client.post(
            "/api/chat",
            json={"model": "gpt-6-luna", "messages": [{"role": "user", "content": "hi"}], "stream": False},
        )
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["message"]["content"], "hello")
        self.assertEqual(body["model"], "gpt-6-luna")

    @patch("chatmock.routes_ollama.start_upstream_request")
    def test_ollama_chat_honors_debug_model_override(self, mock_start) -> None:
        app = self._create_app_without_auth(debug_model="gpt-6.1-terra")
        client = app.test_client()
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.delta", "delta": "hello"},
                    {"type": "response.completed"},
                ]
            ),
            None,
        )
        response = client.post(
            "/api/chat",
            json={"model": "gpt-6-luna", "messages": [{"role": "user", "content": "hi"}], "stream": False},
        )
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_start.call_args.args[0], "gpt-6.1-terra")
        self.assertEqual(body["model"], "gpt-6.1-terra")

    @patch("chatmock.routes_openai.start_upstream_request")
    def test_chat_completions_fast_mode_false_overrides_server_default(self, mock_start) -> None:
        app = self._create_app_without_auth(fast_mode=True)
        client = app.test_client()
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.delta", "delta": "hello"},
                    {"type": "response.completed", "response": {"id": "resp-openai"}},
                ]
            ),
            None,
        )
        response = client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-6-luna",
                "fast_mode": False,
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(mock_start.call_args.kwargs["service_tier"])

    @patch("chatmock.routes_openai.start_upstream_request")
    def test_chat_completions_rejects_unsupported_explicit_fast_mode(self, mock_start) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-6-luna",
                "fast_mode": True,
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        body = response.get_json()
        self.assertEqual(response.status_code, 400)
        self.assertIn("Fast mode is not supported", body["error"]["message"])
        mock_start.assert_not_called()

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_returns_completed_response_object(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {
                        "type": "response.created",
                        "response": {"id": "resp_123", "object": "response", "status": "in_progress"},
                    },
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_123",
                            "object": "response",
                            "status": "completed",
                            "output": [],
                        },
                    },
                ],
                headers={"Content-Type": "text/event-stream"},
            ),
            None,
        )
        response = self.client.post(
            "/v1/responses",
            json={"model": "gpt6-luna", "input": "hello"},
        )
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["id"], "resp_123")
        outbound_payload = mock_start.call_args.args[0]
        self.assertEqual(outbound_payload["model"], "gpt-6-luna")
        self.assertEqual(outbound_payload["store"], False)
        self.assertEqual(
            outbound_payload["input"],
            [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]}],
        )
        self.assertEqual(outbound_payload["reasoning"]["effort"], "medium")
        self.assertIsInstance(outbound_payload["prompt_cache_key"], str)

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_preserves_native_pdf_input_file(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_item.done", "output_index": 1, "item": {"id": "later"}},
                    {
                        "type": "response.output_item.done",
                        "output_index": 0,
                        "item": {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "P12345678"}],
                        },
                    },
                    {
                        "type": "response.completed",
                        "response": {"id": "resp-pdf", "object": "response", "status": "completed", "output": []},
                    }
                ],
                headers={"Content-Type": "text/event-stream"},
            ),
            None,
        )
        pdf_part = {
            "type": "input_file",
            "filename": "report.pdf",
            "file_data": "data:application/pdf;base64,JVBERi0=",
        }
        response = self.client.post(
            "/v1/responses",
            json={
                "model": "gpt-6-luna",
                "input": [{"type": "message", "role": "user", "content": [pdf_part]}],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_start.call_args.args[0]["input"][0]["content"], [pdf_part])
        self.assertEqual(response.get_json()["output"][0]["content"][0]["text"], "P12345678")
        self.assertEqual(response.get_json()["output"][1]["id"], "later")

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_preserves_text_deltas_when_completion_has_no_output(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.delta", "delta": "P123"},
                    {"type": "response.output_text.delta", "delta": "45678"},
                    {"type": "response.output_text.done", "text": "P12345678"},
                    {
                        "type": "response.completed",
                        "response": {"id": "resp-delta", "object": "response", "status": "completed", "output": []},
                    },
                ],
                headers={"Content-Type": "text/event-stream"},
            ),
            None,
        )
        response = self.client.post("/v1/responses", json={"model": "gpt-6-luna", "input": "read this"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["output_text"], "P12345678")

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_preserves_completed_output_text_when_completion_has_no_output(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {"type": "response.output_text.done", "text": "P12345678"},
                    {
                        "type": "response.completed",
                        "response": {"id": "resp-done", "object": "response", "status": "completed", "output": []},
                    },
                ],
                headers={"Content-Type": "text/event-stream"},
            ),
            None,
        )
        response = self.client.post("/v1/responses", json={"model": "gpt-6-luna", "input": "read this"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["output_text"], "P12345678")

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_honors_debug_model_override(self, mock_start) -> None:
        app = self._create_app_without_auth(debug_model="gpt-6.1-terra")
        client = app.test_client()
        mock_start.return_value = (
            FakeUpstream(
                [
                    {
                        "type": "response.created",
                        "response": {"id": "resp_debug", "object": "response", "status": "in_progress"},
                    },
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_debug",
                            "object": "response",
                            "status": "completed",
                            "output": [],
                        },
                    },
                ],
                headers={"Content-Type": "text/event-stream"},
            ),
            None,
        )
        response = client.post(
            "/v1/responses",
            json={"model": "gpt-6-luna", "input": "hello"},
        )
        self.assertEqual(response.status_code, 200)
        outbound_payload = mock_start.call_args.args[0]
        self.assertEqual(outbound_payload["model"], "gpt-6.1-terra")

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_strips_unsupported_max_output_tokens(self, mock_start) -> None:
        mock_start.return_value = (
            FakeUpstream(
                [
                    {
                        "type": "response.created",
                        "response": {"id": "resp_limit", "object": "response", "status": "in_progress"},
                    },
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_limit",
                            "object": "response",
                            "status": "completed",
                            "output": [],
                        },
                    },
                ],
                headers={"Content-Type": "text/event-stream"},
            ),
            None,
        )
        response = self.client.post(
            "/v1/responses",
            json={"model": "gpt-6-luna", "input": "hello", "max_output_tokens": 20},
        )
        self.assertEqual(response.status_code, 200)
        outbound_payload = mock_start.call_args.args[0]
        self.assertNotIn("max_output_tokens", outbound_payload)

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_does_not_use_previous_response_id_for_http_follow_up(self, mock_start) -> None:
        mock_start.side_effect = [
            (
                FakeUpstream(
                    [
                        {
                            "type": "response.created",
                            "response": {"id": "resp_1", "object": "response", "status": "in_progress"},
                        },
                        {
                            "type": "response.output_item.done",
                            "item": {
                                "type": "message",
                                "role": "assistant",
                                "id": "msg_1",
                                "content": [{"type": "output_text", "text": "assistant output"}],
                            },
                        },
                        {
                            "type": "response.completed",
                            "response": {"id": "resp_1", "object": "response", "status": "completed", "output": []},
                        },
                    ],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            ),
            (
                FakeUpstream(
                    [
                        {
                            "type": "response.created",
                            "response": {"id": "resp_2", "object": "response", "status": "in_progress"},
                        },
                        {
                            "type": "response.completed",
                            "response": {"id": "resp_2", "object": "response", "status": "completed", "output": []},
                        },
                    ],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            ),
        ]

        first = self.client.post("/v1/responses", json={"model": "gpt-6-luna", "input": "hello"})
        second = self.client.post(
            "/v1/responses",
            json={
                "model": "gpt-6-luna",
                "input": [
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                    {"type": "message", "role": "assistant", "id": "msg_1", "content": [{"type": "output_text", "text": "assistant output"}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
                ],
            },
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        outbound_payload = mock_start.call_args_list[1].args[0]
        self.assertNotIn("previous_response_id", outbound_payload)
        self.assertEqual(
            outbound_payload["input"],
            [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                {"type": "message", "role": "assistant", "id": "msg_1", "content": [{"type": "output_text", "text": "assistant output"}]},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
            ],
        )

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_falls_back_to_full_create_when_non_input_fields_change(self, mock_start) -> None:
        mock_start.side_effect = [
            (
                FakeUpstream(
                    [
                        {
                            "type": "response.created",
                            "response": {"id": "resp_1", "object": "response", "status": "in_progress"},
                        },
                        {
                            "type": "response.completed",
                            "response": {"id": "resp_1", "object": "response", "status": "completed", "output": []},
                        },
                    ],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            ),
            (
                FakeUpstream(
                    [
                        {
                            "type": "response.created",
                            "response": {"id": "resp_2", "object": "response", "status": "in_progress"},
                        },
                        {
                            "type": "response.completed",
                            "response": {"id": "resp_2", "object": "response", "status": "completed", "output": []},
                        },
                    ],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            ),
        ]

        headers = {"X-Session-Id": "session-fixed"}
        first = self.client.post("/v1/responses", json={"model": "gpt-6-luna", "input": "hello"}, headers=headers)
        second = self.client.post(
            "/v1/responses",
            json={
                "model": "gpt-6-luna",
                "instructions": "changed",
                "input": [
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
                ],
            },
            headers=headers,
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        outbound_payload = mock_start.call_args_list[1].args[0]
        self.assertNotIn("previous_response_id", outbound_payload)
        self.assertEqual(
            outbound_payload["input"],
            [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
            ],
        )

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_clears_reuse_state_after_error(self, mock_start) -> None:
        mock_start.side_effect = [
            (
                FakeUpstream(
                    [
                        {"type": "response.created", "response": {"id": "resp_1"}},
                        {"type": "response.completed", "response": {"id": "resp_1", "output": []}},
                    ],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            ),
            (
                FakeUpstream(
                    [
                        {"type": "response.failed", "response": {"error": {"message": "boom"}}},
                    ],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            ),
            (
                FakeUpstream(
                    [
                        {"type": "response.created", "response": {"id": "resp_3"}},
                        {"type": "response.completed", "response": {"id": "resp_3", "output": []}},
                    ],
                    headers={"Content-Type": "text/event-stream"},
                ),
                None,
            ),
        ]

        headers = {"X-Session-Id": "session-fixed"}
        first = self.client.post("/v1/responses", json={"model": "gpt-6-luna", "input": "hello"}, headers=headers)
        second = self.client.post(
            "/v1/responses",
            json={
                "model": "gpt-6-luna",
                "input": [
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
                ],
            },
            headers=headers,
        )
        third = self.client.post(
            "/v1/responses",
            json={
                "model": "gpt-6-luna",
                "input": [
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "third"}]},
                ],
            },
            headers=headers,
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 502)
        self.assertEqual(third.status_code, 200)
        outbound_payload = mock_start.call_args_list[2].args[0]
        self.assertNotIn("previous_response_id", outbound_payload)
        self.assertEqual(
            outbound_payload["input"],
            [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "third"}]},
            ],
        )

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_stream_passthrough(self, mock_start) -> None:
        chunk = b'data: {"type":"response.output_text.delta","delta":"hello"}\n\n'
        mock_start.return_value = (
            FakeUpstream(
                headers={"Content-Type": "text/event-stream"},
                content=chunk,
            ),
            None,
        )
        response = self.client.post(
            "/v1/responses",
            json={"model": "gpt-6-luna", "input": "hello", "stream": True},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("response.output_text.delta", response.get_data(as_text=True))

    @patch("chatmock.routes_openai.start_upstream_raw_request")
    def test_responses_route_rejects_unsupported_explicit_priority(self, mock_start) -> None:
        response = self.client.post(
            "/v1/responses",
            json={"model": "gpt-6-luna", "input": "hello", "service_tier": "priority"},
        )
        body = response.get_json()
        self.assertEqual(response.status_code, 400)
        self.assertIn("Fast mode is not supported", body["error"]["message"])
        mock_start.assert_not_called()

    @patch("chatmock.websocket_routes.get_effective_chatgpt_auth", return_value=("token", "acct"))
    @patch("chatmock.websocket_routes.connect_upstream_websocket")
    def test_responses_websocket_rewrites_response_create(self, mock_connect, _mock_auth) -> None:
        class FakeUpstreamWebsocket:
            def __init__(self) -> None:
                self.sent: list[str] = []
                self._messages = [
                    json.dumps({"type": "response.created", "response": {"id": "resp_ws_1"}}),
                    json.dumps({
                        "type": "response.output_item.done",
                        "item": {
                            "type": "message",
                            "role": "assistant",
                            "id": "msg_1",
                            "content": [{"type": "output_text", "text": "assistant output"}],
                        },
                    }),
                    json.dumps({"type": "response.completed", "response": {"id": "resp_ws_1"}}),
                    json.dumps({"type": "response.created", "response": {"id": "resp_ws_2"}}),
                    json.dumps({"type": "response.completed", "response": {"id": "resp_ws_2"}}),
                ]

            def send(self, message: str) -> None:
                self.sent.append(message)

            def recv(self) -> str:
                return self._messages.pop(0)

            def close(self) -> None:
                return None

        fake_upstream = FakeUpstreamWebsocket()
        mock_connect.return_value = fake_upstream

        app = self._create_app_without_auth()

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        sock.close()

        server_thread = threading.Thread(
            target=app.run,
            kwargs={
                "host": host,
                "port": port,
                "use_reloader": False,
                "threaded": True,
            },
            daemon=True,
        )
        server_thread.start()
        time.sleep(0.5)

        with ws_connect(f"ws://{host}:{port}/v1/responses") as client:
            client.send(json.dumps({"type": "response.create", "model": "gpt-6-luna", "input": "hello"}))
            first = json.loads(client.recv())
            assistant = json.loads(client.recv())
            second = json.loads(client.recv())
            client.send(
                json.dumps(
                    {
                        "type": "response.create",
                        "model": "gpt-6-luna",
                        "input": [
                            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                            {"type": "message", "role": "assistant", "id": "msg_1", "content": [{"type": "output_text", "text": "assistant output"}]},
                            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]},
                        ],
                    }
                )
            )
            third = json.loads(client.recv())
            fourth = json.loads(client.recv())

        self.assertEqual(first["type"], "response.created")
        self.assertEqual(assistant["type"], "response.output_item.done")
        self.assertEqual(second["type"], "response.completed")
        self.assertEqual(third["type"], "response.created")
        self.assertEqual(fourth["type"], "response.completed")
        outbound = json.loads(fake_upstream.sent[0])
        self.assertEqual(outbound["model"], "gpt-6-luna")
        self.assertNotIn("service_tier", outbound)
        self.assertEqual(outbound["type"], "response.create")
        self.assertEqual(
            outbound["input"],
            [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]}],
        )
        self.assertIn("prompt_cache_key", outbound)
        follow_up = json.loads(fake_upstream.sent[1])
        self.assertEqual(follow_up["previous_response_id"], "resp_ws_1")
        self.assertEqual(
            follow_up["input"],
            [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second"}]}],
        )


if __name__ == "__main__":
    unittest.main()
