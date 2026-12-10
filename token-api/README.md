# Token API

Firefox's real design tokens, converted from their native Style Dictionary format into the [W3C Design Tokens Community Group (DTCG)](https://tr.designtokens.org/format/) format (`$value`/`$type`/`$description`). Where `component-api/` and `guidance-api/` describe *components*, this describes the *design tokens* they are built from.

Nothing here is hand-copied: `sync.py` fetches straight from `https://github.com/mozilla-firefox/firefox`. How to rerun it, and how the conversion works inside, is on the [Maintaining](../MAINTAINING.md) page.

## Reading the files

- **`base/`** holds the central base tokens and **`components/`** every component-level file, one converted file per upstream source file, same filenames. `.nova.` variants are separate files named like their non-nova counterparts.
- **A token is any object with a `$value`.** An alias is the curly-brace dot path `{group.token}`, resolved against the namespace of the file it points into: the source file's stem (`space.tokens.json` → `space`), never a wrapping key inside the file.
- **`.@base`** is the default child of a group that also has named siblings, a Style Dictionary workaround (`--font-weight` and `--font-weight-semibold` cannot both exist otherwise). References keep it literally, so every alias is a directly walkable JSON path.
- **`$value` is one picked branch when the source had several.** A token whose upstream value was keyed by theme (`light`, `dark`, `forcedColors`, `prefersContrast`, `nativeTheme`, `platform`, `brand`, `default`) keeps the complete original object under `$extensions["org.mozilla.themes"]`. Read that, not `$value`, for anything theme-dependent.
- **A `nova` branch is the real Nova value.** Where `$extensions["org.mozilla.themes"].nova` exists, shaped `{comment?, value}`, it wins over `$value` when it sets a normal-mode value (see the resolve algorithm below).
- **`$extensions["org.mozilla.meta"]`** keeps any other non-standard key verbatim, such as upstream's per-token `"override": true`.
- **`$description`** is upstream's `comment`.
- **`$type` is inferred** from the value's shape, then its path. Composite values (border shorthands, multi-layer shadows, bare keywords) stay plain strings and untyped. The full inference table is on Maintaining.

## `id-map.json`

Which token files belong to which component. Firefox's naming often differs from the ids here (`info-bar` vs `infobar`, `toolbarbutton` vs `toolbar-button`), one component can draw from several files, and one file can be shared by several components. Published data rather than logic inside `index.html`, so a consumer reading only `token-api/` can see the mapping. It is hand-maintained: which component's CSS consumes which file's custom properties is a judgment call. `manifest.json` publishes the same link per component as `tokenBasenames`.

```jsonc
{
  "foundational": ["button", "icon"],
  "map": {
    "panel-item": ["panel-menuitem", "panel-item"],
    "button": { "own": ["button"], "resolve": ["toolbarbutton"] },
    "icon-button": { "own": [{ "basename": "button", "onlySegment": "icon" }], "resolve": [] }
  }
}
```

**`foundational`** is loaded for every component, because these basenames are referenced by many unrelated files. They live in `components/` but behave as base tokens.

| Shape under `map` | Means |
|---|---|
| `["a", "b"]` | Every basename listed is this id's own content and is displayed as its rows. |
| `{ "own": [...], "resolve": [...] }` | `own` is displayed; `resolve` is loaded so aliases resolve but is never shown. For when this id aliases into a basename that has its own page: `button` aliases into Toolbar Button's tokens. |
| `{ "basename": "x", "onlySegment": "y" }` | Inside `own`: only the tokens with that exact dotted-path segment. Icon Button is the `button.tokens.json` tokens with an `icon` segment. |
| `{ "basename": "x", "excludeSegments": ["y"] }` | Inside `own`: every token except those with any of these segments, for the other component sharing the file. Tab excludes `group`, which Tab Group takes with `onlySegment`. |

A segment match is exact and position-independent: the token taxonomy only includes the levels a name needs, so the same level lands at different positions in different names, and a substring match would false-positive.

**Fallback.** An id with no entry in `map` tries `<id>.tokens.json` directly, the same fallback `index.html` uses.

**Cross-component aliases** resolve in three cases: `button` and `icon` always (via `foundational`), a basename with its own page via `resolve`, and a basename with no page of its own as a plain extra entry (`panel` lists `popup`). Anything else shows as `(unresolved)` rather than a silently wrong value.

## How to resolve a real token's value

The algorithm `resolve.py` uses for each row's top-level value, so a consumer reading only `token-api/` can reproduce it; `resolved/*.json` is this already done. A row's top-level value in `resolved/` is the branch the pick order below selects: in-content, light/default where a token has one; a token set only under high contrast is not set at the top level (see the `moz-toggle` note below). Dark and the other realms are published beside it where they differ, from a separate per-realm resolver; see "Realms in `resolved/`" below. Component and base token pages show these values for whichever theme is active.

1. **Build the shared lookup.** Flatten every non-`.nova.` `base/*.tokens.json` into a `"<basename>.<dotted.path>"` map keyed by each file's stem, then the `foundational` files from `components/` the same way.
2. **Layer Nova on top, in a separate, later pass.** Flatten every `base/*.nova.tokens.json`, and every `components/<name>.nova.tokens.json` for a `foundational` name, under its **non-nova** stem, overwriting matching keys.
3. **Add the component's own files.** Look up the id in `id-map.json`'s `map` (fall back to `[id]`). For each basename, merge `<basename>.tokens.json`, then `<basename>.nova.tokens.json` on top.
4. **Resolve a value.** Take the token's `nova` branch if it sets a normal-mode value, else `$value`. It does when, like upstream's build, it holds a literal, a `default`, or `light` and `dark`, at the top level or under `brand` or `platform`, or holds `nativeTheme`; a branch holding only high-contrast keys (`forcedColors`, `prefersContrast`) applies only in high-contrast mode, so `$value` stands (`toolbarbutton.outline.color.hover` stays `transparent`). If that value is itself theme-keyed (a Nova branch can be: `text.color.@base`'s is `{prefersContrast, nativeTheme, light, dark}`), reduce it by the same order `sync.py` uses (`default`, `brand`, `light`, `nativeTheme`, `forcedColors`, `platform`, `prefersContrast`, `dark`), skipping the high-contrast keys and any part that sets no normal-mode value, such as a `light` without its `dark`. If the result matches `^\{([^{}]+)\}$`, look the path up and repeat, taking the `nova` branch at every hop. Anything else is the answer.

> **Warning** Step 2 has to be its own pass. A nova file and its non-nova sibling write the same keys, so merging both in one pass leaves the winner depending on fetch order.

> **Warning** Don't skip the foundational half of step 2. `icon.color.@base` is `{color.gray.70}` in `icon.tokens.json` and `{text.color.@base}` in `icon.nova.tokens.json`, so skipping it hands every component resolving through `icon.*` the Proton value where Nova has its own.

> **Warning** Resolving `$value` alone silently shows Proton wherever a `nova` branch exists. `text.color.@base` is `{color.gray.100}`, a Proton grey, in `$value`, and `{color.violet-desaturated.90}` light / `{color.violet-desaturated.0}` dark in its Nova branch.

> **Note** A token whose only theme key is a high-contrast one still gets that value as `$value` in `components/`, from `sync.py`'s `pick_default`, since DTCG requires one; the full upstream value stays in `$extensions`. `resolved/` is the authority on its normal value: none. `moz-toggle`'s five `*.disabled` colours are the case today; upstream declares them only under `forced-colors`, and `moz-toggle.css` uses them only there, so `resolved/` gives them a top-level `{"value": null, "declared": false, "onlyIn": ["forcedColors"]}`. The site's in-page fallback, used only when `resolved/` cannot load, still shows the `$value`.

> **Note** The site shows a token's chrome value beside its in-content one wherever they differ, and the Linux default theme's behind "Other chrome values"; a base token page can filter to just those tokens. The ghost button text colours are the visible case: in-content `#161423`, chrome `currentColor`.

> **Note** A `moz-*` file also registers under its unprefixed name, because Firefox's own files refer to these components without the prefix (`moz-message-bar.tokens.json` contains `oklch(from {message-bar.icon.color} l c h / 20%)`). Flatten such a file a second time under the bare name for lookup only; the exported path keeps the real basename.

> **Note** A path missing from the map is reported unresolved rather than guessed, and a depth cap of 12 guards against a cycle.

Proton scale steps that Nova replaced are already removed at conversion, so a scale holds only steps that belong to it (see Maintaining).

## Light and dark

Values resolve for one theme at a time; the site's theme toggle re-renders the page with that theme's values from `resolved/` rather than swapping a stylesheet. A token's theme values live in `$extensions["org.mozilla.themes"]` as `light` and `dark` alongside `nativeTheme`, `forcedColors` and `prefersContrast`; `$value` is the fallback when a token has no themes block.

A value can change in dark mode three ways, and only the first is visible in the token's own definition:

1. **It declares its own `dark`.** `color.accent.primary.@base` is `{color.violet.50}` light and `{color.violet.30}` dark.
2. **It aliases something that does.** Resolution has to take the dark branch at *every* hop, or the last hop hands back a light value.
3. **Its value is relative to `currentColor`.** `text.color.deemphasized` is `color-mix(in srgb, currentColor 69%, transparent)`, the same string in both themes, rendering from whatever text colour is in force.

So "does this change in dark mode" can only be answered by a fully resolved value per theme. Primitives (`color.blue.50`, `space.small`, every `font.*` and `size.*`) have no theme variance; the semantic layer above them is where light and dark diverge.

## Realms in `resolved/`

Firefox resolves a token per realm, as upstream's `toolkit/themes/tools/token_resolve.py` names them: **in-content** pages load `tokens-shared.css` + `tokens-brand.css`, browser **chrome** loads `tokens-shared.css` + `tokens-platform.css`. `resolved/` adds a third, **chrome-native**: chrome without the in-app browser-theme layers, which is the Linux default theme (native theme) and any add-on theme, Alpenglow included. Chrome is the Windows and macOS default, and chrome under the built-in Light and Dark themes on any OS.

Each row keeps its top-level `value`, `chain` and `unresolvedRefs` (in-content, light; a row set in no realm has no `chain`, see "Not set" below) and may add:

```jsonc
"dark":   { "value": ..., "chain": [...], ... },   // in-content dark, only where it differs from light
"realms": {                                   // only where any realm differs from in-content
  "in-content":    { "light": {...}, "dark": {...} },
  "chrome":        { "light": {...}, "dark": {...} },
  "chrome-native": { "light": {...}, "dark": {...} }
}
```

- **Reading a value:** `realms[realm][scheme]`, else `dark` for dark, else the top-level entry. `realms["in-content"].light` always equals the top level, and `realms["in-content"].dark` equals `dark`.
- **Entries** hold only `value`, `chain`, `unresolvedRefs`, `substituted`, `declared` and `via`; `type` stays at the top level. "Differs" compares `substituted` where present, else `value`, never `chain`.
- **Not set in a realm:** `{"value": null, "declared": false}`, plus `"via": "--name"` when the value needs a token that realm does not declare. `moz-page-nav.margin.block.start` in both chrome realms is the case today: it is `var(--page-space-block-start)`, which only `tokens-brand.css` sets. A token set in no realm at all is undeclared at the top level too, keeping its `type` and naming in `onlyIn` the high-contrast keys it is set under.
- **`resolved/_base.json`** holds every base token (`<stem>.<path>`, 229 today) in the same shape.
- **Not covered:** these are the token sheets' values, not always the painted ones. Sheets that are not token sheets and consumer overrides are not read, and three `tab.text.color.*` rows reference tokens tab's id-map does not load, so they carry no blocks.
- **Edges** (`toolkit/modules/LightweightThemeConsumer.sys.mjs`):
  - An add-on theme sets some values inline from its own data, through `toolkitVariableMap` and `browser/themes/ThemeVariableMap.sys.mjs` (toolbar, field, panel, tab and sidebar colours among them), which override the chrome-native values here. A theme's experiment data can set any property, and load a whole stylesheet.
  - A Nova private window, outside permanent private browsing and with `browser.theme.dark-private-windows` on, swaps a default or in-app theme for the built-in private theme. Chrome there gets the in-app layer, on Linux too, plus that theme's inline values.
  - An AI window swaps in its own theme: the window gets the in-app layer, plus that theme's inline values.
  - A sidebar panel is a separate document. A token sheet imported into its shadow DOM (`sidebar-tab-row.css` imports `tab.tokens.css`) matches `:host` under any theme, but the native-theme switch every non-default theme sets (`forceNonNativeTheme`) applies only to the window's own document, so on Linux such a panel gets chrome-native's values under every theme, built-in Light and Dark included.
- **Checked against upstream** by `realm-check.py`, which runs upstream's own resolver over the generated sheets.

## The "In Figma" column

Every component page and every base token page answers one narrow question per row: does this CSS custom property name also exist as a variable in Mozilla's "Nova Styles (Experimental)" Figma file? A name-vs-name existence check, not "can this value be traced back to Figma".

**Always the Figma REST API directly, never Supernova**, a standing rule for this project family: Supernova's sync of this design system has known gaps.

| Names compared as lowercase word tuples | Result |
| --- | --- |
| same words, same order | `yes` |
| same words, different order | `yes`, `matchType: "reordered"` |
| anything else | `no` |

- **Strictly two states.** A near miss (one word off) is still `no`, recorded with `matchType: "near-miss"` and the close variable in `matchedPath` as a diagnostic only. Hedging on it would hide the drift this check exists to surface.
- **No alias-chain following.** `--box-button-background-color` is `no` even though it resolves through `button/background/color/menu`: a match through a differently-named variable answers a different question. The Figma vs code page below does follow chains, on purpose, because it asks whether values agree, not whether a name exists.
- **`ignoreFigma` is a caveat, not a status.** A base token that upstream marks `$extensions["org.mozilla.meta"].ignoreFigma` keeps its real `yes`/`no` and carries the reason as `valueCaveat`, shown in a `yes` cell's tooltip. Component-level flags (`card.border.color`'s, for one) are not carried into the map yet: `figma-check.py` reads caveats from `base/` only. These are the tokens whose value cannot round-trip to Figma; the [FAQ](../FAQ.md) explains why.
- **Three kinds of `no` are expected:** near misses; names in families the Figma file covers only in part, the largest group; and families it has no variables for at all, such as sidebar, tabs-navbar and breadcrumb.

`figma-token-map.json`'s `counts` block has the current totals. How to regenerate the column is on Maintaining.

## Figma vs code values

The site's "Figma vs code" page sorts every name into one of five sections: values that disagree, missing in Figma, missing in code, couldn't compare, and values that match. `figma-diff.py` writes it to `figma-diff.json` from `resolved/`, the dump's values and the map's `matchedPath`. Its comparison rules are listed in the JSON and on the page, so they are not repeated here. In short:

- **Each component is compared in its own realm.** `component-realms.json` lists the chrome components, each with where upstream uses its tokens; everything else, base tokens included, is in-content. A property defined by both a chrome and an in-content component is compared in-content. Figma has one Light and one Dark value per colour and no chrome or in-content axis. A row is compared in its own realm. A colour that matches there but whose other realm's code value differs gets a note; a chrome group that differs only because code splits the realms is labelled so.
- **Anything no rule covers is "not comparable", with the reason, never "same".** The page lists these under "Couldn't compare", grouped by reason, because nobody has confirmed they match. Chrome sizes given in rem are not compared: chrome's rem base follows the OS font, and the only px values for it come from Figma. Chrome sizes in px are.
- **Differences are grouped by cause**: the deepest token in code's chain whose own Figma match is on the row's Figma chain and differs, so one fix moves the whole group. Otherwise a row is its own cause. A shadow's cause is the Figma part that differs, like `box-shadow/level-2/shadow-2/blur`. Both alias chains are shown. When that token matches Figma in-content and differs only in chrome, the group says so: code gives it two values and Figma has one, so either Figma needs a chrome value or code drops the split.
- **Done is measured, not marked.** A row leaves the list when a later pull and sync compare it as the same. An intentional difference goes in `figma-diff-exceptions.json` with a reason, keyed by cause, scheme and both values, so it stops applying when either value changes; `figma-diff.py` fails while an exception matches nothing.
- **Whole shadows are compared through their parts.** Figma keeps each shadow as `<name>/shadow-M/{x,y,blur,spread,color}` variables, bound into its effect style; code has one composite `box-shadow`. Layer M of code is compared with `shadow-M`, in light and dark. The In Figma column still marks the whole-shadow name `no`, since it checks names only.
- **"Missing in Figma"** lists every CSS property the In Figma column marks `no`, by component, except shadows compared through their parts. A near miss is shown as context, not as a rename: `--badge-border-width` near `border/width` means Figma has only the shared token and no badge one.
- **"Missing in code"** lists Figma variables no tracked CSS name matches, after leaving out hidden variables, helpers, remote copies, collections the page does not compare, and the parts of shadows it compares whole. Absent from this repo's names is not the same as absent from Firefox.

## Files

| File | What it is |
|---|---|
| `base/*.tokens.json` | Converted central base tokens, `.nova.` variants included. |
| `components/*.tokens.json` | Every component-level file, central and colocated, by basename. `sync-manifest.json`'s `source_paths` records where each came from. |
| `id-map.json` | Component id to token basename(s), plus the `foundational` list. |
| `resolve.py`, `resolved/*.json` | Pre-resolved export: every value already walked to its literal, per realm and scheme where they differ; `_base.json` holds the base tokens. Derived, not a source of truth. |
| `realm-check.py` | Read-only check of `resolved/` against upstream's own token resolver at the synced commit. |
| `sync.py` | The fetch and convert script. |
| `sync-manifest.json` | Last sync's record: commit, timestamp, counts, `source_paths`, every `$type`-omitted and meta-flagged token. |
| `sync-report.py` | Writes a gitignored `sync-report.html` of every token change since the last commit; while it exists, the local site's nav shows it as "Last sync report"; the published site never has it. |
| `schema.json` | The `base/`/`components/` tree as a draft 2020-12 JSON Schema, enforced by `validate-schemas.py`. |
| `figma-variables-dump.json`, `figma-dump.py`, `figma-check.py`, `figma-token-map.json` | The "In Figma" column: a REST snapshot of the Figma file with its values, the script that converts the raw response into it, the local matcher, and the map the site fetches. |
| `figma-diff.py`, `figma-diff.json`, `figma-diff-exceptions.json`, `component-realms.json` | The Figma vs code page: the value comparison, its output, intentional differences, and which components are chrome. |

**`resolved/` leaves embedded references alone.** A value holding a reference inside a longer string (`{border.width} solid {button.border.color.@base}`) is not substituted; only a value that is entirely one alias is walked. Each such token carries an `unresolvedRefs` array naming the references still in its `value`, and `substituted`, the same string with each reference replaced by its own resolved value, where this repo can resolve them all.

**Not covered:** composite values are not decomposed into DTCG's structured `border`/`shadow` types, and there is no general cross-component alias resolution beyond `id-map.json`.
