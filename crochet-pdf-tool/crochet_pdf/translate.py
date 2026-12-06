"""Translate a segments file into fr / es / de / it.

Three layers, tried in this order for every segment:
1. RuleEngine  - pure crochet notation lines ("Row 2: (SC, INC) 3 times (9)")
                 are translated deterministically from glossary.json, so the
                 abbreviations are always the same.
2. a Provider  - for normal sentences:
     * AnthropicProvider  needs ANTHROPIC_API_KEY (real AI translation)
     * MemoryProvider     a JSON "translation memory" file (human / previously
                          approved translations, e.g. translations/*.json)
     * StubProvider       NO translation. Marks the text "[FR?] original" so it
                          is impossible to mistake for a real translation.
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
LANGS = {"fr": "French", "es": "Spanish", "de": "German", "it": "Italian"}

TAG_RE = re.compile(r"(<[^>]+>)")
ZW_RE = re.compile("[​﻿]")


def _abbr(key, lang):
    return GLOSSARY["terms"][key][lang]


# --------------------------------------------------------------- rule engine
class RuleEngine:
    """Translates text made ONLY of crochet notation. Returns None if any
    real word is left (then a provider must handle it)."""

    ABBR = ["DC-INC", "HDC", "SLST", "DC", "SC", "INC", "DEC", "FLO", "BLO", "MR", "CH"]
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
                out.append(f"{GLOSSARY['words']['in'][lang]} {GLOSSARY['words']['an'][lang]} {_abbr('MR', lang)}")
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

    def translate(self, items, lang):
        return {k: f"[{lang.upper()}?] {v}" for k, v in items.items()}


class MemoryProvider:
    """Looks translations up in a JSON file {lang: {source_html: target_html}}."""

    def __init__(self, path):
        self.path = Path(path)
        self.mem = json.loads(self.path.read_text(encoding="utf-8"))
        self.name = f"memory:{self.path.name} ({self.mem.get('_by', 'unknown')})"

    def translate(self, items, lang):
        table = self.mem.get(lang, {})
        return {k: table[v] for k, v in items.items() if v in table}


class ProviderError(Exception):
    """A problem the person can fix (no key, wrong key, no credit, no internet)."""


class AnthropicProvider:
    name = "anthropic"
    CHUNK = 40   # segments per request, so long patterns never hit output limits

    def __init__(self, model="claude-opus-5-5", api_key=None):
        try:
            import anthropic  # pip install anthropic
        except ImportError:
            raise ProviderError("The translation part is not installed yet. Close the black window "
                                "and double-click Start Translator again.")
        self.anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.model = model

    def _ask(self, items, lang):
        terms = "\n".join(f"{k} ({v['_en']}) -> {v[lang]}" for k, v in GLOSSARY["terms"].items())
        prompt = (
            f"Translate these amigurumi crochet pattern segments from English (US terms) to {LANGS[lang]}.\n"
            f"Rules: keep every number exactly; keep HTML tags like <span ...> and <b> exactly and around the "
            f"matching words; use ONLY these abbreviations:\n{terms}\n"
            f"Keep brand names, shop names, web addresses and @handles unchanged. "
            f"Write the way a native {LANGS[lang]} crochet designer writes patterns. "
            f"Return only a JSON object id -> translation, nothing else.\n\n"
            + json.dumps(items, ensure_ascii=False, indent=0))
        a = self.anthropic
        try:
            with self.client.beta.messages.stream(
                    model=self.model, max_tokens=64000,
                    output_config={"effort": "low"},
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                    messages=[{"role": "user", "content": prompt}]) as stream:
                msg = stream.get_final_message()
        except a.AuthenticationError:
            raise ProviderError("The API key is not correct. Open Settings and paste the key again.")
        except a.PermissionDeniedError:
            raise ProviderError("This API key is not allowed to translate. Check the key in your Anthropic account.")
        except a.RateLimitError:
            raise ProviderError("Anthropic says: too many requests right now. Wait one minute and press Translate again.")
        except a.BadRequestError as e:
            if "credit" in str(e).lower() or "billing" in str(e).lower():
                raise ProviderError("Your Anthropic account has no credit left. Add credit at "
                                    "console.anthropic.com (Billing), then press Translate again.")
            raise ProviderError(f"Anthropic did not accept the request: {e}")
        except a.APIConnectionError:
            raise ProviderError("No internet connection to Anthropic. Check your internet and try again.")
        except a.APIStatusError as e:
            raise ProviderError(f"Anthropic had a problem (code {e.status_code}). Try again in a few minutes.")
        if msg.stop_reason == "refusal":
            return {}
        txt = "".join(b.text for b in msg.content if b.type == "text")
        try:
            return json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
        except ValueError:
            return {}

    def translate(self, items, lang, progress=None):
        keys, out = list(items), {}
        for i in range(0, len(keys), self.CHUNK):
            part = {k: items[k] for k in keys[i:i + self.CHUNK]}
            got = self._ask(part, lang)
            missing = {k: v for k, v in part.items() if k not in got}
            if missing and len(missing) < len(part):   # one retry for the ones it skipped
                got.update(self._ask(missing, lang))
            out.update({k: v for k, v in got.items() if k in part and isinstance(v, str)})
            if progress:
                progress(min(i + self.CHUNK, len(keys)), len(keys))
        return out


def get_provider(spec: str | None, api_key: str | None = None):
    if spec and spec.startswith("memory:"):
        return MemoryProvider(spec.split(":", 1)[1])
    if spec == "stub":
        return StubProvider()
    if spec == "anthropic" or api_key or (spec is None and os.environ.get("ANTHROPIC_API_KEY")):
        return AnthropicProvider(api_key=api_key)
    return StubProvider()


# ----------------------------------------------------------------- QA
LEFTOVER = re.compile(r"\b(SC|INC|DEC|HDC|SLST|FLO|BLO|Row|times)\b")


def qa(src_html, dst_html):
    issues = []
    strip = lambda h: htmlmod.unescape(TAG_RE.sub("", h))
    sn, dn = Counter(re.findall(r"\d+", strip(src_html))), Counter(re.findall(r"\d+", strip(dst_html)))
    if sn != dn:
        issues.append(f"numbers differ: {dict(sn - dn) or ''} missing, {dict(dn - sn) or ''} extra")
    if len(TAG_RE.findall(src_html)) != len(TAG_RE.findall(dst_html)):
        issues.append("colour/bold tags changed")
    left = LEFTOVER.findall(strip(dst_html))
    if left:
        issues.append(f"English abbreviation left: {sorted(set(left))}")
    return issues


# ----------------------------------------------------------------- driver
def translate_doc(seg_doc, lang, provider, progress=None):
    rules = RuleEngine()
    report = {"lang": lang, "provider": provider.name, "rule": 0, "provider_done": 0,
              "untranslated": 0, "issues": []}
    pending = {}
    for p in seg_doc["pages"]:
        for s in p["segments"]:
            src = ZW_RE.sub("", s["html"])
            r = rules.translate_html(src, lang)
            if r is not None:
                s["new_html"], s["tr_by"] = r, "rules"
                report["rule"] += 1
            else:
                pending[s["id"]] = src
    if not pending:
        got = {}
    elif progress and isinstance(provider, AnthropicProvider):
        got = provider.translate(pending, lang, progress)
    else:
        got = provider.translate(pending, lang)
    for p in seg_doc["pages"]:
        for s in p["segments"]:
            if s["id"] in pending:
                if s["id"] in got:
                    s["new_html"], s["tr_by"] = got[s["id"]], provider.name
                    report["provider_done"] += 1
                else:
                    s["new_html"], s["tr_by"] = f"[{lang.upper()}?] {s['html']}", "MISSING"
                    report["untranslated"] += 1
                    report["issues"].append(f"{s['id']}: NOT TRANSLATED (left in English) | {s['text'][:50]}")
            for i in qa(s["html"], s["new_html"]):
                report["issues"].append(f"{s['id']}: {i}  | {s['text'][:50]}")
    return report
