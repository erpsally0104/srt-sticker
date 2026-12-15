from dataclasses import dataclass, field
from typing import Optional, Tuple
from datetime import datetime
from dateutil.relativedelta import relativedelta
import re

from product_manager import lookup_product
from settings_manager import get_default_shelf
from shelf_life import add_shelf, describe_shelf


@dataclass
class PrintRequest:
    product: str
    weight: str
    quantity: int
    packed_on: str
    best_before: str
    label_type: str = "product"  # "product", "ingredients", "fssai", or "info": a
                                 # product's ingredients & nutrition sticker alone
    ingredients: str = ""        # raw ingredients text for ingredients labels, and
                                 # for a product label's info sticker
    hotel: str = "general"       # hotel/client this product belongs to
    fssai_number: str = ""       # licence number for FSSAI logo labels
    roll_type: str = ""          # "single", "double" or "large"; "" = the default
                                 # label type, filled in when the job is queued
    allergens: str = ""          # "PEANUT" / "GLUTEN (WHEAT), SOY": prints as CONTAINS: ...
    requested_as: str = ""       # what was typed, when the list knew it by another
                                 # name (PHALLI → PEANUTS) or corrected a typo
    as_typed: bool = False       # print the name exactly as typed: no English
                                 # name, no other-name or typo correction
    info_sticker: bool = False   # product label: each one is followed by an
                                 # ingredients & nutrition sticker
    nutrition: dict = field(default_factory=dict)   # that sticker's values per 100 g,
                                 # keyed as product_info.NUTRIENTS; {} = ingredients only


def resolve_date(raw: str, fallback: datetime = None) -> Optional[datetime]:
    """
    Resolve a flexible date string into a datetime.

    Formatting happens later in format_date_pair(), because the printed
    format depends on the shelf life — the gap between the two dates —
    not on either date alone.

    Supported inputs:
        ""  / None          → None (caller uses default)
        "today"             → today's date
        "today + 3 months"  → today + 3 months  (also: "today+3months", "today + 6 month")
        "15/04/2026"        → DD/MM/YYYY parsed
        "15-04-2026"        → DD-MM-YYYY parsed
        "15/04/26"          → DD/MM/YY parsed
        "15-04-26"          → DD-MM-YY parsed

    Returns a datetime, or None if input is empty/blank.
    Raises ValueError on unparseable input.
    """
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None

    low = raw.lower().replace(" ", "")

    # "today" or "today+Nmonth(s)"
    if low.startswith("today"):
        base = fallback or datetime.now()
        rest = low[5:]  # after "today"
        if not rest:
            return base
        # Match +Nmonth(s) or +Nday(s) or +Nyear(s)
        m = re.match(r"^\+(\d+)(months?|days?|years?)$", rest)
        if m:
            num  = int(m.group(1))
            unit = m.group(2)
            if unit.startswith("month"):
                return base + relativedelta(months=num)
            elif unit.startswith("day"):
                return base + relativedelta(days=num)
            elif unit.startswith("year"):
                return base + relativedelta(years=num)
            raise ValueError(f"Unknown unit in date expression: {raw}")
        raise ValueError(f"Cannot parse date expression: {raw}")

    # DD/MM/YYYY or DD-MM-YYYY or DD/MM/YY or DD-MM-YY
    for sep, fmt4, fmt2 in [("/", "%d/%m/%Y", "%d/%m/%y"), ("-", "%d-%m-%Y", "%d-%m-%y")]:
        if sep in raw:
            parts = raw.split(sep)
            if len(parts) == 3:
                year_part = parts[2]
                try:
                    if len(year_part) == 4:
                        return datetime.strptime(raw, fmt4)
                    return datetime.strptime(raw, fmt2)
                except ValueError:
                    pass

    raise ValueError(f"Cannot parse date: {raw}")


# Month abbreviations in capitals — spelled out rather than taken from
# strftime("%b") so the label never changes with the machine's locale.
MONTHS_UPPER = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
                "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def format_date_pair(packed: datetime, expiry: datetime) -> Tuple[str, str]:
    """
    Format the packed and use-by dates per FSSAI Reg 5(10)(b)(i).

    Shelf life up to 3 months → DD/MM/YY
    Shelf life over 3 months  → MON YYYY, month in capital letters

    Both dates take the same format so they read as a pair, which
    Reg 5(10)(e) requires them to when grouped together. The packing day
    stays recoverable from the batch number (SRT + DDMMYY + sequence).
    """
    if expiry > packed + relativedelta(months=3):
        return (
            f"{MONTHS_UPPER[packed.month - 1]} {packed.year}",
            f"{MONTHS_UPPER[expiry.month - 1]} {expiry.year}",
        )
    return packed.strftime("%d/%m/%y"), expiry.strftime("%d/%m/%y")


def normalize_weight(raw: str) -> str:
    """
    Smart weight normalization into Legal Metrology unit symbols.

    User gives "2"       → number < 100  → "2 kg"
    User gives "500"     → number >= 100 → "500 g"
    User gives "2 KGS"   → has unit      → "2 kg"
    User gives "500 GMS" → has unit      → "500 g"
    User gives "2kg" / "2kgs" / "2 kg"   → "2 kg"

    The Legal Metrology (Packaged Commodities) Rules allow only the SI
    symbols — lowercase, singular, no full stop. "KGS" and "GMS" are not
    valid net-quantity declarations, so every input form collapses to
    "kg" or "g" here.
    """
    raw = raw.strip().upper()

    # Already has a unit keyword — rewrite it as the SI symbol
    for unit in ["KGS", "KG", "GMS", "GM", "GRAMS", "GRAM", "G"]:
        if unit in raw:
            number = raw.replace(unit, "").strip()
            if unit in ["KGS", "KG"]:
                return f"{number} kg"
            else:
                return f"{number} g"

    # Pure number — apply auto unit logic
    try:
        value = float(raw)
        if value < 100:
            return f"{int(value) if value == int(value) else value} kg"
        else:
            return f"{int(value) if value == int(value) else value} g"
    except ValueError:
        # Not a number, return as-is
        return raw


def parse_message(
    text: str,
    hotel: str = "general",
    packed_on: str = None,
    best_before: str = None,
    as_typed: bool = False,
    need_weight: bool = True,
) -> Tuple[Optional[PrintRequest], Optional[str]]:
    """
    Parses a print request message.

    need_weight=False lets a product with no weight through with a blank
    one, for a sticker that doesn't print it (ingredients & nutrition only).

    as_typed prints the product name exactly as typed. The product's weight,
    shelf life and allergens still apply when the name is one the list
    knows (its own or another of its names) — but not from a typo match,
    which may be a different product altogether.

    Accepted formats:
        phalli, 10                                              → product uppercased, weight from product list
        PHALLI, 10, 2                                           → weight auto → "2 kg"
        PHALLI, 10, 500                                         → weight auto → "500 g"
        PHALLI, 10, 2 KGS                                       → normalized to "2 kg"
        PHALLI, 10, 500 GMS                                     → normalized to "500 g"
        PHALLI, 10, 2 kg, packed_date, use_by, hotelname        → full format

    packed_on / best_before can also be passed as function args (from UI / server).
    Date values support: today, today + 3 months, DD/MM/YYYY, DD-MM-YYYY, etc.

    Ingredients-only format:
        Refined wheat flour, Whole Wheat Flour ;; i
        Refined wheat flour, Whole Wheat Flour ;; i 5

    FSSAI logo format:
        13620011000563 ;; f
        13620011000563 ;; f 5

    Returns (PrintRequest, None) on success or (None, error_message) on failure.
    """

    # ── Sticker formats: text ;; i [quantity]  or  number ;; f [quantity] ──
    if ";;" in text:
        code = text.split(";;")[-1].split()
        if code and code[0].lower() == "f":
            return _parse_fssai(text)
        return _parse_ingredients(text)

    parts = [p.strip() for p in text.split(',')]

    if len(parts) < 2 or len(parts) > 6:
        return None, _format_error()

    # 1. Product — always uppercase
    product = parts[0].upper().strip()
    if not product:
        return None, _format_error()

    # 2. Quantity
    try:
        quantity = int(parts[1].strip())
        if quantity <= 0:
            return None, "⚠️ Quantity must be a positive number."
        if quantity > 500:
            return None, "⚠️ Quantity cannot exceed 500 per request."
    except ValueError:
        return None, "⚠️ Quantity must be a valid number.\n\n" + _format_error()

    # 3. Weight (optional 3rd param)
    # 4. Packed date (optional 4th param)
    # 5. Best before (optional 5th param)
    # 6. Hotel (optional 6th param)
    req_hotel = hotel
    weight = None
    inline_packed = None
    inline_bb = None

    if len(parts) >= 3 and parts[2].strip():
        weight = normalize_weight(parts[2])
    if len(parts) >= 4 and parts[3].strip():
        inline_packed = parts[3].strip()
    if len(parts) >= 5 and parts[4].strip():
        inline_bb = parts[4].strip()
    if len(parts) >= 6 and parts[5].strip():
        req_hotel = parts[5].strip().lower()

    # Every product prints under its listed (English) name, whatever it was
    # typed as: PHALLI, PALLI and PHALI all print PEANUTS. Unless asked to
    # print it as typed. A spelling guess only applies when the line leaves
    # the weight to the list: with a weight given, the product may well be
    # one that isn't listed, and a guess would print another product's name.
    listed = lookup_product(product, req_hotel, typos=not as_typed and weight is None)
    requested_as = ""
    if listed and not as_typed:
        if listed["name"] != product:
            requested_as = product
        product = listed["name"]
    shelf = (listed["shelf"] if listed else None) or get_default_shelf()

    if weight is None and not need_weight and not (listed and listed["weight"]):
        weight = ""
    if weight is None:
        if not listed or not listed["weight"]:
            # This used to print a made-up 500 g. The net quantity is a
            # mandatory declaration, so ask for it instead.
            where = "" if req_hotel == "general" else f" for {req_hotel}"
            return None, (
                f"⚠️ {product} is not in the product list{where}, so there is no weight to print. "
                f"Include the weight: `{product}, {quantity}, 2 kg`"
            )
        # Normalize on the way out too — stored weights may predate the
        # switch to SI symbols.
        weight = normalize_weight(listed["weight"])

    # Resolve dates — inline params (from bot) take priority over function args (from UI)
    today = datetime.now()

    # Packed on
    raw_packed = inline_packed or packed_on
    try:
        packed_dt = resolve_date(raw_packed, fallback=today)
    except ValueError as e:
        return None, f"⚠️ Invalid packed date: {e}"
    packed_dt = packed_dt or today

    # Use by
    raw_bb = inline_bb or best_before
    try:
        expiry_dt = resolve_date(raw_bb, fallback=today)
    except ValueError as e:
        return None, f"⚠️ Invalid use-by date: {e}"
    # Counted from the packed date, not today, so a backdated packing date
    # does not stretch the shelf life.
    expiry_dt = expiry_dt or add_shelf(packed_dt, shelf)

    packed_on_str, best_before_str = format_date_pair(packed_dt, expiry_dt)

    return PrintRequest(
        product=product,
        weight=weight,
        quantity=quantity,
        packed_on=packed_on_str,
        best_before=best_before_str,
        hotel=req_hotel,
        allergens=", ".join(listed["allergens"]) if listed else "",
        requested_as=requested_as,
        as_typed=as_typed,
    ), None


def _parse_ingredients(text: str) -> Tuple[Optional[PrintRequest], Optional[str]]:
    """
    Parse ingredients-only sticker format.

    Format: <ingredients text> ;; i [quantity]
    Examples:
        Refined wheat flour, Whole Wheat Flour ;; i       → 1 sticker
        Refined wheat flour, Whole Wheat Flour ;; i 5     → 5 stickers
    """
    parts = text.split(";;")
    if len(parts) != 2:
        return None, _ingredients_format_error()

    ingredients_text = parts[0].strip()
    suffix = parts[1].strip()

    # suffix should be "i" or "i <number>"
    suffix_parts = suffix.split()
    if not suffix_parts or suffix_parts[0].lower() != "i":
        return None, _ingredients_format_error()

    if not ingredients_text:
        return None, "⚠️ Ingredients text cannot be empty."

    # Quantity (default 1)
    quantity = 1
    if len(suffix_parts) >= 2:
        try:
            quantity = int(suffix_parts[1])
            if quantity <= 0:
                return None, "⚠️ Quantity must be a positive number."
            if quantity > 500:
                return None, "⚠️ Quantity cannot exceed 500 per request."
        except ValueError:
            return None, "⚠️ Quantity after `i` must be a valid number.\n\n" + _ingredients_format_error()

    return PrintRequest(
        product="INGREDIENTS",
        weight="",
        quantity=quantity,
        packed_on="",
        best_before="",
        label_type="ingredients",
        ingredients=ingredients_text,
    ), None


def _parse_fssai(text: str) -> Tuple[Optional[PrintRequest], Optional[str]]:
    """
    Parse FSSAI logo sticker format.

    Format: <FSSAI number> ;; f [quantity]
    Examples:
        13620011000563 ;; f       → 1 sticker
        13620011000563 ;; f 5     → 5 stickers
    """
    parts = text.split(";;")
    if len(parts) != 2:
        return None, _fssai_format_error()

    # Spaces are dropped so a number copied as "1362 0011 0005 63" still reads
    number = "".join(parts[0].split())
    suffix_parts = parts[1].split()
    if not suffix_parts or suffix_parts[0].lower() != "f":
        return None, _fssai_format_error()

    # FSSAI licence and registration numbers are always 14 digits, so any
    # other length is a typo that would go out on every sticker. [0-9], not
    # \d, which would also pass Devanagari digits the label font cannot draw.
    if not re.fullmatch(r"[0-9]{14}", number):
        return None, "⚠️ FSSAI number must be exactly 14 digits."

    # Quantity (default 1)
    quantity = 1
    if len(suffix_parts) >= 2:
        try:
            quantity = int(suffix_parts[1])
            if quantity <= 0:
                return None, "⚠️ Quantity must be a positive number."
            if quantity > 500:
                return None, "⚠️ Quantity cannot exceed 500 per request."
        except ValueError:
            return None, "⚠️ Quantity after `f` must be a valid number.\n\n" + _fssai_format_error()

    return PrintRequest(
        product=f"FSSAI {number}",   # the job name the print queue shows
        weight="",
        quantity=quantity,
        packed_on="",
        best_before="",
        label_type="fssai",
        fssai_number=number,
    ), None


def default_dates_note() -> str:
    """The date defaults in one sentence, with the current default shelf life."""
    return ("Defaults: Packed = today, Use By = Packed + the product's shelf life "
            f"({describe_shelf(get_default_shelf())} if it sets none).")


def _format_error() -> str:
    return (
        "❌ *Invalid format.* Use:\n\n"
        "`Product, Quantity`\n"
        "`Product, Quantity, Weight`\n"
        "`Product, Quantity, Weight, PackedDate, BestBefore, Hotel`\n\n"
        "*Examples:*\n"
        "`PHALLI, 10`\n"
        "`TOOR DAL, 5, 2`\n"
        "`TOOR DAL, 5, 2 kg`\n"
        "`TOOR DAL, 5, 2 kg, today, today + 6 months, taj`\n"
        "`TOOR DAL, 5, 2 kg, 15/04/2026, 15/07/2026`\n\n"
        f"_Dates are optional. {default_dates_note()}_\n"
        "_Date formats: today, today + N months, today + N days, DD/MM/YYYY, DD-MM-YYYY_\n\n"
        "*Ingredients sticker:*\n"
        "`Refined wheat flour, Rice Flour ;; i`\n"
        "`Refined wheat flour, Rice Flour ;; i 5`\n\n"
        "*FSSAI logo sticker:*\n"
        "`13620011000563 ;; f`\n"
        "`13620011000563 ;; f 5`"
    )


def _ingredients_format_error() -> str:
    return (
        "❌ *Invalid ingredients format.* Use:\n\n"
        "`Ingredients text ;; i`\n"
        "or\n"
        "`Ingredients text ;; i 5`\n\n"
        "*Examples:*\n"
        "`Refined wheat flour, Whole Wheat Flour ;; i`\n"
        "`Refined wheat flour, Rice Flour ;; i 10`"
    )


def _fssai_format_error() -> str:
    return (
        "❌ *Invalid FSSAI sticker format.* Use:\n\n"
        "`FSSAI number ;; f`\n"
        "or\n"
        "`FSSAI number ;; f 5`\n\n"
        "*Example:*\n"
        "`13620011000563 ;; f 10`"
    )
