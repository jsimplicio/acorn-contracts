#!/usr/bin/env python3
"""resolve.py: pre-resolve every component's real token values, for a
consumer who just wants the final answer without reimplementing the
resolution algorithm themselves.

Implements the exact algorithm documented in token-api/README.md's "How to
resolve a real token's value" section, step for step: build the base +
foundational lookup, layer Nova on top in a strict second pass, add each
component's own files (Nova winning there too), then walk every token's
$value to a literal, alias by alias, recording the hop chain.

This is a convenience export, not a new source of truth: base/, components/,
and id-map.json (written by sync.py, by hand, respectively) remain the real
data, with sync-manifest.json's source_paths saying which files are
per-component sheets. Re-run this any time those change.

    python3 token-api/resolve.py

Writes one token-api/resolved/<id>.json per id that id-map.json's
"foundational" list or "map" actually resolves to a real file for (an id
with no real token coverage gets no output file, not an empty one), and
resolved/_base.json for the base tokens. Each row also gets `dark` and
`realms` where its in-content dark or its chrome values differ (see the
README's "Realms in resolved/").
"""

import json
import re
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ALIAS_RE = re.compile(r"^\{([^{}]+)\}$")
# Every {ref} anywhere in a value, not just a value that is entirely one.
# Used to report what resolution left behind, never to substitute: see the
# comment at the write site in resolve_component.
ALIAS_REF_RE = re.compile(r"\{([^{}]+)\}")
MAX_DEPTH = 12


def flatten(node, path_parts, out):
    """A leaf is any object with a $value key (DTCG shape), same rule as
    the wiki's own flattenTokens()."""
    if isinstance(node, dict) and "$value" in node:
        out[".".join(path_parts)] = node
        return
    if isinstance(node, dict):
        for key, sub in node.items():
            flatten(sub, path_parts + [key], out)


def promote_inline_nova(flat, stem):
    """Defensive: promote a literal "nova" path segment onto the real path so
    it wins like any other Nova value. No file has one as of the last sync;
    input, panel-item and panel-list carry nova inside theme-keyed values,
    which sync.py converts to $extensions nova branches instead."""
    prefix = f"{stem}.nova."
    for key in [k for k in flat if k.startswith(prefix)]:
        flat[stem + "." + key[len(prefix):]] = flat.pop(key)


def load_and_flatten(rel_path, stem_override=None):
    full = SCRIPT_DIR / rel_path
    if not full.is_file():
        return {}
    stem = stem_override or full.name[: -len(".tokens.json")]
    data = json.loads(full.read_text(encoding="utf-8"))
    out = {}
    flatten(data, [stem], out)
    promote_inline_nova(out, stem)
    return out


def build_base_lookup(id_map):
    """Step 1 + 2 of the README algorithm: non-nova base files and the
    foundational component files first, then every base-level nova file
    layered on top in a strict second pass (nova wins, never combined with
    step 1 in one pass, an intentional ordering, see README)."""
    lookup = {}
    for f in sorted((SCRIPT_DIR / "base").glob("*.tokens.json")):
        if ".nova." in f.name:
            continue
        lookup.update(load_and_flatten(f"base/{f.name}"))
    for name in id_map.get("foundational", []):
        lookup.update(load_and_flatten(f"components/{name}.tokens.json"))
    for f in sorted((SCRIPT_DIR / "base").glob("*.nova.tokens.json")):
        non_nova_stem = f.name[: -len(".nova.tokens.json")]
        lookup.update(load_and_flatten(f"base/{f.name}", stem_override=non_nova_stem))
    # The foundational component files get their nova siblings layered on in
    # this same second pass. Without it the shared lookup kept Proton values
    # for button.* and icon.*: icon.color.@base is {color.gray.70} in
    # icon.tokens.json and {text.color.@base} in icon.nova.tokens.json, so
    # every component resolving through it exported the Proton value.
    for name in id_map["foundational"]:
        lookup.update(
            load_and_flatten(f"components/{name}.nova.tokens.json", stem_override=name)
        )
    return lookup


# sync.py's pick_default order; _pick also skips the high-contrast keys and dark.
NOVA_PICK_ORDER = (
    "default",
    "brand",
    "light",
    "nativeTheme",
    "forcedColors",
    "platform",
    "prefersContrast",
    "dark",
)


HIGH_CONTRAST_KEYS = ("forcedColors", "prefersContrast")


def _pick(value):
    """First key in NOVA_PICK_ORDER that emits a normal-mode value, as upstream's layers do."""
    if not isinstance(value, dict):
        return value
    for key in NOVA_PICK_ORDER:
        if key in HIGH_CONTRAST_KEYS or key not in value:
            continue
        sub = value[key]
        if key == "default" and not _truthy(sub):
            continue
        if key == "light" and not _truthy(value.get("dark")):
            continue
        if key == "dark":
            continue
        if key in ("brand", "platform") and not _has_normal_value(sub):
            continue
        if key == "nativeTheme" and not _truthy(sub):
            continue
        return _pick(sub)
    return None


def effective_value(token):
    """A token's real Nova value, which is not always its $value.

    Many tokens carry $extensions["org.mozilla.themes"].nova, shaped
    {comment?, value}: that branch is the Nova value and $value is the
    Proton one pick_default surfaced at conversion time. text.color.@base is
    the clearest case, $value is {color.gray.100} (a Proton grey) while its
    Nova value is {color.violet-desaturated.90}. Nova is what this export is
    written against, so the nova branch wins wherever it carries a
    normal-mode value; one holding only high-contrast keys does not.
    See token-api/README.md, step 4 of the resolve algorithm."""
    if not isinstance(token, dict):
        return None
    themes = (token.get("$extensions") or {}).get("org.mozilla.themes") or {}
    nova = themes.get("nova")
    if isinstance(nova, dict) and _truthy(nova.get("value")) and _has_normal_value(nova["value"]):
        return _pick(nova["value"])
    return token.get("$value")


def _truthy(value):
    # JS truthiness for the scalars token JSON holds (an empty {} or [] differs; none occur).
    return bool(value)


def _emits(value):
    # Mirrors upstream format-token.mjs: a layer emits from a literal, a default, or light+dark.
    if isinstance(value, bool):
        return False
    if isinstance(value, (str, int, float)):
        return True
    return isinstance(value, dict) and (_truthy(value.get("default"))
                                        or (_truthy(value.get("light")) and _truthy(value.get("dark"))))


def _has_normal_value(value):
    """Whether a Nova value sets a normal-mode value on any surface, per upstream's layers."""
    if _emits(value):
        return True
    if not isinstance(value, dict):
        return False
    return (any(_emits(value.get(s)) for s in ("brand", "platform"))
            or _truthy(value.get("nativeTheme")))


def resolve_alias(value, lookup, depth=0):
    if depth > MAX_DEPTH or not isinstance(value, str):
        return value, []
    m = ALIAS_RE.match(value)
    if not m:
        return value, []
    path = m.group(1)
    target = lookup.get(path)
    if target is None:
        return f"{value} (unresolved)", []
    # effective_value, not $value: a chain has to take the Nova branch at
    # EVERY hop, or the last one quietly hands back a Proton value.
    inner_value, inner_chain = resolve_alias(effective_value(target), lookup, depth + 1)
    return inner_value, [path] + inner_chain


def load_basename_into(basename, lookup, effective):
    non_nova = load_and_flatten(f"components/{basename}.tokens.json")
    lookup.update(non_nova)
    # Firefox's own files refer to a moz-* component by its UNPREFIXED name:
    # moz-message-bar.tokens.json contains
    # "oklch(from {message-bar.icon.color} l c h / 20%)" and moz-toggle
    # aliases {toggle.dot.height}. Same convention the generated --var names
    # follow (moz-select -> --select-*). These extra lookup keys are what let
    # those resolve; they never reach `effective`, so an exported token path
    # stays the file's own real name.
    if basename.startswith("moz-"):
        bare = basename[len("moz-"):]
        lookup.update(load_and_flatten(f"components/{basename}.tokens.json", stem_override=bare))
        lookup.update(load_and_flatten(f"components/{basename}.nova.tokens.json", stem_override=bare))
    if effective is not None:
        effective.update(non_nova)
    # stem_override=basename, not the filename's own stem ("panel.nova"):
    # a nova sibling must land on the SAME keys as its non-nova
    # counterpart to actually overwrite them. Missing this the first
    # time silently produced base values dressed up as "resolved",
    # caught by checking panel.border.radius against the wiki's own
    # live-rendered value (24px, not what this bug produced).
    nova = load_and_flatten(f"components/{basename}.nova.tokens.json", stem_override=basename)
    lookup.update(nova)
    if effective is not None:
        effective.update(nova)


def resolve_component(id_, entry, base_lookup, index):
    """Steps 3-4: this id's own files (non-nova then nova, nova winning),
    merged into a copy of the base lookup, then every one of its own real
    tokens resolved against that merged lookup.

    `entry` is either a plain basename list (every basename is genuinely
    this id's own content) or {"own": [...], "resolve": [...]} when this
    id's own tokens alias into a basename that also has its own separate
    id/page elsewhere: "resolve" basenames are loaded into the lookup so
    those aliases still resolve, but never added to `effective`, so this
    id's resolved export doesn't duplicate the whole of another id's own
    token file. An "own" entry can also be {"basename": ..., "onlySegment":
    ...} for when this id's real tokens are a subset of a file that ALSO
    has its own separate id/page: only tokens with that exact segment
    somewhere in their dotted path are exported (Panel Separator is
    panel.separator.* inside panel.tokens.json; Icon Button is the 6
    button.*.icon.* tokens inside button.tokens.json, real Acorn taxonomy
    levels -- see token-api/README.md -- not a fixed position, since the
    taxonomy itself says not every level is present in every name), or
    {"basename": ..., "excludeSegments": [...]} for the OTHER id sharing
    that file, so the two partition it instead of one showing the other's
    content too (Tab excludes "group", Tab Group's own entry is the
    onlySegment "group" counterpart, both real separately-implemented
    widgets sharing one real tab.tokens.json). The whole file still feeds
    the lookup either way, only the exported subset is filtered."""
    own = entry if isinstance(entry, list) else entry["own"]
    resolve_only = [] if isinstance(entry, list) else entry.get("resolve", [])
    lookup = dict(base_lookup)
    effective = {}
    for own_entry in own:
        basename = own_entry if isinstance(own_entry, str) else own_entry["basename"]
        only_segment = None if isinstance(own_entry, str) else own_entry.get("onlySegment")
        exclude_segments = None if isinstance(own_entry, str) else own_entry.get("excludeSegments")
        if only_segment is None and exclude_segments is None:
            load_basename_into(basename, lookup, effective)
        else:
            scratch = {}
            load_basename_into(basename, lookup, scratch)
            kept = scratch.items()
            if only_segment is not None:
                kept = [(p, t) for p, t in kept if only_segment in p.split(".")]
            if exclude_segments is not None:
                kept = [(p, t) for p, t in kept if not any(s in p.split(".") for s in exclude_segments)]
            effective.update(dict(kept))
    for basename in resolve_only:
        load_basename_into(basename, lookup, None)
    if not effective:
        return None
    resolved = {}
    for path, token in sorted(effective.items()):
        value, chain = resolve_alias(effective_value(token), lookup)
        resolved[path] = {
            "value": value,
            "type": token.get("$type"),
            "chain": chain,
        }
        # ALIAS_RE is anchored, so a value holding a ref inside a longer
        # string comes back untouched with an empty chain, indistinguishable
        # from a plain literal like "1px". A chain can also end ON a
        # composite. Neither is substituted here, which is deliberate (see
        # resolve_alias, and index.html's substituteAliases); the refs left
        # behind are stated instead. Read off the final value so both cases
        # are covered by one rule.
        refs = ALIAS_REF_RE.findall(value) if isinstance(value, str) else []
        if refs:
            resolved[path]["unresolvedRefs"] = list(dict.fromkeys(refs))
        add_realms(path, resolved[path], index, token)
    return resolved


# Realms: per realm and scheme, as upstream's desktop-format/*.mjs builds them; realm-check.py checks it.
REALMS = ("in-content", "chrome", "chrome-native")
SCHEMES = ("light", "dark")
# token-paths.mjs: files here are per-component sheets, not global tokens.
COMPONENT_ROOTS = ("toolkit/content/widgets/", "browser/themes/shared/")
LIGHT_DARK_RE = re.compile(r"(?<![\w-])light-dark\(", re.IGNORECASE)
# Keys a theme-keyed value may hold; any other fails the run rather than being ignored.
THEME_KEYS = {"default", "light", "dark", "brand", "platform", "nativeTheme", "browserTheme",
              "forcedColors", "prefersContrast", "nova", "comment"}


class RealmError(Exception):
    """The token data holds something the realm picker does not model."""


def css_name(path):
    """A token path's CSS custom property name, as upstream's build writes it."""
    parts = [p for p in path.split(".") if p != "@base"]
    if parts[0].startswith("moz-"):
        parts[0] = parts[0][len("moz-"):]
    return "--" + "-".join(parts)


def load_realm_index():
    """{css name: {"component", "base", "nova"}}, each pass's raw value read from the token files."""
    sources = json.loads((SCRIPT_DIR / "sync-manifest.json").read_text(encoding="utf-8"))["source_paths"]
    index = {}
    for folder in ("base", "components"):
        for f in sorted((SCRIPT_DIR / folder).glob("*.tokens.json")):
            rel = f"{folder}/{f.name}"
            stem = f.name.split(".")[0]
            in_nova_file = ".nova." in f.name
            component = sources.get(rel, "").startswith(COMPONENT_ROOTS)
            flat = {}
            flatten(json.loads(f.read_text(encoding="utf-8")), [stem], flat)
            for path, token in flat.items():
                ext = token.get("$extensions") or {}
                raw = ext.get("org.mozilla.themes", token["$value"])
                css = css_name(path)
                entry = index.setdefault(css, {"component": component, "base": None, "nova": None, "files": {}})

                def claim(pass_, value):
                    if entry["files"].setdefault(pass_, rel) != rel or entry[pass_] is not None:
                        raise RealmError(f"{css} declared twice in the {pass_} pass ({entry['files'][pass_]}, {rel})")
                    entry[pass_] = value

                if in_nova_file:
                    claim("nova", raw)
                    continue
                if not (ext.get("org.mozilla.meta") or {}).get("override"):
                    claim("base", raw)
                # should-skip-token.mjs keeps a token for the Nova pass when its value has a nova key.
                if isinstance(raw, dict) and raw.get("nova") is not None:
                    nova = raw["nova"].get("value") if isinstance(raw["nova"], dict) else None
                    claim("nova", nova if _truthy(nova) else raw)
    return index


def _emit(value):
    """formatToken: the template a layer declares from this value, or None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (str, int, float)):
        return value
    if not isinstance(value, dict):
        return None
    if _truthy(value.get("default")):
        return value["default"]
    if _truthy(value.get("light")) and _truthy(value.get("dark")):
        return ("light-dark", value["light"], value["dark"])
    return None


def _value_object(root):
    """get-browser-theme-value.mjs's getValueObject."""
    if isinstance(root, dict) and _truthy(root.get("light")):
        return {"light": root["light"], "dark": root.get("dark")}
    return {"default": root.get("default") if isinstance(root, dict) else None}


def _candidates(value, component, realm):
    """The pass's declarations for this realm, lowest-ranked first, as upstream's layers and file order."""
    if not isinstance(value, dict):
        return [value]
    if set(value) - THEME_KEYS:
        raise RealmError(f"unknown theme keys {sorted(set(value) - THEME_KEYS)} in {value!r}")
    if any(v == {} or v == [] for v in value.values()):
        raise RealmError(f"an empty object in {value!r}, which JS treats as truthy and _truthy does not")
    native = value.get("nativeTheme")
    if component:
        # A component sheet emits its browser-theme layer for every token (get-token-css.mjs).
        if not _truthy(native):
            return [value] + ([value.get("browserTheme")] if realm != "chrome-native" else [])
        return [native] + ([_value_object(value)] if realm != "chrome-native" else [])
    if realm == "in-content":
        return [value, value.get("brand")]
    if _truthy(native):
        platform = {"default": native,
                    "browserTheme": _value_object(value["platform"] if _truthy(value.get("platform")) else value)}
    else:
        platform = value.get("platform")
    out = [value, platform]
    if realm == "chrome" and isinstance(platform, dict):
        out.append(platform.get("browserTheme"))
    return out


def realm_pick(index, css, realm):
    """The winning template for css in realm, light-dark kept, or None if nothing declares it."""
    entry = index.get(css)
    if entry is None:
        raise RealmError(f"no token named {css}")
    best = None
    for pass_ in ("base", "nova"):
        if entry[pass_] is None:
            continue
        for candidate in _candidates(entry[pass_], entry["component"], realm):
            emitted = _emit(candidate)
            if emitted is not None:
                best = emitted
    return best


def split_scheme(template, scheme):
    """template for one scheme: a light-dark pair picked, and literal light-dark() split in its text."""
    if isinstance(template, tuple):
        template = template[1] if scheme == "light" else template[2]
    if not isinstance(template, str):
        return template
    out, i = [], 0
    while True:
        m = LIGHT_DARK_RE.search(template, i)
        if m is None:
            out.append(template[i:])
            return "".join(out)
        out.append(template[i:m.start()])
        k, level, commas = m.end(), 1, []
        while k < len(template) and level:
            level += {"(": 1, ")": -1}.get(template[k], 0)
            if template[k] == "," and level == 1:
                commas.append(k)
            k += 1
        if level or len(commas) != 1:
            raise RealmError(f"light-dark() without exactly two arguments in {template!r}")
        args = (template[m.end():commas[0]], template[commas[0] + 1:k - 1])
        out.append(split_scheme(args[scheme == "dark"].strip(), scheme))
        i = k


def _refs(template):
    """The {refs} in a template, both schemes, in text order."""
    if isinstance(template, tuple):
        return _refs(template[1]) + _refs(template[2])
    return ALIAS_REF_RE.findall(template) if isinstance(template, str) else []


def _dangling(index, template, realm, depth=0):
    """The first ref, depth-first in text order, that nothing declares in realm, or None."""
    if depth > MAX_DEPTH:
        raise RealmError(f"reference depth over {MAX_DEPTH} in {template!r}")
    for ref in _refs(template):
        target = realm_pick(index, css_name(ref), realm)
        if target is None:
            return css_name(ref)
        deeper = _dangling(index, target, realm, depth + 1)
        if deeper:
            return deeper
    return None


def realm_entry(index, css, realm, scheme):
    """A resolved/ entry for css in one realm and scheme."""
    template = realm_pick(index, css, realm)
    if template is None:
        return {"value": None, "declared": False}
    return entry_from_template(index, template, realm, scheme)


def entry_from_template(index, template, realm, scheme):
    """A resolved/ entry for a declared template: aliases followed, refs listed and substituted."""
    via = _dangling(index, template, realm)
    if via:
        return {"value": None, "declared": False, "via": via}
    value, chain = split_scheme(template, scheme), []
    while isinstance(value, str) and ALIAS_RE.match(value):
        if len(chain) > MAX_DEPTH:
            raise RealmError(f"alias chain over {MAX_DEPTH} from {template!r}")
        ref = ALIAS_RE.match(value).group(1)
        chain.append(ref)
        value = split_scheme(realm_pick(index, css_name(ref), realm), scheme)
    entry = {"value": value, "chain": chain}
    refs = list(dict.fromkeys(ALIAS_REF_RE.findall(value))) if isinstance(value, str) else []
    if refs:
        entry["unresolvedRefs"] = refs
        entry["substituted"] = realm_substitute(index, value, realm, scheme)
    return entry


def realm_substitute(index, value, realm, scheme):
    """value with every {ref} replaced by its own fully substituted value in this realm and scheme."""
    def one(m):
        e = realm_entry(index, css_name(m.group(1)), realm, scheme)
        inner = e.get("substituted", e["value"])
        if isinstance(inner, float) and inner.is_integer():
            inner = int(inner)  # as JS writes a number into a string
        return inner if isinstance(inner, str) else json.dumps(inner)
    return ALIAS_REF_RE.sub(one, value)


def _differs_key(entry):
    if entry.get("declared") is False:
        return ("undeclared", entry.get("via"))
    return str(entry.get("substituted", entry["value"]))


def high_contrast_keys(token):
    """The high-contrast theme keys a token sets, in its own value or its Nova branch, under brand/platform too."""
    themes = (token.get("$extensions") or {}).get("org.mozilla.themes") or {}
    nova = (themes.get("nova") or {}).get("value") if isinstance(themes.get("nova"), dict) else None
    found = set()
    for value in (themes, nova):
        for v in (value, *(value.get(s) for s in ("brand", "platform"))) if isinstance(value, dict) else ():
            found |= set(v) if isinstance(v, dict) else set()
    return sorted(found & set(HIGH_CONTRAST_KEYS))


def add_realms(path, row, index, token):
    """Give row its dark and realms blocks where they differ; fail where the picker disagrees with row."""
    if isinstance(row["value"], str) and "(unresolved)" in row["value"]:
        return  # a ref this repo's id-map cannot reach: today's top level only
    css = css_name(path)
    entries = {(r, s): realm_entry(index, css, r, s) for r in REALMS for s in SCHEMES}
    if all(e.get("declared") is False and "via" not in e for e in entries.values()):
        # Set in no realm (moz-toggle's *.disabled, forced colours only): not set at the top level either.
        only = high_contrast_keys(token)
        row.clear()
        row.update({"value": None, "type": token.get("$type"), "declared": False, **({"onlyIn": only} if only else {})})
        return
    light = entries[("in-content", "light")]
    if (light.get("value"), light.get("chain")) != (row["value"], row["chain"]):
        raise RealmError(f"{path}: in-content light {light!r} is not the top-level {row['value']!r} {row['chain']!r}")
    if "substituted" in light:
        row["substituted"] = light["substituted"]
    keys = {k: _differs_key(e) for k, e in entries.items()}
    if keys[("in-content", "dark")] != keys[("in-content", "light")]:
        row["dark"] = entries[("in-content", "dark")]
    if any(keys[(r, s)] != keys[("in-content", s)] for r in REALMS for s in SCHEMES):
        row["realms"] = {r: {s: entries[(r, s)] for s in SCHEMES} for r in REALMS}


def resolve_base(base_lookup, index):
    """Every base token's top-level entry, keyed <stem>.<path> like the component files."""
    out = {}
    for f in sorted((SCRIPT_DIR / "base").glob("*.tokens.json")):
        stem = f.name.split(".")[0]
        for path in load_and_flatten(f"base/{f.name}", stem_override=stem):
            token = base_lookup[path]
            value, chain = resolve_alias(effective_value(token), base_lookup)
            out[path] = {"value": value, "type": token.get("$type"), "chain": chain}
            refs = ALIAS_REF_RE.findall(value) if isinstance(value, str) else []
            if refs:
                out[path]["unresolvedRefs"] = list(dict.fromkeys(refs))
            add_realms(path, out[path], index, token)
    return dict(sorted(out.items()))


def main():
    id_map = json.loads((SCRIPT_DIR / "id-map.json").read_text(encoding="utf-8"))
    base_lookup = build_base_lookup(id_map)

    # Every id with a real basename list: id-map.json's own map, plus any id
    # that has its own <id>.tokens.json even without a map entry (the same
    # direct-match fallback the wiki itself uses).
    ids = dict(id_map.get("map", {}))
    all_mapped_basenames = set()
    for entry in ids.values():
        own = entry if isinstance(entry, list) else entry["own"]
        resolve_only = [] if isinstance(entry, list) else entry.get("resolve", [])
        all_mapped_basenames.update(o if isinstance(o, str) else o["basename"] for o in own)
        all_mapped_basenames.update(resolve_only)
    for f in (SCRIPT_DIR / "components").glob("*.tokens.json"):
        if ".nova." in f.name:
            continue
        stem = f.name[: -len(".tokens.json")]
        if stem not in ids and stem not in all_mapped_basenames:
            ids.setdefault(stem, [stem])

    out_dir = SCRIPT_DIR / "resolved"
    # Everything is computed before anything is written, so a RealmError leaves resolved/ as it was.
    index = load_realm_index()
    outputs = {"_base.json": {"tokens": resolve_base(base_lookup, index)}}
    for id_, entry in sorted(ids.items()):
        resolved = resolve_component(id_, entry, base_lookup, index)
        if resolved is None:
            continue
        own = entry if isinstance(entry, list) else entry["own"]
        own_basenames = [o if isinstance(o, str) else o["basename"] for o in own]
        outputs[f"{id_}.json"] = {"id": id_, "basenames": own_basenames, "tokens": resolved}

    out_dir.mkdir(exist_ok=True)
    for stale in out_dir.glob("*.json"):
        stale.unlink()
    for name, data in outputs.items():
        with open(out_dir / name, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")

    print(f"Wrote {len(outputs) - 1} resolved token files and _base.json to {out_dir}")


if __name__ == "__main__":
    main()
