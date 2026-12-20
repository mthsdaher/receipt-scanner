"""Premium extraction providers, gated by environment keys.

Both providers are OFF unless their key is configured; the free RapidOCR
path never depends on them. A daily cost ceiling (env) hard-stops premium
calls so a public demo can never burn a key.

- VisionLLMProvider: OpenAI-compatible chat endpoint with image input and
  JSON-schema-shaped prompt (works with economical vision models).
  Env: TAXTRAIL_VISION_API_KEY, TAXTRAIL_VISION_BASE_URL, TAXTRAIL_VISION_MODEL.
- AzureDocumentProvider: Azure AI Document Intelligence prebuilt-receipt.
  Env: TAXTRAIL_AZURE_ENDPOINT, TAXTRAIL_AZURE_KEY.
- TextractProvider: AWS Textract AnalyzeExpense (boto3 optional import).
  Env: TAXTRAIL_AWS_REGION + standard AWS credential chain.

Estimated unit costs (Dec 2026, for the ceiling accounting only):
vision LLM ~US$0.002/receipt, Azure/Textract ~US$0.01/receipt.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.request
from dataclasses import dataclass

from .parser import ParsedReceipt, FieldValue, LineItem

ESTIMATED_COST_USD = {"vision_llm": 0.002, "azure": 0.01, "textract": 0.01}
_spent_today = {"usd": 0.0}


class PremiumDisabled(RuntimeError):
    pass


class CostCeilingReached(RuntimeError):
    pass


def _ceiling() -> float:
    return float(os.environ.get("TAXTRAIL_PREMIUM_DAILY_CEILING_USD", "1.00"))


def _charge(engine: str) -> None:
    cost = ESTIMATED_COST_USD[engine]
    if _spent_today["usd"] + cost > _ceiling():
        raise CostCeilingReached(f"daily premium ceiling US${_ceiling():.2f} reached")
    _spent_today["usd"] += cost


@dataclass
class ProviderStatus:
    engine: str
    enabled: bool
    estimated_cost_usd: float


def provider_status() -> list[ProviderStatus]:
    return [
        ProviderStatus("vision_llm", bool(os.environ.get("TAXTRAIL_VISION_API_KEY")),
                       ESTIMATED_COST_USD["vision_llm"]),
        ProviderStatus("azure", bool(os.environ.get("TAXTRAIL_AZURE_ENDPOINT")
                                     and os.environ.get("TAXTRAIL_AZURE_KEY")),
                       ESTIMATED_COST_USD["azure"]),
        ProviderStatus("textract", bool(os.environ.get("TAXTRAIL_AWS_REGION")),
                       ESTIMATED_COST_USD["textract"]),
    ]


def _from_structured(data: dict, engine: str) -> ParsedReceipt:
    r = ParsedReceipt(engine=engine)
    r.store = FieldValue(data.get("store"), 0.9 if data.get("store") else 0.0)
    r.date = FieldValue(data.get("date"), 0.9 if data.get("date") else 0.0)
    r.subtotal = FieldValue(data.get("subtotal"), 0.9 if data.get("subtotal") is not None else 0.0)
    r.total = FieldValue(data.get("total"), 0.92 if data.get("total") is not None else 0.0)
    for k in ("HST", "GST", "PST", "QST"):
        if data.get(k.lower()) is not None:
            r.taxes[k] = FieldValue(data[k.lower()], 0.9)
    r.items = [LineItem(i.get("description", ""), float(i.get("quantity", 1)),
                        i.get("unit_price"), i.get("line_total"), 0.88)
               for i in data.get("items", [])]
    if data.get("payment_method"):
        r.payment_method = FieldValue(data["payment_method"], 0.85)
    # Same arithmetic validation as the free path: premium output is not trusted blindly.
    from .parser import TOLERANCE
    tax_sum = round(sum(t.value for t in r.taxes.values()), 2)
    v = {}
    if r.items and r.subtotal.value is not None:
        v["items_equal_subtotal"] = abs(
            round(sum(i.line_total or 0 for i in r.items), 2) - r.subtotal.value) <= TOLERANCE
    if r.subtotal.value is not None and r.total.value is not None:
        v["subtotal_plus_taxes_equal_total"] = abs(
            r.subtotal.value + tax_sum - r.total.value) <= TOLERANCE
    r.validation = v
    closes = [x for x in v.values() if isinstance(x, bool)]
    r.overall_confidence = 0.9 if closes and all(closes) else 0.7
    r.status = "ok" if r.total.value is not None and (not closes or all(closes)) else "needs_review"
    return r


PROMPT = (
    "Extract this Canadian receipt as JSON only, keys: store, date (YYYY-MM-DD), "
    "items [{description, quantity, unit_price, line_total}], subtotal, hst, gst, "
    "pst, qst, total, payment_method. Numbers as plain decimals, null when absent. "
    "Do not invent values."
)


class VisionLLMProvider:
    engine = "vision_llm"

    def __init__(self, opener=None):
        self.key = os.environ.get("TAXTRAIL_VISION_API_KEY")
        self.base = os.environ.get("TAXTRAIL_VISION_BASE_URL", "https://api.openai.com/v1")
        self.model = os.environ.get("TAXTRAIL_VISION_MODEL", "gpt-4o-mini")
        self._opener = opener or urllib.request.urlopen

    def extract(self, image_bytes: bytes) -> ParsedReceipt:
        if not self.key:
            raise PremiumDisabled("TAXTRAIL_VISION_API_KEY not configured")
        _charge(self.engine)
        b64 = base64.b64encode(image_bytes).decode()
        body = json.dumps({
            "model": self.model, "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]}],
        }).encode()
        req = urllib.request.Request(
            f"{self.base}/chat/completions", data=body,
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        with self._opener(req, timeout=60) as resp:
            payload = json.loads(resp.read())
        data = json.loads(payload["choices"][0]["message"]["content"])
        return _from_structured(data, self.engine)


class AzureDocumentProvider:
    engine = "azure"

    def __init__(self, opener=None):
        self.endpoint = (os.environ.get("TAXTRAIL_AZURE_ENDPOINT") or "").rstrip("/")
        self.key = os.environ.get("TAXTRAIL_AZURE_KEY")
        self._opener = opener or urllib.request.urlopen

    def extract(self, image_bytes: bytes) -> ParsedReceipt:
        if not (self.endpoint and self.key):
            raise PremiumDisabled("Azure endpoint/key not configured")
        _charge(self.engine)
        url = (f"{self.endpoint}/documentintelligence/documentModels/"
               "prebuilt-receipt:analyze?api-version=2024-11-30")
        req = urllib.request.Request(
            url, data=image_bytes, method="POST",
            headers={"Ocp-Apim-Subscription-Key": self.key,
                     "Content-Type": "application/octet-stream"})
        with self._opener(req, timeout=60) as resp:
            operation = resp.headers.get("Operation-Location")
            if operation:  # async pattern: poll once per call in demo scope
                poll = urllib.request.Request(
                    operation, headers={"Ocp-Apim-Subscription-Key": self.key})
                with self._opener(poll, timeout=60) as r2:
                    payload = json.loads(r2.read())
            else:
                payload = json.loads(resp.read())
        return _from_structured(_azure_fields(payload), self.engine)


def _azure_fields(payload: dict) -> dict:
    docs = payload.get("analyzeResult", {}).get("documents", [])
    if not docs:
        return {}
    f = docs[0].get("fields", {})

    def val(name):
        x = f.get(name, {})
        return x.get("valueCurrency", {}).get("amount", x.get("valueNumber",
               x.get("valueString", x.get("valueDate"))))

    items = []
    for it in f.get("Items", {}).get("valueArray", []):
        o = it.get("valueObject", {})
        def iv(name):
            x = o.get(name, {})
            return x.get("valueCurrency", {}).get("amount", x.get("valueNumber",
                   x.get("valueString")))
        items.append({"description": iv("Description") or "", "quantity": iv("Quantity") or 1,
                      "unit_price": iv("Price"), "line_total": iv("TotalPrice")})
    return {"store": val("MerchantName"), "date": val("TransactionDate"),
            "subtotal": val("Subtotal"), "total": val("Total"),
            "hst": val("TotalTax"), "items": items}


class TextractProvider:
    engine = "textract"

    def __init__(self, client=None):
        self.region = os.environ.get("TAXTRAIL_AWS_REGION")
        self._client = client

    def extract(self, image_bytes: bytes) -> ParsedReceipt:
        if not self.region and self._client is None:
            raise PremiumDisabled("TAXTRAIL_AWS_REGION not configured")
        _charge(self.engine)
        client = self._client
        if client is None:
            import boto3  # optional dependency, only when premium is enabled
            client = boto3.client("textract", region_name=self.region)
        resp = client.analyze_expense(Document={"Bytes": image_bytes})
        return _from_structured(_textract_fields(resp), self.engine)


def _textract_fields(resp: dict) -> dict:
    docs = resp.get("ExpenseDocuments", [])
    if not docs:
        return {}
    summary = {f["Type"]["Text"]: f.get("ValueDetection", {}).get("Text")
               for f in docs[0].get("SummaryFields", [])}

    def money(name):
        raw = summary.get(name)
        if not raw:
            return None
        from .parser import parse_money
        return parse_money(raw.replace("$", ""))

    items = []
    for group in docs[0].get("LineItemGroups", []):
        for li in group.get("LineItems", []):
            fields = {f["Type"]["Text"]: f.get("ValueDetection", {}).get("Text")
                      for f in li.get("LineItemExpenseFields", [])}
            from .parser import parse_money
            items.append({
                "description": fields.get("ITEM", ""),
                "quantity": float(fields["QUANTITY"]) if fields.get("QUANTITY", "").replace(".", "").isdigit() else 1,
                "unit_price": parse_money(fields["UNIT_PRICE"]) if fields.get("UNIT_PRICE") else None,
                "line_total": parse_money(fields["PRICE"]) if fields.get("PRICE") else None})
    return {"store": summary.get("VENDOR_NAME"), "date": summary.get("INVOICE_RECEIPT_DATE"),
            "subtotal": money("SUBTOTAL"), "total": money("TOTAL"),
            "hst": money("TAX"), "items": items}
