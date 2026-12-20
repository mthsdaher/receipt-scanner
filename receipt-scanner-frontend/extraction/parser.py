"""TaxTrail structured receipt parser.

Turns OCR lines (text + optional confidence) into a structured Canadian
receipt: store, date, line items, subtotal, HST/GST/PST, total, payment
method, per-field confidence and arithmetic validation.

Design rule: confidence comes from cross-validation, not from OCR alone.
A field that participates in a closing arithmetic identity
(items = subtotal, subtotal + taxes = total) earns confidence; a field
that breaks one loses it and flags the receipt as needs_review.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Optional

MONEY = r"[-+]?\$?\s*\d{1,3}(?:[,\s]\d{3})*(?:[.,]\d{2})"
MONEY_RE = re.compile(rf"({MONEY})\s*$")
TOLERANCE = 0.02  # cents-level rounding on thermal receipts


def parse_money(raw: str) -> Optional[float]:
    s = raw.strip().replace("$", "").replace(" ", "")
    # 1,234.56 (en) vs 12,34 (fr decimal comma, no thousands)
    if re.fullmatch(r"-?\d+,\d{2}", s):
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


@dataclass
class LineItem:
    description: str
    quantity: float = 1.0
    unit_price: Optional[float] = None
    line_total: Optional[float] = None
    confidence: float = 0.5


@dataclass
class FieldValue:
    value: object = None
    confidence: float = 0.0


@dataclass
class ParsedReceipt:
    store: FieldValue = field(default_factory=FieldValue)
    date: FieldValue = field(default_factory=FieldValue)
    items: list = field(default_factory=list)
    subtotal: FieldValue = field(default_factory=FieldValue)
    taxes: dict = field(default_factory=dict)  # HST/GST/PST/QST -> FieldValue
    total: FieldValue = field(default_factory=FieldValue)
    payment_method: FieldValue = field(default_factory=FieldValue)
    currency: str = "CAD"
    status: str = "needs_review"  # ok | needs_review
    validation: dict = field(default_factory=dict)
    overall_confidence: float = 0.0
    engine: str = "rapidocr"
    raw_lines: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        # Backward compatibility with the old {store,total,date} contract:
        # top-level flat keys stay, structured detail rides alongside.
        d["store_name"] = self.store.value
        return d

    def legacy(self) -> dict:
        return {"store": self.store.value, "total": self.total.value,
                "date": self.date.value}


TAX_PATTERNS = {
    "HST": re.compile(r"\b(HST|TVH)\b", re.I),
    "GST": re.compile(r"\b(GST|TPS)\b", re.I),
    "PST": re.compile(r"\b(PST|TVP)\b", re.I),
    "QST": re.compile(r"\b(QST|TVQ)\b", re.I),
}
SUBTOTAL_RE = re.compile(r"\b(SUBTOTAL|SUB TOTAL|SOUS[- ]TOTAL)\b", re.I)
TOTAL_RE = re.compile(r"\b(TOTAL|AMOUNT DUE|BALANCE DUE|MONTANT)\b", re.I)
NOT_TOTAL_RE = re.compile(r"\b(SUBTOTAL|SUB TOTAL|TOTAL SAVINGS|SAVINGS|POINTS|ITEMS? SOLD|QTY)\b", re.I)
PAYMENT_RE = re.compile(
    r"\b(VISA|MASTERCARD|AMEX|AMERICAN EXPRESS|INTERAC|DEBIT|CASH|APPLE PAY|GOOGLE PAY)\b"
    r"(?:\D{0,12}(\d{4}))?", re.I)
SKIP_ITEM_RE = re.compile(
    r"\b(SUBTOTAL|TOTAL|HST|GST|PST|QST|TVH|TPS|TVQ|CHANGE|CASH|VISA|MASTERCARD|"
    r"INTERAC|DEBIT|TENDER|BALANCE|AMOUNT DUE|SAVINGS|POINTS|THANK|MERCI|"
    r"REGULAR PRICE|YOU SAVED|DEPOSIT|ECO FEE)\b", re.I)
QTY_PRICE_RE = re.compile(
    r"^(?P<qty>\d+(?:[.,]\d+)?)\s*(?:x|@|X)\s*\$?\s*(?P<unit>\d+[.,]\d{2})", re.I)
DATE_RES = [
    (re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{4})\b"), "mdy_or_dmy"),
    (re.compile(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{2})\b"), "mdy2"),
    (re.compile(r"\b(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b", re.I), "mon"),
]
MONTHS = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}


def _fix_ocr_confusions(line: str) -> str:
    """Classic thermal-OCR swaps inside words: SUBT0TAL->SUBTOTAL, T0TAL->TOTAL.
    Only touches 0/1 flanked by letters, never real amounts or dates."""
    line = re.sub(r"(?<=[A-Za-z])0(?=[A-Za-z])", "O", line)
    line = re.sub(r"(?<=[A-Za-z])1(?=[A-Za-z])", "I", line)
    return line


def _extract_date(lines):
    for line in lines:
        for rx, kind in DATE_RES:
            m = rx.search(line)
            if not m:
                continue
            try:
                if kind == "ymd":
                    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                elif kind == "mon":
                    mo = MONTHS[m.group(1).upper()[:3]]
                    d, y = int(m.group(2)), int(m.group(3))
                elif kind == "mdy2":
                    mo, d, y = int(m.group(1)), int(m.group(2)), 2000 + int(m.group(3))
                    if mo > 12 and d <= 12:
                        mo, d = d, mo
                else:  # Canadian receipts are usually MM/DD/YYYY; swap only if impossible
                    mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    if mo > 12 and d <= 12:
                        mo, d = d, mo
                dt = date(y, mo, d)
            except ValueError:
                continue
            conf = 0.9 if dt <= date.today() else 0.3
            return FieldValue(dt.isoformat(), conf)
    return FieldValue(None, 0.0)


def _line_money(line: str) -> Optional[float]:
    m = MONEY_RE.search(line)
    return parse_money(m.group(1)) if m else None


def _labelled_money(line: str) -> Optional[float]:
    """Money on a labelled line (TOTAL/SUBTOTAL/tax): also accept integer
    amounts with thousands separators (e.g. CORD/IDR 60.000, 28,000, 91000),
    which the cents-based item pattern intentionally rejects."""
    v = _line_money(line)
    if v is not None:
        return v
    m = re.search(r"(\d{1,3}(?:[.,]\d{3})+|\d{4,})\s*$", line.strip())
    if not m:
        return None
    return float(m.group(1).replace(".", "").replace(",", ""))


def parse_receipt(lines, confidences=None, engine="rapidocr") -> ParsedReceipt:
    """lines: OCR text lines top-to-bottom. confidences: optional per-line 0..1."""
    lines = [_fix_ocr_confusions(l.strip()) for l in lines if l and l.strip()]
    confs = confidences or [0.8] * len(lines)
    r = ParsedReceipt(engine=engine, raw_lines=lines)

    # Store: first plausible letter line in the header block.
    for i, line in enumerate(lines[:6]):
        if re.match(r"^[A-Za-z][A-Za-z\s&'\-\.]{2,}$", line) and not SKIP_ITEM_RE.search(line):
            r.store = FieldValue(line.title(), round(0.55 + 0.35 * confs[i], 3))
            break

    r.date = _extract_date(lines)

    items, in_items = [], True
    for i, line in enumerate(lines):
        upper = line.upper()
        money = _line_money(line)
        labelled = _labelled_money(line)
        # Taxes first: HST line also contains a money value.
        tax_hit = next((k for k, rx in TAX_PATTERNS.items() if rx.search(line)), None)
        if tax_hit and labelled is not None and not SUBTOTAL_RE.search(line):
            # "HST 13% 1.69" -> last money wins; rate-only lines have no cents value match guard
            if tax_hit not in r.taxes:
                r.taxes[tax_hit] = FieldValue(labelled, round(0.6 + 0.3 * confs[i], 3))
            in_items = False
            continue
        if SUBTOTAL_RE.search(line) and labelled is not None:
            r.subtotal = FieldValue(labelled, round(0.65 + 0.3 * confs[i], 3))
            in_items = False
            continue
        if TOTAL_RE.search(line) and not NOT_TOTAL_RE.search(line) and labelled is not None:
            # Prefer the last plausible total (amount due after taxes).
            r.total = FieldValue(labelled, round(0.65 + 0.3 * confs[i], 3))
            in_items = False
            continue
        pm = PAYMENT_RE.search(line)
        if pm and r.payment_method.value is None:
            label = pm.group(1).title()
            if pm.group(2):
                label += f" ****{pm.group(2)}"
            r.payment_method = FieldValue(label, 0.85)
            continue
        if not in_items or money is None or SKIP_ITEM_RE.search(line):
            continue
        # Item line: description + trailing price, optional qty x unit on same/prev line.
        desc = MONEY_RE.sub("", line).strip(" .-")
        qty, unit = 1.0, None
        qm = QTY_PRICE_RE.search(desc)
        if qm:
            qty = float(qm.group("qty").replace(",", "."))
            unit = parse_money(qm.group("unit"))
            desc = desc[:qm.start()].strip(" .-") or desc
        elif i > 0:
            qm = QTY_PRICE_RE.search(lines[i - 1])
            if qm and re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*(?:x|@|X)\s*\$?\s*\d+[.,]\d{2}\s*", lines[i - 1], re.I):
                qty = float(qm.group("qty").replace(",", "."))
                unit = parse_money(qm.group("unit"))
        # Header noise: address/phone lines rarely end in cents with letters; require letters.
        if len(desc) < 2 or not re.search(r"[A-Za-z]{2,}", desc):
            continue
        if r.date.value and desc.replace("/", "-") in str(r.date.value):
            continue
        conf = 0.45 + 0.4 * confs[i]
        if unit is not None and abs(qty * unit - money) <= TOLERANCE:
            conf += 0.1
        items.append(LineItem(desc.title(), qty, unit, money, round(min(conf, 0.98), 3)))
    r.items = items

    # Arithmetic validation -> confidence adjustments + status.
    tax_sum = round(sum(t.value for t in r.taxes.values() if t.value), 2)
    items_sum = round(sum(i.line_total or 0 for i in items), 2) if items else None
    v = {}
    if items_sum is not None and r.subtotal.value is not None:
        v["items_equal_subtotal"] = abs(items_sum - r.subtotal.value) <= TOLERANCE
        v["items_sum"] = items_sum
    if r.subtotal.value is not None and r.total.value is not None:
        v["subtotal_plus_taxes_equal_total"] = (
            abs(r.subtotal.value + tax_sum - r.total.value) <= TOLERANCE)
        v["tax_sum"] = tax_sum
    if items_sum is not None and r.total.value is not None and r.subtotal.value is None:
        v["items_plus_taxes_equal_total"] = abs(items_sum + tax_sum - r.total.value) <= TOLERANCE
    r.validation = v

    closes = [x for x in v.values() if isinstance(x, bool)]
    if closes and all(closes):
        for fv in [r.subtotal, r.total, *r.taxes.values()]:
            if fv.value is not None:
                fv.confidence = round(min(0.99, fv.confidence + 0.08), 3)
        for it in items:
            it.confidence = round(min(0.99, it.confidence + 0.05), 3)
    elif closes and not any(closes):
        for fv in [r.subtotal, r.total]:
            if fv.value is not None:
                fv.confidence = round(max(0.1, fv.confidence - 0.25), 3)

    core = [r.store, r.date, r.total]
    r.overall_confidence = round(
        sum(f.confidence for f in core) / len(core) * (1.0 if closes and all(closes) else 0.85), 3)
    r.status = ("ok" if r.total.value is not None and r.date.value
                and (not closes or all(closes)) and r.overall_confidence >= 0.6
                else "needs_review")
    return r
