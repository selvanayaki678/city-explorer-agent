"""
Weather tools as an AWS Lambda function, for use as an AgentCore Gateway Lambda target.

Tools: get_air_quality, get_weather
Data:  Open-Meteo (air quality, weather). Weather data by Open-Meteo.com
Geocoding: done by the shared geocode Lambda (GEOCODE_FUNCTION_NAME), not in this file.

How the Gateway calls this function:
  - event   = the tool arguments, for example {"area": "Indiranagar, Bengaluru"}
  - context = carries the tool name in context.client_context.custom["bedrockAgentCoreToolName"],
              in the form "<target name>___<tool name>". The prefix is removed below.
  - the function must return JSON the Gateway can parse.

Only the Python standard library and boto3 (already in the Lambda runtime) are used,
so the function deploys as a single file.
"""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache

logger = logging.getLogger()
logger.setLevel(logging.INFO)

AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WX_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_FUNCTION_NAME = os.getenv("GEOCODE_FUNCTION_NAME", "city-geocode")

TOOL_NAME_DELIMITER = "___"
MAX_AREA_LENGTH = 200


class ConditionsError(Exception):
    """A problem to report to the agent in plain words."""


def http_get_json(url, params, headers=None):
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(f"{url}?{query}", headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        host = urllib.parse.urlparse(url).netloc
        raise ConditionsError(f"request to {host} failed: {e}")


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
        raise ConditionsError(f"could not reach the geocoding service: {e}")

    if response.get("FunctionError") or not isinstance(payload, dict):
        raise ConditionsError("the geocoding service failed. Try again.")
    if "error" in payload:
        raise ConditionsError(payload["error"])
    return payload["lat"], payload["lon"], payload["display_name"]


def aqi_category(aqi):
    """Plain code, not LLM guesswork: US AQI bands."""
    for limit, label in [(50, "Good"), (100, "Moderate"),
                         (150, "Unhealthy for sensitive groups"),
                         (200, "Unhealthy"), (300, "Very unhealthy")]:
        if aqi <= limit:
            return label
    return "Hazardous"


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def get_air_quality(area: str) -> str:
    try:
        lat, lon, resolved = geocode(area)
        data = http_get_json(AQ_URL, {
            "latitude": lat, "longitude": lon,
            "current": "us_aqi,pm2_5,pm10,uv_index", "timezone": "auto"})
        c = data["current"]
    except ConditionsError as e:
        return f"Error: {e}"
    except KeyError as e:
        return f"Error: air quality lookup failed: missing field {e}"

    aqi = c.get("us_aqi")
    rating = f"{aqi} ({aqi_category(aqi)})" if aqi is not None else "not available"
    return (f"Air quality near {resolved} (as of {c.get('time')}): US AQI {rating}, "
            f"PM2.5 {c.get('pm2_5')} ug/m3, PM10 {c.get('pm10')} ug/m3, UV index {c.get('uv_index')}.")


def get_weather(area: str) -> str:
    try:
        lat, lon, resolved = geocode(area)
        data = http_get_json(WX_URL, {
            "latitude": lat, "longitude": lon,
            "current": "temperature_2m,precipitation",
            "daily": "sunrise,sunset,precipitation_probability_max",
            "forecast_days": 1, "timezone": "auto"})
        c, d = data["current"], data["daily"]
        rain = d["precipitation_probability_max"][0]
        sunrise = d["sunrise"][0][-5:]
        sunset = d["sunset"][0][-5:]
    except ConditionsError as e:
        return f"Error: {e}"
    except (KeyError, IndexError) as e:
        return f"Error: weather lookup failed: missing field {e}"

    return (f"Weather near {resolved}: {c.get('temperature_2m')} C now, "
            f"rain chance today up to {rain}%, "
            f"sunrise {sunrise}, sunset {sunset} (local time).")


TOOLS = {
    "get_air_quality": get_air_quality,
    "get_weather": get_weather,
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
    tool = TOOLS.get(name)
    if tool is None:
        return {"result": f"Error: unknown tool '{name}'."}

    area = (event or {}).get("area")
    if not isinstance(area, str) or not area.strip():
        return {"result": "Error: 'area' is required, for example 'Indiranagar, Bengaluru'."}
    area = area.strip()
    if len(area) > MAX_AREA_LENGTH:
        return {"result": f"Error: 'area' is too long (maximum {MAX_AREA_LENGTH} characters)."}

    try:
        return {"result": tool(area)}
    except Exception:
        logger.exception("Tool %s failed for area %r", name, area)
        return {"result": "Error: the weather service had an unexpected problem. Try again."}