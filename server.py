"""Crochet PDF Studio - online version (one app: Editor + Translator).

Run on a server:   python server.py run --host 127.0.0.1 --port 8080   (Caddy in front for https)
Run on your PC:    double-click Start.bat
Set the password:  python server.py set-password
Free languages:    python server.py install-free-langs

All data (PDFs, settings, API key) is kept in the folder given by CROCHET_DATA
(default: ./data). PDFs are deleted by themselves after "keep_days" days.
"""
import copy
import getpass
import hashlib
import json
import os
import secrets
import shutil
import sys
import threading
import time
import traceback
import uuid
from datetime import timedelta
from pathlib import Path

from flask import (Flask, abort, jsonify, redirect, request, send_file,
                   send_from_directory, session)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from crochet_pdf import core, editor, translate

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("CROCHET_DATA", ROOT / "data")).resolve()
PROJECTS = DATA / "projects"
JOBS = DATA / "translate"
CONF_FILE = DATA / "config.json"
KEY_FILE = DATA / "api_key.txt"
STATIC = ROOT / "static"
FONTS = ROOT / "fonts"
for d in (PROJECTS, JOBS):
    d.mkdir(parents=True, exist_ok=True)

LANG_NAMES = translate.LANGS
# for testing without a key or Argos:  set CROCHET_TRANSLATE_PROVIDER=stub  (or memory:<file>)
TEST_PROVIDER = os.environ.get("CROCHET_TRANSLATE_PROVIDER")
DEFAULT_CONF = {"keep_days": 30, "ai_on": False, "ai_model": "cheap"}

_lock = threading.Lock()
_conf_lock = threading.Lock()
_job_slot = threading.Semaphore(1)   # one translation at a time (the free engine is heavy)


# ------------------------------------------------------------------ config
def load_conf():
    c = dict(DEFAULT_CONF)
    if CONF_FILE.exists():
        try:
            c.update(json.loads(CONF_FILE.read_text(encoding="utf-8")))
        except ValueError:
            pass
    return c


def save_conf(c):
    with _conf_lock:
        tmp = CONF_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(c, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(CONF_FILE)


def secret_key():
    c = load_conf()
    if not c.get("secret_key"):
        c["secret_key"] = secrets.token_hex(32)
        save_conf(c)
    return c["secret_key"]


def pw_version(c):
    """Changes when the password changes, so old logins stop working."""
    return hashlib.sha256((c.get("password_hash") or "").encode()).hexdigest()[:16]


# ------------------------------------------------------------------ app
app = Flask(__name__, static_folder=None)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(
    MAX_CONTENT_LENGTH=300 * 1024 * 1024,
    SECRET_KEY=secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("CROCHET_HTTPS") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

PUBLIC = {"/login", "/favicon.ico", "/static/i18n.js", "/static/studio.css", "/static/favicon.svg",
          "/static/login.html"}
_fails = {}   # ip -> (count, blocked_until)


@app.before_request
def need_login():
    p = request.path
    if p in PUBLIC or p.startswith("/static/ui-fonts/"):
        return None
    c = load_conf()
    if session.get("ok") and session.get("pwv") == pw_version(c) and c.get("password_hash"):
        return None
    if p.startswith("/api/"):
        return jsonify(error="Please log in again.", code="login"), 401
    return redirect("/login")


@app.after_request
def no_sniff(r):
    r.headers.setdefault("X-Content-Type-Options", "nosniff")
    r.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    r.headers.setdefault("Referrer-Policy", "same-origin")
    return r


@app.get("/login")
def login_page():
    return send_from_directory(STATIC, "login.html", max_age=0)


@app.post("/login")
def login():
    ip = request.remote_addr or "?"
    n, until = _fails.get(ip, (0, 0))
    if until > time.time():
        return jsonify(error="Too many wrong tries. Wait 5 minutes.", code="wait"), 429
    c = load_conf()
    pw = (request.get_json(silent=True) or {}).get("password", "")
    if not c.get("password_hash"):
        return jsonify(error="No password set yet on the server.", code="nopass"), 400
    if not check_password_hash(c["password_hash"], pw):
        n += 1
        _fails[ip] = (0, time.time() + 300) if n >= 5 else (n, 0)
        time.sleep(1)
        return jsonify(error="Wrong password.", code="wrong"), 401
    _fails.pop(ip, None)
    session.clear()
    session.permanent = True
    session["ok"], session["pwv"] = True, pw_version(c)
    return jsonify(ok=True)


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect("/login")


# ------------------------------------------------------------------ pages
def page(name):
    return send_from_directory(STATIC, name, max_age=0)


@app.get("/")
def home():
    return page("home.html")


@app.get("/designs")
def designs():
    return page("designs.html")


@app.get("/translate")
def translate_page():
    return page("translate.html")


@app.get("/edit/<pid>")
def edit(pid):
    pdir(pid)
    return page("editor.html")


@app.get("/favicon.ico")
def favicon():
    return send_from_directory(STATIC, "favicon.svg", mimetype="image/svg+xml")


@app.get("/static/<path:f>")
def static_files(f):
    return send_from_directory(STATIC, f, max_age=0)


@app.get("/fonts/<path:f>")
def fonts(f):
    return send_from_directory(FONTS, f, max_age=86400)


# ================================================================== EDITOR
def pdir(pid):
    if not pid.isalnum():
        abort(404)
    d = PROJECTS / pid
    if not (d / "project.json").exists():
        abort(404)
    return d


@app.get("/api/fonts")
def api_fonts():
    return jsonify(editor.font_list())


@app.get("/api/projects")
def api_projects():
    out = []
    for d in PROJECTS.iterdir():
        p = d / "project.json"
        if p.exists():
            try:
                j = core.load(p)
            except ValueError:
                continue
            out.append({"id": j["id"], "name": j["name"], "updated": j.get("updated", 0),
                        "pages": len(j["pages"]), "cover": f"/p/{j['id']}/cover.png"})
    out.sort(key=lambda x: -x["updated"])
    return jsonify(out)


@app.post("/api/open")
def api_open():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify(error="Please choose a PDF file.", code="notpdf"), 400
    pid = uuid.uuid4().hex[:10]
    d = PROJECTS / pid
    d.mkdir(parents=True)
    f.save(d / "source.pdf")
    try:
        editor.open_project(d / "source.pdf", d, Path(f.filename).stem)
    except Exception as e:  # damaged / protected PDF
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error=f"This PDF could not be opened: {e}", code="badpdf"), 400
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
        return jsonify(error="That file is not a picture.", code="notpic"), 400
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
    out = d / "export.pdf"
    try:
        rep = editor.export_pdf(d, proj, out)
    except Exception as e:
        return jsonify(error=f"Export failed: {e}"), 500
    t = int(time.time())
    return jsonify(report=rep, url=f"/api/project/{pid}/download?name={safe_name(proj['name'])}.pdf&t={t}",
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


# ================================================================== SETTINGS
def get_key():
    if KEY_FILE.exists():
        k = KEY_FILE.read_text(encoding="utf-8").strip()
        if k:
            return k
    return os.environ.get("ANTHROPIC_API_KEY", "").strip() or None


def masked(k):
    return f"{k[:7]}...{k[-4:]}" if k and len(k) > 14 else ("set" if k else "")


def free_status():
    """Which free language directions are ready on this server."""
    if TEST_PROVIDER:
        return {"installed": True, "missing": []}
    pairs = [(s, "en") for s in ("fr", "es", "de", "it")] + [("en", t) for t in ("fr", "es", "de", "it")]
    miss = translate.argos_missing(pairs)
    return {"installed": miss is not None, "missing": [f"{a}-{b}" for a, b in (miss or [])]}


@app.get("/api/settings")
def api_settings():
    c, k = load_conf(), get_key()
    return jsonify(ai_on=bool(c["ai_on"]), ai_model=c["ai_model"], has_key=bool(k), key=masked(k),
                   keep_days=c["keep_days"], free=free_status(), test_mode=TEST_PROVIDER or "",
                   langs=LANG_NAMES, source_langs=translate.SOURCE_LANGS,
                   ai_only=sorted(translate.AI_ONLY))


@app.post("/api/settings")
def api_settings_save():
    j = request.get_json(silent=True) or {}
    c = load_conf()
    if "key" in j:
        k = (j.get("key") or "").strip()
        if not k:
            KEY_FILE.unlink(missing_ok=True)
        else:
            if not k.startswith("sk-ant-") or len(k) < 30 or any(ch.isspace() for ch in k):
                return jsonify(error="This does not look like an Anthropic API key.", code="keyshape"), 400
            KEY_FILE.write_text(k, encoding="utf-8")
            os.chmod(KEY_FILE, 0o600)
    if "ai_on" in j:
        c["ai_on"] = bool(j["ai_on"])
    if j.get("ai_model") in translate.AI_MODELS:
        c["ai_model"] = j["ai_model"]
    if "keep_days" in j:
        try:
            c["keep_days"] = max(1, min(365, int(j["keep_days"])))
        except (TypeError, ValueError):
            pass
    if c["ai_on"] and not get_key():
        c["ai_on"] = False
    save_conf(c)
    return api_settings()


@app.post("/api/settings/test")
def api_settings_test():
    k = get_key()
    if not k:
        return jsonify(ok=False, error="No key saved yet.", code="nokey")
    try:
        import anthropic
    except ImportError:
        return jsonify(ok=False, error="The AI part is not installed on the server.", code="ai_missing")
    try:
        anthropic.Anthropic(api_key=k).models.list(limit=1)
    except anthropic.AuthenticationError:
        return jsonify(ok=False, error="The key is not correct.", code="badkey")
    except anthropic.APIConnectionError:
        return jsonify(ok=False, error="No internet connection to Anthropic.", code="network")
    except anthropic.APIStatusError as e:
        return jsonify(ok=False, error=f"Anthropic answered with code {e.status_code}.")
    return jsonify(ok=True)


@app.post("/api/password")
def api_password():
    j = request.get_json(silent=True) or {}
    c = load_conf()
    if not check_password_hash(c.get("password_hash", ""), j.get("old", "")):
        return jsonify(error="The old password is wrong.", code="wrong"), 400
    new = j.get("new", "")
    if len(new) < 8:
        return jsonify(error="The new password must have at least 8 letters.", code="short"), 400
    c["password_hash"] = generate_password_hash(new)
    save_conf(c)
    session["pwv"] = pw_version(c)
    return jsonify(ok=True)


# ================================================================== TRANSLATOR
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


def make_provider(engine, key, model):
    if TEST_PROVIDER:
        return translate.get_provider(TEST_PROVIDER)
    if engine == "ai":
        return translate.get_provider("anthropic", api_key=key, model=translate.AI_MODELS.get(model))
    return translate.get_provider("free")


def run_job(d, job, key):
    with _job_slot:
        _run_job(d, job, key)


def _run_job(d, job, key):
    try:
        job["state"], job["step"] = "running", "reading"
        save_job(d, job)
        base = core.extract(d / "source.pdf")
        base["source"] = str(d / "source.pdf")
        if sum(len(p["segments"]) for p in base["pages"]) == 0:
            raise translate.ProviderError(
                "No text was found in this PDF (maybe the pages are pictures/scans).", "notext")
        prov = make_provider(job["engine"], key, job.get("model"))
        for lang in job["langs"]:
            L = job["results"][lang]
            L["state"] = "running"
            job["step"] = "translating"
            job["step_lang"] = lang
            save_job(d, job)

            def progress(done, total, L=L):
                L["progress"] = f"{done} / {total}"
                save_job(d, job)

            doc = copy.deepcopy(base)
            rep = translate.translate_doc(doc, lang, prov, progress, source=job["source"])
            job["step"] = "making"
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
                     shrunk=rep["layout"]["shrunk"], overflow=rep["layout"]["overflow"])
            save_job(d, job)
        job["state"], job["step"] = "done", "done"
    except translate.ProviderError as e:
        job["state"], job["error"], job["error_code"] = "error", str(e), e.code
    except Exception as e:  # keep the details for us, a short message for the person
        (d / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        job["state"], job["error"], job["error_code"] = "error", f"Something went wrong: {e}", "other"
    for L in job["results"].values():
        if L["state"] in ("waiting", "running"):
            L["state"] = "stopped"
    job["finished"] = time.time()
    save_job(d, job)


@app.post("/api/tr/translate")
def api_translate():
    f = request.files.get("file")
    source = request.form.get("source", "en")
    if source not in translate.SOURCE_LANGS:
        source = "en"
    langs = [l for l in request.form.get("langs", "").split(",") if l in LANG_NAMES and l != source]
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify(error="Please choose a PDF file.", code="notpdf"), 400
    if not langs:
        return jsonify(error="Tick at least one language.", code="nolang"), 400
    c, key = load_conf(), get_key()
    engine = "ai" if (c["ai_on"] and key) else "free"
    if engine == "free" and any(l in translate.AI_ONLY for l in langs) and not TEST_PROVIDER:
        return jsonify(error="Roman Urdu needs AI translation. Turn it on in Settings.", code="need_ai"), 400
    jid = uuid.uuid4().hex[:10]
    d = JOBS / jid
    d.mkdir(parents=True)
    f.save(d / "source.pdf")
    job = {"id": jid, "name": Path(f.filename).stem, "langs": langs, "source": source,
           "engine": engine, "model": c["ai_model"], "created": time.time(),
           "state": "waiting", "step": "waiting", "error": "", "error_code": "",
           "results": {l: {"state": "waiting", "progress": ""} for l in langs}}
    save_job(d, job)
    threading.Thread(target=run_job, args=(d, job, key), daemon=True).start()
    return jsonify(id=jid)


@app.get("/api/tr/job/<jid>")
def api_job(jid):
    return jsonify(load_job(jdir(jid)))


@app.get("/api/tr/jobs")
def api_jobs():
    out = []
    for d in JOBS.iterdir():
        if (d / "job.json").exists():
            try:
                out.append(load_job(d))
            except ValueError:
                pass
    out.sort(key=lambda j: -j["created"])
    return jsonify(out[:50])


@app.delete("/api/tr/job/<jid>")
def api_job_delete(jid):
    shutil.rmtree(jdir(jid), ignore_errors=True)
    return jsonify(ok=True)


@app.get("/api/tr/job/<jid>/<lang>.pdf")
def api_job_pdf(jid, lang):
    d = jdir(jid)
    if lang not in LANG_NAMES or not (d / f"{lang}.pdf").exists():
        abort(404)
    job = load_job(d)
    dl = request.args.get("download") == "1"
    tag = "ROMAN-URDU" if lang == "urr" else lang.upper()
    return send_file(d / f"{lang}.pdf", mimetype="application/pdf", as_attachment=dl,
                     download_name=f"{safe_name(job['name'])}_{tag}.pdf")


@app.get("/api/tr/job/<jid>/<lang>/report")
def api_job_report(jid, lang):
    d = jdir(jid)
    p = d / f"{lang}.report.json"
    if lang not in LANG_NAMES or not p.exists():
        abort(404)
    return jsonify(json.loads(p.read_text(encoding="utf-8")))


@app.post("/api/tr/job/<jid>/<lang>/edit")
def api_job_edit(jid, lang):
    """Open a translated PDF in the editor (same app, new tab)."""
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
            return jsonify(error=f"The editor could not open this PDF: {e}", code="badpdf"), 500
        job = load_job(d)
        job["results"][lang]["editor_id"] = pid
        save_job(d, job)
    return jsonify(url=f"/edit/{pid}")


# ================================================================== CLEAN-UP
def mark_stale_jobs():
    """A translation that was running when the server stopped can never finish."""
    for d in JOBS.iterdir():
        try:
            job = load_job(d)
        except (OSError, ValueError):
            continue
        if job["state"] in ("waiting", "running"):
            job["state"], job["error"], job["error_code"] = "error", "The server restarted. Please translate again.", "restart"
            for L in job["results"].values():
                if L["state"] != "done":
                    L["state"] = "stopped"
            save_job(d, job)


def cleanup_once(now=None):
    """Delete designs and translations older than keep_days. Returns how many."""
    now = now or time.time()
    limit = now - load_conf()["keep_days"] * 86400
    gone = 0
    for d in list(PROJECTS.iterdir()) + list(JOBS.iterdir()):
        if not d.is_dir():
            continue
        f = d / "project.json" if d.parent == PROJECTS else d / "job.json"
        try:
            if f.exists():
                j = json.loads(f.read_text(encoding="utf-8"))
                t = j.get("updated") or j.get("finished") or j.get("created") or f.stat().st_mtime
                if j.get("state") in ("waiting", "running"):
                    continue
            else:   # half-made folder (upload broke off)
                t = d.stat().st_mtime + (load_conf()["keep_days"] - 1) * 86400
        except (OSError, ValueError):
            t = d.stat().st_mtime
        if t < limit:
            shutil.rmtree(d, ignore_errors=True)
            gone += 1
    return gone


def cleanup_loop():
    while True:
        try:
            n = cleanup_once()
            if n:
                print(f"  clean-up: deleted {n} old item(s)", flush=True)
        except Exception:
            traceback.print_exc()
        time.sleep(6 * 3600)


# ================================================================== CLI
def set_password():
    p1 = os.environ.get("CROCHET_NEW_PASSWORD") or getpass.getpass("New password (at least 8 letters): ")
    p2 = os.environ.get("CROCHET_NEW_PASSWORD") or getpass.getpass("Type it again: ")
    if p1 != p2:
        sys.exit("The two passwords are not the same. Nothing changed.")
    if len(p1) < 8:
        sys.exit("Too short. Use at least 8 letters/numbers.")
    c = load_conf()
    c["password_hash"] = generate_password_hash(p1)
    save_conf(c)
    print("Password saved.")


def install_free_langs():
    import argostranslate.package as pk
    want = {(a, "en") for a in ("fr", "es", "de", "it")} | {("en", b) for b in ("fr", "es", "de", "it")}
    print("Downloading the free language packs (about 1 GB, a few minutes)...")
    pk.update_package_index()
    for p in pk.get_available_packages():
        if (p.from_code, p.to_code) in want:
            print(f"  {p.from_code} -> {p.to_code}", flush=True)
            pk.install_from_path(p.download())
    miss = translate.argos_missing(sorted(want))
    print("Missing:", miss) if miss else print("All free languages are ready.")
    if not miss:   # warm up once so the first real translation is not slow
        import argostranslate.translate as at
        print("  test:", at.translate("Stuff the head firmly.", "en", "fr"))


def main():
    args = sys.argv[1:] or ["run"]
    cmd = args[0]
    if cmd == "set-password":
        return set_password()
    if cmd == "install-free-langs":
        return install_free_langs()
    if cmd == "has-password":
        sys.exit(0 if load_conf().get("password_hash") else 1)
    if cmd == "cleanup":
        print("deleted", cleanup_once())
        return
    if cmd != "run":
        sys.exit(__doc__)
    host = args[args.index("--host") + 1] if "--host" in args else "127.0.0.1"
    port = int(args[args.index("--port") + 1]) if "--port" in args else 8080
    if not load_conf().get("password_hash"):
        sys.exit("No password yet. Run:  python server.py set-password")
    mark_stale_jobs()
    threading.Thread(target=cleanup_loop, daemon=True).start()
    from waitress import serve
    print(f"\n  Crochet PDF Studio is running on http://{host}:{port}\n", flush=True)
    serve(app, host=host, port=port, threads=8, max_request_body_size=300 * 1024 * 1024,
          channel_timeout=600)


if __name__ == "__main__":
    main()
