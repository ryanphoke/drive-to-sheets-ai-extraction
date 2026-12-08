"""Create labelled placeholder PNGs for every screenshot the README references.

Replace each one with a real screenshot (same file name) as you go through the setup.
docs/SCREENSHOTS.md says exactly what each should show. Existing files are never
overwritten, so re-running this is safe.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

IMAGES = {
    "01-create-project.png": "Google Cloud console: New Project form with the project name filled in",
    "02-enable-apis.png": "API Library: Google Drive API page showing 'API Enabled' (do the same for Google Sheets API)",
    "03-create-service-account.png": "IAM & Admin > Service Accounts > Create: name 'drive-extractor'",
    "04-create-key.png": "Service account > Keys tab > Add key > Create new key > JSON",
    "05-drive-folders.png": "Google Drive: the inbox folder with 'Processed' and 'Needs review' subfolders",
    "06-share-folder.png": "Drive Share dialog: service account email added as Editor",
    "07-folder-id.png": "Browser address bar with the folder ID highlighted",
    "08-share-sheet.png": "Google Sheet Share dialog: service account email added as Editor",
    "10-check-output.png": "Terminal: `python -m drive_extractor check` with every line [ OK ]",
    "before-drive-inbox.png": "BEFORE: inbox folder full of sample PDFs",
    "after-sheet-invoices.png": "AFTER: Invoices tab filled in (and Intake Forms / Letters tabs)",
    "after-needs-review.png": "Needs review folder with the 4 rejected files",
    "after-log-tab.png": "Log tab showing the reason each file went to Needs review",
    "terminal-run.png": "Terminal: `python -m drive_extractor run` processing the samples",
}


def font(size: int):
    for name in ("arial.ttf", "DejaVuSans.ttf", "Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def make(path: Path, caption: str) -> None:
    img = Image.new("RGB", (1200, 520), (246, 247, 249))
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 10, 1189, 509), outline=(160, 166, 175), width=3)
    for x in range(10, 1190, 28):  # dashed top/bottom accent
        draw.line((x, 10, x + 14, 10), fill=(234, 88, 12), width=5)
    draw.text((60, 70), "SCREENSHOT PLACEHOLDER", font=font(40), fill=(234, 88, 12))
    draw.text((60, 130), path.name, font=font(26), fill=(70, 76, 86))
    y = 210
    for line in textwrap.wrap(caption, 58):
        draw.text((60, y), line, font=font(34), fill=(25, 28, 33))
        y += 48
    draw.text((60, 440), "Replace this file with a real screenshot (see docs/SCREENSHOTS.md)",
              font=font(22), fill=(110, 116, 126))
    img.save(path)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "docs" / "images"
    out.mkdir(parents=True, exist_ok=True)
    for name, caption in IMAGES.items():
        target = out / name
        if target.exists():
            print(f"kept   {target}")
        else:
            make(target, caption)
            print(f"placeholder {target}")
