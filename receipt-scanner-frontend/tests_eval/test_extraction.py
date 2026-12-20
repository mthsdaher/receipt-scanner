import io
import json
import os
import sys

import numpy as np
import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from extraction.parser import parse_receipt, parse_money
from extraction.preprocess import preprocess, adaptive_binarize, estimate_skew
from extraction.providers import (VisionLLMProvider, AzureDocumentProvider,
                                  TextractProvider, PremiumDisabled, provider_status)
from extraction.evaluate import evaluate

CANADIAN = ["MAPLE MART GROCERY", "123 YONGE ST", "TORONTO ON", "2026-12-01 14:32",
            "MILK 2% 4L 6.49", "2 x 4.29", "EGGS 12CT 8.58", "BREAD WHOLE WHEAT 3.79",
            "SUBTOTAL 18.86", "HST 13% 2.45", "TOTAL 21.31", "VISA ****1234", "THANK YOU"]


def test_canadian_receipt_full_extraction():
    r = parse_receipt(CANADIAN)
    assert r.store.value == "Maple Mart Grocery"
    assert r.date.value == "2026-12-01"
    assert [i.line_total for i in r.items] == [6.49, 8.58, 3.79]
    assert r.items[1].quantity == 2 and r.items[1].unit_price == 4.29
    assert r.subtotal.value == 18.86 and r.taxes["HST"].value == 2.45
    assert r.total.value == 21.31 and r.payment_method.value == "Visa ****1234"
    assert r.validation["items_equal_subtotal"] is True
    assert r.validation["subtotal_plus_taxes_equal_total"] is True
    assert r.status == "ok" and r.total.confidence > 0.9


def test_gst_pst_separated():
    r = parse_receipt(["NORTHERN PHARMACY", "12/01/2026", "SHAMPOO 10.00",
                       "SUBTOTAL 10.00", "GST 0.50", "PST 0.70", "TOTAL 11.20"])
    assert r.taxes["GST"].value == 0.50 and r.taxes["PST"].value == 0.70
    assert r.status == "ok"


def test_broken_arithmetic_flags_review_and_lowers_confidence():
    good = parse_receipt(CANADIAN)
    bad_lines = [l.replace("TOTAL 21.31", "TOTAL 99.99") for l in CANADIAN]
    bad = parse_receipt(bad_lines)
    assert bad.status == "needs_review"
    assert bad.total.confidence < good.total.confidence


def test_legacy_contract_preserved():
    assert parse_receipt(CANADIAN).legacy() == {
        "store": "Maple Mart Grocery", "total": 21.31, "date": "2026-12-01"}


def test_money_formats():
    assert parse_money("$1,234.56") == 1234.56
    assert parse_money("12,34") == 12.34
    assert parse_money("abc") is None


def test_noisy_ocr_still_extracts_total():
    r = parse_receipt(["MAPLE MART", "2026-12-01", "MILK 6.49", "SUBTOTAL 6.49",
                       "HST 0.84", "TOTAL 7.33"], confidences=[0.6] * 6)
    assert r.total.value == 7.33 and r.status == "ok"


def _receipt_image(angle=0):
    img = Image.new("L", (600, 900), 240)
    d = ImageDraw.Draw(img)
    for i, line in enumerate(CANADIAN):
        d.text((40, 40 + i * 55), line, fill=30)
    return img.rotate(angle, expand=True, fillcolor=240) if angle else img


def test_preprocess_upscales_and_binarizes():
    out = preprocess(_receipt_image())
    assert out.width >= 1600
    binary = adaptive_binarize(np.asarray(out))
    assert set(np.unique(binary)).issubset({0, 255})


def test_skew_estimation_direction():
    skewed = _receipt_image(angle=4)
    assert estimate_skew(np.asarray(skewed)) != 0.0


def test_premium_providers_disabled_without_keys(monkeypatch):
    for var in list(os.environ):
        if var.startswith("TAXTRAIL_"):
            monkeypatch.delenv(var)
    assert all(not s.enabled for s in provider_status())
    with pytest.raises(PremiumDisabled):
        VisionLLMProvider().extract(b"x")
    with pytest.raises(PremiumDisabled):
        AzureDocumentProvider().extract(b"x")
    with pytest.raises(PremiumDisabled):
        TextractProvider().extract(b"x")


class _FakeResponse(io.BytesIO):
    headers = {}
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_vision_provider_with_mock(monkeypatch):
    monkeypatch.setenv("TAXTRAIL_VISION_API_KEY", "test-key")
    payload = {"choices": [{"message": {"content": json.dumps({
        "store": "Maple Mart", "date": "2026-12-01", "subtotal": 18.86, "hst": 2.45,
        "total": 21.31, "items": [{"description": "Milk", "quantity": 1,
                                   "unit_price": 18.86, "line_total": 18.86}]})}}]}
    provider = VisionLLMProvider(opener=lambda req, timeout: _FakeResponse(
        json.dumps(payload).encode()))
    r = provider.extract(b"fake-jpeg")
    assert r.engine == "vision_llm" and r.total.value == 21.31 and r.status == "ok"


def test_azure_provider_with_mock(monkeypatch):
    monkeypatch.setenv("TAXTRAIL_AZURE_ENDPOINT", "https://example.invalid")
    monkeypatch.setenv("TAXTRAIL_AZURE_KEY", "test-key")
    payload = {"analyzeResult": {"documents": [{"fields": {
        "MerchantName": {"valueString": "Maple Mart"},
        "Total": {"valueCurrency": {"amount": 21.31}},
        "Subtotal": {"valueCurrency": {"amount": 18.86}},
        "TotalTax": {"valueCurrency": {"amount": 2.45}},
        "Items": {"valueArray": []}}}]}}
    provider = AzureDocumentProvider(opener=lambda req, timeout: _FakeResponse(
        json.dumps(payload).encode()))
    r = provider.extract(b"fake-jpeg")
    assert r.engine == "azure" and r.taxes["HST"].value == 2.45


def test_textract_provider_with_mock():
    class FakeClient:
        def analyze_expense(self, Document):
            return {"ExpenseDocuments": [{"SummaryFields": [
                {"Type": {"Text": "VENDOR_NAME"}, "ValueDetection": {"Text": "Maple Mart"}},
                {"Type": {"Text": "TOTAL"}, "ValueDetection": {"Text": "$21.31"}},
                {"Type": {"Text": "SUBTOTAL"}, "ValueDetection": {"Text": "$18.86"}},
                {"Type": {"Text": "TAX"}, "ValueDetection": {"Text": "$2.45"}}],
                "LineItemGroups": []}]}
    r = TextractProvider(client=FakeClient()).extract(b"fake-jpeg")
    assert r.engine == "textract" and r.total.value == 21.31


def test_evaluate_synthetic_fixtures():
    path = os.path.join(os.path.dirname(__file__), "fixtures", "synthetic_canadian.json")
    metrics = evaluate(json.loads(open(path).read()))
    assert metrics["receipts"] == 30
    assert metrics["field_accuracy"]["total"] == 1.0
