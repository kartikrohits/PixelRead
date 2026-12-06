import io
import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFont


def _load_font(size: int):
    for name in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "arial.ttf",
    ):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def generate_sample_mixed_pdf(output_path: str) -> None:
    """
    Create a 3-page PDF for instant testing:
      - Page 1: Native selectable PDF text (Executive Report)
      - Page 2: Pure rasterized scanned invoice image (ZERO selectable text -> tests OCR!)
      - Page 3: Mixed native text + embedded image receipt badge (tests Deep Mixed-Page OCR!)
    """
    doc = fitz.open()

    # Page 1: Native Selectable Text
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 70), "PIXELREAD - SAMPLE MIXED PDF REPORT", fontsize=18, fontname="helv")
    p1.insert_text((50, 100), "Page 1: Native Selectable Text (Extracted instantly via PyMuPDF)", fontsize=11, fontname="helv")
    body = (
        "Project Horizon - Q4 Infrastructure & Cloud Operations Summary\n\n"
        "Prepared by: Ananya Sharma, Head of Engineering\n"
        "Document ID: RPT-2026-Q4-8841\n"
        "Region: Asia-Pacific (Mumbai & Singapore Clusters)\n\n"
        "Key Highlights:\n"
        "1. Total quarterly cloud spend was reduced by 18.4% after migrating batch OCR jobs\n"
        "   to spot GPU workers and enabling hybrid native-first PDF indexing.\n"
        "2. Average indexing throughput reached 420 pages per minute for native PDFs and\n"
        "   55 pages per minute for high-resolution scanned documents.\n"
        "3. Primary database storage uses SQLite FTS5 with BM25 ranking for sub-50ms\n"
        "   keyword lookup across multi-hundred-megabyte document archives.\n\n"
        "Note: Page 2 of this PDF is a RASTERIZED SCANNED INVOICE with zero selectable text.\n"
        "Try searching for 'INV-90421', 'Apex Robotics', or '$14,850.00' to verify OCR search!"
    )
    p1.insert_textbox(fitz.Rect(50, 130, 545, 760), body, fontsize=11, fontname="helv")

    # Page 2: Pure Scanned Invoice Image (No selectable text at all)
    img = Image.new("RGB", (1240, 1754), color=(250, 249, 245))
    draw = ImageDraw.Draw(img)
    f_title = _load_font(44)
    f_head = _load_font(30)
    f_body = _load_font(26)

    draw.rectangle([70, 70, 1170, 1680], outline=(60, 60, 60), width=3)
    draw.text((110, 120), "APEX ROBOTICS & SENSORS PVT. LTD.", fill=(20, 35, 80), font=f_title)
    draw.text((110, 185), "SCANNED TAX INVOICE (IMAGE-ONLY PAGE)", fill=(160, 40, 40), font=f_head)
    draw.line([(110, 240), (1130, 240)], fill=(120, 120, 120), width=3)

    lines = [
        "Invoice Number: INV-90421",
        "Invoice Date: November 18, 2026",
        "Due Date: December 18, 2026",
        "Bill To: Horizon Automation Labs, Vadodara, Gujarat",
        "",
        "ITEMIZED CHARGES:",
        "1. Industrial LiDAR Scanner Module (Qty 3) .......... $9,600.00",
        "2. Edge AI Inference Controller (Qty 2) ............. $3,800.00",
        "3. Calibration & Onsite Warranty (12 Months) ........ $1,450.00",
        "",
        "SUBTOTAL: $14,850.00",
        "PAYMENT STATUS: APPROVED - WIRE TRANSFER",
        "AUTHORIZATION CODE: AUTH-7721-ZX",
        "",
        "Remarks: This entire page was rendered as a flat PNG image.",
        "Traditional Ctrl+F PDF search cannot find any text on this page,",
        "but PixelRead OCR extracts and indexes every line automatically.",
    ]
    y = 285
    for line in lines:
        draw.text((115, y), line, fill=(30, 30, 30), font=f_body)
        y += 58

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    p2 = doc.new_page(width=595, height=842)
    p2.insert_image(fitz.Rect(0, 0, 595, 842), stream=buf.getvalue())

    # Page 3: Mixed Native Text + Embedded Graphic Receipt
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((50, 70), "Page 3: Mixed Native Text + Embedded Image", fontsize=16, fontname="helv")
    p3.insert_textbox(
        fitz.Rect(50, 105, 545, 290),
        (
            "This page contains standard selectable PDF text at the top and an embedded "
            "scanned courier receipt graphic at the bottom.\n\n"
            "Enable 'Deep Mixed-Page OCR' when uploading to force OCR even on pages that "
            "already contain selectable text, ensuring text inside embedded screenshots "
            "and receipts is also searchable.\n\n"
            "Warehouse Manager: Rajesh Patel\n"
            "Dispatch Hub: Western Logistics Corridor"
        ),
        fontsize=11,
        fontname="helv",
    )

    badge = Image.new("RGB", (900, 420), color=(240, 247, 255))
    bdraw = ImageDraw.Draw(badge)
    bdraw.rectangle([15, 15, 885, 405], outline=(37, 99, 235), width=4)
    bdraw.text((45, 45), "EMBEDDED COURIER RECEIPT (IMAGE)", fill=(30, 64, 175), font=f_head)
    bdraw.text((45, 120), "Tracking ID: TRK-IND-559012", fill=(20, 20, 20), font=f_body)
    bdraw.text((45, 180), "Package Weight: 18.5 KG (Fragile Optics)", fill=(20, 20, 20), font=f_body)
    bdraw.text((45, 240), "Customs Clearance Code: CUST-4410-OK", fill=(20, 20, 20), font=f_body)
    bdraw.text((45, 305), "Signed By: V. Desai | Verified Delivery", fill=(20, 20, 20), font=f_body)

    bbuf = io.BytesIO()
    badge.save(bbuf, format="PNG")
    p3.insert_image(fitz.Rect(55, 330, 540, 560), stream=bbuf.getvalue())

    doc.save(output_path)
    doc.close()
