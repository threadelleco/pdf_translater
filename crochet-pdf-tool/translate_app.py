"""Crochet PDF Translator - a separate, simple screen (not part of the editor).

Start:  double-click "Start Translator.bat"  (or:  python translate_app.py)  -> http://127.0.0.1:5056

1. Choose a pattern PDF   2. Tick the languages   3. Press Translate
-> one PDF per language to download, each can be opened in the editor to fix things.

Needs your own Anthropic API key (Settings on the page). The key is kept only in
api_key.txt in this folder on your computer.
"""
import copy
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from crochet_pdf import core, editor, translate

ROOT = Path(__file__).resolve().parent
JOBS = ROOT / "work" / "translate"
JOBS.mkdir(parents=True, exist_ok=True)
PROJECTS = ROOT / "work" / "projects"
PROJECTS.mkdir(parents=True, exist_ok=True)
STATIC = ROOT / "static"
KEY_FILE = ROOT / "api_key.txt"
PORT, EDITOR_PORT = 5056, 5055
LANG_NAMES = {"fr": "French", "es": "Spanish", "de": "German", "it": "Italian"}
# for testing without a key:  set CROCHET_TRANSLATE_PROVIDER=stub  (or memory:<file>)
TEST_PROVIDER = os.environ.get("CROCHET_TRANSLATE_PROVIDER")

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 300 * 1024 * 1024
_lock = threading.Lock()


# ------------------------------------------------------------------ key
def get_key():
    if KEY_FILE.exists():
        k = KEY_FILE.read_text(encoding="utf-8").strip()
        if k:
            return k
    return os.environ.get("ANTHROPIC_API_KEY", "").strip() or None


def masked(k):
    return f"{k[:7]}...{k[-4:]}" if k and len(k) > 14 else ("set" if k else "")


# ------------------------------------------------------------------ jobs
def jdir(jid):
    if not jid.isalnum():
        abort(404)
    d = JOBS / jid
    if not (d / "job.json").exists():
        abort(404)
    return d


def save_job(d, job):
    with _lock:
        tmp = d / "job.json.tmp"
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(d / "job.json")


def load_job(d):
    return json.loads((d / "job.json").read_text(encoding="utf-8"))


def safe_name(s):
    return "".join(c for c in s if c.isalnum() or c in " -_").strip() or "pattern"


def run_job(d, job, key):
    try:
        job["state"], job["step"] = "running", "Reading the PDF..."
        save_job(d, job)
        base = core.extract(d / "source.pdf")
        base["source"] = str(d / "source.pdf")
        n_seg = sum(len(p["segments"]) for p in base["pages"])
        if n_seg == 0:
            raise translate.ProviderError(
                "No text was found in this PDF (maybe the pages are pictures/scans). "
                "Only PDFs with real text can be translated.")
        prov = translate.get_provider(TEST_PROVIDER or "anthropic", api_key=None if TEST_PROVIDER else key)
        for lang in job["langs"]:
            L = job["results"][lang]
            L["state"] = "running"
            job["step"] = f"Translating to {LANG_NAMES[lang]}..."
            save_job(d, job)

            def progress(done, total, L=L):
                L["progress"] = f"{done} / {total} text boxes"
                save_job(d, job)

            doc = copy.deepcopy(base)
            rep = translate.translate_doc(doc, lang, prov, progress)
            job["step"] = f"Making the {LANG_NAMES[lang]} PDF..."
            save_job(d, job)
            out = d / f"{lang}.pdf"
            layout = core.rebuild(doc, out)
            core.dump(doc, d / f"{lang}.segments.json")
            rep["layout"] = {k: sum(1 for r in layout if r["status"] == k) for k in ("fit", "shrunk", "overflow")}
            rep["layout_problems"] = [r for r in layout if r["status"] != "fit"]
            (d / f"{lang}.report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
            L.update(state="done", progress="",
                     boxes=rep["rule"] + rep["provider_done"],
                     untranslated=rep["untranslated"],
                     shrunk=rep["layout"]["shrunk"], overflow=rep["layout"]["overflow"],
                     checks=len(rep["issues"]) - rep["untranslated"])
            save_job(d, job)
        job["state"], job["step"] = "done", "Finished"
    except translate.ProviderError as e:
        job["state"], job["error"] = "error", str(e)
    except Exception as e:  # anything unexpected: keep the details for us, a short message for the person
        (d / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        job["state"], job["error"] = "error", f"Something went wrong: {e}"
    for L in job["results"].values():
        if L["state"] in ("waiting", "running"):
            L["state"] = "stopped"
    job["finished"] = time.time()
    save_job(d, job)


# ------------------------------------------------------------------ pages
@app.get("/")
def home():
    return send_from_directory(STATIC, "translate.html")


@app.get("/favicon.ico")
def favicon():
    return send_from_directory(STATIC, "favicon.svg", mimetype="image/svg+xml")


@app.get("/static/<path:f>")
def static_files(f):
    return send_from_directory(STATIC, f, max_age=0)


# ------------------------------------------------------------------ settings
@app.get("/api/settings")
def api_settings():
    k = get_key()
    return jsonify(has_key=bool(k) or bool(TEST_PROVIDER), key=masked(k),
                   from_env=bool(k) and not KEY_FILE.exists(), test_mode=TEST_PROVIDER or "")


@app.post("/api/settings")
def api_settings_save():
    k = ((request.get_json(silent=True) or {}).get("key") or "").strip()
    if not k:
        KEY_FILE.unlink(missing_ok=True)
        return jsonify(ok=True, has_key=bool(get_key()), key=masked(get_key()))
    if not k.startswith("sk-ant-") or len(k) < 30 or any(c.isspace() for c in k):
        return jsonify(error="This does not look like an Anthropic API key. It starts with sk-ant- "
                             "and is one long line. Copy it again from console.anthropic.com."), 400
    KEY_FILE.write_text(k, encoding="utf-8")
    return jsonify(ok=True, has_key=True, key=masked(k))


@app.post("/api/settings/test")
def api_settings_test():
    k = get_key()
    if not k:
        return jsonify(ok=False, error="No key saved yet.")
    try:
        import anthropic
    except ImportError:
        return jsonify(ok=False, error="The translation part is not installed. Close the black window and start again.")
    try:
        anthropic.Anthropic(api_key=k).models.list(limit=1)
    except anthropic.AuthenticationError:
        return jsonify(ok=False, error="The key is not correct. Copy it again from console.anthropic.com.")
    except anthropic.APIConnectionError:
        return jsonify(ok=False, error="No internet connection to Anthropic.")
    except anthropic.APIStatusError as e:
        return jsonify(ok=False, error=f"Anthropic answered with code {e.status_code}.")
    return jsonify(ok=True)


# ------------------------------------------------------------------ translate
@app.post("/api/translate")
def api_translate():
    f = request.files.get("file")
    langs = [l for l in request.form.get("langs", "").split(",") if l in LANG_NAMES]
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify(error="Please choose a PDF file."), 400
    if not langs:
        return jsonify(error="Tick at least one language."), 400
    key = get_key()
    if not key and not TEST_PROVIDER:
        return jsonify(error="nokey"), 400
    jid = uuid.uuid4().hex[:10]
    d = JOBS / jid
    d.mkdir(parents=True)
    f.save(d / "source.pdf")
    job = {"id": jid, "name": Path(f.filename).stem, "langs": langs, "created": time.time(),
           "state": "waiting", "step": "Starting...", "error": "",
           "results": {l: {"state": "waiting", "progress": ""} for l in langs}}
    save_job(d, job)
    threading.Thread(target=run_job, args=(d, job, key), daemon=True).start()
    return jsonify(id=jid)


@app.get("/api/job/<jid>")
def api_job(jid):
    return jsonify(load_job(jdir(jid)))


@app.get("/api/jobs")
def api_jobs():
    out = []
    for d in JOBS.iterdir():
        if (d / "job.json").exists():
            try:
                out.append(load_job(d))
            except ValueError:
                pass
    out.sort(key=lambda j: -j["created"])
    return jsonify(out[:30])


@app.delete("/api/job/<jid>")
def api_job_delete(jid):
    shutil.rmtree(jdir(jid), ignore_errors=True)
    return jsonify(ok=True)


@app.get("/api/job/<jid>/<lang>.pdf")
def api_job_pdf(jid, lang):
    d = jdir(jid)
    if lang not in LANG_NAMES or not (d / f"{lang}.pdf").exists():
        abort(404)
    job = load_job(d)
    dl = request.args.get("download") == "1"
    return send_file(d / f"{lang}.pdf", mimetype="application/pdf", as_attachment=dl,
                     download_name=f"{safe_name(job['name'])}_{lang.upper()}.pdf")


@app.get("/api/job/<jid>/<lang>/report")
def api_job_report(jid, lang):
    d = jdir(jid)
    p = d / f"{lang}.report.json"
    if lang not in LANG_NAMES or not p.exists():
        abort(404)
    return jsonify(json.loads(p.read_text(encoding="utf-8")))


# ------------------------------------------------------------------ open in editor
def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ensure_editor():
    if port_open(EDITOR_PORT):
        return True
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--no-browser"], cwd=str(ROOT),
                     creationflags=flags)
    for _ in range(60):
        time.sleep(0.25)
        if port_open(EDITOR_PORT):
            return True
    return False


@app.post("/api/job/<jid>/<lang>/edit")
def api_job_edit(jid, lang):
    d = jdir(jid)
    if lang not in LANG_NAMES or not (d / f"{lang}.pdf").exists():
        abort(404)
    job = load_job(d)
    pid = job["results"][lang].get("editor_id")
    if not pid or not (PROJECTS / pid / "project.json").exists():
        pid = uuid.uuid4().hex[:10]
        p = PROJECTS / pid
        p.mkdir(parents=True)
        shutil.copy(d / f"{lang}.pdf", p / "source.pdf")
        try:
            editor.open_project(p / "source.pdf", p, f"{job['name']} ({LANG_NAMES[lang]})")
        except Exception as e:
            shutil.rmtree(p, ignore_errors=True)
            return jsonify(error=f"The editor could not open this PDF: {e}"), 500
        job = load_job(d)
        job["results"][lang]["editor_id"] = pid
        save_job(d, job)
    if not ensure_editor():
        return jsonify(error="The editor did not start. Double-click Start.bat, then try again."), 500
    return jsonify(url=f"http://127.0.0.1:{EDITOR_PORT}/edit/{pid}")


def mark_stale_jobs():
    """A translation that was running when the window was closed can never finish."""
    for d in JOBS.iterdir():
        try:
            job = load_job(d)
        except (OSError, ValueError):
            continue
        if job["state"] in ("waiting", "running"):
            job["state"], job["error"] = "error", "The window was closed before this finished. Please translate again."
            for L in job["results"].values():
                if L["state"] != "done":
                    L["state"] = "stopped"
            save_job(d, job)


if __name__ == "__main__":
    mark_stale_jobs()
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    print(f"\n  Crochet PDF Translator is running:  http://127.0.0.1:{PORT}"
          "\n  Keep this window open while you work. Close it to stop.\n")
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
