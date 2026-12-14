from dateutil.relativedelta import relativedelta

# ── Shelf life ─────────────────────────────────
# How long a product is good for after packing: a whole number of months
# (rava, dal, dry fruits) or of days (short-life goods, e.g. 45 days).
# Use By = Packed + the shelf life.
#
# Kept as (n, unit) in code. Stored with the unit in the key, one key per
# entry: a product as "shelf_months": 6 or "shelf_days": 45, the settings
# default as "default_shelf_months" / "default_shelf_days". Lists written
# before days existed only ever hold the months key, so they read unchanged.

UNITS = ("months", "days")          # also relativedelta()'s keyword names

# (min, max) for each unit: up to five years either way
LIMITS = {"months": (1, 60), "days": (1, 1825)}


def shelf_from(data: dict, prefix: str = ""):
    """
    (n, unit) from a dict's {prefix}shelf_days or {prefix}shelf_months, or
    None when it sets neither. A hand-edited value that is not a whole
    number reads as unset; one out of range is pulled back into range.
    """
    if not isinstance(data, dict):
        return None
    for unit in ("days", "months"):
        raw = data.get(f"{prefix}shelf_{unit}")
        try:
            n = int(raw)
        except (TypeError, ValueError):
            continue
        if n > 0:
            lo, hi = LIMITS[unit]
            return max(lo, min(hi, n)), unit
    return None


def shelf_fields(shelf, prefix: str = "") -> dict:
    """{prefix + "shelf_" + unit: n} for storing, {} for no shelf life."""
    if not shelf:
        return {}
    n, unit = shelf
    return {f"{prefix}shelf_{unit}": n}


def _blank(raw) -> bool:
    return raw is None or str(raw).strip() == ""


def validate_shelf(months=None, days=None):
    """
    ((n, unit) or None, error or None) from a months value and a days value,
    as a form or request sends them. Both blank means "use the default".
    """
    if not _blank(months) and not _blank(days):
        return None, "Give the shelf life in months or in days, not both"
    unit, raw = ("days", days) if not _blank(days) else ("months", months)
    if _blank(raw):
        return None, None
    try:
        n = int(str(raw).strip())
    except ValueError:
        return None, f"Shelf life must be a whole number of {unit}"
    lo, hi = LIMITS[unit]
    if not lo <= n <= hi:
        return None, f"Shelf life must be between {lo} and {hi} {unit}"
    return (n, unit), None


def describe_shelf(shelf) -> str:
    """'45 days', '1 month', '6 months'."""
    n, unit = shelf
    return f"{n} {unit[:-1] if n == 1 else unit}"


def add_shelf(dt, shelf):
    """dt + the shelf life. 31 Jan + 1 month is 28/29 Feb, not 3 Mar."""
    n, unit = shelf
    return dt + relativedelta(**{unit: n})
