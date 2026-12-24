from __future__ import annotations

from dataclasses import asdict, dataclass


US_TIMEZONES = {
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "US Mountain Standard Time": "America/Phoenix",
    "Pacific Standard Time": "America/Los_Angeles",
    "Alaskan Standard Time": "America/Anchorage",
    "Hawaiian Standard Time": "Pacific/Honolulu",
}


@dataclass(frozen=True)
class RegionProfile:
    country: str
    locale: str
    chrome_languages: str
    windows_timezone: str
    iana_timezone: str
    latitude: float
    longitude: float

    def to_dict(self) -> dict:
        return asdict(self)


def get_region(country: str, us_timezone: str = "") -> RegionProfile:
    code = country.upper().strip()
    if code == "GB":
        return RegionProfile("GB", "en-GB", "en-GB,en", "GMT Standard Time", "Europe/London", 51.5085, -0.1257)
    if code == "US":
        if us_timezone not in US_TIMEZONES:
            raise ValueError("美国出口必须由用户确认有效的 Windows 时区。")
        coordinates = {
            "Eastern Standard Time": (40.7128, -74.0060),
            "Central Standard Time": (41.8781, -87.6298),
            "Mountain Standard Time": (39.7392, -104.9903),
            "US Mountain Standard Time": (33.4484, -112.0740),
            "Pacific Standard Time": (34.0522, -118.2437),
            "Alaskan Standard Time": (61.2181, -149.9003),
            "Hawaiian Standard Time": (21.3099, -157.8581),
        }[us_timezone]
        return RegionProfile("US", "en-US", "en-US,en", us_timezone, US_TIMEZONES[us_timezone], *coordinates)
    raise ValueError(f"暂不支持出口国家或地区：{code or '未知'}")
