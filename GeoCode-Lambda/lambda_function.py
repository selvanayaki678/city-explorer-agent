"""
Geocode Lambda: turns a place name into coordinates using OpenStreetMap Nominatim.

This is a shared helper. It is NOT a gateway tool. The Weather and Places Lambdas
invoke it directly (boto3 lambda.invoke), so there is one place that owns the
Nominatim User-Agent, the cache and the 1-request-per-second rule.

Input:   {"area": "Indiranagar, Bengaluru"}
Success: {"lat": 12.97, "lon": 77.64, "display_name": "..."}
Failure: {"error": "plain-words message"}

Only the Python standard library is used, so the function deploys as a single file.
"""

import json
import logging
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache

logger = logging.getLogger()
logger.setLevel(logging.INFO)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Nominatim's usage policy asks for an identifying User-Agent. Set it with an environment variable.
USER_AGENT = os.getenv("NOMINATIM_USER_AGENT", "city-explorer-agent/1.0")
MAX_AREA_LENGTH = 200


class GeocodeError(Exception):
    """A problem to report to the caller in plain words."""


# The cache and the lock live per Lambda container, so they only help while the
# container stays warm. Several containers at once can still exceed 1 request/second.
_lock = threading.Lock()
_last_call = -math.inf


@lru_cache(maxsize=256)
def geocode(area: str):
    """Return (lat, lon, display_name). Only successful lookups are cached."""
    global _last_call
    with _lock:
        wait = 1.1 - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        try:
            query = urllib.parse.urlencode({"q": area, "format": "json", "limit": 1})
            request = urllib.request.Request(
                f"{NOMINATIM_URL}?{query}", headers={"User-Agent": USER_AGENT}
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                results = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            raise GeocodeError(f"geocoding '{area}' failed: {e}")
        finally:
            _last_call = time.monotonic()

    if not results:
        raise GeocodeError(f"could not find a location matching '{area}'. Try a more specific name.")
    first = results[0]
    return float(first["lat"]), float(first["lon"]), first["display_name"]


def lambda_handler(event, context):
    area = (event or {}).get("area")
    if not isinstance(area, str) or not area.strip():
        return {"error": "'area' is required, for example 'Indiranagar, Bengaluru'."}
    area = area.strip()
    if len(area) > MAX_AREA_LENGTH:
        return {"error": f"'area' is too long (maximum {MAX_AREA_LENGTH} characters)."}

    try:
        lat, lon, display_name = geocode(area)
    except GeocodeError as e:
        return {"error": str(e)}
    except Exception:
        logger.exception("Unexpected geocode failure for %r", area)
        return {"error": "the geocoding service had an unexpected problem. Try again."}

    return {"lat": lat, "lon": lon, "display_name": display_name}