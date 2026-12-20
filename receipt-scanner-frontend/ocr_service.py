"""TaxTrail OCR service.

Free path: image preprocessing -> RapidOCR (PP-OCR models via ONNX,
pinned, CPU-friendly) -> structured Canadian receipt parser with
per-field confidence and arithmetic validation.

Premium path (optional, gated by env keys, daily cost ceiling):
POST /ocr?engine=vision_llm|azure|textract

Response keeps the legacy flat {store,total,date} keys and adds the
structured extraction under "extraction" for the review UI.
"""
import asyncio
import os
from io import BytesIO
from time import perf_counter

import numpy as np
from fastapi import FastAPI, File, Query, UploadFile
from fastapi.responses import JSONResponse
from PIL import Image

from extraction.parser import parse_receipt
from extraction.preprocess import preprocess
from extraction.providers import (AzureDocumentProvider, CostCeilingReached,
                                  PremiumDisabled, TextractProvider,
                                  VisionLLMProvider, provider_status)

try:
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
except Exception:
    pass

app = FastAPI(title="TaxTrail OCR")
_engine = None


def get_engine():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    return _engine


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ocr", "engine": "rapidocr",
            "premium": [{"engine": s.engine, "enabled": s.enabled,
                         "estimated_cost_usd": s.estimated_cost_usd}
                        for s in provider_status()]}


def run_free_extraction(file_bytes: bytes):
    with Image.open(BytesIO(file_bytes)) as img:
        prepared = preprocess(img)
    result, _ = get_engine()(np.asarray(prepared))
    lines = [r[1] for r in result] if result else []
    confidences = [float(r[2]) for r in result] if result else []
    return parse_receipt(lines, confidences, engine="rapidocr")


PREMIUM = {"vision_llm": VisionLLMProvider, "azure": AzureDocumentProvider,
           "textract": TextractProvider}


@app.post("/ocr")
async def read_image(file: UploadFile = File(...),
                     engine: str = Query("rapidocr")):
    start = perf_counter()
    try:
        file_bytes = await file.read()
        if engine in PREMIUM:
            parsed = await asyncio.get_event_loop().run_in_executor(
                None, lambda: PREMIUM[engine]().extract(file_bytes))
        elif engine == "rapidocr":
            parsed = await asyncio.get_event_loop().run_in_executor(
                None, lambda: run_free_extraction(file_bytes))
        else:
            return JSONResponse(content={"error": f"unknown engine {engine}"},
                                status_code=400)
        payload = parsed.legacy()
        payload["extraction"] = parsed.to_dict()
        payload["processing_seconds"] = round(perf_counter() - start, 3)
        return JSONResponse(content=payload)
    except PremiumDisabled as e:
        return JSONResponse(content={"error": str(e), "code": "PREMIUM_DISABLED"},
                            status_code=503)
    except CostCeilingReached as e:
        return JSONResponse(content={"error": str(e), "code": "COST_CEILING"},
                            status_code=429)
    except Exception as e:
        return JSONResponse(content={"error": str(e)}, status_code=500)
