"""
SpendWise Receipt Scanning Service (Module 7)
Validates uploaded bill photos/PDFs (max 5 MB), extracts merchant, amount, and date
via Gemini Vision (when GEMINI_API_KEY is set) or PDF text fallback, and suggests category.
"""
import base64
import io
import json
import os
import re
from datetime import date, datetime
import requests
from pypdf import PdfReader

MAX_RECEIPT_BYTES = 5 * 1024 * 1024  # 5 MB
ALLOWED_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}


def validate_receipt_file(filename: str, raw_bytes: bytes) -> tuple[bool, str, str]:
    """
    Validates filename extension and file size (<= 5 MB).
    Returns (valid, mime_type_or_empty, error_message).
    """
    fname = (filename or "").strip().lower()
    ext = ""
    if "." in fname:
        ext = "." + fname.rsplit(".", 1)[1]

    if ext not in ALLOWED_MIME_TYPES:
        return False, "", "Invalid file type. Only JPG, PNG, WEBP images and PDF files are allowed."

    if not raw_bytes:
        return False, "", "Uploaded receipt file is empty."

    if len(raw_bytes) > MAX_RECEIPT_BYTES:
        return False, "", "File too large. Maximum allowed receipt size is 5 MB."

    return True, ALLOWED_MIME_TYPES[ext], ""


def _parse_pdf_text_fallback(raw_bytes: bytes) -> dict:
    """Extracts merchant, total amount, and date from a PDF receipt using pypdf + regex."""
    merchant = ""
    amount = 0.0
    parsed_date = date.today().strftime("%Y-%m-%d")

    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:3])
    except Exception:
        text = ""

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines:
        merchant = lines[0][:80]

    # Look for total amount patterns
    amt_matches = re.findall(
        r"(?:total|grand\s*total|amount\s*paid|net\s*amount|rs\.?|₹|inr)\s*[:\-]?\s*([0-9,]+\.\d{1,2}|[0-9,]+)",
        text,
        flags=re.IGNORECASE,
    )
    if amt_matches:
        try:
            vals = [float(m.replace(",", "")) for m in amt_matches]
            amount = max(vals) if vals else 0.0
        except ValueError:
            amount = 0.0

    # Look for YYYY-MM-DD or DD/MM/YYYY
    iso_m = re.search(r"\b(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\b", text)
    if iso_m:
        try:
            parsed_date = datetime.strptime(iso_m.group(1).replace("/", "-"), "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            pass
    else:
        dmy_m = re.search(r"\b(\d{1,2}[-/]\d{1,2}[-/](?:20\d{2}|\d{2}))\b", text)
        if dmy_m:
            raw_d = dmy_m.group(1).replace("-", "/")
            for fmt in ("%d/%m/%Y", "%d/%m/%y"):
                try:
                    parsed_date = datetime.strptime(raw_d, fmt).strftime("%Y-%m-%d")
                    break
                except ValueError:
                    continue

    return {
        "merchant": merchant,
        "amount": round(amount, 2),
        "date": parsed_date,
        "payment_method": "UPI",
    }


def extract_receipt_fields(raw_bytes: bytes, mime_type: str, filename: str) -> tuple[dict, str | None]:
    """
    Uses Gemini Vision API (if GEMINI_API_KEY is configured) to extract merchant, amount, date,
    and payment_method from an image or PDF receipt. Falls back gracefully if key is missing/fails.
    Returns (extracted_dict, warning_note_or_None).
    """
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == "your-gemini-api-key-here":
        if mime_type == "application/pdf":
            return _parse_pdf_text_fallback(raw_bytes), "Extracted using local PDF parser (GEMINI_API_KEY not set)."
        return {
            "merchant": os.path.splitext(filename)[0][:60],
            "amount": 0.0,
            "date": date.today().strftime("%Y-%m-%d"),
            "payment_method": "UPI",
        }, "Vision OCR unavailable (GEMINI_API_KEY not set). Please verify details manually."

    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    b64_data = base64.b64encode(raw_bytes).decode("ascii")

    prompt = (
        "Extract the receipt details from this bill/invoice and return ONLY valid JSON with keys: "
        '{"merchant": string, "amount": number, "date": "YYYY-MM-DD", "payment_method": "UPI|Cash|Credit Card|Debit Card|Bank Transfer|Others"}. '
        f"If date is unclear, use {date.today().strftime('%Y-%m-%d')}. "
        "For amount, extract the final total paid."
    )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": mime_type, "data": b64_data}},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    try:
        resp = requests.post(url, json=payload, timeout=25)
        if resp.status_code != 200:
            raise RuntimeError(f"Vision API HTTP {resp.status_code}")

        data = resp.json()
        text_out = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text_out)

        merchant = str(parsed.get("merchant") or "").strip()[:100]
        try:
            amount = round(float(parsed.get("amount") or 0.0), 2)
        except (ValueError, TypeError):
            amount = 0.0

        raw_date = str(parsed.get("date") or date.today().strftime("%Y-%m-%d")).strip()[:10]
        try:
            datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError:
            raw_date = date.today().strftime("%Y-%m-%d")

        pm = str(parsed.get("payment_method") or "UPI").strip()
        return {
            "merchant": merchant,
            "amount": max(0.0, amount),
            "date": raw_date,
            "payment_method": pm,
        }, None
    except Exception:
        if mime_type == "application/pdf":
            return _parse_pdf_text_fallback(raw_bytes), "Vision OCR failed; used local PDF text fallback."
        return {
            "merchant": os.path.splitext(filename)[0][:60],
            "amount": 0.0,
            "date": date.today().strftime("%Y-%m-%d"),
            "payment_method": "UPI",
        }, "Vision OCR could not read this image automatically. Please review fields before saving."
