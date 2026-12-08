"""Generate the sample documents in samples/.

All organizations and people are fictional. Six documents are clean and should land in
"Processed"; the rest are built to fail validation and land in "Needs review":

  invoice_brightline_printing_BP-5531.pdf   totals don't add up
  intake_form_unsigned_blank.pdf            no name, no phone or email
  flyer_winter_coat_drive.pdf               not an invoice, form or letter
  meeting_notes.txt                         not a PDF

Usage:  python scripts/make_sample_pdfs.py [output_dir]
"""

from __future__ import annotations

import sys
from pathlib import Path

from fpdf import FPDF

FOOD_BANK = ["Riverbend Community Food Bank", "418 Mill Street", "Riverbend, OR 97401"]


class Doc(FPDF):
    def __init__(self) -> None:
        super().__init__(format="Letter")
        self.set_auto_page_break(True, margin=20)
        self.set_margins(20, 18, 20)
        self.add_page()
        self.set_font("Helvetica", size=10)

    def text_line(self, text: str, size: float = 10, style: str = "", h: float = 5.5, align: str = "L") -> None:
        self.set_font("Helvetica", style, size)
        self.cell(0, h, text, new_x="LMARGIN", new_y="NEXT", align=align)

    def para(self, text: str, size: float = 10.5, h: float = 5.6) -> None:
        self.set_font("Helvetica", "", size)
        self.multi_cell(0, h, text, new_x="LMARGIN", new_y="NEXT")
        self.ln(2.5)

    def rule(self) -> None:
        self.set_draw_color(180, 180, 180)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.ln(4)


def money(value: float) -> str:
    return f"${value:,.2f}"


# --------------------------------------------------------------------------- invoices

def invoice(path: Path, *, vendor: list[str], color: tuple[int, int, int], number: str, date: str, due: str,
            terms: str, items: list[tuple[str, float, float]], tax_label: str, tax: float,
            total_override: float | None = None, footer: str = "") -> None:
    pdf = Doc()
    pdf.set_text_color(*color)
    pdf.text_line(vendor[0], size=18, style="B", h=9)
    pdf.set_text_color(90, 90, 90)
    for line in vendor[1:]:
        pdf.text_line(line, size=9, h=4.6)
    pdf.set_text_color(0, 0, 0)

    pdf.set_xy(130, 18)
    pdf.set_font("Helvetica", "B", 22)
    pdf.cell(60, 10, "INVOICE", align="R", new_x="LMARGIN", new_y="NEXT")
    for label, value in (("Invoice #", number), ("Invoice date", date), ("Due date", due), ("Terms", terms)):
        pdf.set_x(115)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(35, 5, label, align="R")
        pdf.set_font("Helvetica", "", 9)
        pdf.cell(25, 5, value, align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.set_y(58)
    pdf.text_line("BILL TO", size=9, style="B")
    for line in FOOD_BANK + ["Attn: Accounts Payable"]:
        pdf.text_line(line, size=10, h=5)
    pdf.ln(6)

    widths = (95, 20, 27, 28)
    pdf.set_fill_color(*color)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 9.5)
    for text, w, align in zip(("Description", "Qty", "Unit price", "Amount"), widths, "LRRR"):
        pdf.cell(w, 8, text, fill=True, align=align)
    pdf.ln()
    pdf.set_text_color(0, 0, 0)
    pdf.set_font("Helvetica", "", 9.5)
    subtotal = 0.0
    for i, (desc, qty, price) in enumerate(items):
        amount = round(qty * price, 2)
        subtotal += amount
        pdf.set_fill_color(245, 245, 245) if i % 2 else pdf.set_fill_color(255, 255, 255)
        qty_text = f"{qty:g}"
        for text, w, align in zip((desc, qty_text, money(price), money(amount)), widths, "LRRR"):
            pdf.cell(w, 7.5, text, fill=True, align=align)
        pdf.ln()
    pdf.ln(3)

    total = total_override if total_override is not None else round(subtotal + tax, 2)
    for label, value, bold in (("Subtotal", subtotal, False), (tax_label, tax, False), ("TOTAL DUE", total, True)):
        pdf.set_x(110)
        pdf.set_font("Helvetica", "B" if bold else "", 11 if bold else 9.5)
        pdf.cell(42, 7, label, align="R")
        pdf.cell(28, 7, money(value), align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(12)
    pdf.set_text_color(90, 90, 90)
    pdf.para(footer or "Please include the invoice number with your payment. Thank you for your business!", size=9)
    pdf.output(str(path))


# --------------------------------------------------------------------------- intake forms

def intake_form(path: Path, fields: dict[str, str], *, consent: bool, signature: str, date: str) -> None:
    pdf = Doc()
    pdf.set_text_color(35, 90, 60)
    pdf.text_line(FOOD_BANK[0], size=15, style="B", h=8)
    pdf.set_text_color(0, 0, 0)
    pdf.text_line("CLIENT INTAKE FORM", size=12, style="B", h=7)
    pdf.text_line("Please print clearly. All information is kept confidential.", size=8.5, h=5)
    pdf.ln(3)
    pdf.rule()

    for section, keys in (
        ("1. About you", ("Full name", "Date of birth", "Phone", "Email", "Home address")),
        ("2. Your household", ("Number of people in household", "How did you hear about us?")),
        ("3. Services requested", ("Services needed",)),
        ("4. Emergency contact", ("Emergency contact name", "Emergency contact phone")),
    ):
        pdf.text_line(section, size=10.5, style="B", h=7)
        for key in keys:
            pdf.set_font("Helvetica", "", 8)
            pdf.set_text_color(100, 100, 100)
            pdf.cell(0, 4.5, key.upper(), new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(15, 15, 120)
            pdf.set_font("Courier", "", 11)
            pdf.set_draw_color(150, 150, 150)
            pdf.cell(0, 7.5, fields.get(key, ""), border="B", new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(0, 0, 0)
            pdf.ln(1.5)
        pdf.ln(2)

    pdf.text_line("5. Consent", size=10.5, style="B", h=7)
    pdf.set_font("Helvetica", "", 9.5)
    pdf.cell(6, 6, "X" if consent else "", border=1, align="C")
    pdf.multi_cell(0, 5, "  I agree that Riverbend Community Food Bank may store this information to provide "
                         "services and may contact me about my application.", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(5)
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(100, 100, 100)
    pdf.cell(110, 4.5, "SIGNATURE")
    pdf.cell(0, 4.5, "DATE", new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(15, 15, 120)
    pdf.set_font("Times", "I", 14)
    pdf.cell(100, 8, signature, border="B")
    pdf.cell(10, 8, "")
    pdf.set_font("Courier", "", 11)
    pdf.cell(0, 8, date, border="B", new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(8)
    pdf.set_font("Helvetica", "I", 8)
    pdf.cell(0, 5, "Office use only:  Intake #______   Staff initials ______", new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))


# --------------------------------------------------------------------------- letters

def letter(path: Path, *, org: list[str], color: tuple[int, int, int], date: str, recipient: list[str],
           subject: str, body: list[str], closing: list[str]) -> None:
    pdf = Doc()
    pdf.set_text_color(*color)
    pdf.text_line(org[0], size=16, style="B", h=8)
    pdf.set_text_color(110, 110, 110)
    pdf.text_line("  |  ".join(org[1:]), size=8.5, h=5)
    pdf.set_text_color(0, 0, 0)
    pdf.ln(2)
    pdf.rule()
    pdf.ln(4)
    pdf.text_line(date, size=10.5)
    pdf.ln(5)
    for line in recipient:
        pdf.text_line(line, size=10.5, h=5.2)
    pdf.ln(6)
    pdf.text_line(f"Re: {subject}", size=10.5, style="B")
    pdf.ln(4)
    for paragraph in body:
        pdf.para(paragraph)
    pdf.ln(2)
    for i, line in enumerate(closing):
        pdf.text_line(line, size=10.5, style="I" if i == 1 else "", h=5.4)
        if i == 0:
            pdf.ln(9)
    pdf.output(str(path))


# --------------------------------------------------------------------------- flyer

def flyer(path: Path) -> None:
    pdf = Doc()
    pdf.set_fill_color(30, 80, 140)
    pdf.rect(0, 0, pdf.w, 70, style="F")
    pdf.set_text_color(255, 255, 255)
    pdf.set_y(20)
    pdf.text_line("WINTER COAT DRIVE", size=30, style="B", h=14, align="C")
    pdf.text_line("Keep Riverbend warm this season", size=14, h=8, align="C")
    pdf.set_text_color(0, 0, 0)
    pdf.set_y(85)
    for line in (
        "Drop off clean, gently used coats, hats, gloves and scarves.",
        "All sizes welcome - kids' coats are especially needed!",
        "",
        "Saturdays in December, 10am - 2pm",
        "418 Mill Street (side entrance)",
        "",
        "Volunteers needed to sort and hang donations.",
        "Questions? Call the front desk at (555) 201-0100.",
    ):
        pdf.text_line(line, size=13, h=9, align="C")
    pdf.output(str(path))


# --------------------------------------------------------------------------- build

def build(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []

    def p(name: str) -> Path:
        made.append(out / name)
        return out / name

    invoice(
        p("invoice_northwind_office_supply_INV-20417.pdf"),
        vendor=["Northwind Office Supply Co.", "77 Commerce Way, Eugene, OR 97402", "billing@northwind-office.example",
                "(555) 340-2210"],
        color=(25, 70, 140), number="INV-20417", date="2026-11-03", due="2026-12-03", terms="Net 30",
        items=[("Copy paper, 8.5x11, case of 10 reams", 10, 42.99), ("Toner cartridge, black (HP 58A)", 2, 89.50),
               ("Folding table, 6 ft, white", 3, 64.00)],
        tax_label="Sales tax (8.25%)", tax=66.07,
    )
    invoice(
        p("invoice_greenleaf_catering_GL-1182.pdf"),
        vendor=["Greenleaf Catering", "1200 Orchard Ave, Springfield, OR 97477", "hello@greenleaf-catering.example"],
        color=(40, 120, 70), number="GL-1182", date="11/14/2026", due="12/14/2026", terms="Net 30",
        items=[("Volunteer appreciation lunch (boxed, per person)", 45, 12.50), ("Delivery and setup", 1, 35.00)],
        tax_label="Tax (exempt - 501(c)(3))", tax=0.00,
    )
    invoice(
        p("invoice_brightline_printing_BP-5531.pdf"),
        vendor=["Brightline Printing", "9 Press Lane, Eugene, OR 97401", "orders@brightline-print.example"],
        color=(170, 60, 30), number="BP-5531", date="2026-11-21", due="2026-12-05", terms="Net 14",
        items=[("Tri-fold brochures, full color (per 500)", 2, 160.00), ("Event posters, 18x24", 20, 6.50)],
        tax_label="Sales tax (8.25%)", tax=37.13, total_override=512.13,  # should be 487.13
    )

    intake_form(
        p("intake_form_maria_lopez.pdf"),
        {"Full name": "Maria Elena Lopez", "Date of birth": "03/14/1986", "Phone": "(555) 201-4478",
         "Email": "maria.lopez@example.com", "Home address": "2215 Alder St, Apt 4, Riverbend, OR 97401",
         "Number of people in household": "4", "How did you hear about us?": "School counselor",
         "Services needed": "Weekly food pantry; help applying for SNAP",
         "Emergency contact name": "Rosa Lopez (sister)", "Emergency contact phone": "(555) 201-9932"},
        consent=True, signature="Maria E. Lopez", date="11/18/2026",
    )
    intake_form(
        p("intake_form_daniel_okafor.pdf"),
        {"Full name": "Daniel Okafor", "Date of birth": "07/02/1958", "Phone": "(555) 487-1203", "Email": "",
         "Home address": "88 Cedar Ct, Riverbend, OR 97401", "Number of people in household": "1",
         "How did you hear about us?": "Senior center flyer",
         "Services needed": "Utility bill assistance; senior food box",
         "Emergency contact name": "", "Emergency contact phone": ""},
        consent=True, signature="Daniel Okafor", date="11/20/2026",
    )
    intake_form(
        p("intake_form_unsigned_blank.pdf"),
        {"Services needed": "Food pantry", "Number of people in household": "3"},
        consent=False, signature="", date="11/22/2026",
    )

    letter(
        p("letter_hartwell_foundation_grant_award.pdf"),
        org=["The Hartwell Family Foundation", "500 Willamette St, Suite 300, Eugene, OR 97401",
             "grants@hartwell-foundation.example"],
        color=(110, 40, 100), date="November 10, 2026",
        recipient=["Ms. Alicia Chen, Executive Director", *FOOD_BANK],
        subject="Grant Award #HFF-2026-044",
        body=[
            "Dear Ms. Chen,",
            "On behalf of the Board of Trustees, I am pleased to inform you that the Hartwell Family Foundation "
            "has approved a grant of $25,000 to Riverbend Community Food Bank to support your Fresh Produce "
            "Access program during calendar year 2027.",
            "To receive the funds, please sign and return the enclosed grant agreement no later than "
            "January 15, 2027. Payment will be issued within 30 days of receiving the signed agreement. A "
            "brief interim report will be due on July 31, 2027.",
            "Congratulations on this award. We look forward to our partnership.",
        ],
        closing=["Sincerely,", "Jonathan Hartwell", "Jonathan Hartwell, Program Officer"],
    )
    letter(
        p("letter_oakridge_lease_renewal.pdf"),
        org=["Oakridge Property Management", "1450 River Rd, Eugene, OR 97404", "(555) 610-7788"],
        color=(60, 60, 60), date="December 1, 2026",
        recipient=["Riverbend Community Food Bank", "Attn: Operations", "418 Mill Street", "Riverbend, OR 97401"],
        subject="Lease renewal - Warehouse Unit B, 420 Mill Street",
        body=[
            "Dear Tenant,",
            "Your lease for Warehouse Unit B expires on February 28, 2027. We would be glad to renew it for a "
            "further 12 months, from March 1, 2027 to February 29, 2028.",
            "Under the renewal terms, monthly rent will change from $2,400.00 to $2,520.00. All other terms "
            "remain the same. Please confirm in writing by January 31, 2027 whether you intend to renew. If we "
            "do not hear from you by then, the unit may be offered to other tenants.",
            "Please contact our office with any questions.",
        ],
        closing=["Best regards,", "Karen Diaz", "Karen Diaz, Property Manager"],
    )

    flyer(p("flyer_winter_coat_drive.pdf"))

    notes = p("meeting_notes.txt")
    notes.write_text("Board meeting notes - Dec 2\n- Coat drive volunteers: 12 signed up\n- Budget review moved to Jan\n",
                     encoding="utf-8")
    return made


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "samples"
    for path in build(target):
        print(f"wrote {path}")
