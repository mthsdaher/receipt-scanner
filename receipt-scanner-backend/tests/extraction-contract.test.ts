import { OcrResponse } from "../src/types/extraction";

describe("TaxTrail extraction contract", () => {
  it("keeps legacy flat fields alongside structured extraction", () => {
    const payload: OcrResponse = {
      store: "Maple Mart Grocery",
      total: 21.31,
      date: "2026-12-01",
      extraction: {
        store: { value: "Maple Mart Grocery", confidence: 0.9 },
        date: { value: "2026-12-01", confidence: 0.9 },
        items: [{ description: "Milk 2% 4L", quantity: 1, unit_price: 6.49,
                  line_total: 6.49, confidence: 0.9 }],
        subtotal: { value: 18.86, confidence: 0.95 },
        taxes: { HST: { value: 2.45, confidence: 0.95 } },
        total: { value: 21.31, confidence: 0.97 },
        payment_method: { value: "Visa ****1234", confidence: 0.85 },
        currency: "CAD",
        status: "ok",
        validation: { items_equal_subtotal: true,
                      subtotal_plus_taxes_equal_total: true },
        overall_confidence: 0.93,
        engine: "rapidocr",
        raw_lines: ["MAPLE MART GROCERY"],
      },
    };
    expect(payload.store).toBe(payload.extraction?.store.value);
    expect(payload.extraction?.taxes.HST?.value).toBe(2.45);
    expect(payload.extraction?.status).toBe("ok");
  });
});
