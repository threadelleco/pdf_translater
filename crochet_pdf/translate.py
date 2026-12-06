"""Translate a segments file between English, French, Spanish, German, Italian
and Roman Urdu.

Three layers, tried in this order for every segment:
1. RuleEngine  - pure crochet notation lines ("Row 2: (SC, INC) 3 times (9)")
                 are translated deterministically from glossary.json, so the
                 abbreviations are always the same (only when the pattern is
                 written in English).
2. a Provider  - for normal sentences:
     * ArgosProvider      FREE, runs on the server itself (Argos Translate).
                          English <-> French / Spanish / German / Italian.
                          No Roman Urdu.
     * AnthropicProvider  AI translation with the person's own Anthropic key.
                          Better quality, and the only one that can do Roman Urdu.
     * MemoryProvider     a JSON "translation memory" file
     * StubProvider       NO translation. Marks the text "[FR?] original".
3. QA checks   - numbers, colour tags and leftover English abbreviations are
                 checked on every result; problems go to the report.
"""
from __future__ import annotations

import html as htmlmod
import json
import os
import re
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
GLOSSARY = json.loads((HERE / "glossary.json").read_text(encoding="utf-8"))

# every language a PDF can be translated INTO
LANGS = {"en": "English", "fr": "French", "es": "Spanish", "de": "German",
         "it": "Italian", "urr": "Roman Urdu"}
# languages a pattern can be written in (the "from" language)
SOURCE_LANGS = ["en", "fr", "es", "de", "it"]
# what the free engine can do
FREE_LANGS = {"en", "fr", "es", "de", "it"}
AI_ONLY = {"urr"}

AI_MODELS = {"cheap": "claude-haiku-5-5", "best": "claude-opus-5-5"}

TAG_RE = re.compile(r"(<[^>]+>)")
ZW_RE = re.compile("[​﻿]")


def _abbr(key, lang):
    return GLOSSARY["terms"][key][lang]


class ProviderError(Exception):
    """A problem the person can fix (no key, wrong key, no credit, no internet).
    `code` lets the web page show the message in the person's own language."""

    def __init__(self, msg, code="other"):
        super().__init__(msg)
        self.code = code


# --------------------------------------------------------------- rule engine
class RuleEngine:
    """Translates text made ONLY of English crochet notation. Returns None if
    any real word is left (then a provider must handle it)."""

    TOKEN = re.compile(
        r"(?P<row>Row\s*\d+(?:\s*-\s*\d+)?\s*:)"
        r"|(?P<rref>\bR\d+(?:-\d+)?\b)"
        r"|(?P<abbr>(?:\d+\s*)?(?:DC-INC|HDC|SLST|DC|SC|INC|DEC|FLO|BLO|MR|CH)\b)"
        r"|(?P<inmr>in\s+(?:an\s+)?MR)\b"
        r"|(?P<word>times|in|turn|to the end)\b"
        r"|(?P<num>\d+)"
        r"|(?P<punct>[\s(),:.*-]+)",
        re.I)

    def translate_text(self, text, lang):
        out, pos = [], 0
        text = ZW_RE.sub("", text)
        for m in self.TOKEN.finditer(text):
            if m.start() != pos:
                return None          # something we don't understand
            pos = m.end()
            kind, tok = m.lastgroup, m.group()
            if kind == "row":
                nums = re.findall(r"\d+", tok)
                out.append(f"{_abbr('ROW', lang)} {'-'.join(nums)}{' :' if lang == 'fr' else ':'}")
            elif kind == "rref":
                out.append(_abbr("ROW", lang) + tok[1:])
            elif kind == "abbr":
                mm = re.match(r"(\d+)?\s*(.+)", tok)
                n, a = mm.group(1), mm.group(2).upper()
                ab = _abbr(a, lang)
                out.append(f"{n} {ab}" if n else ab)
            elif kind == "inmr":
                if lang == "urr":
                    out.append(f"{_abbr('MR', lang)} {GLOSSARY['words']['in'][lang]}")
                else:
                    an = GLOSSARY["words"]["an"][lang]
                    out.append(" ".join(x for x in (GLOSSARY["words"]["in"][lang], an, _abbr("MR", lang)) if x))
            elif kind == "word":
                out.append(GLOSSARY["words"][tok.lower()][lang])
            else:
                out.append(tok)
        if pos != len(text):
            return None
        return "".join(out)

    def translate_html(self, h, lang):
        parts = TAG_RE.split(h)
        res = []
        for p in parts:
            if not p or TAG_RE.fullmatch(p):
                res.append(p)
                continue
            t = self.translate_text(htmlmod.unescape(p), lang)
            if t is None:
                return None
            res.append(htmlmod.escape(t, quote=False))
        return "".join(res)


# ----------------------------------------------------------------- providers
class StubProvider:
    name = "stub (NOT translated)"

    def translate(self, items, lang, source="en", progress=None):
        return {k: f"[{lang.upper()}?] {v}" for k, v in items.items()}


class MemoryProvider:
    """Looks translations up in a JSON file {lang: {source_html: target_html}}."""

    def __init__(self, path):
        self.path = Path(path)
        self.mem = json.loads(self.path.read_text(encoding="utf-8"))
        self.name = f"memory:{self.path.name} ({self.mem.get('_by', 'unknown')})"

    def translate(self, items, lang, source="en", progress=None):
        table = self.mem.get(lang, {})
        return {k: table[v] for k, v in items.items() if v in table}


# ---- free engine ------------------------------------------------------------
ABBR_WORD = re.compile(r"\b(\d+\s*)?(DC-INC|HDC|SLST|DC|SC|INC|DEC|FLO|BLO|MR|CH)\b")
ROW_WORD = re.compile(r"\bRow\s*(\d+(?:\s*-\s*\d+)?)\s*:")
HAS_LETTER = re.compile(r"[^\W\d_]")


def argos_missing(pairs):
    """Which (from, to) language pairs are not installed for the free engine.
    Returns None when Argos itself is not installed."""
    try:
        import argostranslate.translate as at
    except (ImportError, OSError):  # OSError: engine DLL blocked (e.g. Windows App Control)
        return None
    langs = {l.code: l for l in at.get_installed_languages()}
    miss = []
    for a, b in pairs:
        la, lb = langs.get(a), langs.get(b)
        if not la or not lb or la.get_translation(lb) is None:
            miss.append((a, b))
    return miss


class ArgosProvider:
    """Free offline translation. Works on the text runs between colour/bold
    tags, so formatting stays where it was. Crochet abbreviations are swapped
    for the right ones of the target language before translating."""

    name = "free (Argos)"

    def __init__(self):
        try:
            import argostranslate.translate as at
        except (ImportError, OSError):
            raise ProviderError("The free translation engine is not installed on the server.",
                                "free_missing")
        self.at = at
        self.cache = {}

    def _tr(self, text, source, lang):
        key = (text, source, lang)
        if key not in self.cache:
            self.cache[key] = self.at.translate(text, source, lang)
        return self.cache[key]

    def _run(self, text, source, lang):
        if not HAS_LETTER.search(text):
            return text
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        core = text.strip()
        if source == "en":
            core = ROW_WORD.sub(lambda m: f"{_abbr('ROW', lang)} {m.group(1)}:", core)
            core = ABBR_WORD.sub(lambda m: (m.group(1) or "") + _abbr(m.group(2), lang), core)
        out = self._tr(core, source, lang)
        return lead + out + trail

    def translate(self, items, lang, source="en", progress=None):
        if lang not in FREE_LANGS or source not in FREE_LANGS:
            raise ProviderError("The free engine can not translate into this language. "
                                "Turn on AI translation in Settings.", "free_lang")
        miss = argos_missing([(source, lang)] if "en" in (source, lang)
                             else [(source, "en"), ("en", lang)])
        if miss is None:
            raise ProviderError("The free translation engine is not installed on the server.",
                                "free_missing")
        if miss:
            raise ProviderError("The free language packs are not installed: "
                                + ", ".join(f"{a}->{b}" for a, b in miss), "free_missing")
        out, keys = {}, list(items)
        for n, k in enumerate(keys, 1):
            parts = TAG_RE.split(items[k])
            res = []
            for p in parts:
                if not p or TAG_RE.fullmatch(p):
                    res.append(p)
                else:
                    t = self._run(htmlmod.unescape(p), source, lang)
                    res.append(htmlmod.escape(t, quote=False))
            out[k] = "".join(res)
            if progress and (n % 5 == 0 or n == len(keys)):
                progress(n, len(keys))
        return out


# ---- AI engine --------------------------------------------------------------
def _lang_desc(code):
    if code == "urr":
        return ("Roman Urdu (Urdu written in English/Latin letters, the casual way Pakistani "
                "crocheters write on WhatsApp and Instagram, e.g. 'Har row ke aakhir mein ...')")
    return LANGS[code]


class AnthropicProvider:
    name = "AI (Claude)"
    CHUNK = 40   # segments per request, so long patterns never hit output limits

    def __init__(self, model="claude-haiku-5-5", api_key=None):
        try:
            import anthropic  # pip install anthropic
        except ImportError:
            raise ProviderError("The AI translation part is not installed on the server.", "ai_missing")
        self.anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.model = model
        self.name = f"AI ({model})"

    def _ask(self, items, lang, source):
        terms = "\n".join(f"{v[source]} ({v['_en']}) -> {v[lang]}" for v in GLOSSARY["terms"].values())
        prompt = (
            f"Translate these amigurumi crochet pattern segments from {_lang_desc(source)} "
            f"to {_lang_desc(lang)}.\n"
            f"Rules: keep every number exactly; keep HTML tags like <span ...> and <b> exactly and around the "
            f"matching words; use ONLY these abbreviations:\n{terms}\n"
            f"Keep brand names, shop names, web addresses and @handles unchanged. "
            f"Write the way a native crochet designer writes patterns in that language. "
            f"Return only a JSON object id -> translation, nothing else.\n\n"
            + json.dumps(items, ensure_ascii=False, indent=0))
        a = self.anthropic
        try:
            if self.model.startswith("claude-haiku"):
                # Haiku has no server-side fallback
                with self.client.messages.stream(
                        model=self.model, max_tokens=64000,
                        output_config={"effort": "low"},
                        messages=[{"role": "user", "content": prompt}]) as stream:
                    msg = stream.get_final_message()
            else:
                with self.client.beta.messages.stream(
                        model=self.model, max_tokens=64000,
                        output_config={"effort": "low"},
                        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                        messages=[{"role": "user", "content": prompt}]) as stream:
                    msg = stream.get_final_message()
        except a.AuthenticationError:
            raise ProviderError("The API key is not correct. Open Settings and paste the key again.", "badkey")
        except a.PermissionDeniedError:
            raise ProviderError("This API key is not allowed to translate. Check the key in your Anthropic account.",
                                "badkey")
        except a.RateLimitError:
            raise ProviderError("Anthropic says: too many requests right now. Wait one minute and try again.",
                                "ratelimit")
        except a.BadRequestError as e:
            if "credit" in str(e).lower() or "billing" in str(e).lower():
                raise ProviderError("Your Anthropic account has no credit left. Add credit at "
                                    "console.anthropic.com (Billing), then try again.", "nocredit")
            raise ProviderError(f"Anthropic did not accept the request: {e}")
        except a.APIConnectionError:
            raise ProviderError("No internet connection to Anthropic. Try again.", "network")
        except a.APIStatusError as e:
            raise ProviderError(f"Anthropic had a problem (code {e.status_code}). Try again in a few minutes.")
        if msg.stop_reason == "refusal":
            return {}
        txt = "".join(b.text for b in msg.content if b.type == "text")
        try:
            return json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
        except ValueError:
            return {}

    def translate(self, items, lang, source="en", progress=None):
        keys, out = list(items), {}
        for i in range(0, len(keys), self.CHUNK):
            part = {k: items[k] for k in keys[i:i + self.CHUNK]}
            got = self._ask(part, lang, source)
            missing = {k: v for k, v in part.items() if k not in got}
            if missing and len(missing) < len(part):   # one retry for the ones it skipped
                got.update(self._ask(missing, lang, source))
            out.update({k: v for k, v in got.items() if k in part and isinstance(v, str)})
            if progress:
                progress(min(i + self.CHUNK, len(keys)), len(keys))
        return out


def get_provider(spec: str | None, api_key: str | None = None, model: str | None = None):
    if spec and spec.startswith("memory:"):
        return MemoryProvider(spec.split(":", 1)[1])
    if spec == "stub":
        return StubProvider()
    if spec == "free":
        return ArgosProvider()
    if spec == "anthropic" or api_key or (spec is None and os.environ.get("ANTHROPIC_API_KEY")):
        return AnthropicProvider(model=model or AI_MODELS["cheap"], api_key=api_key)
    return StubProvider()


# ----------------------------------------------------------------- QA
LEFTOVER = re.compile(r"\b(SC|INC|DEC|HDC|SLST|FLO|BLO|Row|times)\b")


def qa(src_html, dst_html, lang="fr", source="en"):
    issues = []
    strip = lambda h: htmlmod.unescape(TAG_RE.sub("", h))
    sn, dn = Counter(re.findall(r"\d+", strip(src_html))), Counter(re.findall(r"\d+", strip(dst_html)))
    if sn != dn:
        issues.append(f"numbers differ: {dict(sn - dn) or ''} missing, {dict(dn - sn) or ''} extra")
    if len(TAG_RE.findall(src_html)) != len(TAG_RE.findall(dst_html)):
        issues.append("colour/bold tags changed")
    if source == "en" and lang not in ("en", "urr"):
        left = LEFTOVER.findall(strip(dst_html))
        if left:
            issues.append(f"English abbreviation left: {sorted(set(left))}")
    return issues


# ----------------------------------------------------------------- driver
def translate_doc(seg_doc, lang, provider, progress=None, source="en"):
    rules = RuleEngine()
    report = {"lang": lang, "source": source, "provider": provider.name, "rule": 0,
              "provider_done": 0, "untranslated": 0, "issues": []}
    pending = {}
    for p in seg_doc["pages"]:
        for s in p["segments"]:
            src = ZW_RE.sub("", s["html"])
            r = rules.translate_html(src, lang) if source == "en" else None
            if r is not None:
                s["new_html"], s["tr_by"] = r, "rules"
                report["rule"] += 1
            else:
                pending[s["id"]] = src
    got = provider.translate(pending, lang, source, progress) if pending else {}
    for p in seg_doc["pages"]:
        for s in p["segments"]:
            if s["id"] in pending:
                if s["id"] in got:
                    s["new_html"], s["tr_by"] = got[s["id"]], provider.name
                    report["provider_done"] += 1
                else:
                    s["new_html"], s["tr_by"] = f"[{lang.upper()}?] {s['html']}", "MISSING"
                    report["untranslated"] += 1
                    report["issues"].append(f"{s['id']}: NOT TRANSLATED | {s['text'][:50]}")
            for i in qa(s["html"], s["new_html"], lang, source):
                report["issues"].append(f"{s['id']}: {i}  | {s['text'][:50]}")
    return report
