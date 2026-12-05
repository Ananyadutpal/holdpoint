"""Numeric requirement checks with pint. The model reads numbers; Python compares them."""
from __future__ import annotations

import re
from functools import lru_cache

import pint

_ALIASES = {
    "ka": "kA", "kaic": "kA", "ka rms": "kA", "ka sym": "kA", "ka symmetrical": "kA", "a": "A", "amp": "A", "amps": "A",
    "ampere": "A", "amperes": "A", "v": "V", "volt": "V", "volts": "V", "vac": "V", "kv": "kV", "kva": "kVA", "mva": "MVA",
    "w": "W", "kw": "kW", "mw": "MW", "hz": "Hz", "°c": "degC", "degc": "degC", "deg c": "degC", "c": "degC", "celsius": "degC",
    "°f": "degF", "degf": "degF", "f": "degF", "%": "percent", "percent": "percent", "pct": "percent", "mm": "mm", "in": "inch",
    "inch": "inch", "inches": "inch", "ft": "ft", "feet": "ft", "lb": "lb", "lbs": "lb", "kg": "kg", "db": "dB", "dba": "dB",
    "months": "month", "month": "month", "years": "year", "year": "year", "weeks": "week", "week": "week", "days": "day",
    "day": "day", "cycles": "count", "cycle": "count", "": "dimensionless",
}


@lru_cache(maxsize=1)
def ureg() -> pint.UnitRegistry:
    u = pint.UnitRegistry(autoconvert_offset_to_baseunit=True)
    u.define("count = []")
    return u


def norm_unit(unit: str) -> str | None:
    s = (unit or "").strip().lower().replace("·", " ")
    s = re.sub(r"\s+", " ", s)
    if s in _ALIASES:
        return _ALIASES[s]
    s2 = s.split(" ")[0]
    if s2 in _ALIASES:
        return _ALIASES[s2]
    try:
        ureg().Unit(unit)
        return unit
    except Exception:
        return None


def quantity(value: float | None, unit: str):
    if value is None:
        return None
    u = norm_unit(unit)
    if u is None:
        return None
    if u == "dB":
        return ureg().Quantity(value, "dimensionless")
    try:
        return ureg().Quantity(float(value), u)
    except Exception:
        return None


def compare(req_op: str, req_value: float | None, req_unit: str, offered_value: float | None, offered_unit: str,
            req_max: float | None = None) -> tuple[str, str]:
    """Return (status, explanation). status: complies | deviates | unclear."""
    op = (req_op or "").strip().replace("≥", ">=").replace("≤", "<=").replace("=>", ">=").replace("=<", "<=")
    op = {"min": ">=", "at least": ">=", "not less than": ">=", "max": "<=", "at most": "<=", "not more than": "<=",
          "equals": "=", "==": "="}.get(op.lower(), op)
    rq = quantity(req_value, req_unit)
    oq = quantity(offered_value, offered_unit or req_unit)
    if rq is None or oq is None:
        return "unclear", f"could not read units (required '{req_unit}', offered '{offered_unit}')"
    try:
        o = oq.to(rq.units)
    except pint.DimensionalityError:
        return "unclear", f"units don't compare: {rq.units} vs {oq.units}"
    ov, rv = float(o.magnitude), float(rq.magnitude)
    fmt = lambda v: f"{v:g}"  # noqa: E731
    unit_txt = f"{rq.units:~}" if str(rq.units) != "dimensionless" else ""
    if op == ">=":
        ok = ov >= rv - 1e-9
        rel = f"required >= {fmt(rv)} {unit_txt}; offered {fmt(ov)} {unit_txt}"
    elif op == "<=":
        ok = ov <= rv + 1e-9
        rel = f"required <= {fmt(rv)} {unit_txt}; offered {fmt(ov)} {unit_txt}"
    elif op in ("range", "between") and req_max is not None:
        mx = quantity(req_max, req_unit)
        ok = rv - 1e-9 <= ov <= float(mx.to(rq.units).magnitude) + 1e-9
        rel = f"required {fmt(rv)}-{fmt(float(mx.magnitude))} {unit_txt}; offered {fmt(ov)} {unit_txt}"
    elif op in ("=", ""):
        ok = abs(ov - rv) <= max(1e-9, abs(rv) * 1e-6)
        rel = f"required = {fmt(rv)} {unit_txt}; offered {fmt(ov)} {unit_txt}"
    else:
        return "unclear", f"unknown comparison '{req_op}'"
    return ("complies" if ok else "deviates"), rel.strip()
