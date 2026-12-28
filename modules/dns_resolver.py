import ipaddress
import socket
import threading
import time
from urllib.parse import urlparse

import httpx

import config

_ORIG_GETADDRINFO = socket.getaddrinfo
_INSTALLED = False
_CACHE_LOCK = threading.Lock()
_DNS_CACHE = {}  # (hostname_lower, rtype) -> (expires_at, [ips])
_LOCAL = threading.local()

_TYPE_MAP = {"A": 1, "AAAA": 28}


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _get_doh_hosts(doh_urls) -> set:
    hosts = set()
    for url in doh_urls or []:
        try:
            h = urlparse(url).hostname
            if h:
                hosts.add(h.lower())
        except Exception:
            pass
    return hosts


def clear_dns_cache():
    with _CACHE_LOCK:
        _DNS_CACHE.clear()


def get_doh_wire_url(doh_urls=None) -> str:
    """Return an RFC 8484 wireformat DoH URL for libcurl (CURLOPT_DOH_URL) and Chrome.

    Translates Google's JSON endpoint (/resolve) to its wireformat endpoint (/dns-query).
    Falls back to Cloudflare DoH if none are configured.
    """
    if doh_urls is None:
        doh_urls = getattr(config, "DNS_SERVERS", [])
    for url in doh_urls or []:
        u = (url or "").strip()
        if not u:
            continue
        if "/dns-query" in u:
            return u
    for url in doh_urls or []:
        u = (url or "").strip()
        if "dns.google/resolve" in u:
            return u.replace("/resolve", "/dns-query")
    return "https://cloudflare-dns.com/dns-query"


def resolve_host_doh(hostname: str, rtype: str = "A", doh_urls=None, timeout: float = 5.0):
    """Resolve hostname via configured DNS-over-HTTPS (JSON) endpoints.

    Returns a list of IP address strings, or [] if resolution fails.
    """
    if not hostname or not isinstance(hostname, str):
        return []

    host_lower = hostname.strip().lower()
    if not host_lower or host_lower == "localhost" or host_lower.endswith(".local") or _is_ip_literal(host_lower):
        return []

    if doh_urls is None:
        doh_urls = getattr(config, "DNS_SERVERS", [])
    if not doh_urls or host_lower in _get_doh_hosts(doh_urls):
        return []

    expected_type = _TYPE_MAP.get(rtype.upper())
    if expected_type is None:
        return []

    cache_key = (host_lower, rtype.upper())
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _DNS_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return list(cached[1])

    proxy_url = (getattr(config, "PROXY_URL", "") or "").strip() or None
    for url in doh_urls:
        try:
            get_kwargs = {
                "params": {"name": hostname, "type": rtype.upper()},
                "headers": {"Accept": "application/dns-json"},
                "timeout": timeout,
            }
            if proxy_url:
                get_kwargs["proxy"] = proxy_url
            resp = httpx.get(url, **get_kwargs)
            if resp.status_code != 200:
                continue
            data = resp.json()
            answers = data.get("Answer") or []
            ips = []
            ttls = []
            for ans in answers:
                if ans.get("type") == expected_type and ans.get("data"):
                    ip_str = str(ans["data"]).strip()
                    if _is_ip_literal(ip_str):
                        ips.append(ip_str)
                        ttl = ans.get("TTL")
                        if isinstance(ttl, (int, float)) and ttl > 0:
                            ttls.append(ttl)
            if ips:
                ttl_sec = min(max(min(ttls) if ttls else 300, 60), 3600)
                with _CACHE_LOCK:
                    _DNS_CACHE[cache_key] = (time.monotonic() + ttl_sec, ips)
                return list(ips)
        except Exception:
            continue

    return []


def _doh_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if (
        getattr(_LOCAL, "active", False)
        or not getattr(config, "ENABLE_CUSTOM_DNS", False)
        or not host
        or not isinstance(host, (str, bytes))
    ):
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)

    host_str = host.decode("utf-8", errors="ignore") if isinstance(host, bytes) else host
    host_lower = host_str.strip().lower()
    doh_urls = getattr(config, "DNS_SERVERS", [])
    if (
        not doh_urls
        or not host_lower
        or host_lower == "localhost"
        or host_lower.endswith(".local")
        or _is_ip_literal(host_lower)
        or host_lower in _get_doh_hosts(doh_urls)
    ):
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)

    _LOCAL.active = True
    try:
        results = []
        force_v4 = getattr(config, "FORCE_IPV4", False)
        want_v4 = family in (0, socket.AF_UNSPEC, socket.AF_INET)
        want_v6 = (not force_v4) and family in (0, socket.AF_UNSPEC, socket.AF_INET6)

        if want_v4:
            for ip in resolve_host_doh(host_str, "A", doh_urls=doh_urls):
                try:
                    results.extend(_ORIG_GETADDRINFO(ip, port, socket.AF_INET, type, proto, flags))
                except socket.gaierror:
                    continue

        if want_v6:
            for ip in resolve_host_doh(host_str, "AAAA", doh_urls=doh_urls):
                try:
                    results.extend(_ORIG_GETADDRINFO(ip, port, socket.AF_INET6, type, proto, flags))
                except socket.gaierror:
                    continue

        if results:
            return results
    finally:
        _LOCAL.active = False

    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)


def install_custom_dns() -> bool:
    """Install the DoH-backed socket.getaddrinfo hook if ENABLE_CUSTOM_DNS is True."""
    global _INSTALLED
    if not getattr(config, "ENABLE_CUSTOM_DNS", False):
        return False
    if not _INSTALLED:
        socket.getaddrinfo = _doh_getaddrinfo
        _INSTALLED = True
    return True


def uninstall_custom_dns():
    """Restore the original socket.getaddrinfo."""
    global _INSTALLED
    socket.getaddrinfo = _ORIG_GETADDRINFO
    _INSTALLED = False
