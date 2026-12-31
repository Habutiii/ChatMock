from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time


@dataclass(frozen=True)
class AuthDecision:
    allowed: bool
    status_code: int = 200
    message: str = ""


class ApiSecurityManager:
    def __init__(
        self,
        api_keys: tuple[str, ...] | list[str] | None,
        *,
        api_key_file: Path | None,
        blacklist_attempts: int,
        window_seconds: int,
        blacklist_path: Path,
    ) -> None:
        self.api_keys = tuple(token for token in (api_keys or ()) if isinstance(token, str) and token)
        self.api_key_file = Path(api_key_file) if api_key_file is not None else None
        self.blacklist_attempts = max(1, int(blacklist_attempts))
        self.window_seconds = max(1, int(window_seconds))
        self.blacklist_path = Path(blacklist_path)
        self._lock = threading.Lock()
        self._failed_attempts: OrderedDict[str, list[float]] = OrderedDict()
        self._blacklisted_ips = self._load_blacklist()

    @property
    def enabled(self) -> bool:
        if self.api_keys:
            return True
        return self.api_key_file is not None

    def authorize(
        self, provided_token: str | None, client_ip: str | None, *, allow_local_exemption: bool = True
    ) -> AuthDecision:
        if not self.enabled:
            return AuthDecision(True)

        ip = canonical_ip(client_ip) or "unknown"
        exempt = allow_local_exemption and _is_blacklist_exempt_ip(ip)
        valid_tokens = self._get_valid_tokens()

        if not valid_tokens:
            return AuthDecision(
                False,
                status_code=503,
                message="Authentication token file is missing or empty.",
            )

        with self._lock:
            if ip in self._blacklisted_ips and not exempt:
                return AuthDecision(False, status_code=403, message="IP address is blacklisted.")

            if provided_token and self._matches_token(provided_token, valid_tokens):
                return AuthDecision(True)

            if exempt:
                return AuthDecision(False, status_code=401, message="Missing or invalid Authorization bearer token.")

            failures = self._prune_failures(ip)
            now = time()
            while self._failed_attempts:
                oldest = next(iter(self._failed_attempts.values()))
                if oldest[-1] >= now - self.window_seconds:
                    break
                self._failed_attempts.popitem(last=False)
            if ip not in self._failed_attempts and len(self._failed_attempts) >= 10_000:
                return AuthDecision(False, status_code=429, message="Too many authentication attempts.")
            failures.append(now)
            count = len(failures)
            self._failed_attempts[ip] = failures
            self._failed_attempts.move_to_end(ip)

            if count >= self.blacklist_attempts:
                self._failed_attempts.pop(ip, None)
                self._blacklisted_ips[ip] = {
                    "blocked_at": datetime.now(UTC).isoformat(),
                    "failures": count,
                }
                try:
                    self._persist_blacklist()
                except OSError:
                    # Continue enforcing the block in memory if storage is unavailable.
                    logging.getLogger(__name__).exception("Unable to persist IP blacklist")
                return AuthDecision(False, status_code=403, message="IP address has been blacklisted after repeated failed authentication attempts.")

            return AuthDecision(False, status_code=401, message="Missing or invalid Authorization bearer token.")

    def _get_valid_tokens(self) -> tuple[str, ...]:
        tokens = list(self.api_keys)
        tokens.extend(self._load_api_keys_from_file())
        return tuple(dict.fromkeys(tokens))

    def _load_api_keys_from_file(self) -> list[str]:
        if self.api_key_file is None:
            return []
        try:
            lines = self.api_key_file.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        except Exception:
            return []

        tokens: list[str] = []
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            tokens.append(line)
        return tokens

    def _matches_token(self, provided_token: str, valid_tokens: tuple[str, ...]) -> bool:
        encoded = provided_token.encode("utf-8")
        for token in valid_tokens:
            if hmac.compare_digest(encoded, token.encode("utf-8")):
                return True
        return False

    def _prune_failures(self, ip: str) -> list[float]:
        cutoff = time() - self.window_seconds
        kept = [stamp for stamp in self._failed_attempts.get(ip, []) if stamp >= cutoff]
        if kept:
            self._failed_attempts[ip] = kept
        else:
            self._failed_attempts.pop(ip, None)
        return kept

    def _load_blacklist(self) -> dict[str, dict[str, object]]:
        try:
            data = json.loads(self.blacklist_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except Exception:
            return {}

        ips = data.get("ips") if isinstance(data, dict) else None
        if not isinstance(ips, dict):
            return {}
        return {
            address: value for ip, value in ips.items()
            if isinstance(value, dict) and (address := canonical_ip(ip)) is not None
        }

    def _persist_blacklist(self) -> None:
        self.blacklist_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": datetime.now(UTC).isoformat(),
            "ips": self._blacklisted_ips,
        }
        temporary_path = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.blacklist_path.parent, delete=False) as handle:
                temporary_path = Path(handle.name)
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            temporary_path.replace(self.blacklist_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


def canonical_ip(value: str | None) -> str | None:
    if not value or "%" in value:
        return None
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def _is_loopback_ip(ip: str) -> bool:
    """Keep local clients recoverable when their configured token changes."""
    if ip.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def _is_blacklist_exempt_ip(ip: str) -> bool:
    """Allow only loopback and this container's direct Docker gateway to recover from bad local tokens."""
    return _is_loopback_ip(ip) or ip in _docker_default_gateway_ips()


@lru_cache(maxsize=1)
def _docker_default_gateway_ips() -> frozenset[str]:
    """Return Docker's directly connected default gateway, not an entire private subnet.

    A host-network client reaches a bridge-network container through this gateway
    (for example ``172.21.0.1``). Trusting only that one address preserves the
    blacklist for LAN and internet clients, even when they use private ranges.
    """
    if not Path("/.dockerenv").exists():
        return frozenset()
    try:
        routes = Path("/proc/net/route").read_text(encoding="utf-8").splitlines()[1:]
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return frozenset()
    gateways: set[str] = set()
    for route in routes:
        fields = route.split()
        if len(fields) < 3 or fields[1] != "00000000":
            continue
        try:
            gateway = int(fields[2], 16).to_bytes(4, byteorder="little")
            gateways.add(str(ipaddress.IPv4Address(gateway)))
        except (ValueError, OverflowError):
            continue
    return frozenset(gateways)


def get_bearer_token(headers: dict[str, str] | object) -> str | None:
    if not hasattr(headers, "get"):
        return None
    authorization = headers.get("Authorization")
    if not isinstance(authorization, str):
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    value = token.strip()
    return value or None
