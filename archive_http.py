"""Credential-aware HTTP access for Trains.com archive content."""
from __future__ import annotations

import os
import time
from urllib.parse import urljoin, urlsplit

import requests


class UnsafeURL(ValueError):
    """A request URL or redirect is outside the credential policy."""


def _media_hosts() -> set[str]:
    return {item.strip().lower().rstrip(".") for item in os.environ.get("TRAINS_MEDIA_HOSTS", "").split(",") if item.strip()}


def _host(url: str) -> str:
    try:
        parts = urlsplit(url)
        if chr(92) in parts.netloc or any(ord(c) < 32 for c in url):
            raise UnsafeURL("Invalid URL characters")
        if parts.scheme.lower() != "https" or not parts.hostname:
            raise UnsafeURL("Only HTTPS archive URLs are allowed")
        if parts.username is not None or parts.password is not None:
            raise UnsafeURL("URLs containing credentials are not allowed")
        if parts.port not in (None, 443):
            raise UnsafeURL("Non-standard URL ports are not allowed")
        return parts.hostname.lower().rstrip(".")
    except ValueError as exc:
        raise UnsafeURL("Invalid or unsafe URL") from exc


def is_approved_media_url(url: str) -> bool:
    """Return whether an HTTPS URL is approved for anonymous media access."""
    try:
        host = _host(url)
    except UnsafeURL:
        return False
    return host in {"trains.com", "www.trains.com"} or host in _media_hosts()


def _cookie_matches(cookie: dict, host: str, path: str) -> bool:
    name, value = cookie.get("name"), cookie.get("value")
    if name is None or value is None:
        return False
    name, value = str(name), str(value)
    if not name or any(ord(char) < 0x21 or ord(char) >= 0x7f or char in '()<>@,;:\\"/[]?={}\t' for char in name):
        return False
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in value):
        return False
    domain = str(cookie.get("domain") or "www.trains.com").lower().lstrip(".").rstrip(".")
    host_only = bool(cookie.get("hostOnly", not str(cookie.get("domain") or "").startswith(".")))
    if host_only and host != domain:
        return False
    if not host_only and host != domain and not host.endswith("." + domain):
        return False
    cookie_path = str(cookie.get("path") or "/")
    if not cookie_path.startswith("/"):
        cookie_path = "/"
    if not path.startswith(cookie_path):
        return False
    if len(path) > len(cookie_path) and not cookie_path.endswith("/") and path[len(cookie_path)] != "/":
        return False
    try:
        expiry = cookie.get("expiry")
        if expiry is not None and float(expiry) <= time.time():
            return False
    except (TypeError, ValueError, OverflowError):
        return False
    return True


class TrainsSession:
    """Small requests-compatible client that validates every redirect hop."""

    def __init__(self, cookies=()):
        if isinstance(cookies, dict):
            # Legacy callers may provide a flat cookie mapping. Restrict these
            # to the primary host because their original browser scope is lost.
            self.cookies = [
                {"name": name, "value": value, "domain": "www.trains.com", "hostOnly": True}
                for name, value in cookies.items()
            ]
        else:
            self.cookies = [dict(cookie) for cookie in (cookies or ()) if isinstance(cookie, dict)]
        self.headers = {"User-Agent": "Mozilla/5.0 (compatible; TrainsArchive/1.0)"}

    def get(self, url, *, media=False, **kwargs):
        current = str(url)
        supplied_headers = dict(self.headers)
        supplied_headers.update(kwargs.pop("headers", {}) or {})
        # Callers cannot smuggle credentials through a header or requests' auth
        # option. Cookies are attached below only after host/path checks.
        supplied_headers = {
            key: value for key, value in supplied_headers.items()
            if str(key).lower() not in {"cookie", "authorization", "proxy-authorization"}
        }
        timeout = kwargs.pop("timeout", 120)
        stream = kwargs.pop("stream", False)
        max_redirects = int(kwargs.pop("max_redirects", 10))
        if kwargs.pop("allow_redirects", False) not in (False, None):
            # Redirect handling is always performed here, after validating each hop.
            pass
        if "cookies" in kwargs:
            kwargs.pop("cookies")
        kwargs.pop("auth", None)
        for hop in range(max_redirects + 1):
            host = _host(current)
            approved_external = host in _media_hosts()
            if host not in {"trains.com", "www.trains.com"} and not (media and approved_external):
                raise UnsafeURL("URL host is outside the approved Trains.com scope")
            cookies = {}
            if host in {"trains.com", "www.trains.com"}:
                path = urlsplit(current).path or "/"
                cookies = {
                    str(cookie["name"]): str(cookie["value"])
                    for cookie in self.cookies
                    if _cookie_matches(cookie, host, path)
                }
            response = requests.get(
                # Supplying an explicit no-op auth handler prevents implicit .netrc credentials.
                current, cookies=cookies, headers=supplied_headers, auth=lambda request: request,
                timeout=timeout, stream=stream, allow_redirects=False, **kwargs,
            )
            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            location = response.headers.get("Location")
            if not location:
                return response
            response.close()
            if hop >= max_redirects:
                raise UnsafeURL("Too many redirects")
            current = urljoin(current, location)
        raise UnsafeURL("Too many redirects")

    def close(self):
        """Compatibility with requests.Session users; this client holds no pool."""
        return None
