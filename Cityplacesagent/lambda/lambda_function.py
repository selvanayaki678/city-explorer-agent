"""
Places tools as an AWS Lambda function, for use as an AgentCore Gateway Lambda target.

Tools: find_places, plan_walking_route, meet_in_the_middle, compare_areas
Data:  Foursquare Places API (live places). Geocoding is done by the shared geocode Lambda
       (GEOCODE_FUNCTION_NAME), not in this file.

How the Gateway calls this function:
  - event   = the tool arguments, for example {"area": "Indiranagar, Bengaluru", "interest": "cafe"}
  - context = carries the tool name in context.client_context.custom["bedrockAgentCoreToolName"],
              in the form "<target name>___<tool name>". The prefix is removed below.
  - the function must return JSON the Gateway can parse.

Environment variables:
  FSQ_SECRET_NAME        name of the AWS Secrets Manager secret that holds the Foursquare API key
                         (stored as a plain string). Use this when deployed.
  FSQ_API_KEY            the key itself. For local testing only. Used when FSQ_SECRET_NAME is not set.
  GEOCODE_FUNCTION_NAME  optional. Defaults to "city-geocode".

Only the Python standard library and boto3 (already in the Lambda runtime) are used,
so the function deploys as a single file.
"""

import json
import logging
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from urllib.parse import quote

logger = logging.getLogger()
logger.setLevel(logging.INFO)

FSQ_SEARCH_URL = "https://places-api.foursquare.com/places/search"
FSQ_FIELDS = "fsq_place_id,name,categories,location,distance,latitude,longitude"
WALK_METERS_PER_MIN = 5000 / 60  # ~5 km/h
GEOCODE_FUNCTION_NAME = os.getenv("GEOCODE_FUNCTION_NAME", "city-geocode")

TOOL_NAME_DELIMITER = "___"
MAX_TEXT_LENGTH = 200


class PlacesError(Exception):
    """A problem to report to the agent in plain words."""


# ---------------------------------------------------------------------------
# Geocoding: call the shared geocode Lambda
# ---------------------------------------------------------------------------
_lambda_client = None


def _get_lambda_client():
    global _lambda_client
    if _lambda_client is None:
        import boto3
        from botocore.config import Config

        _lambda_client = boto3.client(
            "lambda",
            config=Config(connect_timeout=5, read_timeout=20, retries={"max_attempts": 2}),
        )
    return _lambda_client


@lru_cache(maxsize=256)
def geocode(area: str):
    """Return (lat, lon, display_name) by invoking the geocode Lambda. Only successes are cached."""
    try:
        response = _get_lambda_client().invoke(
            FunctionName=GEOCODE_FUNCTION_NAME,
            InvocationType="RequestResponse",
            Payload=json.dumps({"area": area}).encode("utf-8"),
        )
        payload = json.loads(response["Payload"].read())
    except Exception as e:
        logger.exception("Could not invoke %s", GEOCODE_FUNCTION_NAME)
        raise PlacesError(f"could not reach the geocoding service: {e}")

    if response.get("FunctionError") or not isinstance(payload, dict):
        raise PlacesError("the geocoding service failed. Try again.")
    if "error" in payload:
        raise PlacesError(payload["error"])
    return payload["lat"], payload["lon"], payload["display_name"]


# ---------------------------------------------------------------------------
# Foursquare API key: read from AWS Secrets Manager
# ---------------------------------------------------------------------------
FSQ_SECRET_NAME = os.getenv("FSQ_SECRET_NAME", "")
KEY_CACHE_SECONDS = 300  # a rotated key is picked up within this time, with no redeploy

_secrets_client = None
_fsq_key_cache = None  # (key, time it was fetched)


def _get_secrets_client():
    global _secrets_client
    if _secrets_client is None:
        import boto3
        from botocore.config import Config

        _secrets_client = boto3.client(
            "secretsmanager",
            config=Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2}),
        )
    return _secrets_client


def _get_fsq_api_key():
    """Return the Foursquare key. Deployed: from Secrets Manager, cached for a few minutes."""
    global _fsq_key_cache
    if not FSQ_SECRET_NAME:
        local_key = os.environ.get("FSQ_API_KEY", "").strip()  # local testing only
        if not local_key:
            raise PlacesError("no Foursquare API key is configured (set FSQ_SECRET_NAME).")
        return local_key

    now = time.monotonic()
    if _fsq_key_cache and now - _fsq_key_cache[1] < KEY_CACHE_SECONDS:
        return _fsq_key_cache[0]
    try:
        response = _get_secrets_client().get_secret_value(SecretId=FSQ_SECRET_NAME)
        key = response["SecretString"].strip()
    except Exception:
        logger.exception("Could not read the secret %s", FSQ_SECRET_NAME)
        raise PlacesError("could not read the Foursquare API key. Check the secret and the function's permission.")
    if not key:
        raise PlacesError("the Foursquare API key secret is empty.")
    _fsq_key_cache = (key, now)
    return key


# ---------------------------------------------------------------------------
# Foursquare search
# ---------------------------------------------------------------------------
def search_foursquare(lat, lon, query="", radius=2000, limit=5):
    api_key = _get_fsq_api_key()

    params = {"ll": f"{lat},{lon}", "radius": int(radius), "limit": limit, "fields": FSQ_FIELDS}
    if query:
        params["query"] = query

    request = urllib.request.Request(
        f"{FSQ_SEARCH_URL}?{urllib.parse.urlencode(params)}",
        headers={
            "Authorization": f"Bearer {api_key}",
            "X-Places-Api-Version": "2025-06-17",
            "accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8")).get("results", [])
    except urllib.error.HTTPError as e:  # must come before URLError, which it extends
        body = e.read().decode("utf-8", "replace")[:200]
        raise PlacesError(f"Places search failed (status {e.code}): {body}")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise PlacesError(f"Error searching places: {e}")


def _coords(place):
    lat, lon = place.get("latitude"), place.get("longitude")
    if lat is None or lon is None:
        main = (place.get("geocodes") or {}).get("main") or {}
        lat, lon = main.get("latitude"), main.get("longitude")
    if lat is None or lon is None:
        return None
    return float(lat), float(lon)


def _summarize(place):
    return {
        "id": place.get("fsq_place_id") or place.get("name"),
        "name": place.get("name", "Unknown"),
        "category": (place.get("categories") or [{}])[0].get("name", "N/A"),
        "address": (place.get("location") or {}).get("address", "address not listed"),
        "distance_m": place.get("distance"),
        "coords": _coords(place),
    }


# ---------------------------------------------------------------------------
# Geometry and formatting helpers (plain code: this is what an LLM can't do reliably)
# ---------------------------------------------------------------------------
def haversine_m(a, b):
    """Straight-line distance in meters between two (lat, lon) points."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(h))


def midpoint(a, b):
    """Geographic midpoint of two (lat, lon) points."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    bx = math.cos(la2) * math.cos(lo2 - lo1)
    by = math.cos(la2) * math.sin(lo2 - lo1)
    lat3 = math.atan2(math.sin(la1) + math.sin(la2), math.sqrt((math.cos(la1) + bx) ** 2 + by**2))
    lon3 = lo1 + math.atan2(by, math.cos(la1) + bx)
    return math.degrees(lat3), (math.degrees(lon3) + 540) % 360 - 180


def fmt_dist(meters):
    return f"{round(meters)} m" if meters < 1000 else f"{meters / 1000:.1f} km"


def walk_min(meters):
    return max(1, round(meters / WALK_METERS_PER_MIN))


def map_link(coords):
    return f"https://www.google.com/maps/search/?api=1&query={coords[0]},{coords[1]}"


def route_link(origin, stops):
    """Google Maps walking directions: origin -> stops -> last stop."""
    pts = [f"{lat},{lon}" for lat, lon in stops]
    link = (
        "https://www.google.com/maps/dir/?api=1&travelmode=walking"
        f"&origin={origin[0]},{origin[1]}&destination={pts[-1]}"
    )
    if len(pts) > 1:
        link += "&waypoints=" + quote("|".join(pts[:-1]), safe=",")
    return link


# ---------------------------------------------------------------------------
# Tools (same logic as the Places agent; they return plain text)
# ---------------------------------------------------------------------------
def find_places(area: str, interest: str = "") -> str:
    try:
        lat, lon, resolved = geocode(area)
        results = search_foursquare(lat, lon, interest)
    except PlacesError as e:
        return f"Error: {e}"

    if not results:
        return f"No {interest or 'places'} found near {resolved}."

    lines = [f"Places near {resolved}:"]
    for p in map(_summarize, results):
        link = f" | map: {map_link(p['coords'])}" if p["coords"] else ""
        lines.append(f"- {p['name']} ({p['category']}) - {p['address']} - {p['distance_m']} m from center{link}")
    return "\n".join(lines)


def plan_walking_route(area: str, interests: list, keep_order: bool = False) -> str:
    interests = [i for i in (interests or []) if i and i.strip()][:5]
    if len(interests) < 2:
        return "Error: give at least two interests to plan a route (use find_places for one)."

    try:
        lat, lon, resolved = geocode(area)
        candidates, missing = {}, []
        for interest in interests:
            found = [c for c in map(_summarize, search_foursquare(lat, lon, interest, radius=1500, limit=5)) if c["coords"]]
            if found:
                candidates[interest] = found
            else:
                missing.append(interest)
    except PlacesError as e:
        return f"Error: {e}"

    if not candidates:
        return f"No matching places found near {resolved} for: {', '.join(interests)}."

    start = (lat, lon)
    current, used, stops = start, set(), []
    remaining = [i for i in interests if i in candidates]

    while remaining:
        def best_for(interest):
            options = [c for c in candidates[interest] if c["id"] not in used]
            return min(options, key=lambda c: haversine_m(current, c["coords"])) if options else None

        if keep_order:
            interest = remaining[0]
        else:
            scored = [(haversine_m(current, b["coords"]), i) for i in remaining if (b := best_for(i))]
            if not scored:
                break
            interest = min(scored)[1]

        remaining.remove(interest)
        pick = best_for(interest)
        if pick is None:
            missing.append(interest)
            continue
        leg = haversine_m(current, pick["coords"])
        stops.append((interest, pick, leg))
        used.add(pick["id"])
        current = pick["coords"]

    if not stops:
        return f"Could not build a route near {resolved}."

    total = sum(leg for _, _, leg in stops)
    lines = [f"Walking plan from {resolved} (straight-line estimates; real streets are usually longer):"]
    for n, (interest, p, leg) in enumerate(stops, 1):
        lines.append(
            f"{n}. [{interest}] {p['name']} ({p['category']}) - {p['address']} - "
            f"{fmt_dist(leg)}, ~{walk_min(leg)} min walk - map: {map_link(p['coords'])}"
        )
    lines.append(f"Total walking: about {fmt_dist(total)}, ~{walk_min(total)} min (not counting time at stops).")
    lines.append("Full route in Google Maps: " + route_link(start, [p["coords"] for _, p, _ in stops]))
    if missing:
        lines.append("No match found for: " + ", ".join(missing))
    return "\n".join(lines)


def meet_in_the_middle(area_a: str, area_b: str, interest: str = "cafe") -> str:
    try:
        a_lat, a_lon, a_name = geocode(area_a)
        b_lat, b_lon, b_name = geocode(area_b)
        a, b = (a_lat, a_lon), (b_lat, b_lon)
        apart = haversine_m(a, b)
        mid = midpoint(a, b)
        radius = min(max(apart / 4, 1000), 5000)
        results = search_foursquare(mid[0], mid[1], interest, radius=radius, limit=10)
    except PlacesError as e:
        return f"Error: {e}"

    rows = []
    for p in map(_summarize, results):
        if not p["coords"]:
            continue
        da, db = haversine_m(a, p["coords"]), haversine_m(b, p["coords"])
        rows.append((max(da, db), da, db, p))
    rows.sort(key=lambda r: r[0])

    if not rows:
        return f"No {interest} found near the midpoint between {area_a} and {area_b}."

    lines = [f"{area_a} and {area_b} are about {fmt_dist(apart)} apart (straight line). Spots near the midpoint:"]
    if apart > 40000:
        lines.append("Note: these areas are far apart, so a midpoint meeting may not be practical.")
    for _, da, db, p in rows[:5]:
        lines.append(
            f"- {p['name']} ({p['category']}) - {p['address']} - "
            f"{area_a}: {fmt_dist(da)}, {area_b}: {fmt_dist(db)} - map: {map_link(p['coords'])}"
        )
    return "\n".join(lines)


def compare_areas(areas: list, interest: str) -> str:
    areas = [a for a in (areas or []) if a and a.strip()][:4]
    if len(areas) < 2 or not interest:
        return "Error: give at least two areas and one kind of place to compare."

    lines = [f"Number of '{interest}' places within 1.5 km of each area's center (counts stop at 50):"]
    try:
        for area in areas:
            lat, lon, _ = geocode(area)
            found = search_foursquare(lat, lon, interest, radius=1500, limit=50)
            count = f"{len(found)}+" if len(found) >= 50 else str(len(found))
            examples = ", ".join(p.get("name", "?") for p in found[:3]) or "none found"
            lines.append(f"- {area}: {count} (e.g. {examples})")
    except PlacesError as e:
        return f"Error: {e}"
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Input checks: the Gateway schema only checks basic types, so check the rest here.
# ---------------------------------------------------------------------------
def _clean_text(value, field, required=True):
    if value is None or value == "":
        if required:
            raise PlacesError(f"'{field}' is required.")
        return ""
    if not isinstance(value, str):
        raise PlacesError(f"'{field}' must be text.")
    value = value.strip()
    if required and not value:
        raise PlacesError(f"'{field}' is required.")
    if len(value) > MAX_TEXT_LENGTH:
        raise PlacesError(f"'{field}' is too long (maximum {MAX_TEXT_LENGTH} characters).")
    return value


def _clean_list(value, field, max_items):
    if not isinstance(value, list):
        raise PlacesError(f"'{field}' must be a list of text values.")
    items = [_clean_text(v, field, required=False) for v in value]
    return [i for i in items if i][:max_items]


def _args_find_places(event):
    return {
        "area": _clean_text(event.get("area"), "area"),
        "interest": _clean_text(event.get("interest"), "interest", required=False),
    }


def _args_plan_walking_route(event):
    return {
        "area": _clean_text(event.get("area"), "area"),
        "interests": _clean_list(event.get("interests"), "interests", 5),
        "keep_order": event.get("keep_order") is True,
    }


def _args_meet_in_the_middle(event):
    return {
        "area_a": _clean_text(event.get("area_a"), "area_a"),
        "area_b": _clean_text(event.get("area_b"), "area_b"),
        "interest": _clean_text(event.get("interest"), "interest", required=False) or "cafe",
    }


def _args_compare_areas(event):
    return {
        "areas": _clean_list(event.get("areas"), "areas", 4),
        "interest": _clean_text(event.get("interest"), "interest"),
    }


TOOLS = {
    "find_places": (find_places, _args_find_places),
    "plan_walking_route": (plan_walking_route, _args_plan_walking_route),
    "meet_in_the_middle": (meet_in_the_middle, _args_meet_in_the_middle),
    "compare_areas": (compare_areas, _args_compare_areas),
}


# ---------------------------------------------------------------------------
# Lambda entrypoint
# ---------------------------------------------------------------------------
def _tool_name(context) -> str:
    """The Gateway sends '<target name>___<tool name>'. Return only the tool name."""
    client_context = getattr(context, "client_context", None)
    custom = getattr(client_context, "custom", None) or {}
    full_name = custom.get("bedrockAgentCoreToolName", "")
    if TOOL_NAME_DELIMITER in full_name:
        return full_name.split(TOOL_NAME_DELIMITER, 1)[1]
    return full_name


def lambda_handler(event, context):
    event = event or {}
    # The Gateway always sends the tool name in the context. The AWS console Test tab cannot
    # set a context, so for console tests the tool name can also be given as {"tool": "..."}.
    name = _tool_name(context) or event.get("tool", "")
    entry = TOOLS.get(name)
    if entry is None:
        return {"result": f"Error: unknown tool '{name}'."}

    tool, parse_args = entry
    try:
        return {"result": tool(**parse_args(event))}
    except PlacesError as e:
        return {"result": f"Error: {e}"}
    except Exception:
        logger.exception("Tool %s failed", name)
        return {"result": "Error: the places service had an unexpected problem. Try again."}