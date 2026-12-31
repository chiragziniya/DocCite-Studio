"""Regenerate the fictional sample documents in examples/ (needs the dev dependencies)."""

import csv
from pathlib import Path

import docx
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

HANDBOOK = """\
# Northwind Lantern Co. handbook

Northwind Lantern Co. is a fictional company. Everything in this file is made up.

## Working hours

The workshop is open from 08:00 to 17:30, Monday to Thursday. On Fridays it closes at 14:00.

## Remote work

Office staff may work remotely up to three days per week. Tuesday is the shared office day,
and everyone attends in person.

## Travel

Train travel is preferred for trips under five hours. The daily meal allowance is 42 euros.
"""

NOTES = """\
Lantern maintenance notes (fictional)

Clean the glass with lukewarm water and a cotton cloth. Never use solvents, because they
damage the seal.

Replace the wick after 60 hours of use. The replacement part number is LW-204.

If the flame flickers, check the air inlet first. In most cases it is blocked by dust.
"""

EQUIPMENT_PAGES = [
    [
        "Equipment policy (fictional sample)",
        "",
        "Northwind Lantern Co. lends tools and laptops to its employees.",
        "Every item is registered under an asset number.",
        "Damaged items must be reported to the equipment desk within two days.",
    ],
    [
        "Returning equipment",
        "",
        "Equipment must be returned within 14 days after a project ends.",
        "Laptops are returned to the equipment desk in room B12.",
        "An extension of up to 30 days can be requested from the workshop manager.",
    ],
]

PRODUCTS = [
    ("sku", "name", "price_eur", "stock", "note"),
    ("LN-100", "Harbour lantern", "89.00", "14", "Brass, suitable for outdoor use"),
    ("LN-120", "Attic lantern", "59.50", "0", "Expected back in stock in March"),
    ("LN-200", "Garden lantern", "74.00", "32", "Solar panel included"),
    ("LW-204", "Replacement wick", "4.20", "310", "Fits LN-100 and LN-120"),
]


def make_docx(path: Path) -> None:
    document = docx.Document()
    document.add_heading("Onboarding guide (fictional)", level=0)
    document.add_heading("First week", level=1)
    document.add_paragraph("New colleagues receive a workshop tour on their first day.")
    document.add_paragraph("Safety training takes place on Wednesday at 10:00 in room A3.")
    document.add_heading("Contacts", level=1)
    document.add_paragraph("Use these extensions for internal calls:")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Team", "Extension"
    for team, extension in [("Equipment desk", "210"), ("Payroll", "225"), ("Workshop", "300")]:
        cells = table.add_row().cells
        cells[0].text, cells[1].text = team, extension
    document.save(str(path))


def make_pdf(path: Path) -> None:
    canvas = Canvas(str(path), pagesize=A4, invariant=1)
    canvas.setTitle("Equipment policy (fictional sample)")
    for lines in EQUIPMENT_PAGES:
        text = canvas.beginText(72, 760)
        text.setFont("Helvetica", 12)
        text.setLeading(20)
        for line in lines:
            text.textLine(line)
        canvas.drawText(text)
        canvas.showPage()
    canvas.save()


def main() -> None:
    EXAMPLES.mkdir(exist_ok=True)
    (EXAMPLES / "handbook.md").write_text(HANDBOOK, encoding="utf-8")
    (EXAMPLES / "maintenance-notes.txt").write_text(NOTES, encoding="utf-8")
    with (EXAMPLES / "products.csv").open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle, lineterminator="\n").writerows(PRODUCTS)
    make_docx(EXAMPLES / "onboarding.docx")
    make_pdf(EXAMPLES / "equipment-policy.pdf")


if __name__ == "__main__":
    main()
