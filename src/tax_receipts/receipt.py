"""Draws an official donation receipt as a PDF.

The layout follows the charity's sample receipt and includes everything the
Canada Revenue Agency requires on an official donation receipt (Income Tax
Regulations s. 3501): the official statement, the charity's legal name and
address, its registration number, a unique serial number, the place and date
of issue, the date of the gift, the donor's name and address, the amount of
the gift, any advantage and the eligible amount, a signature and the CRA's
name and website. Gifts in kind add a description and the appraiser.

render_receipt() works only from the snapshot passed in, so an issued receipt
can always be reproduced exactly as it was issued.
"""

import io

from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

PAGE_WIDTH, PAGE_HEIGHT = letter

REGULAR = "Times-Roman"
BOLD = "Times-Bold"
ITALIC = "Times-BoldItalic"

LEFT = 72
RIGHT = PAGE_WIDTH - 72

TITLE = "OFFICIAL DONATION RECEIPT FOR INCOME TAX PURPOSES"
CRA_LINE = "Canada Revenue Agency \u2013 canada.ca/charities-giving"
THANK_YOU = "Thank you for your support!"

MONTHS = (
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
)


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def long_date(iso_date):
    """'2026-10-10' -> 'October 10, 2026'."""
    year, month, day = (int(part) for part in iso_date.split("-"))
    return f"{MONTHS[month - 1]} {day}, {year}"


def format_money(cents):
    return f"${cents // 100:,}.{cents % 100:02d}"


def split_address(address):
    """Split an address into at most two printed lines.

    Uses line breaks if there are any, otherwise puts everything before the
    first comma (the street) on line one and the rest on line two.
    """
    address = (address or "").strip()

    if not address:
        return []

    if "\n" in address:
        return [line.strip() for line in address.splitlines() if line.strip()]

    street, comma, rest = address.partition(",")
    if comma and rest.strip():
        return [street.strip(), rest.strip()]

    return [address]


def unprintable_characters(*texts):
    """Characters the receipt font cannot print (outside Western European)."""
    found = set()
    for text in texts:
        for character in text or "":
            try:
                character.encode("cp1252")
            except UnicodeEncodeError:
                found.add(character)
    return sorted(found)


def check_printable(*texts):
    bad = unprintable_characters(*texts)
    if bad:
        raise ValueError(
            "These characters cannot be printed on the receipt: "
            + " ".join(bad)
        )


def _wrap(text, font, size, first_width, width):
    """Greedy word wrap where the first line may be narrower."""
    lines = []
    current = ""
    limit = first_width

    for word in text.split():
        trial = f"{current} {word}".strip()
        if stringWidth(trial, font, size) <= limit or not current:
            current = trial
        else:
            lines.append(current)
            current = word
            limit = width

    if current:
        lines.append(current)

    return lines


# ---------------------------------------------------------------------------
# Drawing helpers
# ---------------------------------------------------------------------------

def _label_value(pdf, x, y, label, value, size=11, bold_value=True):
    """Draw 'Label: value' with the value in bold. Returns the end x."""
    pdf.setFont(REGULAR, size)
    pdf.drawString(x, y, label)
    x += stringWidth(label, REGULAR, size)

    pdf.setFont(BOLD if bold_value else REGULAR, size)
    pdf.drawString(x, y, value)

    return x + stringWidth(value, BOLD if bold_value else REGULAR, size)


def _draw_image(pdf, data, x, y, width, height, anchor="ne"):
    """Draw an image scaled to fit the box without distortion."""
    reader = ImageReader(io.BytesIO(data))
    image_width, image_height = reader.getSize()
    scale = min(width / image_width, height / image_height)
    draw_width = image_width * scale
    draw_height = image_height * scale

    if anchor == "ne":
        px, py = x + width - draw_width, y + height - draw_height
    elif anchor == "s":
        px, py = x + (width - draw_width) / 2, y
    else:
        px, py = x, y

    pdf.drawImage(reader, px, py, draw_width, draw_height, mask="auto")


def _paragraph(pdf, x, y, label, text, max_lines, width=RIGHT - LEFT):
    """Label followed by wrapped bold text. Returns the new y."""
    size = 10.5
    label_text = label + " "
    label_width = stringWidth(label_text, REGULAR, size)
    lines = _wrap(text, BOLD, size, width - label_width, width)

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" .,;") + "\u2026"

    pdf.setFont(REGULAR, size)
    pdf.drawString(x, y, label_text)
    pdf.setFont(BOLD, size)

    for index, line in enumerate(lines):
        pdf.drawString(x + (label_width if index == 0 else 0), y, line)
        y -= 14

    return y


# ---------------------------------------------------------------------------
# The receipt
# ---------------------------------------------------------------------------

def render_receipt(snapshot, logo=None, signature=None):
    """Return the receipt as PDF bytes.

    snapshot holds everything printed (see tax_receipts.receipt_store).
    logo and signature are optional image bytes (PNG or JPEG).
    """
    charity = snapshot["charity"]
    donor = snapshot["donor"]

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    pdf.setTitle(f"Official donation receipt No. {snapshot['receipt_number']}")
    pdf.setAuthor(charity["legal_name"])
    pdf.setSubject("Official donation receipt for income tax purposes")

    # Page border
    pdf.setLineWidth(0.75)
    pdf.setStrokeColor(HexColor("#000000"))
    pdf.rect(36, 36, PAGE_WIDTH - 72, PAGE_HEIGHT - 72)

    # Title, underlined
    pdf.setFont(BOLD, 14)
    pdf.drawCentredString(PAGE_WIDTH / 2, PAGE_HEIGHT - 84, TITLE)
    title_width = stringWidth(TITLE, BOLD, 14)
    pdf.setLineWidth(1)
    pdf.line(
        (PAGE_WIDTH - title_width) / 2, PAGE_HEIGHT - 87,
        (PAGE_WIDTH + title_width) / 2, PAGE_HEIGHT - 87,
    )

    # Receipt number, issue date and place
    y = PAGE_HEIGHT - 130
    _label_value(
        pdf, LEFT, y, "Receipt No.  ", str(snapshot["receipt_number"]),
        bold_value=False,
    )
    _label_value(
        pdf, LEFT, y - 18, "Receipt Issued: ", long_date(snapshot["issued_on"])
    )
    _label_value(
        pdf, LEFT, y - 34, "Location Issued:  ", charity["place_of_issue"],
        bold_value=False,
    )

    # Logo, top right
    if logo:
        _draw_image(
            pdf, logo, 290, PAGE_HEIGHT - 232, RIGHT - 290, 120, anchor="ne"
        )

    # Charity name, address, website, registration number
    y = PAGE_HEIGHT - 262
    pdf.setFont(BOLD, 11.5)
    pdf.drawString(LEFT, y, charity["legal_name"])
    y -= 15

    pdf.setFont(REGULAR, 11)
    for line in charity["address_lines"]:
        pdf.drawString(LEFT, y, line)
        y -= 14

    if charity.get("website"):
        pdf.setFillColor(HexColor("#1F5C99"))
        pdf.drawString(LEFT, y, charity["website"])
        website_width = stringWidth(charity["website"], REGULAR, 11)
        pdf.setStrokeColor(HexColor("#1F5C99"))
        pdf.setLineWidth(0.5)
        pdf.line(LEFT, y - 1.5, LEFT + website_width, y - 1.5)
        url = charity["website"]
        if not url.lower().startswith("http"):
            url = "https://" + url
        pdf.linkURL(
            url, (LEFT, y - 3, LEFT + website_width, y + 10), relative=0
        )
        pdf.setFillColor(HexColor("#000000"))
        pdf.setStrokeColor(HexColor("#000000"))
        y -= 14

    y -= 12
    pdf.setFont(BOLD, 11)
    pdf.drawString(
        LEFT, y, f"Charitable Registration #:  {charity['registration_number']}"
    )
    y -= 28

    # A replacement receipt must say which receipt it replaces
    if snapshot.get("replaces_number"):
        pdf.setFont(ITALIC, 11)
        pdf.drawString(
            LEFT, y,
            f"This receipt cancels and replaces receipt No. "
            f"{snapshot['replaces_number']}.",
        )
        y -= 26

    # Donor
    donor_lines = donor["address_lines"] or [""]
    label_end = _label_value(pdf, LEFT, y, "Donated By: ", donor["name"])
    y -= 16
    address_x = _label_value(pdf, LEFT, y, "Address:  ", donor_lines[0])
    address_text_x = LEFT + stringWidth("Address:  ", REGULAR, 11)
    for extra_line in donor_lines[1:]:
        y -= 15
        pdf.setFont(BOLD, 11)
        pdf.drawString(address_text_x, y, extra_line)
    y -= 24

    # Date of gift (left) and amounts (right)
    gift_label = (
        "Date Received: " if snapshot["in_kind"] else "Donation Received: "
    )
    _label_value(pdf, LEFT, y, gift_label, long_date(snapshot["donation_date"]))

    amount_rows = [("Amount of Gift:", format_money(snapshot["amount_cents"]))]
    if snapshot["advantage_cents"]:
        amount_rows.append(
            ("Value of Advantage:", format_money(snapshot["advantage_cents"]))
        )
    amount_rows.append(
        ("Eligible Amount of Gift:", format_money(snapshot["eligible_cents"]))
    )

    row_y = y
    pdf.setFont(REGULAR, 11)
    for label, amount in amount_rows:
        pdf.drawString(318, row_y, label)
        pdf.drawRightString(RIGHT, row_y, amount)
        row_y -= 16

    y = min(y - 20, row_y - 4)

    # Gift in kind, appraisal, advantage
    if snapshot["in_kind"]:
        y = _paragraph(
            pdf, LEFT, y, "Description of Gift:", snapshot["gift_description"], 3
        )
        if snapshot.get("appraiser_name"):
            appraiser = snapshot["appraiser_name"]
            if snapshot.get("appraiser_address"):
                appraiser += ", " + snapshot["appraiser_address"]
            y = _paragraph(pdf, LEFT, y - 4, "Appraised by:", appraiser, 2)

    if snapshot["advantage_cents"]:
        y = _paragraph(
            pdf, LEFT, y - 4, "Description of Advantage:",
            snapshot["advantage_description"], 2,
        )
        if snapshot.get("advantage_nominal"):
            pdf.setFont(REGULAR, 9)
            pdf.drawString(
                LEFT, y - 2,
                "The advantage is nominal, so it is not deducted from the "
                "eligible amount.",
            )

    # Signature
    line_y = 150
    pdf.setFont(REGULAR, 11)
    pdf.drawString(LEFT - 12, line_y + 2, "Authorized Signature:")
    line_start = LEFT + 130
    line_end = line_start + 240
    pdf.setLineWidth(0.75)
    pdf.line(line_start, line_y, line_end, line_y)

    if signature:
        _draw_image(
            pdf, signature, line_start + 10, line_y + 3, 220, 52, anchor="s"
        )

    if charity.get("signer_name") or charity.get("signer_title"):
        signer = ", ".join(
            part for part in (charity.get("signer_name"),
                              charity.get("signer_title")) if part
        )
        pdf.setFont(REGULAR, 9.5)
        pdf.drawCentredString((line_start + line_end) / 2, line_y - 13, signer)

    # Footer
    pdf.setFont(REGULAR, 9.5)
    pdf.drawCentredString(PAGE_WIDTH / 2, 104, CRA_LINE)
    pdf.drawCentredString(PAGE_WIDTH / 2, 90, THANK_YOU)

    pdf.showPage()
    pdf.save()

    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Void stamp and combining
# ---------------------------------------------------------------------------

def _void_overlay():
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    pdf.saveState()
    pdf.translate(PAGE_WIDTH / 2, PAGE_HEIGHT / 2)
    pdf.rotate(45)
    pdf.setFillColor(Color(0.78, 0.05, 0.05, alpha=0.30))
    pdf.setFont("Helvetica-Bold", 170)
    pdf.drawCentredString(0, -60, "VOID")
    pdf.restoreState()
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def stamp_void(pdf_bytes):
    """Return a copy of the receipt with a large VOID across the page."""
    overlay = PdfReader(io.BytesIO(_void_overlay())).pages[0]
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()

    for page in reader.pages:
        writer.add_page(page)
        writer.pages[-1].merge_page(overlay)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def combine_pdfs(pdf_list):
    """Join several PDFs into one file (for printing in one go)."""
    writer = PdfWriter()

    for data in pdf_list:
        for page in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(page)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()