"""Crochet PDF tool - command line.

  python cli.py extract  pattern.pdf  work/            -> work/pattern.segments.json + work/images/
  python cli.py ocr      work/pattern.segments.json    -> lists pictures that contain text
  python cli.py build    work/pattern.segments.json  out.pdf      (after editing new_html / replace_with)
  python cli.py translate work/pattern.segments.json --lang fr,es,de,it --provider memory:translations/x.json
                          [--images translations/x.images.json] --out out_dir/
Providers: anthropic (needs ANTHROPIC_API_KEY) | memory:<file.json> | stub (no translation, marked [FR?])
"""
import argparse
import copy
import json
from pathlib import Path

from crochet_pdf import core, translate, image_text


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("extract"); a.add_argument("pdf"); a.add_argument("outdir")
    a = sub.add_parser("ocr"); a.add_argument("segments")
    a = sub.add_parser("build"); a.add_argument("segments"); a.add_argument("out")
    a = sub.add_parser("translate"); a.add_argument("segments"); a.add_argument("--lang", default="fr,es,de,it")
    a.add_argument("--provider"); a.add_argument("--images"); a.add_argument("--out", default="out")
    args = ap.parse_args()

    if args.cmd == "extract":
        out = Path(args.outdir); out.mkdir(parents=True, exist_ok=True)
        doc = core.extract(args.pdf, out / "images")
        p = out / (Path(args.pdf).stem + ".segments.json")
        core.dump(doc, p)
        n = sum(len(pg["segments"]) for pg in doc["pages"])
        print(f"{n} text segments, {sum(len(pg['images']) for pg in doc['pages'])} images -> {p}")

    elif args.cmd == "ocr":
        doc = core.load(args.segments)
        img_dir = Path(args.segments).parent / "images"
        for pg in doc["pages"]:
            for im in pg["images"]:
                t = image_text.detect(img_dir / f"img_{im['xref']}.png")
                if t:
                    print(f"page {pg['number'] + 1}  image {im['xref']}: {t}")

    elif args.cmd == "build":
        doc = core.load(args.segments)
        rep = core.rebuild(doc, args.out)
        for r in rep:
            if r["status"] != "fit":
                print(r)
        print(f"{len(rep)} changed segments -> {args.out}")

    elif args.cmd == "translate":
        base = core.load(args.segments)
        prov = translate.get_provider(args.provider)
        imgs = json.loads(Path(args.images).read_text(encoding="utf-8")) if args.images else {}
        out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
        stem = Path(base["source"]).stem
        for lang in args.lang.split(","):
            doc = copy.deepcopy(base)
            rep = translate.translate_doc(doc, lang, prov)
            for pg in doc["pages"]:
                for im in pg["images"]:
                    spec = imgs.get(str(im["xref"]))
                    if spec and spec.get(lang):
                        png = out / f"img_{im['xref']}_{lang}.png"
                        image_text.render_text_image(spec[lang], (im["w"], im["h"]), png,
                                                     font_file=spec.get("font", "Creepster-Regular.ttf"))
                        im["replace_with"] = str(png)
            core.dump(doc, out / f"{stem}.{lang}.segments.json")
            layout = core.rebuild(doc, out / f"{stem}_{lang}.pdf")
            rep["layout"] = {k: sum(1 for r in layout if r["status"] == k) for k in ("fit", "shrunk", "overflow")}
            rep["layout_problems"] = [r for r in layout if r["status"] != "fit"]
            (out / f"{stem}_{lang}.report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
            print(lang, {k: rep[k] for k in ("provider", "rule", "provider_done", "untranslated", "layout")},
                  f"QA issues: {len(rep['issues'])}")
            for i in rep["issues"]:
                print("   ", i)


if __name__ == "__main__":
    main()
