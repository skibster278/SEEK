"""Example SEEK plugin. Any *.py in plugins/ is loaded at startup and on "Reload plugins".

Write a function, decorate it with @tool, save the file, click Reload in the Tools panel:
SEEK can use it immediately, no rebuild or restart.
"""
import datetime
import json
import urllib.request

from seek.tools import ToolResult, tool


@tool(
    "current_time",
    "Get the current date and time in any IANA timezone (e.g. 'Asia/Tokyo').",
    {"properties": {"timezone": {"type": "string"}}},
    category="plugins",
)
def current_time(ctx, timezone: str = "UTC"):
    from zoneinfo import ZoneInfo

    try:
        now = datetime.datetime.now(ZoneInfo(timezone))
    except Exception:
        return ToolResult(f"Unknown timezone '{timezone}'.", is_error=True)
    return now.strftime("%A %Y-%m-%d %H:%M:%S %Z")


@tool(
    "weather",
    "Current weather for a latitude/longitude (Open-Meteo, no API key).",
    {"properties": {"latitude": {"type": "number"}, "longitude": {"type": "number"}},
     "required": ["latitude", "longitude"]},
    category="plugins",
)
def weather(ctx, latitude: float, longitude: float):
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={latitude}&longitude={longitude}"
           "&current=temperature_2m,wind_speed_10m,weather_code")
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.dumps(json.load(r).get("current", {}))
