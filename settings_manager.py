import json
import os
import re

from shelf_life import shelf_from, shelf_fields, validate_shelf

SETTINGS_FILE = os.path.join(os.path.dirname(__file__), "settings.json")

# Label types, one per roll the printer can hold:
#   single — one small label per row
#   double — two small labels side by side (2-up)
#   large  — one 75 x 50 mm CRYSTAL CLEAR label per row
# Every print job carries its own type. The "roll_type" setting is only the
# default: what the web UI starts on and what Telegram always prints.
VALID_ROLL_TYPES = {"single", "double", "large"}

# ── Print geometry (all values in mm) ─────────
GEOMETRY_DEFAULTS = {
    "label_width_mm":   50,   # small sticker width (single and 2-up)
    "label_height_mm":  40,   # small sticker height (single and 2-up)
    "single_vgap_mm":   2,    # vertical gap between labels on the 1-up roll
    "double_vgap_mm":   2,    # vertical gap between rows on the 2-up roll
    "double_gap_mm":    1,    # horizontal gap between the two stickers (2-up)
    "double_margin_mm": 2,    # blank margin on each outer edge (2-up)
    "large_width_mm":   75,   # large (CRYSTAL CLEAR) sticker width
    "large_height_mm":  50,   # large (CRYSTAL CLEAR) sticker height
    "large_vgap_mm":    2,    # vertical gap between labels on the large roll
    # Print offset, per roll: moves the whole print right (x) and down (y),
    # negative for left and up, so it sits square on the pre-printed stock
    "single_offset_x_mm": 0,
    "single_offset_y_mm": 0,
    "double_offset_x_mm": 0,
    "double_offset_y_mm": 0,
    "large_offset_x_mm":  0,
    "large_offset_y_mm":  0,
}

# (min, max) allowed range for each geometry field, in mm
GEOMETRY_LIMITS = {
    "label_width_mm":   (20, 100),
    "label_height_mm":  (20, 100),
    "single_vgap_mm":   (0, 20),
    "double_vgap_mm":   (0, 20),
    "double_gap_mm":    (0, 30),
    "double_margin_mm": (0, 30),
    # The large layout is drawn for 75 x 50: these are the sizes it still
    # fits (below 49 mm tall the footer lines run into each other)
    "large_width_mm":   (70, 100),
    "large_height_mm":  (49, 60),
    "large_vgap_mm":    (0, 20),
    # Enough to square up a roll. Print moved further than the 1-2 mm the
    # layouts keep clear at their edges would cut into the text.
    "single_offset_x_mm": (-3, 3),
    "single_offset_y_mm": (-3, 3),
    "double_offset_x_mm": (-3, 3),
    "double_offset_y_mm": (-3, 3),
    "large_offset_x_mm":  (-3, 3),
    "large_offset_y_mm":  (-3, 3),
}

# How the offsets are named in an error, as the Settings tab labels them
GEOMETRY_NAMES = {
    f"{roll}_offset_{axis}_mm": f"{label}: move print {direction}"
    for roll, label in (("single", "1-up roll"), ("double", "2-up roll"), ("large", "Large label"))
    for axis, direction in (("x", "right"), ("y", "down"))
}

# ── Print quality ──────────────────────────────
# Sent with every job (TSPL DENSITY and SPEED), so labels come out the same
# whatever the printer was last left at. Darker and slower prints solid
# black; too dark and the type starts to bleed. Tune both with a test label.
PRINT_DEFAULTS = {
    "print_density": 8,   # darkness, 0 (lightest) to 15 (darkest)
    "print_speed":   3,   # inches per second
}

# (min, max), whole numbers. The TE244 prints at 2 to 6 inches per second.
PRINT_LIMITS = {
    "print_density": (0, 15),
    "print_speed":   (2, 6),
}
PRINT_NAMES = {"print_density": "Darkness", "print_speed": "Print speed"}

# ── Label text defaults ────────────────────────
# These are all mandatory declarations under FSSAI Reg 5(6)(a), 5(7) and
# Reg 10, so they are content settings only — there is deliberately no
# switch to hide any of them.
LABEL_TEXT_DEFAULTS = {
    "fssai_number":    "13620011000563",
    # Reg 5(6)(a): the name must be preceded by a qualifying phrase.
    "company_prefix":  "Packed & Marketed by",
    "company_name":    "SRI RADHE TRADERS",
    # Reg 5(6)(a) requires the COMPLETE address, door number included.
    "company_address": "15-7-173/A, BEGUM BAZAR, HYDERABAD, TELANGANA - 500012",
    # Reg 10(4): a non-retail pack must say it is not for sale to consumers.
    # Printed in capitals at the foot of every product label.
    "non_retail_text": "NOT FOR DIRECT SALE TO CONSUMER",
}

# The longest non-retail statement. Ordinary wording this long still sets
# at 14 px or more on both label sizes. The printer never goes below 12 px
# (capitals 1.1 mm tall) and squeezes the line sideways instead.
NON_RETAIL_TEXT_MAX = 60

# ── Brand (large label only) ───────────────────
# The registered trade mark printed across the top of the 75 x 50 label.
# The mark is a setting, not hard-coded: Trade Marks Act s.107 makes it an
# offence to show (R) on a mark that is not registered, or on goods outside
# the classes it is registered for — switch to (TM) or none if that applies.
BRAND_DEFAULTS = {
    "brand_name":    "CRYSTAL CLEAR",
    "brand_mark":    "®",
    # Printed as "Customer Care: <this>". Optional — blank leaves the line off.
    "customer_care": "radhetraders.dk@gmail.com",
}

VALID_BRAND_MARKS = {"®", "™", ""}   # (R), (TM), none

# ── Date defaults ──────────────────────────────
# Use By = Packed + this shelf life for any product that does not set its
# own. A setting rather than a constant because it is a business decision:
# FSSAI fixes the FORMAT of the two dates, not the shelf life.
#
# Stored as ONE of the two keys, whichever unit was picked (see
# shelf_life.py); the months key below only fills in when neither is set.
DATE_DEFAULTS = {
    "default_shelf_months": 2,
}
DATE_KEYS = ("default_shelf_months", "default_shelf_days")

# ── Document printer (Docs tab) ────────────────
# The office printer the Docs tab prints files on, and how often the server
# knocks on it over the network. A knock keeps a Wi-Fi printer's connection
# in use and tells the Docs tab when the printer has stopped answering.
DOC_DEFAULTS = {
    "doc_printer":           "",   # Windows printer name; blank = the HP printer, found automatically
    "doc_keepalive_minutes": 2,    # 0 = off
}

DOC_KEEPALIVE_LIMITS = (0, 30)   # minutes

# Dropped in the FSSAI compliance pass: the two visibility toggles could
# produce a label with no licence number or no name and address, and
# company_line has been split into prefix / name / address above.
RETIRED_KEYS = ("show_fssai", "show_company_line", "company_line")

DEFAULT_SETTINGS = {
    "roll_type": "single",  # default label type: "single" | "double" | "large"
    **GEOMETRY_DEFAULTS,
    **PRINT_DEFAULTS,
    **DATE_DEFAULTS,
    **LABEL_TEXT_DEFAULTS,
    **BRAND_DEFAULTS,
    **DOC_DEFAULTS,
}


def _coerce_mm(value, default):
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    # keep whole numbers as ints so TSPL emits "50 mm" not "50.0 mm"
    return int(num) if float(num).is_integer() else num


def _load() -> dict:
    if not os.path.exists(SETTINGS_FILE):
        _save(DEFAULT_SETTINGS.copy())
        return DEFAULT_SETTINGS.copy()
    try:
        with open(SETTINGS_FILE, "r") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        data = {}
    # Ensure all default keys exist
    changed = False
    for key, val in DEFAULT_SETTINGS.items():
        # A default shelf life in days stands in for the months key
        if key in DATE_KEYS and any(k in data for k in DATE_KEYS):
            continue
        if key not in data:
            data[key] = val
            changed = True
    # Drop settings that no longer drive the label
    for key in RETIRED_KEYS:
        if key in data:
            del data[key]
            changed = True
    if changed:
        _save(data)
    return data


def _save(data: dict):
    # Atomic write: open(..., "w") truncates first, so an interrupted or
    # concurrent write would leave a partial file that _load() cannot parse.
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, SETTINGS_FILE)


def get_settings() -> dict:
    return _load()


def normalize_roll_type(value):
    """'single' / 'double' / 'large' from any casing, or None if it is not one of them."""
    value = (value or "").strip().lower()
    return value if value in VALID_ROLL_TYPES else None


def get_roll_type() -> str:
    """Returns the default label type: 'single', 'double' or 'large'."""
    return normalize_roll_type(_load().get("roll_type")) or "single"


def set_roll_type(value: str):
    """
    Set the default label type. Returns the normalized value on success,
    or None if the value is invalid.
    """
    value = normalize_roll_type(value)
    if value is None:
        return None
    data = _load()
    data["roll_type"] = value
    _save(data)
    return value


def get_geometry() -> dict:
    """Return all print-geometry values (mm), coerced and clamped to valid ranges."""
    data = _load()
    geo = {}
    for key, default in GEOMETRY_DEFAULTS.items():
        val = _coerce_mm(data.get(key, default), default)
        lo, hi = GEOMETRY_LIMITS[key]
        val = max(lo, min(hi, val))
        geo[key] = int(val) if float(val).is_integer() else val
    return geo


def set_geometry(updates: dict):
    """
    Update one or more geometry values. Returns (applied_dict, None) on success
    or (None, error_message) if any value is invalid / out of range.
    """
    if not updates:
        return {}, None
    data = _load()
    applied = {}
    for key, raw in updates.items():
        if key not in GEOMETRY_DEFAULTS:
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None, f"Invalid value for {key}"
        lo, hi = GEOMETRY_LIMITS[key]
        if val < lo or val > hi:
            name = GEOMETRY_NAMES.get(key) or key.replace('_mm', '').replace('_', ' ')
            return None, f"{name} must be between {lo} and {hi} mm"
        val = int(val) if float(val).is_integer() else val
        data[key] = val
        applied[key] = val
    _save(data)
    return applied, None


def get_print_offset(roll: str) -> tuple:
    """(right, down) in mm that the roll's print is moved by, clamped to range."""
    geo = get_geometry()
    return geo.get(f"{roll}_offset_x_mm", 0), geo.get(f"{roll}_offset_y_mm", 0)


# ── Print quality settings ────────────────────────
def get_print_settings() -> dict:
    """Darkness and speed for the print job, as whole numbers clamped to range."""
    data = _load()
    out = {}
    for key, default in PRINT_DEFAULTS.items():
        lo, hi = PRINT_LIMITS[key]
        try:
            val = int(data.get(key, default))
        except (TypeError, ValueError):
            val = default
        out[key] = max(lo, min(hi, val))
    return out


def set_print_settings(updates: dict):
    """
    Update the darkness and speed. Returns (applied_dict, None) on success or
    (None, error_message) if a value is not a whole number in range.
    """
    if not updates:
        return {}, None
    data = _load()
    applied = {}
    for key, raw in updates.items():
        if key not in PRINT_DEFAULTS:
            continue
        lo, hi = PRINT_LIMITS[key]
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            val = None
        if val is None or not lo <= val <= hi:
            return None, f"{PRINT_NAMES[key]} must be a whole number from {lo} to {hi}"
        data[key] = val
        applied[key] = val
    _save(data)
    return applied, None


# ── Date settings ─────────────────────────────────
def get_default_shelf():
    """(n, "months" | "days"): the shelf life of a product that sets none."""
    return (shelf_from(_load(), prefix="default_")
            or (DATE_DEFAULTS["default_shelf_months"], "months"))


def set_date_settings(updates: dict):
    """
    Set the default shelf life from default_shelf_months or
    default_shelf_days (one of them). Returns (applied_dict, None) on
    success or (None, error_message) if it is not a whole number in range.
    """
    updates = {k: v for k, v in (updates or {}).items() if k in DATE_KEYS}
    if not updates:
        return {}, None
    shelf, err = validate_shelf(updates.get("default_shelf_months"),
                                updates.get("default_shelf_days"))
    if err:
        return None, err.replace("Shelf life", "Default shelf life", 1)
    if shelf is None:
        return None, "Default shelf life cannot be blank"
    data = _load()
    for key in DATE_KEYS:
        data.pop(key, None)            # the other unit's key goes
    applied = shelf_fields(shelf, prefix="default_")
    data.update(applied)
    _save(data)
    return applied, None


# ── Document printer settings ─────────────────────
def get_doc_settings() -> dict:
    """The Docs tab's printer name ('' = automatic) and keep-alive minutes, clamped to range."""
    data = _load()
    lo, hi = DOC_KEEPALIVE_LIMITS
    try:
        minutes = int(data.get("doc_keepalive_minutes", DOC_DEFAULTS["doc_keepalive_minutes"]))
    except (TypeError, ValueError):
        minutes = DOC_DEFAULTS["doc_keepalive_minutes"]
    return {
        "doc_printer":           str(data.get("doc_printer") or "").strip(),
        "doc_keepalive_minutes": max(lo, min(hi, minutes)),
    }


def set_doc_settings(updates: dict):
    """
    Update the document printer settings. Returns (applied_dict, None) on
    success or (None, error_message) if a value is invalid. Whether the
    printer is installed is checked by the caller, which can see Windows.
    """
    if not updates:
        return {}, None
    data = _load()
    applied = {}
    lo, hi = DOC_KEEPALIVE_LIMITS
    for key, raw in updates.items():
        if key == "doc_printer":
            val = str(raw or "").strip()
            if len(val) > 200:
                return None, "Printer name is too long"
        elif key == "doc_keepalive_minutes":
            try:
                val = int(str(raw).strip())
            except (TypeError, ValueError):
                val = None
            if val is None or not lo <= val <= hi:
                return None, f"Keep-awake check must be a whole number of minutes from {lo} to {hi}"
        else:
            continue
        data[key] = val
        applied[key] = val
    _save(data)
    return applied, None


# ── Label text settings (FSSAI / company line) ────
def get_label_text_settings() -> dict:
    """Return the label text visibility & content settings."""
    data = _load()
    return {k: data.get(k, v) for k, v in LABEL_TEXT_DEFAULTS.items()}


def set_label_text_settings(updates: dict):
    """
    Update label text settings. Accepts any subset of LABEL_TEXT_DEFAULTS keys.
    Returns (applied_dict, None) on success or (None, error_message) on failure.
    """
    if not updates:
        return {}, None
    data = _load()
    applied = {}
    for key, raw in updates.items():
        if key not in LABEL_TEXT_DEFAULTS:
            continue
        val = str(raw).strip()
        if not val:
            # Every one of these is a mandatory declaration — blanking any
            # of them would print a non-compliant label.
            return None, f"{key.replace('_', ' ').title()} cannot be empty"
        if key == "fssai_number":
            # Always 14 digits, as the logo sticker checks. A number saved a
            # digit or two short prints in full and passes for right, so it
            # went out on every label. Spaces are dropped; [0-9], not \d,
            # which passes digits the label font cannot draw.
            val = "".join(val.split())
            if not re.fullmatch(r"[0-9]{14}", val):
                return None, "FSSAI number must be exactly 14 digits"
        if key == "non_retail_text":
            val = " ".join(val.split()).upper()
            if len(val) > NON_RETAIL_TEXT_MAX:
                return None, f"Non-retail statement must be {NON_RETAIL_TEXT_MAX} characters or fewer"
        data[key] = val
        applied[key] = val
    _save(data)
    return applied, None


# ── Brand settings (large label) ──────────────────
def set_brand_settings(updates: dict):
    """
    Update the brand name, its registration mark and the customer care line.
    Returns (applied_dict, None) on success or (None, error_message) on failure.
    """
    if not updates:
        return {}, None
    data = _load()
    applied = {}
    for key, raw in updates.items():
        if key not in BRAND_DEFAULTS:
            continue
        val = str(raw).strip()
        if key == "brand_name" and not val:
            return None, "Brand name cannot be empty"
        if key == "brand_mark" and val not in VALID_BRAND_MARKS:
            return None, "Brand mark must be ®, ™ or none"
        data[key] = val
        applied[key] = val
    _save(data)
    return applied, None
