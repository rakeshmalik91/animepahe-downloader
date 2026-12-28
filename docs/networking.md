# Networking, DoH, ECH & Proxy Specification

This document describes the network resilience layer added to **AnimePahe Auto-Downloader** across commits `ed557d6`, `2cf5db9`, and `b74b511`, covering DNS-over-HTTPS (DoH), TLS 1.3 Encrypted Client Hello (ECH), browser-impersonating HTTP requests, optional proxy routing, mirror failure diagnostics, and Chrome DoH fallback configuration.

---

## Summary of Commits

| Commit | Date | Summary |
| :--- | :--- | :--- |
| `ed557d6` | 2026-12-28 | `feat(dns): add configurable DNS-over-HTTPS (DoH) resolver` — added `modules/dns_resolver.py`, `ENABLE_CUSTOM_DNS`, `DNS_SERVERS`, and startup hook in `animepahe_download.py`. |
| `2cf5db9` | 2026-12-28 | `feat(network): add optional PROXY_URL support and clearer mirror failure reasons` — added `PROXY_URL` wiring across CLI, GUI, and DoH requests, plus explicit mirror failure diagnostics in `modules/utils.py`. |
| `b74b511` | 2026-12-28 | `fix(network): use curl_cffi with DoH and TLS 1.3 ECH and enable Chrome DoH` — added `ENABLE_ECH`, `get_doh_wire_url()`, `create_http_client()`, `curl_cffi` cookie/error compatibility, and a DoH-enabled Chrome profile for browser fallback. |

---

## Problem Statement

On networks that filter anime domains, mirror checks can fail at four separate layers:

1. **ISP DNS poisoning** — OS DNS returns sinkhole IPs (e.g., `49.44.79.236` / `2405:200:1607:2820:41::36`) for domains such as `animepahe.pw`, `animepahe.com`, and `animepahe.si`, while unpoisoned domains like `animepahe.org` still redirect (`301`) to `animepahe.pw`.
2. **ISP SNI-based TLS resets (`WinError 10054` / curl error 35)** — Even when connecting to real Cloudflare IPs via DoH, plain TLS sends the target domain in plaintext inside the ClientHello `SNI` extension, causing middleboxes to inject TCP RST packets.
3. **Cloudflare TLS-fingerprint blocking (`403`)** — Non-browser TLS stacks such as `httpx` trigger Cloudflare's hard `Attention Required! | Cloudflare` / `Sorry, you have been blocked` page even when valid cached `cf_clearance` cookies are present.
4. **Browser fallback DNS timeout (`net::ERR_CONNECTION_TIMED_OUT`)** — Launching `undetected_chromedriver` without DoH causes Chrome to follow `animepahe.org → animepahe.pw` using the poisoned OS DNS and time out.

No external software is required to address these layers; `curl_cffi` is already listed in `requirements.txt` and ships `libcurl` with BoringSSL, native DoH (`CURLOPT_DOH_URL`), and native ECH (`CURLOPT_ECH`).

---

## Architecture Overview

```mermaid
flowchart TD
    Startup["animepahe_download.py / gui.py"] --> DoH["install_custom_dns()<br/>(modules/dns_resolver.py)"]
    Startup --> Factory["create_http_client(timeout)<br/>(modules/utils.py)"]

    Factory -->|ENABLE_ECH=True & curl_cffi available| Curl["curl_cffi.requests.Session<br/>impersonate='chrome'<br/>CurlOpt.ECH='true'<br/>CurlOpt.DOH_URL=get_doh_wire_url()<br/>CurlOpt.IPRESOLVE=1 (if FORCE_IPV4)<br/>proxies=PROXY_URL (if set)"]
    Factory -->|fallback| Httpx["httpx.Client<br/>http2=True, follow_redirects=True<br/>proxy=PROXY_URL (if set)"]

    DoH -.->|hooks socket.getaddrinfo| Httpx
    Curl -->|uses cached cookies + matching UA| CF["Cloudflare ECH mirrors<br/>(.pw, .com, .org)"]
    Curl -->|on 403/503 challenge| Browser["get_browser_cookies()<br/>(modules/scraper.py)<br/>temp --user-data-dir Local State DoH"]
```

---

## Configuration (`config.py`)

All settings live in `config.py` (`config.py:38-45`):

| Key | Default | Purpose |
| :--- | :--- | :--- |
| `FORCE_IPV4` | `False` | Forces IPv4 (`CurlOpt.IPRESOLVE = 1` for `curl_cffi`, `local_address="0.0.0.0"` for `httpx`, skips `AAAA` lookups in `dns_resolver.py`). |
| `ENABLE_CUSTOM_DNS` | `True` | Enables DoH resolution in `modules/dns_resolver.py`, `CurlOpt.DOH_URL` on `curl_cffi`, and Chrome's `Local State` DoH config during browser fallback. |
| `ENABLE_ECH` | `True` | Uses `curl_cffi` (`impersonate="chrome"`) with `CurlOpt.ECH = "true"` and DoH instead of `httpx.Client`. |
| `DNS_SERVERS` | `["https://dns.google/resolve", "https://cloudflare-dns.com/dns-query"]` | Ordered DoH endpoints for JSON lookups (`resolve_host_doh`). |
| `PROXY_URL` | `""` | Optional HTTP/HTTPS/SOCKS5 proxy URL (e.g., `"http://127.0.0.1:7890"`). Empty disables proxy routing. |

---

## Component Details

### 1. DNS-over-HTTPS Resolver (`modules/dns_resolver.py`)

Added in `ed557d6`, extended in `2cf5db9` and `b74b511`:

- **`resolve_host_doh(hostname, rtype="A", doh_urls=None, timeout=5.0)`** (`dns_resolver.py:66`):
  - Queries each configured JSON DoH endpoint with `Accept: application/dns-json`.
  - Passes `PROXY_URL` when configured (`2cf5db9`).
  - Validates returned records with `ipaddress.ip_address()` and caches results in memory with TTL clamped to 60–3600 seconds.
  - Skips `localhost`, `*.local`, IP literals, and the DoH endpoints' own hostnames to avoid recursion.
- **`install_custom_dns()` / `uninstall_custom_dns()`** (`dns_resolver.py:181`, `dns_resolver.py:192`):
  - Wraps `socket.getaddrinfo` when `ENABLE_CUSTOM_DNS` is `True` (installed at import time in `animepahe_download.py:79`).
  - Uses a thread-local re-entrancy guard (`_LOCAL.active`) and falls back to the original OS `getaddrinfo` if DoH returns no records.
- **`get_doh_wire_url(doh_urls=None)`** (`dns_resolver.py:45`):
  - Added in `b74b511` because `libcurl`'s `CURLOPT_DOH_URL` and Chrome require **RFC 8484 wireformat** DoH (`application/dns-message`), not Google's JSON `/resolve` API.
  - Prefers any configured URL containing `/dns-query` (e.g., `https://cloudflare-dns.com/dns-query`), translates `https://dns.google/resolve` → `https://dns.google/dns-query` if needed, and falls back to `https://cloudflare-dns.com/dns-query`.
- **`clear_dns_cache()`** (`dns_resolver.py:40`): Clears the in-memory DoH cache (used by tests).

### 2. Shared HTTP Client (`modules/utils.py`, `animepahe_download.py`, `gui.py`)

- **`create_http_client(timeout=15)`** (`utils.py:69`):
  - When `ENABLE_ECH` is `True` and `curl_cffi` is importable, returns a `curl_cffi.requests.Session` configured with:
    - `impersonate="chrome"` to avoid Cloudflare's non-browser TLS fingerprint block.
    - `CurlOpt.ECH = "true"` (opportunistic TLS 1.3 Encrypted Client Hello: encrypts SNI when the domain publishes an `HTTPS` DNS record with an `ech=` config, and falls back to regular TLS otherwise).
    - `CurlOpt.DOH_URL = get_doh_wire_url()` when `ENABLE_CUSTOM_DNS` is `True` (required so `libcurl` fetches the DNS `HTTPS` record carrying the ECH config).
    - `CurlOpt.IPRESOLVE = 1` when `FORCE_IPV4` is `True`.
    - `proxies={"http": proxy_url, "https": proxy_url}` when `PROXY_URL` is non-empty.
  - Falls back to `httpx.Client(http2=True, follow_redirects=True, ...)` when `ENABLE_ECH` is `False` or `curl_cffi` cannot be imported.
  - Used by `animepahe_download.py:145` (`--format-years`), `animepahe_download.py:220` (`main()`), and `gui.py:1241` (`check_mirrors_background()`).
- **Cookie compatibility** (`utils.py:136`):
  - `load_animepahe_session_to_client()` coerces `domain = c.get('domain') or ""` because `curl_cffi`'s `Cookies.set()` raises `AttributeError` on `domain=None`.
- **Mirror failure diagnostics** (`utils.py:292`):
  - `_ensure_working_site_mirror()` maps exceptions to concise reasons when `verbose=True`:
    - `FAIL (connection reset / possible ISP TLS block)` — matches `10054`, `forcibly closed`, `connection reset`, and curl's `connection was reset`.
    - `FAIL (timed out / possible DNS block)` — matches `timed out` and `timeout`.
    - `FAIL (SSL certificate error)` — matches `CERTIFICATE_VERIFY_FAILED` and `ssl certificate`.

### 3. Browser Fallback DoH Profile (`modules/scraper.py`)

Added in `b74b511`:

- In `_get_browser_cookies_unlocked()` (`scraper.py:117-135`), when `ENABLE_CUSTOM_DNS` is `True`, a temporary Chrome `--user-data-dir` (`animepahe_profile_*`) is created with a `Local State` JSON file:
  ```json
  {
    "dns_over_https": {
      "mode": "secure",
      "templates": "https://cloudflare-dns.com/dns-query"
    }
  }
  ```
- This prevents Chrome from hitting poisoned OS DNS (and lets Chrome automatically negotiate ECH) when the user needs to solve a Cloudflare challenge interactively.
- The temporary profile directory is removed in the `finally` block (`scraper.py:330-331`).

---

## Operational Notes

- **Cloudflare ECH mirrors**: `animepahe.pw`, `animepahe.com`, and `animepahe.org` all publish DNS `HTTPS` records with `ech=`, so `CurlOpt.DOH_URL` + `CurlOpt.ECH="true"` reliably avoids SNI-based resets on those domains.
- **`animepahe.si`**: Does not publish an ECH record in DNS (hosted directly on `162.4.84.239` with a Let's Encrypt certificate), so ISP SNI resets can still affect it.
- **Session cookies**: Cached `cf_clearance` cookies are matched with the saved `User-Agent`; when `curl_cffi` matches a browser TLS fingerprint, valid cached sessions succeed immediately with HTTP `200` without launching Chrome.
- **My-IDM integration**: No changes are required in `my-idm` for these commits—CLI flags, backlog output, and log output are unchanged, and `my-idm` launches `animepahe_download.py` with `cwd` set to this repo. Frozen release builds of `animepahe-downloader` bundled with `my-idm` should be rebuilt to include these commits.

---

## Testing

Unit tests live in:
- `tests/test_dns_resolver.py` — covers JSON DoH resolution/caching, recursion guards, `socket.getaddrinfo` hook and OS fallback, disabled config, proxy forwarding, `get_doh_wire_url()`, `create_http_client()` with `curl_cffi` + ECH/DoH/IPv4/proxy, and `httpx.Client` fallback when `ENABLE_ECH=False`.
- `tests/test_main.py` — patches `animepahe_download.create_http_client` across CLI tests.

Run the suite with:
```powershell
python -m pytest tests -q
```
