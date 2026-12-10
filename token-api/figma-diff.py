#!/usr/bin/env python3
"""Compare token values between code (resolved/) and Figma (figma-variables-dump.json).

Usage: python3 token-api/figma-diff.py

Pure local computation, no network. Writes token-api/figma-diff.json, the data
behind the site's "Figma vs code" page. Rows are paired by figma-token-map.json's
matchedPath, the same name match as the In Figma column; unlike that column, this
follows both sides' alias chains, because it asks whether the values agree. A
CSS box-shadow with no same-named variable is compared through Figma's
<name>/shadow-M/{x,y,blur,spread,color} part variables, code layer M against
shadow-M.

Each component is compared in its own realm (component-realms.json): code's
light and dark values there against Figma's Theme Light and Dark, with Surface
Brand for dimensions. Chrome rem values are not compared, since the only px base
for chrome comes from Figma itself. Anything no rule covers is "not comparable"
with a reason, never "same". The rules are listed in RULES and on the page.

Differing rows are grouped by cause: the deepest node of the code chain whose own
Figma match is on the row's Figma chain and resolves differently. When that node
matches Figma in-content and differs only in chrome, the group is labelled as a
chrome/in-content split: code gives the node two values and Figma has one. Otherwise the row is its own cause.
figma-diff-exceptions.json marks a cause as intentional, keyed by both values as
shown in figma-diff.json, so it lapses when either changes; one that matches
nothing fails the run.

Exits 1 on a stale exception, or if a Figma id or file-key-shaped string reaches
the dump, figma-diff.json or the exceptions file (or a 40-hex variable key reaches
the dump, which unlike the other two never holds a git SHA).
"""
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DUMP = HERE / "figma-variables-dump.json"
MAP = HERE / "figma-token-map.json"
REALMS = HERE / "component-realms.json"
EXCEPTIONS = HERE / "figma-diff-exceptions.json"
OUT = HERE / "figma-diff.json"
REM_PX = 15
TOLERANCE_PX = 0.05
SCHEMES = {"light": "Light", "dark": "Dark"}
WEIGHTS = {"normal": 400, "regular": 400, "medium": 500, "semibold": 600, "bold": 700}
ID_RE = re.compile(r"Variable(?:ID|CollectionId):")
HEX40_RE = re.compile(r"\b[0-9a-f]{40}\b")
TOKEN_RE = re.compile(r"\b[0-9A-Za-z]{22,128}\b")
MISSING_EXCLUDED = (
    ("hidden", lambda v: v["hidden"]),
    ("brand/ and platform/ helpers", lambda v: v["name"].startswith(("brand/", "platform/"))),
    ("system/ helpers", lambda v: v["name"].startswith("system/")),
    ("HCM Theme", lambda v: v["collection"] == "HCM Theme"),
    ("Tab Group Theme", lambda v: v["collection"] == "Tab Group Theme"),
    ("remote copies", lambda v: v["remote"]),
)
# Words that name a part of a thing rather than a variant of it: a name that adds one is a different property.
PART_WORDS = {"text", "icon", "label", "border", "background", "outline", "shadow", "fill", "stroke", "color",
              "width", "height", "radius", "size", "padding", "margin", "gap", "offset", "opacity", "font", "weight"}
# Couldn't-compare reasons, bucketed so the page can group them; the full reason stays on each row.
REASON_GROUPS = (
    ("code value is inherit", "Code value is inherit"),
    ("code value refers to", "Code value refers to a token that doesn't resolve"),
    ("Figma value is not a plain colour", "Figma value isn't a plain colour"),
    ("Figma value is not a number", "Figma value isn't a number"),
    ("oklch() colour", "Code value is an oklch() colour outside sRGB or in relative syntax"),
    ("is not a plain colour", "Code value is color-mix(), currentColor or a system colour"),
    ("is not a plain number", "Code value is calc() or another expression"),
    ("is an expression", "Code value is calc() or another expression"),
    ("not a plain box-shadow", "Code shadow isn't plain layers"),
    ("defined twice", "Defined twice in Figma with different values"),
    ("chrome rem", "Chrome size in rem"),
    ("different word order", "Name matches in a different word order"),
    ("values are not compared", "Figma value is text"),
    ("does not resolve", "Figma alias does not resolve in this file"),
    ("does not set it", "Code does not set it in this realm"),
    ("not in the dump", "Matched Figma variable not in the dump"),
)

RULES = [
    "Each component is compared in its own realm: chrome for those in component-realms.json, in-content for the rest. A property both use is compared in-content.",
    "Colours: code light and dark against Figma's Light and Dark. Figma has one value for chrome and in-content; a chrome row that differs only because code splits them is labelled so.",
    "Colours compare as 8-bit RGBA from hex, rgb(), rgba(), oklch() and transparent. Two fully transparent colours are equal.",
    f"Sizes: in-content rem at {REM_PX}px against Figma's Brand mode, within {TOLERANCE_PX}px. Chrome rem isn't compared: its base follows the OS font.",
    "Opacity: Figma's value is read as a percentage (50 is 0.5).",
    "Font weights: Figma's keywords compare as numbers (semibold is 600).",
    "Shadows: code's box-shadow layer M against Figma's <name>/shadow-M/x, y, blur, spread and color variables, in light and dark.",
    "Figma's Operating System modes use each collection's default.",
    "Anything else is listed under Couldn't compare, with the reason.",
]


def css_var(path):
    segs = path.split(".")
    first = segs[0][4:] if segs[0].startswith("moz-") else segs[0]
    rest = [s for s in segs[1:] if s != "@base"]
    return "--" + first + ("-" + "-".join(rest) if rest else "")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Figma:
    def __init__(self, dump):
        self.cols = {(c["name"], c["remote"]): c for c in dump["collections"]}
        self.by_key = {(v["name"], v["collection"], v["remote"]): v for v in dump["variables"]}
        self.by_name = defaultdict(list)
        for v in dump["variables"]:
            self.by_name[v["name"]].append(v)

    def candidates(self, name):
        found = self.by_name.get(name, [])
        return [v for v in found if not v["remote"]] or [v for v in found if v["remote"]]

    def resolve(self, var, theme):
        """(value, chain) under Theme=theme and Surface=Brand; value None if unresolvable."""
        chain = [var["name"]]
        for _ in range(20):
            col = self.cols[(var["collection"], var["remote"])]
            mode = {"Theme": theme, "Surface": "Brand"}.get(var["collection"])
            raw = var["values"].get(mode if mode in col["modes"] else col["defaultMode"])
            raw, opacity = (raw["color"], raw.get("opacity")) if isinstance(raw, dict) and "color" in raw else (raw, None)
            if isinstance(raw, dict) and "alias" in raw:
                target = raw["alias"] and self.by_key.get((raw["alias"], raw["collection"], raw["remote"]))
                if not target:
                    return None, chain + ["(alias to a variable not in this file)"]
                if opacity is not None:
                    value, rest = self.resolve(target, theme)
                    return (with_opacity(value, opacity), chain + rest)
                var = target
                chain.append(var["name"])
                continue
            return (with_opacity(raw, opacity) if opacity is not None else raw), chain
        return None, chain + ["(alias loop)"]


def with_opacity(colour, opacity):
    if not isinstance(colour, dict) or opacity is None:
        return colour
    return {**colour, "a": colour.get("a", 1) * opacity / 100}


def figma_rgba(c):
    if not isinstance(c, dict) or not {"r", "g", "b"} <= set(c):
        return None
    return tuple(round(c[k] * 255) for k in "rgb") + (round(c.get("a", 1) * 255),)


def code_rgba(s):
    s = str(s).strip().lower()
    if s == "transparent":
        return (0, 0, 0, 0)
    m = re.fullmatch(r"#([0-9a-f]{3,8})", s)
    if m and len(m[1]) in (3, 4, 6, 8):
        h = m[1] if len(m[1]) > 4 else "".join(ch * 2 for ch in m[1])
        h = h + "ff" if len(h) == 6 else h
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4, 6))
    m = re.fullmatch(r"oklch\(\s*([\d.]+|none)(%?)\s+([\d.]+|none)(%?)\s+([\d.]+|none)(?:deg)?\s*(?:/\s*([\d.]+)(%?))?\s*\)", s)
    if m:
        num = lambda v: 0.0 if v == "none" else float(v)
        return oklch_rgba(num(m[1]) / (100 if m[2] else 1), num(m[3]) * (0.004 if m[4] else 1), num(m[5]),
                          float(m[6]) / (100 if m[7] else 1) if m[6] else 1)
    m = re.fullmatch(r"rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)", s)
    if m:
        a = m[4] or "1"
        a = float(a[:-1]) / 100 if a.endswith("%") else float(a)
        return tuple(round(float(m[i])) for i in (1, 2, 3)) + (round(a * 255),)
    return None


def oklch_rgba(L, C, H, alpha):
    """CSS Color 4's OKLCH to 8-bit sRGB; None when out of the sRGB gamut, since browsers would map it."""
    a, b = C * math.cos(math.radians(H)), C * math.sin(math.radians(H))
    l_, m_, s_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3, (L - 0.1055613458 * a - 0.0638541728 * b) ** 3, (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    lin = (4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
           -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
           -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_)
    if any(v < -1e-4 or v > 1 + 1e-4 for v in lin):
        return None
    enc = [12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055 for v in (min(max(v, 0), 1) for v in lin)]
    return tuple(round(v * 255) for v in enc) + (round(alpha * 255),)


def hex_of(rgba):
    return "#" + "".join(f"{x:02x}" for x in (rgba[:3] if rgba[3] == 255 else rgba))


def code_number(s):
    m = re.fullmatch(r"(-?\d*\.?\d+)(px|rem)?", str(s).strip(), re.ASCII)
    return (float(m[1]), m[2]) if m else (None, None)


def show_figma(value, type_):
    if type_ == "COLOR":
        rgba = figma_rgba(value)
        return hex_of(rgba) if rgba else None
    if isinstance(value, float):
        return int(value) if value.is_integer() else round(value, 4)
    return value


def key_shaped(s):
    return any(c.isupper() for c in s) and any(c.islower() for c in s) and any(c.isdigit() for c in s)


def compare(css, type_, code, figma, realm):
    """(verdict, reason) for one context."""
    if str(code).strip() == "inherit":
        return "not comparable", "code value is inherit"
    if "(unresolved)" in str(code):
        return "not comparable", f"code value refers to a token that doesn't resolve: {code}"
    if "{" in str(code):
        return "not comparable", f"code value {code} is an expression"
    if type_ == "COLOR":
        c, f = code_rgba(code), figma_rgba(figma)
        if f is None:
            return "not comparable", "Figma value is not a plain colour"
        if c is None and str(code).strip().lower().startswith("oklch("):
            return "not comparable", f"code value {code} is an oklch() colour this page can't convert"
        if c is None:
            return "not comparable", f"code value {code} is not a plain colour"
        return ("same", None) if c == f or (c[3] == 0 and f[3] == 0) else ("differs", None)
    if type_ == "FLOAT" or (type_ == "STRING" and str(figma).lower() in WEIGHTS):
        f = WEIGHTS.get(str(figma).lower(), figma)
        if not isinstance(f, (int, float)) or isinstance(f, bool):
            return "not comparable", "Figma value is not a number"
        n, unit = code_number(code)
        if n is None:
            return "not comparable", f"code value {code} is not a plain number"
        if unit == "rem":
            if realm == "chrome":
                return "not comparable", "chrome rem values have no px base outside Figma"
            n *= REM_PX
        if "opacity" in css and unit is None and n <= 1:
            f = f / 100
        return ("same", None) if abs(n - f) <= TOLERANCE_PX else ("differs", None)
    return "not comparable", f"Figma {type_.lower()} values are not compared"


def code_entry(row, realm, scheme):
    e = ((row.get("realms") or {}).get(realm) or {}).get(scheme)
    if e is None:
        e = row["dark"] if scheme == "dark" and row.get("dark") else row
    return e


def main():
    dump, tmap = load_json(DUMP), load_json(MAP)["properties"]
    chrome = set(load_json(REALMS)["chrome"])
    exceptions = load_json(EXCEPTIONS)["exceptions"] if EXCEPTIONS.is_file() else []
    figma = Figma(dump)
    owners, by_path = defaultdict(dict), {}
    for f in sorted((HERE / "resolved").glob("*.json")):
        comp = "base" if f.stem == "_base" else f.stem
        for path, row in load_json(f)["tokens"].items():
            by_path.setdefault(path, row)
            owners[css_var(path)][comp] = (path, row)
    for f in sorted((HERE.parent / "component-api").glob("*.json")):
        if f.name in ("schema.json", "_meta.json", "drift-manifest.json"):
            continue
        for prop in load_json(f).get("cssProperties") or []:
            owners[prop["name"]].setdefault(f.stem, (None, None))

    out_rows, fired = {}, set()
    for css in sorted(tmap):
        m = tmap[css]
        if m["status"] != "yes":
            continue
        own = {c: pr for c, pr in owners.get(css, {}).items() if pr[1] is not None}
        entry = {"components": sorted(owners.get(css, {})), "figmaPath": m["matchedPath"], "contexts": {}}
        if m.get("valueCaveat"):
            entry["caveat"] = m["valueCaveat"]
        if not own:
            entry["kind"] = "no code value"
            entry["reasonGroup"] = "No code value"
            out_rows[css] = entry
            continue
        realm = "in-content" if any(c not in chrome for c in own) else "chrome"
        path, row = own[min(c for c in own if (c in chrome) == (realm == "chrome"))]
        entry["realm"] = realm
        cands = figma.candidates(m["matchedPath"])
        if cands:
            entry["type"] = cands[0]["type"]
        reason = None
        if m.get("matchType") != "exact":
            reason = f"name matched in a different word order ({m['matchedPath']})"
        elif len(cands) > 1:
            vals = {c["collection"]: [show_figma(figma.resolve(c, t)[0], c["type"]) for t in SCHEMES.values()] for c in cands}
            if len({json.dumps(v) for v in vals.values()}) > 1:
                reason = "defined twice in the Figma file with different values: " + "; ".join(
                    f"{k} {' / '.join(str(x) if x != '' else '(empty)' for x in v)}" for k, v in sorted(vals.items()))
        var = cands[0] if cands else None
        if var is None:
            reason = reason or "matched Figma variable not in the dump"
        shown = var is not None and not (reason or "").startswith("defined twice")
        verdicts = []
        for scheme, theme in SCHEMES.items():
            e = code_entry(row, realm, scheme)
            ctx = {"code": e.get("value"), "codeChain": e.get("chain") or []}
            if var is not None:
                fv, fchain = figma.resolve(var, theme)
                if shown:
                    ctx.update({"figma": show_figma(fv, var["type"]), "figmaChain": fchain})
            if reason:
                v, why = "not comparable", reason
            elif ctx["code"] is None:
                v, why = "not comparable", "code does not set it in this realm"
            elif fv is None:
                v, why = "not comparable", "Figma alias does not resolve in this file"
            else:
                v, why = compare(css, var["type"], ctx["code"], fv, realm)
            ctx["verdict"] = v
            if why:
                ctx["reason"] = why
            other = "in-content" if realm == "chrome" else "chrome"
            oe = code_entry(row, other, scheme)
            if var is not None and var["type"] == "COLOR" and v == "same" and oe.get("value") != ctx["code"]:
                ctx["note"] = f"Figma has one value, code has two: {other} {scheme} is {oe.get('value')}"
            if v == "differs":
                cause, ckind = find_cause(figma, tmap, by_path, ctx, realm, scheme, theme) or (css, "token")
                ctx["cause"], ctx["causeKind"] = cause, ckind
                if ckind == "chrome":
                    ctx["reason"] = f"code gives {cause} a different chrome value than in-content; Figma has one value, matching in-content"
                for i, x in enumerate(exceptions):
                    if (x["cause"], x["scheme"], str(x["code"]), str(x["figma"])) == (cause, scheme, str(ctx["code"]), str(ctx["figma"])):
                        v = ctx["verdict"] = "intentional"
                        ctx["reason"] = "Intentional (figma-diff-exceptions.json): " + x["reason"]
                        fired.add(i)
            entry["contexts"][scheme] = ctx
            verdicts.append(v)
        entry["kind"] = next(k for k in ("differs", "not comparable", "intentional", "same") if k in verdicts)
        if entry["kind"] == "not comparable":
            why = next(c["reason"] for c in entry["contexts"].values() if c["verdict"] == "not comparable")
            entry["reasonGroup"] = next((label for key, label in REASON_GROUPS if key in why), why)
        out_rows[css] = entry

    shadows = shadow_parts(figma)
    families = defaultdict(list)
    for prefix in shadows:
        families[words_of(prefix)].append(prefix)
    compared_shadows, compared_families, uncompared_families = set(), set(), set()
    for css in sorted(tmap):
        if tmap[css]["status"] == "yes":
            continue
        own = {c: pr for c, pr in owners.get(css, {}).items() if pr[1] is not None}
        matches = families.get(words_of(css), [])
        if len(matches) != 1 or not own:
            continue
        realm = "in-content" if any(c not in chrome for c in own) else "chrome"
        path, row = own[min(c for c in own if (c in chrome) == (realm == "chrome"))]
        parts = shadows[matches[0]]
        contexts = compare_shadow(css, row, parts, figma, realm)
        entry = {"components": sorted(owners.get(css, {})), "figmaPath": next(iter(parts.values()))["_prefix"],
                 "realm": realm, "type": "SHADOW", "contexts": contexts,
                 "caveat": "Compared through its Figma shadow-M part variables"}
        for scheme, ctx in contexts.items():
            for i, x in enumerate(exceptions):
                if ctx["verdict"] == "differs" and (x["cause"], x["scheme"], str(x["code"]), str(x["figma"])) == (ctx["cause"], scheme, str(ctx["code"]), str(ctx["figma"])):
                    ctx["verdict"] = "intentional"
                    ctx["reason"] = "Intentional (figma-diff-exceptions.json): " + x["reason"]
                    fired.add(i)
        verdicts = [c["verdict"] for c in contexts.values()]
        entry["kind"] = next(k for k in ("differs", "not comparable", "intentional", "same") if k in verdicts)
        if entry["kind"] == "not comparable":
            why = next(c["reason"] for c in contexts.values() if c["verdict"] == "not comparable")
            entry["reasonGroup"] = next((label for key, label in REASON_GROUPS if key in why), "Shadow can't be compared layer by layer")
        out_rows[css] = entry
        compared_shadows.add(css)
        (uncompared_families if entry["kind"] == "not comparable" else compared_families).add(entry["figmaPath"])
    out_rows = dict(sorted(out_rows.items()))

    groups, gkind, rem_rows, rem16 = defaultdict(list), {}, set(), set()
    for css, e in out_rows.items():
        for scheme, ctx in e["contexts"].items():
            if ctx["verdict"] == "differs":
                groups[ctx["cause"]].append({"css": css, "scheme": scheme})
                gkind[ctx["cause"]] = "chrome" if ctx["causeKind"] == "chrome" else "token"
                n, unit = code_number(ctx["code"])
                if unit == "rem" and isinstance(ctx.get("figma"), (int, float)):
                    rem_rows.add(css)
                    if abs(n * 16 - ctx["figma"]) <= TOLERANCE_PX:
                        rem16.add(css)
    matched = {(m["matchedPath"]) for m in tmap.values() if m["status"] == "yes"}
    not_in_figma = sorted(({"css": css, "components": sorted(owners.get(css, {})),
                            **closest(css, m)}
                           for css, m in tmap.items() if m["status"] != "yes" and css not in compared_shadows),
                          key=lambda x: (x["components"][:1], x["css"]))
    missing, excluded = [], Counter()
    for v in dump["variables"]:
        if v["name"] in matched:
            continue
        part = SHADOW_PART.match(v["name"])
        why = ("shadow parts, compared as whole shadows" if part and part[1] in compared_families else
               "shadow parts, listed under Couldn't compare" if part and part[1] in uncompared_families else
               next((label for label, test in MISSING_EXCLUDED if test(v)), None))
        if why:
            excluded[why] += 1
        else:
            missing.append({"name": v["name"], "collection": v["collection"], "type": v["type"]})
    out = {
        "generatedBy": "token-api/figma-diff.py",
        "generatedFrom": ["token-api/resolved/", "token-api/sync-manifest.json", "component-api/", "token-api/figma-variables-dump.json", "token-api/figma-token-map.json",
                          "token-api/component-realms.json", "token-api/figma-diff-exceptions.json"],
        "figmaFetchedAt": dump.get("fetchedAt"),
        "codeSynced": {k: (load_json(HERE / "sync-manifest.json").get("source") or {}).get(k) for k in ("commit", "commit_date")},
        "rules": RULES,
        "counts": dict(sorted(Counter(e["kind"] for e in out_rows.values()).items())),
        "patterns": [f"{len(rem16)} of {len(rem_rows)} rem differences match Figma at 16px per rem, not {REM_PX}."] if rem_rows else [],
        "causes": [{"cause": k, "kind": gkind[k], "hits": v} for k, v in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))],
        "rows": out_rows,
        "missingInFigma": {"names": not_in_figma},
        "missingInCode": {"names": sorted(missing, key=lambda x: x["name"]), "excluded": dict(sorted(excluded.items()))},
    }
    text = json.dumps(out, indent=2, ensure_ascii=False) + "\n"
    problems = []
    for p, body in ((OUT, text), (DUMP, DUMP.read_text(encoding="utf-8")),
                    (EXCEPTIONS, EXCEPTIONS.read_text(encoding="utf-8") if EXCEPTIONS.is_file() else "")):
        if ID_RE.search(body) or any(key_shaped(t) for t in TOKEN_RE.findall(body)) or (p == DUMP and HEX40_RE.search(body)):
            problems.append(f"{p.name} carries a Figma id or key-shaped string; nothing is written")
    stale = [x for i, x in enumerate(exceptions) if i not in fired]
    for x in stale:
        problems.append(f"exception for {x['cause']} {x['scheme']} ({x['code']} vs {x['figma']}) no longer matches; remove it")
    if any("nothing is written" in p for p in problems):
        print("\n".join("  FAIL " + p for p in problems))
        return 1
    OUT.write_text(text, encoding="utf-8")
    print(f"Wrote {OUT.name}: " + ", ".join(f"{n} {k}" for k, n in out["counts"].items())
          + f"; {len(groups)} causes; {len(not_in_figma)} code names not in Figma; {len(missing)} Figma names not in code.")
    for p in problems:
        print("  FAIL " + p)
    return 1 if problems else 0


def closest(css, m):
    """The near-miss Figma variable. "general" only when its words sit unbroken inside the CSS name's (border/width in
    --badge-border-width) and no word after them names a sub-part (-text on an attention fill)."""
    if m.get("matchType") != "near-miss" or not m.get("matchedPath"):
        return {}
    words = lambda s: tuple(w for w in re.split(r"[^a-z0-9]+", s.lower().lstrip("-")) if w and w != "base")
    a, b = words(css), words(m["matchedPath"])
    at = [i for i in range(len(a) - len(b) + 1) if a[i:i + len(b)] == b]
    general = len(a) > len(b) and any(not set(a[i + len(b):]) & PART_WORDS for i in at)
    return {"closest": m["matchedPath"], "relation": "general" if general else "other"}


SHADOW_PART = re.compile(r"^(.+)/shadow-(\d+)/(x|y|blur|spread|color)$")


def split_top(value):
    """Split on commas outside parentheses: one entry per box-shadow layer."""
    out, depth, cur = [], 0, ""
    for ch in value:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return out + [cur.strip()]


def shadow_layers(value, realm):
    """[(x, y, blur, spread, colour)] in px, or None when a layer isn't plain lengths plus one colour, or uses rem in chrome."""
    if re.search(r"\binset\b", value):
        return None
    layers = []
    for layer in split_top(value):
        m = re.fullmatch(r"((?:-?[\d.]+(?:px|rem)?\s+){2,4})(.+)", layer, re.ASCII)
        if not m:
            return None
        nums = []
        for tok in m[1].split():
            n, unit = code_number(tok)
            if n is None or (unit is None and n != 0):
                return None
            if unit == "rem" and realm == "chrome":
                return None
            nums.append(n * REM_PX if unit == "rem" else n)
        nums += [0.0] * (4 - len(nums))
        layers.append((*nums, m[2].strip()))
    return layers


def compare_shadow(css, row, parts, figma, realm):
    """A shadow row's contexts: code layer M against Figma's shadow-M parts, which must be numbered 1..n."""
    contexts = {}
    numbers = sorted(parts)
    prefix = parts[numbers[0]]["_prefix"]
    for scheme, theme in SCHEMES.items():
        e = code_entry(row, realm, scheme)
        code = e.get("substituted") or e.get("value")
        layers = shadow_layers(code, realm) if isinstance(code, str) else None
        fig, problems = {}, []
        for m_ in numbers:
            vals = {}
            for field in ("x", "y", "blur", "spread", "color"):
                var = parts[m_].get(field)
                if var is None:
                    problems.append(f"Figma is missing shadow-{m_}/{field}")
                elif var == "ambiguous":
                    problems.append(f"shadow-{m_}/{field} is defined twice in the Figma file with different values")
                else:
                    vals[field] = figma.resolve(var, theme)[0]
                    if vals[field] is None:
                        problems.append(f"Figma alias does not resolve for shadow-{m_}/{field}")
                    elif field != "color" and (isinstance(vals[field], bool) or not isinstance(vals[field], (int, float))):
                        problems.append(f"Figma value is not a number for shadow-{m_}/{field}")
            fig[m_] = vals
        shown = None if problems else ", ".join(
            f"{show_figma(v['x'], 'FLOAT')}px {show_figma(v['y'], 'FLOAT')}px {show_figma(v['blur'], 'FLOAT')}px" +
            (f" {show_figma(v['spread'], 'FLOAT')}px" if v["spread"] else "") + f" {show_figma(v['color'], 'COLOR')}" for v in fig.values())
        ctx = {"code": code, "codeChain": [], "figma": shown, "figmaChain": []}
        bad, unknown = [], None
        if not isinstance(code, str):
            unknown = "code does not set it in this realm"
        elif layers is None:
            unknown = f"code value {code} is not a plain box-shadow (lengths in px, or rem in-content, then one colour per layer)"
        elif numbers != list(range(1, len(numbers) + 1)):
            unknown = f"Figma's parts are numbered {', '.join(f'shadow-{n}' for n in numbers)}, not 1 to {len(numbers)}"
        elif len(layers) != len(numbers):
            unknown = f"code has {len(layers)} shadow layers, Figma has {len(numbers)}"
        elif problems:
            unknown = "; ".join(problems)
        else:
            for m_ in numbers:
                lay, v = layers[m_ - 1], fig[m_]
                for field, cv in zip(("x", "y", "blur", "spread"), lay[:4]):
                    if not isinstance(v[field], (int, float)) or abs(cv - v[field]) > TOLERANCE_PX:
                        bad.append((f"{prefix}/shadow-{m_}/{field}",
                                    f"shadow-{m_} {field}: {round(cv, 4):g}px in code, {show_figma(v[field], 'FLOAT')}px in Figma"))
                verdict, why = compare(css, "COLOR", lay[4], v["color"], realm)
                if verdict == "not comparable":
                    unknown = f"shadow-{m_} color: {why}"
                    break
                if verdict != "same":
                    bad.append((f"{prefix}/shadow-{m_}/color",
                                f"shadow-{m_} color: {lay[4]} in code, {show_figma(v['color'], 'COLOR')} in Figma"))
        if unknown:
            ctx.update(verdict="not comparable", reason=unknown)
        else:
            ctx["verdict"] = "differs" if bad else "same"
            if bad:
                ctx["reason"] = "; ".join(text for _, text in bad)
                ctx["cause"], ctx["causeKind"] = bad[0][0], "token"
        contexts[scheme] = ctx
    return contexts


def shadow_parts(figma):
    """{prefix: {M: {field: variable or "ambiguous", "_prefix": prefix}}} for every local <prefix>/shadow-M/<field>."""
    out = defaultdict(lambda: defaultdict(dict))
    for name, found in figma.by_name.items():
        m = SHADOW_PART.match(name)
        local = [v for v in found if not v["remote"]]
        if not (m and local):
            continue
        values = {json.dumps([figma.resolve(v, t)[0] for t in SCHEMES.values()]) for v in local}
        out[m[1]][int(m[2])][m[3]] = local[0] if len(values) == 1 else "ambiguous"
        out[m[1]][int(m[2])]["_prefix"] = m[1]
    return out


def words_of(name):
    return tuple(w for w in re.split(r"[^a-z0-9]+", name.lower().lstrip("-")) if w and w != "base")


def find_cause(figma, tmap, by_path, ctx, realm, scheme, theme):
    """(css, kind) of the deepest code-chain node whose Figma match is on this row's Figma chain and differs."""
    on_chain = set(ctx.get("figmaChain") or [])
    for node in reversed(ctx["codeChain"]):
        m = tmap.get(css_var(node))
        row = by_path.get(node)
        if not m or m["status"] != "yes" or m.get("matchType") != "exact" or m["matchedPath"] not in on_chain or row is None:
            continue
        cands = figma.candidates(m["matchedPath"])
        if not cands:
            continue
        fv, _ = figma.resolve(cands[0], theme)
        code = code_entry(row, realm, scheme).get("value")
        if fv is not None and code is not None and compare(css_var(node), cands[0]["type"], code, fv, realm)[0] == "differs":
            home = code_entry(row, "in-content", scheme).get("value")
            if realm == "chrome" and home is not None and compare(css_var(node), cands[0]["type"], home, fv, "in-content")[0] == "same":
                return css_var(node), "chrome"
            return css_var(node), "token"
    return None


if __name__ == "__main__":
    sys.exit(main())
