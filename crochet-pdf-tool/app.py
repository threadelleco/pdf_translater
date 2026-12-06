"""Crochet PDF Studio - a Canva-style editor for your pattern PDFs.

Start:  double-click Start.bat  (or:  python app.py)  -> http://127.0.0.1:5055

* Open a PDF -> every text box and picture can be clicked, edited, moved, resized.
* Export PDF -> untouched parts stay exactly like the original.

Translation is a separate tool:  python cli.py translate ...  (see README.md)
"""
import shutil
import threading
import time
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from crochet_pdf import core, editor

ROOT = Path(__file__).resolve().parent
PROJECTS = ROOT / "work" / "projects"
PROJECTS.mkdir(parents=True, exist_ok=True)
STATIC = ROOT / "static"
FONTS = ROOT / "fonts"

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 300 * 1024 * 1024


def pdir(pid):
    if not pid.isalnum():
        abort(404)
    d = PROJECTS / pid
    if not (d / "project.json").exists():
        abort(404)
    return d


@app.get("/")
def home():
    return send_from_directory(STATIC, "home.html")


@app.get("/edit/<pid>")
def edit(pid):
    pdir(pid)
    return send_from_directory(STATIC, "editor.html")


@app.get("/favicon.ico")
def favicon():
    return send_from_directory(STATIC, "favicon.svg", mimetype="image/svg+xml")


@app.get("/static/<path:f>")
def static_files(f):
    return send_from_directory(STATIC, f, max_age=0)


@app.get("/fonts/<path:f>")
def fonts(f):
    return send_from_directory(FONTS, f, max_age=86400)


@app.get("/api/fonts")
def api_fonts():
    return jsonify(editor.font_list())


@app.get("/api/projects")
def api_projects():
    out = []
    for d in PROJECTS.iterdir():
        p = d / "project.json"
        if p.exists():
            j = core.load(p)
            out.append({"id": j["id"], "name": j["name"], "updated": j.get("updated", 0),
                        "pages": len(j["pages"]), "cover": f"/p/{j['id']}/cover.png"})
    out.sort(key=lambda x: -x["updated"])
    return jsonify(out)


@app.post("/api/open")
def api_open():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify(error="Please choose a PDF file."), 400
    pid = uuid.uuid4().hex[:10]
    d = PROJECTS / pid
    d.mkdir(parents=True)
    f.save(d / "source.pdf")
    try:
        editor.open_project(d / "source.pdf", d, Path(f.filename).stem)
    except Exception as e:  # damaged / protected PDF
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"This PDF could not be opened: {e}"), 400
    return jsonify(id=pid)


@app.route("/api/project/<pid>", methods=["GET", "PUT", "DELETE"])
def api_project(pid):
    d = pdir(pid)
    if request.method == "GET":
        return jsonify(core.load(d / "project.json"))
    if request.method == "DELETE":
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(ok=True)
    j = request.get_json()
    j["id"], j["updated"] = pid, time.time()
    core.dump(j, d / "project.json")
    return jsonify(ok=True, updated=j["updated"])


@app.post("/api/project/<pid>/reset")
def api_reset(pid):
    d = pdir(pid)
    j = core.load(d / "opened.json")
    j["name"] = core.load(d / "project.json")["name"]
    j["updated"] = time.time()
    core.dump(j, d / "project.json")
    return jsonify(j)


@app.post("/api/project/<pid>/upload")
def api_upload(pid):
    d = pdir(pid)
    f = request.files.get("file")
    if not f:
        return jsonify(error="no file"), 400
    from PIL import Image, ImageOps
    try:
        im = ImageOps.exif_transpose(Image.open(f.stream))
    except Exception:
        return jsonify(error="That file is not a picture."), 400
    im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
    im.thumbnail((2400, 2400))
    (d / "uploads").mkdir(exist_ok=True)
    name = f"up_{uuid.uuid4().hex[:8]}.{'png' if im.mode == 'RGBA' else 'jpg'}"
    im.save(d / "uploads" / name, quality=92)
    return jsonify(src=f"uploads/{name}", w=im.width, h=im.height)


@app.get("/api/project/<pid>/uploads")
def api_uploads(pid):
    d = pdir(pid) / "uploads"
    files = sorted(d.iterdir(), key=lambda p: -p.stat().st_mtime) if d.exists() else []
    return jsonify([f"uploads/{p.name}" for p in files])


@app.post("/api/project/<pid>/export")
def api_export(pid):
    d = pdir(pid)
    j = request.get_json(silent=True)
    if j:
        j["id"], j["updated"] = pid, time.time()
        core.dump(j, d / "project.json")
    proj = core.load(d / "project.json")
    safe = "".join(c for c in proj["name"] if c.isalnum() or c in " -_").strip() or "pattern"
    out = d / "export.pdf"
    try:
        rep = editor.export_pdf(d, proj, out)
    except Exception as e:
        return jsonify(error=f"Export failed: {e}"), 500
    t = int(time.time())
    return jsonify(report=rep, url=f"/api/project/{pid}/download?name={safe}.pdf&t={t}",
                   preview=f"/api/project/{pid}/preview?t={t}")


@app.get("/api/project/<pid>/download")
def api_download(pid):
    d = pdir(pid)
    name = request.args.get("name", "pattern.pdf")
    return send_file(d / "export.pdf", as_attachment=True, download_name=name)


@app.get("/api/project/<pid>/preview")
def api_preview(pid):
    """The exported PDF shown in the browser (no download)."""
    return send_file(pdir(pid) / "export.pdf", mimetype="application/pdf")


@app.get("/p/<pid>/<path:f>")
def project_file(pid, f):
    return send_from_directory(pdir(pid), f, max_age=3600)


if __name__ == "__main__":
    import sys
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:5055")).start()
    print("\n  Crochet PDF Studio is running:  http://127.0.0.1:5055"
          "\n  Keep this window open while you work. Close it to stop.\n")
    app.run(host="127.0.0.1", port=5055, debug=False, threaded=True)
