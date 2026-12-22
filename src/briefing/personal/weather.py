from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..core.runtime import ROOT, now


def _fmt_num(val: float) -> str:
    return format(float(val), ".0f") if float(val).is_integer() else format(float(val), ".1f")


def build_open_meteo_url(latitude: float, longitude: float, timezone_name: str = "Asia/Shanghai") -> str:
    tz_enc = timezone_name.replace("/", "%2F")
    return (
        f"https://api.open-meteo.com/v1/forecast?latitude={latitude:.4f}&longitude={longitude:.4f}"
        "&daily=temperature_2m_max,temperature_2m_min"
        "&hourly=temperature_2m,apparent_temperature,precipitation_probability,wind_speed_10m,wind_direction_10m,visibility"
        f"&timezone={tz_enc}&forecast_days=1"
    )


def weather_from_cache(
    sources: dict[str, dict[str, Any]],
    day: str,
    root: Path = ROOT,
    location_cfg: dict[str, Any] | None = None,
    salutation: str = "读者",
) -> dict[str, Any]:
    """
    100% deterministic local weather builder from cached Open-Meteo JSON.
    Supports any configured city/coordinates (configurable per edition or recipient).
    """
    loc = location_cfg or {}
    city_name = str(loc.get("city_name") or loc.get("city") or "北京").replace("市", "").strip() or "本地"
    label = str(loc.get("label") or f"{city_name}市区")
    mode = str(loc.get("mode") or "city_reference")
    prefix = f"{salutation}，" if salutation else ""

    source = sources.get("weather") or {}
    if source.get("status") != "ok":
        return {
            "status": "unavailable",
            "city_name": city_name,
            "location_label": label,
            "mode": mode,
            "summary": "本次未能取得可靠的实时天气，天气接口暂不可用，不作数值推测。",
            "morning": "暂无可靠数据。",
            "evening": "暂无可靠数据。",
            "queried_at": source.get("fetched_at") or now().isoformat(),
            "valid_date": day,
            "source_ids": [],
            "evidence": [],
            "air_quality": "暂无可靠空气质量数据。",
            "warnings": "本次未取得可核实的官方生效预警材料，不能据此判断有无预警。",
            "care": f"{prefix}出门前请查看实时天气并酌情增减衣物。",
        }

    raw = (Path(root) / source["raw_path"]).read_text(encoding="utf-8")
    data = json.loads(raw)
    hourly = data["hourly"]
    daily = data["daily"]
    if daily["time"][0] != day:
        raise ValueError("stale_weather")

    def _indices(begin_h: int, end_h: int) -> list[int]:
        return [
            i
            for i, ts in enumerate(hourly["time"])
            if ts.startswith(day) and begin_h <= int(ts[11:13]) <= end_h
        ]

    def _values(key: str, ix: list[int]) -> list[float]:
        return [float(hourly[key][i]) for i in ix if hourly[key][i] is not None]

    def _span(key: str, ix: list[int], unit: str) -> str:
        xs = _values(key, ix)
        if not xs:
            return "暂无可靠数据"
        return f"{_fmt_num(min(xs))}至{_fmt_num(max(xs))}{unit}"

    morning_ix = _indices(6, 9)
    evening_ix = _indices(17, 20)

    def _describe(ix: list[int]) -> str:
        return (
            f"气温预报约{_span('temperature_2m', ix, '℃')}，"
            f"体感预报约{_span('apparent_temperature', ix, '℃')}，"
            f"降水概率{_span('precipitation_probability', ix, '%')}，"
            f"风速{_span('wind_speed_10m', ix, ' km/h')}。"
        )

    quotes: list[dict[str, str]] = []
    for key in (
        "temperature_2m_min",
        "temperature_2m_max",
        "temperature_2m",
        "apparent_temperature",
        "precipitation_probability",
        "wind_speed_10m",
        "time",
    ):
        m = re.search(rf'"{key}"\s*:\s*\[[^\]]+\]', raw)
        if m and len(m.group(0)) >= 12:
            quotes.append({"source_id": "weather", "quote": m.group(0)})

    t_min = daily["temperature_2m_min"][0]
    t_max = daily["temperature_2m_max"][0]
    t_min_str = "0" if abs(float(t_min)) < 0.05 else str(t_min)

    rain_morning = max(_values("precipitation_probability", morning_ix) or [0.0])
    rain_evening = max(_values("precipitation_probability", evening_ix) or [0.0])
    min_feel = min(_values("apparent_temperature", morning_ix + evening_ix) or [10.0])

    if max(rain_morning, rain_evening) >= 40.0:
        care = f"{prefix}今天出行时段有明显降水概率，记得随身带伞并注意防滑；按体感温度及时增减衣物。"
    elif min_feel <= 5.0:
        care = f"{prefix}早晚体感偏冷，出门记得多加一件挡风保暖外套，留意现场天气变化。"
    else:
        care = f"{prefix}出门前按体感温度添减衣物，留意现场天气变化。"

    summary = (
        f"按{city_name}市区公开模型预报参考（定位锚点：{label}），坐标 {data['latitude']}、{data['longitude']}，不作为站点实测数据。"
        f"Open-Meteo所给{day}日最低至最高气温预报约{t_min_str}至{t_max}℃。"
        "数据时区为Asia/Shanghai。查询时间以本次获取日志为准，接口未提供独立的预报发布时刻，不能把查询时间称为模型更新时间。"
    )

    return {
        "status": "ok",
        "city_name": city_name,
        "location_label": label,
        "mode": mode,
        "summary": summary,
        "morning": _describe(morning_ix),
        "evening": _describe(evening_ix),
        "queried_at": source["fetched_at"],
        "valid_date": day,
        "source_ids": ["weather"],
        "evidence": quotes,
        "air_quality": "暂无可靠空气质量数据，当前接口未提供AQI或首要污染物。",
        "warnings": "本次未取得可核实的官方生效预警材料，不能据此判断有无预警。",
        "care": care,
    }
