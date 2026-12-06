# Crochet PDF Studio (older PC version)

> This is the older version. The newer online version is in the main folder of this repo (see the README there).

Edit the text and pictures of an existing crochet pattern PDF, and translate a
whole pattern to French / Spanish / German / Italian with the same layout.
Separate from the cross stitch app. Nothing is deployed; it runs on your PC.

## Start (Windows)
Double-click **Start.bat** (or the "Crochet PDF Editor" shortcut on the Desktop).
The first start installs what it needs (1-2 minutes, needs Python). Your browser
opens **Crochet PDF Studio** at http://127.0.0.1:5055. Keep the black window open
while you work; close it to stop.

Manual start: `pip install -r requirements.txt` then `python app.py`.

## 1. Edit a PDF (Canva-style editor)
* Drop a PDF on the home screen. Every paragraph becomes a text box, every photo
  a picture you can move.
* Click a text box to select it, click again (or double-click) to type.
  Select some words to make only them bold, underlined or another colour.
* Drag to move, pull the round handles to resize. Corners of a text box make the
  text bigger/smaller (like Canva). Pink lines help you line things up.
* Toolbar: font (18 free fonts, all with é ñ ü ß à ç), size, colour (colours of
  the pattern are listed first), bold, underline, alignment, line spacing, aA.
* Pictures: Replace, True shape, Duplicate, Delete, layer order, or upload new
  pictures in the Pictures tab. Cropped / rounded photos keep their shape.
* Pages: thumbnails on the left, move up/down, delete, add blank page.
* Undo/redo (Ctrl+Z / Ctrl+Y), zoom (Ctrl + mouse wheel), right-click menu,
  everything saves by itself. "Start over" goes back to the opened PDF.
* **Export PDF**: only the boxes you changed are redrawn; everything you did not
  touch stays exactly as in the original (original fonts, full-quality photos).

Note: in the editor all text is shown in the replacement font (for example Mali
for Sukar), because the PDF only contains part of the original font. Text you do
not touch is exported in its original font.

## 2. Translate (separate tool, not part of the editor)
Double-click **Start Translator.bat** (or the "Crochet PDF Translator" shortcut on
the Desktop). Your browser opens http://127.0.0.1:5056.
1. First time only: **Settings** -> paste your own Anthropic API key
   (console.anthropic.com -> API keys). It is saved only in `api_key.txt` in this
   folder. Never send it to anyone. "Test key" checks that it works.
2. Choose a PDF, tick French / Spanish / German / Italian, press **Translate**.
3. For each language: **View**, **Download**, or **Fix in editor** (opens that
   translated PDF in the editor; the editor starts by itself if it is closed).
Earlier translations stay listed on the page. Text inside pictures is not
translated; change it in the editor. Uses Claude Opus 5.5 at low effort.

Command line (for advanced use):
    python cli.py extract  pattern.pdf work
    python cli.py ocr      work/pattern.segments.json          # which pictures contain text
    python cli.py translate work/pattern.segments.json --lang fr,es,de,it \
        --provider anthropic --images translations/pattern.images.json --out out
Providers:
* `anthropic` - real AI translation, needs `ANTHROPIC_API_KEY`.
* `memory:translations/<name>.memory.json` - a saved translation file
  (the `translations/` folder is not in git; it stays on the PC).
* `stub` - no translation, text is marked `[FR?] ...` so it can never look translated.

Row lines like `Row 2: (SC, INC) 3 times (9)` are translated by fixed rules from
`crochet_pdf/glossary.json` (no AI), so the abbreviations are always the same.
Every result is checked: same numbers, same colour/bold tags, no English
abbreviation left. Each language gets `*_report.json` with problems and boxes
that had to shrink.

## How it works
* The PDF keeps all pictures, background art, frames and bullets as they are.
* Only changed text is removed (redaction) and new text is written in the same
  box, re-wrapped, shrunk up to 72% if it is longer.
* Original fonts (Sukar etc.) are embedded as subsets: they do not have é ñ ü ß,
  so new text uses Mali (for Sukar), Poppins, Asap from Google Fonts (free, OFL).
* Picture text: OCR finds it; title/banner pictures are redrawn with the new words
  (Creepster font for the Halloween title). Text on real photos needs a manual edit.

## Not in git
`.venv/`, `work/` (opened PDFs and results), `translations/`, `api_key.txt` and all PDFs
stay only on the PC. Start.bat makes `.venv` again by itself.
