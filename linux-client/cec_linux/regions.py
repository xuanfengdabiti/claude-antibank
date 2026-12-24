from __future__ import annotations

from dataclasses import asdict, dataclass

# IANA timezone -> (latitude, longitude) for US exits. Users must pick one.
US_TIMEZONES = {
    "America/New_York": (40.7128, -74.0060),
    "America/Chicago": (41.8781, -87.6298),
    "America/Denver": (39.7392, -104.9903),
    "America/Phoenix": (33.4484, -112.0740),
    "America/Los_Angeles": (34.0522, -118.2437),
    "America/Anchorage": (61.2181, -149.9003),
    "Pacific/Honolulu": (21.3099, -157.8581),
}


@dataclass(frozen=True)
class RegionProfile:
    country: str
    locale: str
    chrome_languages: str
    timezone: str
    latitude: float
    longitude: float

    @property
    def linux_locale(self) -> str:
        return self.locale.replace("-", "_") + ".UTF-8"

    def to_dict(self) -> dict:
        return asdict(self)


def us_timezone_choices() -> list[str]:
    return list(US_TIMEZONES)


def get_region(country: str, timezone: str = "") -> RegionProfile:
    code = country.upper().strip()
    if code == "GB":
        return RegionProfile("GB", "en-GB", "en-GB,en", "Europe/London", 51.5085, -0.1257)
    if code == "US":
        if timezone not in US_TIMEZONES:
            raise ValueError(
                "美国出口必须指定 IANA 时区（--timezone），可选：" + "、".join(US_TIMEZONES)
            )
        lat, lon = US_TIMEZONES[timezone]
        return RegionProfile("US", "en-US", "en-US,en", timezone, lat, lon)
    raise ValueError(f"暂不支持出口国家或地区：{code or '未知'}")
