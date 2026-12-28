import re
import os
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

from .utils import log_debug, ensure_working_mirror, ensure_working_kwik_mirror, ensure_working_jikan_mirror, extract_season_number

class KwikDecoder:
    """Helper to decode Kwik's obfuscated JavaScript links."""
    BASE_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ+/"
    
    @staticmethod
    def _base_to_int(s, iy, ms):
        h = KwikDecoder.BASE_ALPHABET[:iy]
        i = KwikDecoder.BASE_ALPHABET[:ms]
        j = 0
        for idx, ch in enumerate(reversed(s)):
            try:
                pos = h.index(ch)
                j += pos * (iy ** idx)
            except ValueError: continue
        if j == 0: return int(i[0])
        k = ""
        while j > 0:
            k = i[j % ms] + k
            j //= ms
        return int(k) if k else 0

    @staticmethod
    def decode(hb, wg, of, jg):
        gj = ""
        i = 0
        while i < len(hb):
            s = ""
            while i < len(hb) and hb[i] != wg[jg]:
                s += hb[i]
                i += 1
            for j, char in enumerate(wg):
                s = s.replace(char, str(j))
            try:
                code = KwikDecoder._base_to_int(s, jg, 10) - of
                if 0 <= code <= 0x10FFFF:
                    gj += chr(code)
            except: pass
            i += 1
        return gj

_browser_lock = threading.Lock()

def get_browser_cookies(url, extra_url=None):
    """Thread-safe entry point to open browser for Cloudflare solve and extraction."""
    with _browser_lock:
        return _get_browser_cookies_unlocked(url, extra_url=extra_url)

def _get_browser_cookies_unlocked(url, extra_url=None):
    """Helper to open a browser, solve Cloudflare, and extract the direct link.
    Returns (cookies, ua, resolved_url)
    """
    try:
        import undetected_chromedriver as uc
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        
        # Patch __del__ and quit to prevent OSError during GC on Windows
        if hasattr(uc.Chrome, '__del__'):
            original_del = uc.Chrome.__del__
            def patched_del(self):
                try:
                    if original_del: original_del(self)
                except (OSError, AttributeError):
                    pass
            uc.Chrome.__del__ = patched_del
            
        if hasattr(uc.Chrome, 'quit'):
            original_quit = uc.Chrome.quit
            def patched_quit(self, *args, **kwargs):
                try:
                    if original_quit: original_quit(self, *args, **kwargs)
                except (OSError, AttributeError):
                    pass
            uc.Chrome.quit = patched_quit
            
    except ImportError:
        log_debug("Requirements for browser bypass missing.")
        return None, None, None

    log_debug(f"Opening browser for full resolution: {url}")
    tqdm.write(f"\n[Browser Resolve] Opening browser to extract direct link...", file=sys.stdout)
    
    options = uc.ChromeOptions()
    options.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    
    existing_chrome_hwnds = set()
    try:
        from modules.browser_embed import get_container_hwnd, get_existing_chrome_hwnds
        if get_container_hwnd():
            existing_chrome_hwnds = get_existing_chrome_hwnds()
            options.add_argument("--window-position=-32000,-32000")
    except Exception:
        pass
    
    import tempfile
    import shutil
    temp_dl_dir = tempfile.mkdtemp(prefix="animepahe_temp_")
    temp_profile_dir = None
    if getattr(config, "ENABLE_CUSTOM_DNS", False):
        try:
            import json
            from .dns_resolver import get_doh_wire_url
            temp_profile_dir = tempfile.mkdtemp(prefix="animepahe_profile_")
            local_state_path = os.path.join(temp_profile_dir, "Local State")
            with open(local_state_path, "w", encoding="utf-8") as f:
                json.dump({
                    "dns_over_https": {
                        "mode": "secure",
                        "templates": get_doh_wire_url(),
                    }
                }, f)
            options.add_argument(f"--user-data-dir={temp_profile_dir}")
            log_debug(f"Configured Chrome DoH profile: {get_doh_wire_url()}")
        except Exception as doh_err:
            log_debug(f"Failed to configure Chrome DoH profile: {doh_err}")
    prefs = {
        "download.default_directory": temp_dl_dir,
        "download.prompt_for_download": False,
        "download.directory_upgrade": True,
        "safebrowsing.enabled": False
    }
    options.add_experimental_option("prefs", prefs)

    # Dynamic Chrome version detection
    version = getattr(config, 'BROWSER_VERSION_MAIN', None)
    if not version and sys.platform == 'win32':
        try:
            import winreg
            for key_path in [r'Software\Google\Chrome\BLBeacon', r'SOFTWARE\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Google Chrome']:
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                        val, _ = winreg.QueryValueEx(key, 'version')
                        if val:
                            version = int(val.split('.')[0])
                            break
                except Exception:
                    pass
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                        val, _ = winreg.QueryValueEx(key, 'version')
                        if val:
                            version = int(val.split('.')[0])
                            break
                except Exception:
                    pass
        except Exception as reg_err:
            log_debug(f"Failed to query registry for Chrome version: {reg_err}")

    try:
        log_debug(f"Initializing uc.Chrome with version_main={version}")
        driver = uc.Chrome(options=options, version_main=version)
    except Exception as e:
        log_debug(f"uc.Chrome initialization failed: {e}")
        err_str = str(e)
        if "183" in err_str or isinstance(e, FileExistsError):
            log_debug("Detected chromedriver file contention (WinError 183). Pausing 2s and retrying...")
            time.sleep(2)
            try:
                driver = uc.Chrome(options=options, version_main=version)
                e = None
            except Exception as e_retry:
                e = e_retry
                err_str = str(e)
        if e is not None:
            # Fallback 1: Parse version mismatch from the exception message
            match = re.search(r"Current browser version is (\d+)", str(e))
            if match:
                parsed_version = int(match.group(1))
                log_debug(f"Parsed Chrome version {parsed_version} from error message. Retrying...")
                try:
                    driver = uc.Chrome(options=options, version_main=parsed_version)
                except Exception as e_inner:
                    log_debug(f"Retry with parsed version {parsed_version} failed: {e_inner}")
                    raise e_inner
            else:
                # Fallback 2: Try running with version_main=None if we haven't already
                if version is not None:
                    log_debug("Retrying with version_main=None")
                    try:
                        driver = uc.Chrome(options=options, version_main=None)
                    except Exception as e_inner:
                        raise e_inner
                else:
                    raise e
    
    try:
        from modules.browser_embed import embed_chrome_driver, detach_current_embedded
        embed_chrome_driver(driver, existing_hwnds=existing_chrome_hwnds)
    except Exception as embed_err:
        log_debug(f"Failed to embed Chrome driver: {embed_err}")

    resolved_url = None
    try:
        driver.get(url)
        # 1. Wait for challenge (give user plenty of time if needed)
        start_time = time.time()
        while time.time() - start_time < 300:
            if "Cloudflare" not in driver.title and "Just a moment" not in driver.title and "Verify" not in driver.title:
                log_debug("Page seems clear of Cloudflare.")
                break
            time.sleep(2)
        
        # 2. Click the download button & wait for redirect (for Kwik or redirectors)
        if "kwik" not in driver.current_url and ("pahe.win" in url or "redirect" in url):
            log_debug("Waiting for redirector to forward to Kwik...")
            wait_kw = time.time()
            while time.time() - wait_kw < 12:
                if "kwik" in driver.current_url:
                    log_debug(f"Redirected to Kwik: {driver.current_url}")
                    break
                time.sleep(1)

        if "kwik" in url or "kwik" in driver.current_url:
            try:
                log_debug("Looking for download button...")
                wait = WebDriverWait(driver, 30)
                
                # Try multiple selectors for Kwik's button
                button = None
                for selector in ["button", "input[type='submit']", ".button"]:
                    try:
                        button = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, selector)))
                        if button: break
                    except: continue
                
                if button:
                    driver.execute_script("arguments[0].click();", button)
                    log_debug("Download button clicked.")
                else:
                    log_debug("Could not find download button automatically. User might need to click it.")
                
                # 3. Wait for redirect to CDN (check all tabs and logs)
                start_time_cdn = time.time()
                log_debug("Waiting for direct link capture via Logs...")
                
                while time.time() - start_time_cdn < 60:
                    # A. Scan performance logs (Very thorough)
                    try:
                        logs = driver.get_log("performance")
                        for entry in logs:
                            entry_text = entry.get("message", "")
                            if "owocdn.top" in entry_text or "m3u8" in entry_text:
                                match = re.search(r'https?://[^\s"\'\\]+', entry_text)
                                if match:
                                    found = match.group(0)
                                    if "owocdn.top" in found or ".m3u8" in found:
                                        log_debug(f"Captured direct link from performance log: {found}")
                                        resolved_url = found
                                        break
                    except Exception as pe:
                        log_debug(f"Error checking performance log: {pe}")
                    
                    if resolved_url: break
                    
                    # B. Check current URL of all windows
                    try:
                        for handle in driver.window_handles:
                            driver.switch_to.window(handle)
                            if "owocdn.top" in driver.current_url:
                                resolved_url = driver.current_url
                                break
                    except: pass

                    if resolved_url: break
                    time.sleep(1)
                
                if resolved_url:
                    log_debug(f"Captured resolved URL: {resolved_url}")
            except Exception as e:
                log_debug(f"Browser resolve error: {e}")

        all_cookies = driver.get_cookies()
        
        # Optional: if browser didn't redirect but we have cookies, try visiting extra_url
        if not resolved_url and extra_url:
            try:
                driver.get(extra_url)
                time.sleep(5)
                if "owocdn.top" in driver.current_url:
                    resolved_url = driver.current_url
                # Merge
                cdn_cookies = driver.get_cookies()
                seen = {(c['domain'], c['name']): c for c in all_cookies}
                for c in cdn_cookies: seen[(c['domain'], c['name'])] = c
                all_cookies = list(seen.values())
            except: pass

        ua = driver.execute_script("return navigator.userAgent")
        return all_cookies, ua, resolved_url
    except Exception as e:
        log_debug(f"Browser bypass error: {e}")
        return None, None, None
    finally:
        try:
            from modules.browser_embed import detach_current_embedded
            detach_current_embedded()
        except: pass
        try: 
            if 'driver' in locals() and driver:
                driver.quit()
        except: pass
        try:
            if 'driver' in locals() and driver:
                del driver
            import gc
            gc.collect()
        except: pass
        try:
            import shutil
            shutil.rmtree(temp_dl_dir, ignore_errors=True)
            if temp_profile_dir:
                shutil.rmtree(temp_profile_dir, ignore_errors=True)
        except: pass

def resolve_kwik_direct(kwik_url, referer, retry_with_browser=True):
    """Resolve a Kwik download link.
    If blocked by Cloudflare, it optionally launches a visible browser for the user to solve the challenge.
    """
    try:
        from curl_cffi import requests as curl_requests
        import json
    except ImportError:
        log_debug("curl_cffi not installed")
        return None
        
    try:
        log_debug(f"Resolving Kwik: {kwik_url}")
        
        # 1. Try with curl_cffi using cached cookies if we have them
        session = curl_requests.Session(impersonate="chrome124")
        
        from .db import get_kwik_session, save_kwik_session
        kwik_cookies, kwik_ua = get_kwik_session()
        
        encode_pattern = r'\(\s*"([^",]*)"\s*,\s*\d+\s*,\s*"([^",]*)"\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*\d+[a-zA-Z]?\s*\)'
        
        headers = {
            "Referer": referer,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
        }

        # Override user-agent if provided
        if kwik_ua:
            headers["User-Agent"] = kwik_ua
        
        domain_main = re.search(r'https?://([^/]+)', kwik_url).group(1) if re.search(r'https?://([^/]+)', kwik_url) else "kwik.cx"
        if kwik_cookies:
            # Handle both old dict format and new list-of-dicts format
            if isinstance(kwik_cookies, dict):
                for name, value in kwik_cookies.items():
                    session.cookies.set(name, value, domain=domain_main)
            elif isinstance(kwik_cookies, list):
                for c in kwik_cookies:
                    if isinstance(c, dict):
                        session.cookies.set(c['name'], c['value'], domain=c.get('domain'))
        
        res = session.get(kwik_url, headers=headers, timeout=20)
        
        # Log failure details for diagnosis
        if res.status_code != 200 or "eval(function" not in res.text:
            title_match = re.search(r'<title>(.*?)</title>', res.text, re.IGNORECASE)
            title = title_match.group(1).strip() if title_match else "No Title"
            log_debug(f"Kwik initial resolution failed (Status: {res.status_code}, Title: '{title}', ScriptFound: {'eval' in res.text})")

        # New: If this is a forced bypass, we might want to pre-extract a potential direct link
        # to visit it in the browser too.
        force_bypass = (retry_with_browser == "force")
        pre_extracted_direct = None
        if force_bypass:
            try:
                # Try a quick extraction with current (maybe stale) session
                match_pe = re.search(encode_pattern, re.sub(r"\s+", " ", res.text))
                if match_pe:
                    # Very simple extraction just for the purpose of getting a domain
                    # This won't work for the final link but might give us the CDN host
                    decoded_pe = KwikDecoder.decode(match_pe.group(1), match_pe.group(2), int(match_pe.group(3)), int(match_pe.group(4)))
                    # Usually Kwik's decoded script has the action URL
                    post_url_pe = re.search(r'action="(\S*)"', decoded_pe)
                    if post_url_pe:
                        pre_extracted_direct = post_url_pe.group(1).replace("/f/", "/d/")
            except: pass

        if (res.status_code != 200 or "eval(function" not in res.text or force_bypass) and retry_with_browser and getattr(config, "ENABLE_BROWSER_BYPASS", False):
            if force_bypass:
                log_debug(f"Browser bypass forced by caller. Pre-extracted: {pre_extracted_direct}")
            else:
                log_debug(f"Kwik blocked (Status: {res.status_code}). Attempting browser bypass...")
            
            new_cookies, new_ua, new_resolved = get_browser_cookies(kwik_url, extra_url=pre_extracted_direct)
            
            if new_cookies is not None and new_ua is not None:
                # Persist to DB instead of config.py
                save_kwik_session(new_cookies, new_ua)
                
                # If the browser already resolved it, USE IT!
                if new_resolved:
                    log_debug(f"Kwik resolved via browser: {new_resolved}")
                    return new_resolved
                
                # Retry the request with new session
                session = curl_requests.Session(impersonate="chrome124")
                headers["User-Agent"] = new_ua
                if new_cookies:
                    if isinstance(new_cookies, dict):
                       for name, value in new_cookies.items():
                           session.cookies.set(name, value, domain=domain_main)
                    else:
                        for c in new_cookies:
                            session.cookies.set(c['name'], c['value'], domain=c.get('domain'))
                
                res = session.get(kwik_url, headers=headers, timeout=20)
            else:
                log_debug("Browser bypass failed or was cancelled.")

        page_content = res.text
        current_url = kwik_url
        
        if res.status_code != 200 or "eval(function" not in page_content:
            log_debug(f"Kwik still blocked after bypass attempt (Status: {res.status_code}).")
            return None
                
        # 3. We have the page content, decode the link
        clean_text = re.sub(r"\s+", " ", page_content)
        match = re.search(encode_pattern, clean_text)
        if not match:
            log_debug(f"Kwik: encoded script not found in response from {current_url}. Body snippet: {page_content[:200]}")
            return None
        
        decoded = KwikDecoder.decode(match.group(1), match.group(2), int(match.group(3)), int(match.group(4)))
        token_match = re.search(r'name="_token"[^"]*"(\S*)"', decoded)
        post_url_match = re.search(r'action="(\S*)"', decoded)
        if not token_match:
            log_debug("Kwik: _token not found in decoded script")
            return None
        
        token = token_match.group(1)
        post_url = post_url_match.group(1) if post_url_match else current_url
        if "/f/" in post_url:
            post_url = post_url.replace("/f/", "/d/")
        
        # 4. Do the POST request via curl_cffi
        time.sleep(1.5)
        post_headers = headers.copy()
        post_headers.update({
            "Referer": current_url,
            "Origin": re.match(r'https?://[^/]+', current_url).group(0),
            "Upgrade-Insecure-Requests": "1"
        })
        post_res = session.post(
            post_url,
            data={"_token": token},
            headers=post_headers,
            allow_redirects=False,
            timeout=20
        )
        
        if post_res.status_code == 302:
            return post_res.headers.get("Location")
        else:
            log_debug(f"Kwik POST failed with {post_res.status_code}")
    except Exception as e:
        log_debug(f"Kwik resolution error: {e}")
    return None

def get_direct_link(client, anime_id, session, target_quality="720p", target_lang="jap", retry_with_browser=True):
    """
    Combined Extraction: 
    Phase 1 (AnimePahe): Use HTTPX (HTTP/2) to bypass DDoS-Guard
    Phase 2 & 3 (Redirector/Kwik): Use Cloudscraper
    
    target_lang: 'en' for English dub, 'jap' for Japanese (sub)
    """
    # Use Firefox fingerprint - often bypasses Kwik/Cloudflare blocks better than Chrome
    scraper = cloudscraper.create_scraper(browser={'browser': 'firefox', 'platform': 'windows', 'mobile': False})
    play_url = f"{config.ANIMEPAHE_URL}/play/{anime_id}/{session}"
    
    try:
        log_debug(f"Phase 1: Fetching play page {play_url}")
        res = client.get(play_url, headers={"Referer": f"{config.ANIMEPAHE_URL}/anime/{anime_id}"})
        log_debug(f"Phase 1 status: {res.status_code}")
        
        if res.status_code != 200:
            log_debug(f"Phase 1 failed with {res.status_code}. Attempting mirror rotation...")
            if res.status_code == 429:
                retry_after = getattr(res, "headers", {}).get("Retry-After")
                backoff = int(retry_after) if retry_after and retry_after.isdigit() else getattr(config, 'RATE_LIMIT_BACKOFF', 4)
                log_debug(f"Phase 1 rate limited (429). Backing off for {backoff}s before retry/rotation...")
                time.sleep(backoff)
            exclude = config.ANIMEPAHE_URL if res.status_code in (429, 500, 502, 503) else None
            if ensure_working_mirror(client, exclude_mirror=exclude):
                # Update URL and retry
                play_url = f"{config.ANIMEPAHE_URL}/play/{anime_id}/{session}"
                log_debug(f"Retrying Phase 1 with new mirror: {play_url}")
                res = client.get(play_url, headers={"Referer": f"{config.ANIMEPAHE_URL}/anime/{anime_id}"})
                log_debug(f"Phase 1 retry status: {res.status_code}")
            
        if res.status_code != 200: return None

        # Link extraction - capture full inner HTML to detect language badges
        # Pattern captures: (url, inner_html_of_link)
        pattern = r'href="(https?://(?:pahe\.win|kwik\.[^/]+)/[^"]+)"[^>]*>(.*?)</a>'
        raw_matches = re.findall(pattern, res.text, re.DOTALL)
        
        if not raw_matches:
            # Fallback: Mirrors inside script/JSON tags
            log_debug("Checking scripts for mirrors...")
            script_pattern = r'["\']((https?://(?:pahe\.win|kwik\.[^/]+)/[^"\']+))["\']'
            script_matches = re.findall(script_pattern, res.text)
            if script_matches:
                for url in script_matches:
                    raw_matches.append((url, "720p" if "720" in url else "unknown"))

        if not raw_matches:
            log_debug(f"No mirrors found. Snippet: {res.text[:300]}")
            return None
        
        # Parse each mirror: extract quality, group, and language
        mirrors = []
        for url, inner_html in raw_matches:
            text = re.sub(r'<[^>]+>', '', inner_html).strip()  # Strip HTML tags for text
            has_eng_badge = 'badge' in inner_html and '>eng<' in inner_html.lower()
            lang = 'en' if has_eng_badge else 'jap'
            mirrors.append((url, text, lang))
        
        log_debug(f"Mirrors found: {[(t, l) for _, t, l in mirrors]}")
        
        # Filter by language preference, then by quality
        available_langs = set(m[2] for m in mirrors)
        lang_matches = [m for m in mirrors if m[2] == target_lang]
        if not lang_matches:
            log_debug(f"No mirrors for lang={target_lang}, available: {available_langs}")
            return None, target_lang, available_langs
        
        selected_url = None
        actual_lang = lang_matches[0][2]
        target_q = target_quality.lower()
        
        # Try exact match first
        for url, text, lang in lang_matches:
            if target_q in text.lower():
                selected_url = url
                actual_lang = lang
                break
                
        # If no exact match, try normalized resolution match
        if not selected_url:
            for url, text, lang in lang_matches:
                m = re.search(r'(\d+)p', text.lower())
                if m:
                    resolution = int(m.group(1))
                    if resolution <= 360:
                        norm_q = "360p"
                    elif resolution <= 720:
                        norm_q = "720p"
                    else:
                        norm_q = "1080p"
                        
                    if norm_q == target_q:
                        selected_url = url
                        actual_lang = lang
                        break
                        
        if not selected_url: selected_url = lang_matches[0][0]
        
        log_debug(f"Phase 2: Resolving redirector {selected_url}")
        res = None
        # Try curl_cffi first as it bypasses modern Cloudflare TLS checks on pahe.win natively
        try:
            from curl_cffi import requests as curl_requests
            curl_session = curl_requests.Session(impersonate="chrome124")
            res_curl = curl_session.get(selected_url, headers={"Referer": play_url}, timeout=20)
            if res_curl.status_code == 200:
                res = res_curl
                log_debug(f"Phase 2 (curl_cffi) status: {res.status_code}")
        except Exception as e_curl:
            log_debug(f"Phase 2 curl_cffi error: {e_curl}")
            
        if not res or res.status_code != 200:
            try:
                res = scraper.get(selected_url, headers={"Referer": play_url}, timeout=20)
                log_debug(f"Phase 2 (scraper) status: {getattr(res, 'status_code', None)}")
            except Exception as e_scraper:
                log_debug(f"Phase 2 scraper error: {e_scraper}")
                
        kwik_result = None
        kwik_match = None
        if res:
            kwik_match = re.search(r'https?://kwik\.[^/]+/[^"\'\s>]+', getattr(res, "text", ""))
            if kwik_match:
                log_debug(f"Phase 2 found Kwik URL: {kwik_match.group(0)}")
                kwik_result = resolve_kwik_direct(kwik_match.group(0), selected_url, retry_with_browser=retry_with_browser)
            elif "kwik" in getattr(res, "url", ""):
                log_debug(f"Phase 2 redirected to Kwik URL: {res.url}")
                kwik_result = resolve_kwik_direct(res.url, selected_url, retry_with_browser=retry_with_browser)
                
        # If redirector is blocked headlessly and browser bypass is enabled, resolve in browser
        if not kwik_result and retry_with_browser and getattr(config, "ENABLE_BROWSER_BYPASS", False):
            log_debug("Phase 2: Redirector blocked headlessly. Attempting browser resolution...")
            _, _, resolved_url = get_browser_cookies(selected_url)
            if resolved_url:
                kwik_result = resolved_url
        
        if kwik_result:
            return kwik_result, actual_lang, available_langs
        else:
            # Extraction failed (e.g. 403), but language WAS found - return empty avail_langs
            # so processor shows "Extraction failed" not "language not available"
            return None, actual_lang, set()
    except Exception as e:
        log_debug(f"Extraction error: {e}")
    return None, None, set()

def fetch_anilist_kitsu_titles(client, query):
    """Fallback search using AniList & Kitsu APIs when Jikan API is down or timing out."""
    alt_titles = set()
    # 1. Try AniList GraphQL API
    try:
        gql = "query ($search: String) { Media (search: $search, type: ANIME) { title { romaji english } synonyms } }"
        res = client.post("https://graphql.anilist.co", json={"query": gql, "variables": {"search": query}}, timeout=8)
        if res.status_code == 200:
            data = res.json().get("data", {}).get("Media") or {}
            title_obj = data.get("title") or {}
            log_debug(f"[ANILIST DEBUG] Query: '{query}' -> english='{title_obj.get('english')}', romaji='{title_obj.get('romaji')}', synonyms={data.get('synonyms')}")
            if title_obj.get("english"):
                alt_titles.add(title_obj["english"])
            if title_obj.get("romaji"):
                alt_titles.add(title_obj["romaji"])
            for syn in data.get("synonyms") or []:
                if syn and isinstance(syn, str):
                    alt_titles.add(syn)
    except Exception as e:
        log_debug(f"AniList fallback error: {e}")

    # 2. Try Kitsu REST API if AniList returned empty
    if not alt_titles:
        try:
            res = client.get(f"https://kitsu.io/api/edge/anime?filter[text]={query}", timeout=8)
            if res.status_code == 200:
                data = res.json().get("data", [])
                if data:
                    attrs = data[0].get("attributes") or {}
                    log_debug(f"[KITSU DEBUG] Query: '{query}' -> canonicalTitle='{attrs.get('canonicalTitle')}', abbreviatedTitles={attrs.get('abbreviatedTitles')}")
                    if attrs.get("canonicalTitle"):
                        alt_titles.add(attrs["canonicalTitle"])
                    for ab in attrs.get("abbreviatedTitles") or []:
                        if ab and isinstance(ab, str):
                            alt_titles.add(ab)
        except Exception as e:
            log_debug(f"Kitsu fallback error: {e}")

    return alt_titles

def search_anime(client, query, return_all=False):
    """Returns (anime_id, title, api_ok) or if return_all=True returns (list_of_tuples, api_ok). api_ok=True means API responded (even if no match)."""
    # Normalize full-width colon to standard colon for search
    import Levenshtein
    
    query = query.replace('：', ':').replace(':', ' ')
    
    all_data = []
    api_ok = False
    
    search_url = f"{config.ANIMEPAHE_URL}/api?m=search&q={query}"
    try:
        res = client.get(search_url, headers={
            "X-Requested-With": "XMLHttpRequest",
        })
        if res.status_code != 200:
            log_debug(f"Search API error (Status {res.status_code}). Attempting mirror rotation...")
            if res.status_code == 429:
                retry_after = getattr(res, "headers", {}).get("Retry-After")
                backoff = int(retry_after) if retry_after and retry_after.isdigit() else getattr(config, 'RATE_LIMIT_BACKOFF', 4)
                log_debug(f"Search API rate limited (429). Backing off for {backoff}s before retry/rotation...")
                time.sleep(backoff)
            exclude = config.ANIMEPAHE_URL if res.status_code in (429, 500, 502, 503) else None
            if ensure_working_mirror(client, exclude_mirror=exclude):
                 search_url = f"{config.ANIMEPAHE_URL}/api?m=search&q={query}"
                 log_debug(f"Retrying search with new mirror: {search_url}")
                 res = client.get(search_url, headers={
                    "X-Requested-With": "XMLHttpRequest",
                })
        
        if res.status_code == 200:
            try:
                data = res.json()
                log_debug(f"[ANIMEPAHE SEARCH DEBUG] Query: '{query}' -> {len(data.get('data', []))} results")
                api_ok = True
                if data and data.get('data'):
                    all_data.extend(data['data'])
            except:
                log_debug("Search API returned non-JSON (DDoS-Guard?).")
        else:
            log_debug(f"Search API error (Status {res.status_code})")
            if res.status_code == 429:
                time.sleep(getattr(config, 'RATE_LIMIT_BACKOFF', 4))
    except Exception as e:
        log_debug(f"Search API exception: {e}")
    
    # Deduplicate by session ID
    seen_ids = set()
    unique_data = []
    for item in all_data:
        sid = item.get('session')
        if sid and sid not in seen_ids:
            seen_ids.add(sid)
            unique_data.append(item)
    all_data = unique_data
    
    # Fallback: if all results are movies/specials/OVAs and query doesn't look like 
    # a movie/special query, the main TV series might be listed under a different name.
    # Try scraping the anime page of any result to discover alternative titles and re-search.
    if all_data and not return_all:
        q_lower = query.lower()
        q_is_movie = any(x in q_lower for x in ['movie', 'movie:', 'the movie'])
        q_is_sp = bool(re.search(r'\b(?:special|ova|ona|specials)\b', q_lower))
        
        if not q_is_movie and not q_is_sp:
            has_tv = any(item.get('type', '').upper() == 'TV' for item in all_data)
            if not has_tv:
                log_debug(f"Search for '{query}' returned only movies/specials. Trying Jikan API for alternative titles...")
                alt_titles = set()
                jikan_ok = False
                try:
                    if ensure_working_jikan_mirror(client):
                        jikan_url = f"{config.JIKAN_API_URL}/anime?q={query}&type=tv&limit=1"
                        jikan_res = client.get(jikan_url, timeout=10)
                        
                        if jikan_res.status_code >= 400:
                            log_debug(f"Jikan API error ({jikan_res.status_code}). Attempting mirror rotation...")
                            if ensure_working_jikan_mirror(client):
                                jikan_url = f"{config.JIKAN_API_URL}/anime?q={query}&type=tv&limit=1"
                                jikan_res = client.get(jikan_url, timeout=10)

                        if jikan_res.status_code == 200:
                            try:
                                jdata = jikan_res.json()
                            except:
                                jdata = None
                                
                            if jdata and jdata.get('data'):
                                anime_info = jdata['data'][0]
                                log_debug(f"[JIKAN DEBUG] Response for '{query}': title_english='{anime_info.get('title_english')}', title_synonyms={anime_info.get('title_synonyms')}")
                                if anime_info.get('title_english'):
                                    alt_titles.add(anime_info['title_english'])
                                if anime_info.get('title_synonyms'):
                                    for syn in anime_info['title_synonyms']:
                                        alt_titles.add(syn)
                                jikan_ok = True
                except Exception as e:
                    log_debug(f"Jikan API fetch error: {e}")

                if not jikan_ok or not alt_titles:
                    log_debug("Jikan API unavailable or returned 0 results. Trying AniList & Kitsu fallback APIs...")
                    alt_titles.update(fetch_anilist_kitsu_titles(client, query))
                                
                if alt_titles:
                    log_debug(f"Found alternative titles: {list(alt_titles)}")
                    for alt in alt_titles:
                        alt_clean = alt.replace('：', ' ').replace(':', ' ')
                        if alt_clean.lower() == query.lower():
                            continue
                        log_debug(f"Trying alternative title search: '{alt_clean}'")
                        try:
                            alt_url = f"{config.ANIMEPAHE_URL}/api?m=search&q={alt_clean}"
                            alt_res = client.get(alt_url, headers={"X-Requested-With": "XMLHttpRequest"})
                            if alt_res.status_code == 200:
                                alt_data = alt_res.json()
                                log_debug(f"[ALT SEARCH DEBUG] '{alt_clean}' -> {len(alt_data.get('data', []))} results")
                                if alt_data and alt_data.get('data'):
                                    for aitem in alt_data['data']:
                                        asid = aitem.get('session')
                                        if asid and asid not in seen_ids:
                                            seen_ids.add(asid)
                                            all_data.append(aitem)
                                            log_debug(f"  Added alt result: session={asid} title='{aitem.get('title')}'")
                        except Exception as e:
                            log_debug(f"Alt search error for '{alt_clean}': {e}")
            
    if not api_ok:
        return ([], False) if return_all else (None, None, False, float('inf'))
        
    if not all_data:
        return ([], True) if return_all else (None, None, True, float('inf'))

    if return_all:
        results = []
        for item in all_data:
            clean_t = re.sub(r'[\\/*?:"<>|：]', ' ', item.get('title'))
            clean_t = re.sub(r'\s+', ' ', clean_t).strip()
            results.append((item.get('session'), clean_t, item.get('title'), item))
        return results, True
        
    # Find closest match using seasonal-aware and type-aware Levenshtein distance
    best_match = None
    best_dist = float('inf')
    
    # Extract target season from query
    q_s = extract_season_number(query)
    
    q_lower = query.lower()
    # Clean query for distance: remove symbols and normalize spaces
    q_clean = re.sub(r'[^a-z0-9 ]', ' ', q_lower).strip()
    q_clean = re.sub(r'\s+', ' ', q_clean)

    for item in all_data:
        item_title_raw = item.get('title', '')
        item_title = item_title_raw.lower()
        
        # Clean item title for distance calculation
        t_clean = re.sub(r'[^a-z0-9 ]', ' ', item_title).strip()
        t_clean = re.sub(r'\s+', ' ', t_clean)
        
        dist = Levenshtein.distance(q_clean, t_clean)
        raw_dist = dist
        
        # Detect type in result
        item_type = str(item.get('type') or '').lower()
        is_movie = any(x in item_title for x in ['movie', 'movie:', 'the movie']) or item_type == 'movie'
        is_sp = bool(re.search(r'\b(?:special|ova|ona|specials|episode one)\b', item_title)) or item_type in ('special', 'ova', 'ona')
        
        q_is_movie = any(x in q_lower for x in ['movie', 'movie:', 'the movie'])
        q_is_sp = bool(re.search(r'\b(?:special|ova|ona|specials|episode one)\b', q_lower))
        
        # Exact / near-exact match check - if query matches result closely after cleaning, skip type penalties
        exact_match = (q_clean == t_clean)
        substring_match = (q_clean in t_clean)
        near_exact_movie = (
            is_movie
            and not q_is_movie
            and Levenshtein.ratio(q_clean, t_clean) >= 0.85
            and not re.search(r'\b(?:the\s+)?movie\b', item_title)
        )
        
        # Type penalties/bonuses (skip if exact or near-exact movie match - user clearly wants this title)
        if not exact_match:
            if is_movie and not q_is_movie and not near_exact_movie:
                dist += 30 # Penalty to avoid movies for series folders without burying valid movie titles
            if is_sp and not q_is_sp:
                dist += 40
        
        # Substring/Exact word match bonus
        if exact_match:
            dist -= 20
        elif substring_match:
            dist -= 10
        
        # Detect season in result
        res_s = extract_season_number(item_title)
        # If item title has no season number, we assume it's Season 1 / Base Title
        if res_s is None:
            res_s = 1
        res_has_season = res_s != 1  # True if result explicitly has a season number > 1
        
        # Match Logic:
        # 1. If query specified a season (e.g. "Season 1"), and result is different number (e.g. "Season 2"), penalize.
        # 2. If query specified "Season 1", and result HAS NO season number, it's a very good match for base title.
        if q_s is not None:
            if q_s != res_s:
                dist += 100 # Heavy penalty for different season numbers
            elif q_s == res_s == 1 and not res_has_season:
                dist -= 5 # Bonus for matching Season 1 to a base title
        else:
            # If query has no season, penalize RESULTS that have Season numbers > 1
            if res_has_season:
                dist += 30
        
        log_debug(f"  [MATCH DEBUG] item='{item_title_raw}' q_clean='{q_clean}' t_clean='{t_clean}' raw_dist={raw_dist} final_dist={dist} (type={'movie' if is_movie else 'sp' if is_sp else 'tv'})")
        
        if dist < best_dist:
            best_dist = dist
            best_match = item
    
    if not best_match: best_match = all_data[0]
    
    anime_id = best_match.get('session')
    title = best_match.get('title')
    log_debug(f"[MATCH RESULT] Selected: '{title}' (session={anime_id}) with dist={best_dist}")
    # Replace both colons for filenames/folders
    clean_title = re.sub(r'[\\/*?:"<>|：]', ' ', title)
    clean_title = re.sub(r'\s+', ' ', clean_title).strip()
    return anime_id, clean_title, True, best_dist  # API OK, matched

