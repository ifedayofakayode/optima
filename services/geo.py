import logging
import time

import requests

logger = logging.getLogger(__name__)

# ISO 3166-1 alpha-2 codes for African countries (African Union members + territories).
AFRICAN_COUNTRIES = {
    "AO", "BF", "BI", "BJ", "BW", "CD", "CF", "CG", "CI", "CM", "CV", "DJ", "DZ",
    "EG", "EH", "ER", "ET", "GA", "GH", "GM", "GN", "GQ", "GW", "KE", "KM", "LR",
    "LS", "LY", "MA", "MG", "ML", "MR", "MU", "MW", "MZ", "NA", "NE", "NG", "RW",
    "SC", "SD", "SL", "SO", "SS", "ST", "SZ", "TD", "TG", "TN", "TZ", "UG", "YT",
    "ZA", "ZM", "ZW",
}

GEO_LOOKUP_URL = "https://ipapi.co/{ip}/json/"
GEO_TIMEOUT_SECONDS = 4
CACHE_TTL_SECONDS = 24 * 60 * 60
MAX_CACHE_ENTRIES = 5000

# ip -> (country_code_or_None, fetched_at)
_cache = {}


def _lookup_country_code(ip):
    """Ask ipapi.co which country an IP belongs to. Returns alpha-2 code or None."""
    try:
        response = requests.get(
            GEO_LOOKUP_URL.format(ip=ip),
            params={"fields": "country_code"},
            timeout=GEO_TIMEOUT_SECONDS,
        )
        data = response.json()
        code = data.get("country_code")
        return code.upper() if isinstance(code, str) and len(code) == 2 else None
    except Exception as e:
        logger.warning(f"Geo lookup failed for {ip}: {type(e).__name__}: {e}")
        return None


def country_code_for_ip(ip):
    """Cached country lookup. Returns alpha-2 code, or None if unknown."""
    if not ip or ip in ("127.0.0.1", "::1", "localhost"):
        return None

    now = time.time()
    cached = _cache.get(ip)
    if cached and now - cached[1] < CACHE_TTL_SECONDS:
        return cached[0]

    code = _lookup_country_code(ip)
    if len(_cache) >= MAX_CACHE_ENTRIES:
        _cache.clear()
    _cache[ip] = (code, now)
    return code


def region_for_ip(ip):
    """
    'africa' for African countries (Paystack/NGN), 'international' for everyone else (Polar/USD).
    Unknown IPs default to 'africa' — our primary market is Nigeria, and Paystack
    checkout also works for other African users.
    """
    code = country_code_for_ip(ip)
    if code is None:
        return "africa"
    return "africa" if code in AFRICAN_COUNTRIES else "international"
