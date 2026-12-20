/**
 * TaxTrail structured extraction contract (Phase 1).
 * Mirrors the OCR service response; legacy {store,total,date} stays flat
 * on the payload so the current frontend keeps working unchanged.
 */
export interface ExtractedField<T> {
  value: T | null;
  confidence: number; // 0..1
}

export interface ExtractedItem {
  description: string;
  quantity: number;
  unit_price: number | null;
  line_total: number | null;
  confidence: number;
}

export interface StructuredExtraction {
  store: ExtractedField<string>;
  date: ExtractedField<string>;
  items: ExtractedItem[];
  subtotal: ExtractedField<number>;
  taxes: Partial<Record<"HST" | "GST" | "PST" | "QST", ExtractedField<number>>>;
  total: ExtractedField<number>;
  payment_method: ExtractedField<string>;
  currency: string;
  status: "ok" | "needs_review";
  validation: Record<string, boolean | number>;
  overall_confidence: number;
  engine: "rapidocr" | "vision_llm" | "azure" | "textract";
  raw_lines: string[];
}

export interface OcrResponse {
  store: string | null;
  total: number | null;
  date: string | null;
  extraction?: StructuredExtraction;
  processing_seconds?: number;
}
