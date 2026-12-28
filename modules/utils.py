import re
import os
import posixpath
import sys
import time
import socket
import webbrowser
import httpx
import cloudscraper
import requests
import sqlite3
from tqdm import tqdm
import concurrent.futures
import threading
from datetime import datetime
import config

PROMPT_HANDLER = None

def set_prompt_handler(handler):
    global PROMPT_HANDLER
    PROMPT_HANDLER = handler

def prompt_user(prompt_text, default="n"):
    global PROMPT_HANDLER
    if PROMPT_HANDLER is not None:
        try:
            res = PROMPT_HANDLER(prompt_text, default)
            return res.strip().lower() if isinstance(res, str) else res
        except Exception as e:
            log_debug(f"Prompt handler error: {e}")
            return default
    try:
        return input(prompt_text).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return default

def log_debug(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n"
    try:
        content = ""
        if os.path.exists(config.LOG_PATH):
            with open(config.LOG_PATH, "r", encoding="utf-8") as f:
                content = f.read()
        with open(config.LOG_PATH, "w", encoding="utf-8") as f:
            f.write(line + content)
    except Exception:
        pass

_mirror_update_callbacks = []

def register_mirror_callback(cb):
    if cb not in _mirror_update_callbacks:
        _mirror_update_callbacks.append(cb)

def unregister_mirror_callback(cb):
    if cb in _mirror_update_callbacks:
        _mirror_update_callbacks.remove(cb)

def notify_mirror_update(site_type, is_ok, url=None):
    for cb in _mirror_update_callbacks:
        try:
            cb(site_type, is_ok, url)
        except Exception:
            pass

_mirror_check_lock = threading.Lock()

def create_http_client(timeout=15):
    """Create the shared HTTP client.

    When ENABLE_ECH is True and curl_cffi is available, returns a Chrome-impersonating
    curl_cffi Session configured with DoH + TLS 1.3 Encrypted Client Hello (ECH) so
    ISP SNI resets and Cloudflare TLS-fingerprint blocks are avoided.
    Falls back to httpx.Client otherwise.
    """
    proxy_url = (getattr(config, "PROXY_URL", "") or "").strip() or None
    force_ipv4 = bool(getattr(config, "FORCE_IPV4", False))
    enable_doh = bool(getattr(config, "ENABLE_CUSTOM_DNS", False))
    enable_ech = bool(getattr(config, "ENABLE_ECH", True))

    if enable_ech:
        try:
            from curl_cffi import requests as curl_requests, CurlOpt
            from .dns_resolver import get_doh_wire_url

            curl_options = {
                CurlOpt.ECH: "true",
            }
            if enable_doh:
                curl_options[CurlOpt.DOH_URL] = get_doh_wire_url()
            if force_ipv4:
                curl_options[CurlOpt.IPRESOLVE] = 1  # CURL_IPRESOLVE_V4

            session_kwargs = {
                "impersonate": "chrome",
                "curl_options": curl_options,
                "timeout": timeout,
            }
            if proxy_url:
                session_kwargs["proxies"] = {"http": proxy_url, "https": proxy_url}

            session = curl_requests.Session(**session_kwargs)
            log_debug(
                f"Created curl_cffi HTTP client (ECH=true, DoH={curl_options.get(CurlOpt.DOH_URL, 'off')}, "
                f"IPv4={force_ipv4}, proxy={'on' if proxy_url else 'off'})"
            )
            return session
        except Exception as e:
            log_debug(f"Falling back to httpx.Client (curl_cffi unavailable): {e}")

    transport = httpx.HTTPTransport(local_address="0.0.0.0") if force_ipv4 else None
    client_kwargs = {"http2": True, "transport": transport, "timeout": timeout, "follow_redirects": True}
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    return httpx.Client(**client_kwargs)


def load_animepahe_session_to_client(client, target_domain=None):
    """Loads cached Cloudflare session cookies and User-Agent from DB to the httpx client."""
    from .db import get_animepahe_session
    from urllib.parse import urlparse
    try:
        cookies, ua = get_animepahe_session()
        if cookies:
            target_domains = set()
            if target_domain:
                target_domains.add(target_domain.lstrip('.'))
            for m in getattr(config, 'ANIMEPAHE_URLS', []):
                try:
                    target_domains.add(urlparse(m).netloc.lstrip('.'))
                except Exception:
                    pass

            for c in cookies:
                domain = c.get('domain') or ""
                try:
                    client.cookies.set(c['name'], c['value'], domain=domain)
                except Exception:
                    pass
                for td in target_domains:
                    try:
                        client.cookies.set(c['name'], c['value'], domain=td)
                    except Exception:
                        pass
            log_debug("Loaded cached AnimePahe session cookies.")
        if ua:
            client.headers.update({"User-Agent": ua})
            if not getattr(config, 'USER_AGENT', None) or config.USER_AGENT != ua:
                config.USER_AGENT = ua
    except Exception as e:
        log_debug(f"Failed to load AnimePahe session: {e}")

def ensure_working_mirror(client, verbose=False, exclude_mirror=None):
    if exclude_mirror is not None:
        return _ensure_working_site_mirror(client, "animepahe", verbose, exclude_mirror=exclude_mirror)
    return _ensure_working_site_mirror(client, "animepahe", verbose)

def ensure_working_kwik_mirror(client, verbose=False, exclude_mirror=None):
    if exclude_mirror is not None:
        return _ensure_working_site_mirror(client, "kwik", verbose, exclude_mirror=exclude_mirror)
    return _ensure_working_site_mirror(client, "kwik", verbose)

def ensure_working_jikan_mirror(client, verbose=False):
    return _ensure_working_site_mirror(client, "jikan", verbose)

def ensure_working_anilist_mirror(client, verbose=False):
    return _ensure_working_site_mirror(client, "anilist", verbose)

def ensure_working_kitsu_mirror(client, verbose=False):
    return _ensure_working_site_mirror(client, "kitsu", verbose)

def _ensure_working_site_mirror(client, site_type, verbose=False, exclude_mirror=None):
    """Generic mirror checker for AnimePahe, Kwik, Jikan, AniList, or Kitsu."""
    with _mirror_check_lock:
        from .db import get_last_working_mirror, save_working_mirror
        
        if site_type == "animepahe":
            load_animepahe_session_to_client(client)
            # First priority: check database for last known working mirror
            last_working = get_last_working_mirror("animepahe")
            mirrors = config.ANIMEPAHE_URLS.copy()
            current_url = getattr(config, "ANIMEPAHE_URL", last_working or mirrors[0])
            display_name = "AnimePahe"
        elif site_type == "jikan":
            last_working = get_last_working_mirror("jikan")
            mirrors = getattr(config, "JIKAN_API_URLS", ["https://api.jikan.moe/v4"]).copy()
            current_url = getattr(config, "JIKAN_API_URL", last_working or mirrors[0])
            display_name = "Jikan"
        elif site_type == "anilist":
            last_working = get_last_working_mirror("anilist")
            mirrors = getattr(config, "ANILIST_API_URLS", ["https://graphql.anilist.co"]).copy()
            current_url = getattr(config, "ANILIST_API_URL", last_working or mirrors[0])
            display_name = "AniList"
        elif site_type == "kitsu":
            last_working = get_last_working_mirror("kitsu")
            mirrors = getattr(config, "KITSU_API_URLS", ["https://kitsu.io/api/edge"]).copy()
            current_url = getattr(config, "KITSU_API_URL", last_working or mirrors[0])
            display_name = "Kitsu"
        else:
            last_working = get_last_working_mirror("kwik")
            mirrors = config.KWIK_URLS.copy()
            current_url = getattr(config, "KWIK_URL", last_working or mirrors[0])
            display_name = "Kwik"

        if verbose: tqdm.write(f"Checking {display_name} mirrors...", file=sys.stdout)
        
        # Priority order: current_url, last_working (if different), then others
        ordered_mirrors = []
        if current_url: ordered_mirrors.append(current_url)
        if last_working and last_working not in ordered_mirrors:
            ordered_mirrors.append(last_working)
        
        for m in mirrors:
            if m not in ordered_mirrors:
                ordered_mirrors.append(m)

        if exclude_mirror:
            clean_exclude = exclude_mirror.rstrip('/')
            ordered_mirrors = [m for m in ordered_mirrors if m.rstrip('/') != clean_exclude] + [m for m in ordered_mirrors if m.rstrip('/') == clean_exclude]

        working_mirror_found = False
        first_cf_blocked_mirror = None
        for mirror in ordered_mirrors:
            try:
                if site_type == "animepahe":
                    try:
                        from urllib.parse import urlparse
                        host = urlparse(mirror).netloc
                        load_animepahe_session_to_client(client, target_domain=host)
                    except Exception:
                        pass
                if verbose: tqdm.write(f" - {mirror.replace('https://', '')}...", end=' ', file=sys.stdout)
                headers = {
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.5",
                    "Referer": f"{mirror}/"
                }
                res = client.get(mirror, headers=headers, timeout=10)
                
                if res.status_code in (403, 503) and site_type == "animepahe":
                    if not first_cf_blocked_mirror:
                        first_cf_blocked_mirror = mirror
                        
                # AnimePahe returns 403 for Cloudflare challenges. We only accept status < 400.
                is_ok = res.status_code < 400 if site_type == "animepahe" else res.status_code < 500
                if is_ok:
                    if hasattr(res.url, 'scheme'):
                        # httpx style
                        path = getattr(res.url, 'path', '')
                        final_url = f"{res.url.scheme}://{res.url.host}{path}".rstrip('/')
                        host = res.url.host
                    else:
                        # requests/cloudscraper style
                        from urllib.parse import urlparse
                        parsed = urlparse(res.url)
                        final_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip('/')
                        host = parsed.netloc

                    if verbose: 
                        if final_url.rstrip('/') != mirror.rstrip('/'):
                            tqdm.write(f"OK (redirected to {host})", file=sys.stdout)
                        else:
                            tqdm.write("OK", file=sys.stdout)
                    
                    # Save as working mirror in DB
                    save_working_mirror(site_type, mirror)
                    
                    if site_type == "animepahe":
                        config.ANIMEPAHE_URL = final_url
                        client.cookies.set("__ddg2_", "", domain=host)
                        client.headers.update({"Referer": f"{final_url}/"})
                    elif site_type == "jikan":
                        config.JIKAN_API_URL = final_url
                    elif site_type == "anilist":
                        config.ANILIST_API_URL = final_url
                    elif site_type == "kitsu":
                        config.KITSU_API_URL = final_url
                    else:
                        config.KWIK_URL = final_url
                    
                    log_debug(f"Selected working {display_name} mirror: {final_url} (was {mirror})")
                    working_mirror_found = True
                    notify_mirror_update(site_type, True, final_url)
                    return True
                else:
                    if verbose: tqdm.write(f"FAIL ({res.status_code})", file=sys.stdout)
            except Exception as e:
                err_str = str(e)
                if verbose:
                    err_low = err_str.lower()
                    if "10054" in err_str or "forcibly closed" in err_low or "connection reset" in err_low or "connection was reset" in err_low:
                        tqdm.write("FAIL (connection reset / possible ISP TLS block)", file=sys.stdout)
                    elif "timed out" in err_low or "timeout" in err_low:
                        tqdm.write("FAIL (timed out / possible DNS block)", file=sys.stdout)
                    elif "CERTIFICATE_VERIFY_FAILED" in err_str or "ssl certificate" in err_low:
                        tqdm.write("FAIL (SSL certificate error)", file=sys.stdout)
                    else:
                        tqdm.write("FAIL", file=sys.stdout)
                log_debug(f"{display_name} mirror {mirror} failed: {e}")
                continue
        
        if site_type == "animepahe" and not working_mirror_found and first_cf_blocked_mirror:
            bypass_target = first_cf_blocked_mirror
            try:
                from .scraper import get_browser_cookies
                from .db import save_animepahe_session
                tqdm.write(f"\nAll mirrors return 403. Opening browser to solve Cloudflare challenge...", file=sys.stdout)
                cookies, ua, _ = get_browser_cookies(bypass_target)
                if cookies and ua:
                    save_animepahe_session(cookies, ua)
                    if hasattr(config, 'USER_AGENT'):
                        config.USER_AGENT = ua

                    # Reset idle connection pool on client to avoid WinError 10054 (stale socket)
                    try:
                        if hasattr(client, '_transport') and hasattr(client._transport, '_pool'):
                            client._transport._pool.close()
                    except Exception:
                        pass

                    candidate_mirrors = [bypass_target] + [m for m in ordered_mirrors if m.rstrip('/') != bypass_target.rstrip('/')]
                    for candidate in candidate_mirrors:
                        from urllib.parse import urlparse
                        host = urlparse(candidate).netloc
                        load_animepahe_session_to_client(client, target_domain=host)
                        
                        if verbose: tqdm.write(f" - {candidate.replace('https://', '')} (after bypass)...", end=' ', file=sys.stdout)
                        headers = {
                            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                            "Accept-Language": "en-US,en;q=0.5",
                            "Referer": f"{candidate}/"
                        }
                        
                        for attempt in range(2):
                            try:
                                res = client.get(candidate, headers=headers, timeout=12)
                                if res.status_code < 400:
                                    if hasattr(res.url, 'scheme'):
                                        path = getattr(res.url, 'path', '')
                                        final_url = f"{res.url.scheme}://{res.url.host}{path}".rstrip('/')
                                        final_host = res.url.host
                                    else:
                                        parsed = urlparse(res.url)
                                        final_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip('/')
                                        final_host = parsed.netloc

                                    if verbose: tqdm.write("OK", file=sys.stdout)
                                    save_working_mirror("animepahe", candidate)
                                    config.ANIMEPAHE_URL = final_url
                                    client.cookies.set("__ddg2_", "", domain=final_host)
                                    client.headers.update({"Referer": f"{final_url}/"})
                                    log_debug(f"Selected working AnimePahe mirror after bypass: {final_url} (was {candidate})")
                                    notify_mirror_update(site_type, True, final_url)
                                    return True
                                else:
                                    if attempt == 1 and verbose:
                                        tqdm.write(f"FAIL ({res.status_code})", file=sys.stdout)
                            except Exception as ce:
                                try:
                                    if hasattr(client, '_transport') and hasattr(client._transport, '_pool'):
                                        client._transport._pool.close()
                                except Exception:
                                    pass
                                if attempt == 1:
                                    if verbose: tqdm.write("FAIL", file=sys.stdout)
                                    log_debug(f"AnimePahe post-bypass mirror {candidate} failed: {ce}")
                                else:
                                    time.sleep(0.5)
            except Exception as e:
                log_debug(f"AnimePahe browser bypass failed: {e}")
                
        notify_mirror_update(site_type, False, None)
        return False

def normalize_path(path):
    """Normalize colons, slashes and case for robust comparison."""
    if not path: return ""
    # Replace all colon variations with spaces
    n = path.replace('：', ' ').replace(':', ' ').lower()
    # Collapse multiple spaces and handle path separators
    n = re.sub(r'\s+', ' ', n).strip()
    # Separator-agnostic: a tracking DB written on Windows must still
    # fuzzy-match when read on POSIX (and vice versa), so fold
    # backslashes to slashes and normalize with posixpath on every OS
    # instead of os.path.normpath (which treats '\' as a literal
    # character on POSIX and never matches the '/' form).
    n = n.replace('\\', '/')
    return posixpath.normpath(n)

def get_latest_episode_local(folder):
    if not os.path.exists(folder): return -1
    max_ep = -1
    patterns = [r' - (\d+)', r'_-_(\d+)_', r'Episode (\d+)', r'\[(\d+)\]', r'\((\d+)\)']
    for root, dirs, files in os.walk(folder):
        for f in files:
            for pattern in patterns:
                match = re.search(pattern, f)
                if match:
                    try:
                        ep = int(match.group(1))
                        if ep > max_ep: max_ep = ep
                        break 
                    except ValueError: continue
    return max_ep

def is_episode_already_present(folder, ep_num, anime_title):
    """Check if a specific episode number exists anywhere in the folder tree."""
    # Stricter patterns to avoid matching "Season 4" as "Episode 4"
    num_patterns = [
        rf'_-_0*{ep_num}_',           # AnimePahe style
        rf'\s-\s0*{ep_num}(?:\s|\[)', # common " - 04" style
        rf'Episode\s+0*{ep_num}\b',   # "Episode 04" style
        rf'\[0*{ep_num}\]',           # "[04]" style
        rf'\(0*{ep_num}\)'            # "(04)" style
    ]
    for root, dirs, files in os.walk(folder):
        for f in files:
            if not (f.lower().endswith('.mp4') or f.lower().endswith('.mkv')):
                continue
            for patt in num_patterns:
                if re.search(patt, f, re.IGNORECASE):
                    return True
    return False

def detect_lang_from_files(folder_path):
    """Detect language preference from existing filenames. Returns 'en', 'jap', or None."""
    eng_indicators = ['eng_dub', 'eng.dub', 'english', 'yameii', '_eng_', '.eng.']
    jap_indicators = ['subsplease', 'judas', 'erai-raws', '_jpn_', '_jap_', 'horriblesubs']
    for root, _, files in os.walk(folder_path):
        for f in files:
            if not (f.endswith('.mp4') or f.endswith('.mkv')): continue
            fl = f.lower()
            for ind in eng_indicators:
                if ind in fl: return 'en'
            for ind in jap_indicators:
                if ind in fl: return 'jap'
    return None

def send_windows_notification(title, message, folder_path=None):
    if os.name != 'nt':
        return
    if not getattr(config, 'ENABLE_NOTIFICATIONS', True):
        return
    try:
        import subprocess
        import base64
        
        if folder_path:
            folder_path_escaped = folder_path.replace('"', '""').replace("'", "''")
            click_action = f"""
            $action = {{
                Start-Process -FilePath "explorer.exe" -ArgumentList '"{folder_path_escaped}"'
                $global:clicked = $true
            }}
            Register-ObjectEvent -InputObject $notify -EventName BalloonTipClicked -Action $action | Out-Null
            """
        else:
            click_action = ""

        ps_script = f"""
        Add-Type -AssemblyName System.Windows.Forms
        $notify = New-Object System.Windows.Forms.NotifyIcon
        $notify.Icon = [System.Drawing.SystemIcons]::Information
        $notify.Visible = $true
        
        {click_action}
        
        $notify.ShowBalloonTip(5000, "{title}", "{message}", [System.Windows.Forms.ToolTipIcon]::None)
        
        $global:clicked = $false
        $timeout = [DateTime]::Now.AddSeconds(7)
        while (([DateTime]::Now -lt $timeout) -and (-not $global:clicked)) {{
            [System.Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 100
        }}
        
        $notify.Visible = $false
        $notify.Dispose()
        """
        encoded = base64.b64encode(ps_script.encode('utf-16le')).decode('utf-8')
        subprocess.Popen(['powershell', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded], 
                         creationflags=subprocess.CREATE_NO_WINDOW)
    except Exception as e:
        log_debug(f"Failed to send notification: {e}")

def is_season_folder_name(name):
    """
    Returns True if the given folder name represents a season, part, cour, OVA, special, or movie subfolder.
    """
    if not name:
        return False
    # Strip any trailing year tag if accidentally present (e.g. "Season 1 (2020)")
    clean_name = re.sub(r'\s*\(\d{4}(?:-\d{4}|-)?\)$', '', name.strip())
    
    patterns = [
        r'^(?:Season|S|Part|Cour)\s*\d+$',
        r'^\d+(?:st|nd|rd|th)\s*Season$',
        r'^(?:Season|S)\s*\d+(?:\s*(?:Part|Cour)\s*\d+)?$',
        r'^(?:Part|Cour)\s*\d+$',
        r'^(?:OVA|OVAs|Special|Specials|Movie|Movies)$'
    ]
    return any(re.match(p, clean_name, re.IGNORECASE) for p in patterns)


def extract_season_number(text):
    """
    Extract season number from various formats:
    - "Season 3" → 3
    - "S 3" → 3
    - "2nd Season" → 2
    - "Second Season" → 2
    - "3rd Season" → 3
    - "Third Season" → 3
    - "Season 3 Part 2" → 3
    Returns int or None if not found.
    """
    if not text:
        return None
    
    text = text.strip()
    
    # Pattern 1: "Season N", "S N", "Season N Part M", "S N Part M"
    match = re.search(r'(?:Season|S)\s*(\d+)', text, re.IGNORECASE)
    if match:
        return int(match.group(1))
    
    # Pattern 2: "Nth Season", "Nnd Season", "Nrd Season", "Nst Season"
    match = re.search(r'(\d+)(?:st|nd|rd|th)\s*Season', text, re.IGNORECASE)
    if match:
        return int(match.group(1))
    
    # Pattern 3: "First Season", "Second Season", "Third Season", etc.
    ordinal_words = {
        'first': 1, 'second': 2, 'third': 3, 'fourth': 4, 'fifth': 5,
        'sixth': 6, 'seventh': 7, 'eighth': 8, 'ninth': 9, 'tenth': 10,
        'eleventh': 11, 'twelfth': 12, 'thirteenth': 13, 'fourteenth': 14,
        'fifteenth': 15, 'sixteenth': 16, 'seventeenth': 17, 'eighteenth': 18,
        'nineteenth': 19, 'twentieth': 20
    }
    for word, num in ordinal_words.items():
        if re.search(rf'\b{word}\s*Season\b', text, re.IGNORECASE):
            return num
    
    return None


def parse_year_tag(start_year, end_year=None, status=None, is_ongoing=False):
    """
    Format year tag string:
    - (2020)
    - (2020-2024)
    - (2020-)
    """
    if not start_year:
        return ""
    try:
        sy = int(start_year)
    except (ValueError, TypeError):
        return ""
        
    ey = None
    if end_year:
        try:
            ey = int(end_year)
        except (ValueError, TypeError):
            ey = None
            
    ongoing = is_ongoing
    if status and isinstance(status, str):
        st_lower = status.lower()
        if any(x in st_lower for x in ['currently airing', 'releasing', 'ongoing']):
            ongoing = True
            
    if ongoing and (ey is None or ey >= datetime.now().year):
        return f"({sy}-)"
    elif ey and ey != sy:
        return f"({sy}-{ey})"
    else:
        return f"({sy})"

def format_anime_folder_name(folder_name, year_tag=""):
    """
    Appends year_tag at end of anime folder name if not already there.
    Ensures year_tag is NOT added to season folders (and strips year from season folders if present).
    """
    if not folder_name:
        return folder_name
        
    folder_name = folder_name.strip()
    
    # If folder is a season folder (e.g. "Season 1"), never add year and strip year if present
    if is_season_folder_name(folder_name):
        return re.sub(r'\s*\(\d{4}(?:-\d{4}|-)?\)$', '', folder_name).strip()
        
    if not year_tag:
        return folder_name
        
    year_tag = year_tag.strip()
    
    # Check if folder_name already ends with a valid year tag format: (2020), (2020-2024), (2020-)
    if re.search(r'\(\d{4}(?:-\d{4}|-)?\)$', folder_name):
        return folder_name
        
    return f"{folder_name} {year_tag}".strip()

def get_anime_parent_folder(folder_path):
    """
    Finds the main anime directory path for folder_path.
    """
    if not folder_path:
        return folder_path
        
    base = os.path.abspath(getattr(config, 'BASE_DOWNLOAD_DIR', ''))
    folder_abs = os.path.abspath(folder_path)
    
    if not base or not folder_abs.startswith(base + os.sep):
        if is_season_folder_name(os.path.basename(folder_abs)):
            return os.path.dirname(folder_abs)
        return folder_abs
        
    rel = folder_abs[len(base):].strip('\\/')
    parts = [p for p in rel.split(os.sep) if p]
    
    if len(parts) >= 2 and is_season_folder_name(parts[-1]):
        return os.path.dirname(folder_abs)
    elif len(parts) >= 2:
        return os.path.join(base, parts[0])
    else:
        return folder_abs

def fetch_jikan_year(client, anime_title):
    """
    Queries Jikan (MAL) API for anime_title and returns release year as int or None.
    """
    if not anime_title or not client:
        return None
    try:
        clean_q = re.sub(r'\s*\(\d{4}[^)]*\)', '', anime_title).strip()
        clean_q = clean_q.replace('：', ' ').replace(':', ' ')
        jikan_base = getattr(config, 'JIKAN_API_URL', 'https://api.jikan.moe/v4')
        url = f"{jikan_base}/anime?q={clean_q}&limit=1"
        res = client.get(url, timeout=10)
        if res.status_code == 200:
            jdata = res.json()
            if jdata and jdata.get('data'):
                item = jdata['data'][0]
                if item.get('year'):
                    return int(item['year'])
                aired_prop = item.get('aired', {}).get('prop', {}).get('from', {})
                if aired_prop and aired_prop.get('year'):
                    return int(aired_prop['year'])
    except Exception as e:
        log_debug(f"Jikan API year fetch error: {e}")
    return None

def extract_year_from_title(title):
    """
    Extracts release year from an official AnimePahe title string if present (e.g. 'Ranma ½ (2024)' -> 2024).
    """
    if not title:
        return None
    m = re.findall(r'\b(?:19|20)\d{2}\b', str(title))
    if m:
        try:
            return int(m[0])
        except (ValueError, TypeError):
            pass
    return None

def format_manual_year(year_val):
    """
    Validates and formats a manual year string: e.g. 2024 -> '(2024)', '(2020-2024)' -> '(2020-2024)'.
    """
    if not year_val:
        return ""
    y_str = str(year_val).strip()
    if not y_str.startswith('(') and not y_str.endswith(')'):
        return f"({y_str})"
    return y_str

def is_franchise_match(base_title, candidate_title):
    """
    Checks if candidate_title belongs to the same franchise as base_title,
    filtering out unrelated fuzzy search matches.
    """
    if not base_title or not candidate_title:
        return False
    import Levenshtein

    def _norm(s):
        s = re.sub(r'\s*\(\d{4}(?:-\d{4}|-)?\)', '', s)
        s = re.sub(r'(?:Season|S)\s*\d+', '', s, flags=re.IGNORECASE)
        s = re.sub(r'[^a-z0-9 ]', ' ', s.lower())
        return re.sub(r'\s+', ' ', s).strip()

    b_clean = _norm(base_title)
    c_clean = _norm(candidate_title)
    if not b_clean or not c_clean:
        return False
    if c_clean.startswith(b_clean) or b_clean.startswith(c_clean):
        return True
    if Levenshtein.ratio(b_clean, c_clean) >= 0.7:
        return True
    return False

def ensure_folder_year(folder_path, anime_title=None, anime_id=None, meta=None, client=None,
                       manual_year=None, add_years=None, update_years=None):
    """
    Renames top-level anime folder to include release year tag at the end.
    - If manual_year is given, overrides all and applies it.
    - If folder already has year tag: keeps it unless update_years=True or manual_year is given.
    - If folder lacks year tag: adds year if add_years=True (defaults True).
    - If single-season folder: fetches year for that specific anime entry.
    - If multi-season folder: gathers years from all matching franchise seasons and formats as
      (oldest-latest) or (oldest-) if still airing.
    - Fallbacks: AnimePahe -> Jikan/MAL API -> AnimePahe official title string.
    Ensures season subfolders do NOT have year tag appended.
    Returns updated folder_path.
    """
    if not folder_path or not os.path.exists(folder_path):
        return folder_path

    if add_years is None:
        add_years = getattr(config, 'ADD_YEARS', getattr(config, 'ENABLE_YEAR_TAGS', True))
    if update_years is None:
        update_years = getattr(config, 'UPDATE_YEARS', False)

    if not manual_year and not add_years and not update_years:
        return folder_path

    # Clean season folder name if it accidentally has a year tag attached
    folder_name = os.path.basename(folder_path)
    parent_dir = os.path.dirname(folder_path)
    if is_season_folder_name(folder_name):
        clean_season_name = format_anime_folder_name(folder_name, "")
        if clean_season_name != folder_name:
            new_season_path = os.path.join(parent_dir, clean_season_name)
            if not os.path.exists(new_season_path):
                try:
                    os.rename(folder_path, new_season_path)
                    from .db import rename_tracked_folder
                    rename_tracked_folder(folder_path, new_season_path)
                    folder_path = new_season_path
                except Exception as e:
                    log_debug(f"Error cleaning season folder name: {e}")

    target_anime_folder = get_anime_parent_folder(folder_path)
    if not os.path.exists(target_anime_folder):
        return folder_path

    anime_folder_name = os.path.basename(target_anime_folder)
    anime_parent_dir = os.path.dirname(target_anime_folder)

    has_existing_year = bool(re.search(r'\((?:19|20)\d{2}(?:-(?:19|20)\d{2}|-)?\)$', anime_folder_name))

    # If folder already contains a year, don't change it unless update_years or manual_year is passed
    if has_existing_year and not update_years and not manual_year:
        return folder_path

    # If folder lacks a year and add_years is false, don't add it
    if not has_existing_year and not add_years and not update_years and not manual_year:
        return folder_path

    clean_anime_title = re.sub(r'\s*\(\d{4}(?:-\d{4}|-)?\)$', '', anime_folder_name).strip()

    # Manual year specified
    if manual_year:
        year_tag = format_manual_year(manual_year)
        new_anime_folder_name = f"{clean_anime_title} {year_tag}".strip()
        if new_anime_folder_name != anime_folder_name:
            new_anime_path = os.path.join(anime_parent_dir, new_anime_folder_name)
            if not os.path.exists(new_anime_path):
                try:
                    os.rename(target_anime_folder, new_anime_path)
                    from .db import rename_tracked_folder
                    rename_tracked_folder(target_anime_folder, new_anime_path)
                    log_debug(f"Renamed anime folder with manual year tag: '{anime_folder_name}' -> '{new_anime_folder_name}'")
                    if os.path.abspath(folder_path) == os.path.abspath(target_anime_folder):
                        return new_anime_path
                    else:
                        rel_sub = os.path.relpath(folder_path, target_anime_folder)
                        return os.path.join(new_anime_path, rel_sub)
                except Exception as e:
                    log_debug(f"Error renaming anime folder: {e}")
        return folder_path

    # Check if target anime folder contains multiple season subdirectories
    season_subdirs = []
    try:
        if os.path.exists(target_anime_folder):
            season_subdirs = [
                s for s in os.listdir(target_anime_folder)
                if os.path.isdir(os.path.join(target_anime_folder, s)) and is_season_folder_name(s)
            ]
    except Exception:
        pass
    folder_season_num = extract_season_number(folder_name)
    is_multi_season = (len(season_subdirs) > 1) or (folder_season_num is not None and folder_season_num > 1)

    year_tag = ""

    if is_multi_season:
        # Multi-season folder: search AnimePahe for all seasons of this franchise
        franchise_years = []
        latest_status = None
        latest_year = -1

        if client:
            query_title = anime_title or clean_anime_title
            query_clean = re.sub(r'\s*\(\d{4}[^)]*\)', '', query_title).strip()
            query_clean = query_clean.replace('：', ' ').replace(':', ' ')
            try:
                from .scraper import search_anime
                results, api_ok = search_anime(client, query_clean, return_all=True)
                if results:
                    for r_aid, r_clean, r_title, r_meta in results:
                        if is_franchise_match(clean_anime_title, r_title):
                            if r_meta and r_meta.get('year'):
                                try:
                                    y_int = int(r_meta.get('year'))
                                    franchise_years.append(y_int)
                                    if y_int >= latest_year:
                                        latest_year = y_int
                                        latest_status = r_meta.get('status')
                                except (ValueError, TypeError):
                                    pass
            except Exception as e:
                log_debug(f"Multi-season search API error: {e}")

        # Also incorporate direct meta if provided
        if meta and meta.get('year'):
            try:
                y_int = int(meta.get('year'))
                franchise_years.append(y_int)
                if y_int >= latest_year:
                    latest_year = y_int
                    latest_status = meta.get('status')
            except (ValueError, TypeError):
                pass

        if franchise_years:
            oldest_year = min(franchise_years)
            latest_y = max(franchise_years)
            is_ongoing = False
            if latest_status:
                st = str(latest_status).lower()
                if any(x in st for x in ['currently airing', 'releasing', 'ongoing']):
                    is_ongoing = True
            if is_ongoing:
                year_tag = f"({oldest_year}-)"
            elif oldest_year != latest_y:
                year_tag = f"({oldest_year}-{latest_y})"
            else:
                year_tag = f"({oldest_year})"

    if not year_tag:
        # Single-season folder or multi-season fallback: fetch year for the specific anime
        single_year = None
        # 1. From meta if available
        if meta and meta.get('year'):
            try:
                single_year = int(meta.get('year'))
            except (ValueError, TypeError):
                pass

        # 2. From AnimePahe search for the specific anime if client available
        if single_year is None and client:
            query_title = anime_title or clean_anime_title
            query_clean = re.sub(r'\s*\(\d{4}[^)]*\)', '', query_title).strip()
            query_clean = query_clean.replace('：', ' ').replace(':', ' ')
            try:
                from .scraper import search_anime
                results, api_ok = search_anime(client, query_clean, return_all=True)
                if results:
                    for r_aid, r_clean, r_title, r_meta in results:
                        if is_franchise_match(clean_anime_title, r_title):
                            if r_meta and r_meta.get('year'):
                                try:
                                    single_year = int(r_meta.get('year'))
                                    break
                                except (ValueError, TypeError):
                                    pass
            except Exception as e:
                log_debug(f"Single-season AnimePahe year fetch error: {e}")

        # 3. Fallback to Jikan (MAL) API
        if single_year is None and client:
            single_year = fetch_jikan_year(client, anime_title or clean_anime_title)

        # 4. Fallback to extracting year from AnimePahe's official title string (e.g. Ranma ½ (2024))
        if single_year is None and anime_title:
            single_year = extract_year_from_title(anime_title)

        if single_year:
            year_tag = f"({single_year})"

    if not year_tag:
        return folder_path

    new_anime_folder_name = f"{clean_anime_title} {year_tag}".strip()
    if new_anime_folder_name != anime_folder_name:
        new_anime_path = os.path.join(anime_parent_dir, new_anime_folder_name)
        if not os.path.exists(new_anime_path):
            try:
                os.rename(target_anime_folder, new_anime_path)
                from .db import rename_tracked_folder
                rename_tracked_folder(target_anime_folder, new_anime_path)
                log_debug(f"Renamed anime folder with correct year tag: '{anime_folder_name}' -> '{new_anime_folder_name}'")

                if os.path.abspath(folder_path) == os.path.abspath(target_anime_folder):
                    return new_anime_path
                else:
                    rel_sub = os.path.relpath(folder_path, target_anime_folder)
                    return os.path.join(new_anime_path, rel_sub)
            except Exception as e:
                log_debug(f"Error renaming anime folder: {e}")
    return folder_path

    if not getattr(config, 'ENABLE_YEAR_TAGS', True):
        return folder_path

    # Clean season folder name if it accidentally has a year tag attached

    folder_name = os.path.basename(folder_path)
    parent_dir = os.path.dirname(folder_path)
    if is_season_folder_name(folder_name):
        clean_season_name = format_anime_folder_name(folder_name, "")
        if clean_season_name != folder_name:
            new_season_path = os.path.join(parent_dir, clean_season_name)
            if not os.path.exists(new_season_path):
                try:
                    os.rename(folder_path, new_season_path)
                    from .db import rename_tracked_folder
                    rename_tracked_folder(folder_path, new_season_path)
                    folder_path = new_season_path
                except Exception as e:
                    log_debug(f"Error cleaning season folder name: {e}")

    target_anime_folder = get_anime_parent_folder(folder_path)
    if not os.path.exists(target_anime_folder):
        return folder_path

    anime_folder_name = os.path.basename(target_anime_folder)
    anime_parent_dir = os.path.dirname(target_anime_folder)

    # Clean base anime title by removing any existing year tag: e.g. "Bleach Thousand-Year Blood War (2026-)" -> "Bleach Thousand-Year Blood War"
    clean_anime_title = re.sub(r'\s*\(\d{4}(?:-\d{4}|-)?\)$', '', anime_folder_name).strip()

    years = []
    is_ongoing = False

    # 1. From meta if provided
    if meta:
        if meta.get('year'):
            try: years.append(int(meta.get('year')))
            except (ValueError, TypeError): pass
        if meta.get('status'):
            st = str(meta.get('status')).lower()
            if any(x in st for x in ['currently airing', 'releasing', 'ongoing']):
                is_ongoing = True

    # 2. Search AnimePahe API for all entries matching the base anime title to get franchise years
    if client:
        query_title = anime_title or clean_anime_title
        query_clean = re.sub(r'\s*\(\d{4}[^)]*\)', '', query_title).strip()
        query_clean = query_clean.replace('：', ' ').replace(':', ' ')
        try:
            from .scraper import search_anime
            results, api_ok = search_anime(client, query_clean, return_all=True)
            if results:
                for r_aid, r_clean, r_title, r_meta in results:
                    if r_meta and r_meta.get('year'):
                        try: years.append(int(r_meta.get('year')))
                        except (ValueError, TypeError): pass
                    if r_meta and r_meta.get('status'):
                        st = str(r_meta.get('status')).lower()
                        if any(x in st for x in ['currently airing', 'releasing', 'ongoing']):
                            is_ongoing = True
        except Exception as e:
            log_debug(f"Search API year fetch error: {e}")

    # 3. Check physical subfolders for year indicators
    try:
        for sub in os.listdir(target_anime_folder):
            m_sub_y = re.search(r'\b(19|20)\d{2}\b', sub)
            if m_sub_y:
                years.append(int(m_sub_y.group(0)))
    except Exception:
        pass

    # 4. Extract year from title string if available
    title_years = []
    if anime_title:
        m_title_y = re.findall(r'\b(?:19|20)\d{2}\b', anime_title)
        for y_str in m_title_y:
            title_years.append(int(y_str))
            years.append(int(y_str))

    if not years:
        return folder_path

    # Prioritize year from title if available (most specific to this series)
    # Otherwise use minimum year from all sources
    if title_years:
        start_year = min(title_years)
    else:
        start_year = min(years)
    latest_year = max(years)

    year_tag = parse_year_tag(start_year, latest_year if not is_ongoing else None, is_ongoing=is_ongoing)
    if not year_tag:
        return folder_path

    new_anime_folder_name = f"{clean_anime_title} {year_tag}".strip()
    if new_anime_folder_name != anime_folder_name:
        new_anime_path = os.path.join(anime_parent_dir, new_anime_folder_name)
        if not os.path.exists(new_anime_path):
            try:
                os.rename(target_anime_folder, new_anime_path)
                from .db import rename_tracked_folder
                rename_tracked_folder(target_anime_folder, new_anime_path)
                log_debug(f"Renamed anime folder with correct year tag: '{anime_folder_name}' -> '{new_anime_folder_name}'")
                
                if os.path.abspath(folder_path) == os.path.abspath(target_anime_folder):
                    return new_anime_path
                else:
                    rel_sub = os.path.relpath(folder_path, target_anime_folder)
                    return os.path.join(new_anime_path, rel_sub)
            except Exception as e:
                log_debug(f"Error renaming anime folder: {e}")

    return folder_path


def cleanup_empty_folders(base_dir=None) -> int:
    """Recursively prune empty folders under base_dir (bottom-up).

    Leaves base_dir itself intact. Skips protected system/repo directories.
    Deletes harmless metadata files (like .DS_Store, Thumbs.db, desktop.ini) if
    they are the only contents of a directory, allowing the directory to be pruned.
    Returns the count of deleted directories.
    """
    if base_dir is None:
        base_dir = getattr(config, "BASE_DOWNLOAD_DIR", None)

    if not base_dir or not os.path.isdir(base_dir):
        return 0

    base_abs = os.path.abspath(base_dir)
    ignored_files = {".ds_store", "thumbs.db", "desktop.ini"}
    ignored_dirs = {".git", "__pycache__", ".agents", ".pytest_cache", ".kilo"}
    removed_count = 0

    try:
        for root, dirs, files in os.walk(base_abs, topdown=False):
            root_abs = os.path.abspath(root)
            if root_abs == base_abs:
                continue

            # Don't touch protected/special directory trees
            parts = [p.lower() for p in root_abs.split(os.sep)]
            if any(p in ignored_dirs for p in parts):
                continue

            try:
                entries = os.listdir(root_abs)
            except OSError:
                continue

            # Check if directory is empty or only contains harmless OS junk
            remaining = [e for e in entries if e.lower() not in ignored_files]
            if not remaining:
                # Remove ignored junk files first
                for e in entries:
                    try:
                        os.remove(os.path.join(root_abs, e))
                    except OSError:
                        pass

                try:
                    os.rmdir(root_abs)
                    removed_count += 1
                    log_debug(f"Removed empty folder: {root_abs}")
                except OSError as err:
                    log_debug(f"Could not remove empty folder {root_abs}: {err}")

        if removed_count > 0:
            log_debug(f"Cleaned up {removed_count} empty folder(s).")
            tqdm.write(f"Cleaned up {removed_count} empty folder(s).", file=sys.stdout)
    except Exception as e:
        log_debug(f"Error during empty folder cleanup: {e}")

    return removed_count





