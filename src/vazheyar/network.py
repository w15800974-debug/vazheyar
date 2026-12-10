"""Network and system proxy resolution respecting GNOME settings and environment variables."""

from __future__ import annotations

import os
from urllib.parse import urlparse

import requests

from .config import AppConfig

try:
    from gi.repository import Gio
except Exception:  # pragma: no cover - fallback when GI is absent
    Gio = None  # type: ignore[assignment]


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:136.0) Gecko/20100101 Firefox/136.0"
)


class NetworkError(RuntimeError):
    """Raised when an HTTP request fails due to connectivity, proxy, or remote error."""


def normalize_proxy_url(proxy_url: str) -> str:
    """Ensure SOCKS schemes resolve DNS through the proxy (socks5h / socks4a)."""
    cleaned = proxy_url.strip()
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme in ("socks", "socks5"):
        return cleaned.replace(f"{parsed.scheme}://", "socks5h://", 1)
    if scheme == "socks4":
        return cleaned.replace(f"{parsed.scheme}://", "socks4a://", 1)
    return cleaned


def _host_in_no_proxy(hostname: str | None, no_proxy: str) -> bool:
    if not hostname or not no_proxy:
        return False
    host = hostname.lower()
    for token in no_proxy.split(","):
        rule = token.strip().lower()
        if not rule:
            continue
        if rule == "*":
            return True
        rule_host = rule.lstrip(".")
        if host == rule_host or host.endswith(f".{rule_host}"):
            return True
    return False


def _env_proxy_for_url(url: str) -> str | None:
    parsed = urlparse(url)
    no_proxy = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    if _host_in_no_proxy(parsed.hostname, no_proxy):
        return None
    scheme = parsed.scheme.lower()
    candidates = [
        f"{scheme}_proxy",
        f"{scheme.upper()}_PROXY",
        "all_proxy",
        "ALL_PROXY",
    ]
    for key in candidates:
        val = os.environ.get(key)
        if val and val.strip():
            return normalize_proxy_url(val)
    return None


def resolve_proxy_for_url(url: str, config: AppConfig) -> tuple[str | None, bool]:
    """Return `(proxy_url_or_None, trust_env)` for the given URL and AppConfig."""
    mode = (config.proxy_mode or "system").strip().lower()
    if mode == "none":
        return None, False

    if mode == "manual":
        normalized = normalize_proxy_url(config.manual_proxy_url)
        return (normalized or None), False

    # mode == "system": query GNOME/GLib ProxyResolver first, then fall back to env vars.
    if Gio is not None:
        try:
            resolver = Gio.ProxyResolver.get_default()
            if resolver is not None and resolver.is_supported():
                proxies = resolver.lookup(url, None)
                for entry in proxies:
                    if entry and entry != "direct://":
                        return normalize_proxy_url(entry), False
        except Exception:
            pass

    env_proxy = _env_proxy_for_url(url)
    if env_proxy:
        return env_proxy, False
    return None, True


def describe_active_proxy(config: AppConfig, sample_url: str = "https://translate.googleapis.com") -> str:
    """Return a clean Persian description of the effective proxy setting."""
    mode = (config.proxy_mode or "system").strip().lower()
    if mode == "none":
        return "بدون پروکسی (اتصال مستقیم)"
    if mode == "manual":
        norm = normalize_proxy_url(config.manual_proxy_url)
        return f"پروکسی دستی: {norm}" if norm else "پروکسی دستی (تنظیم نشده)"
    resolved, _ = resolve_proxy_for_url(sample_url, config)
    if resolved:
        return f"پروکسی سیستم فعال: {resolved}"
    return "تنظیمات سیستم: اتصال مستقیم (بدون پروکسی)"


def http_get_json(
    url: str,
    config: AppConfig,
    params: dict[str, str] | None = None,
    timeout: tuple[float, float] = (4.5, 9.0),
) -> object:
    """Perform an HTTP GET returning parsed JSON while respecting system/manual proxies."""
    proxy_url, trust_env = resolve_proxy_for_url(url, config)
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    session = requests.Session()
    session.trust_env = trust_env
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "application/json, text/plain, */*",
    }
    try:
        resp = session.get(
            url,
            params=params,
            headers=headers,
            proxies=proxies,
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        raise NetworkError(str(exc)) from exc
    except ValueError as exc:
        raise NetworkError(f"Invalid JSON response: {exc}") from exc
    finally:
        session.close()
