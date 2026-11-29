#!/usr/bin/env python3
"""Génère le site des recettes (GitHub Pages) à partir de recettes/*.json.

Chaque recette recettes/<slug>.json (+ recettes/<slug>.jpg) devient docs/<slug>/index.html,
avec les données schema.org/Recipe en JSON-LD : c'est ce que lit
« Ajouter depuis internet » dans My Recipe Box.

Usage : python3 build_site.py https://<utilisateur>.github.io/<depot>
"""
import json, sys, re, html, shutil, pathlib

BASE = sys.argv[1].rstrip("/")
ROOT = pathlib.Path(__file__).parent
SRC, OUT = ROOT / "recettes", ROOT / "docs"


def iso_minutes(txt):
    """'3 h' / '30 min' / '1 h 30' / '210' -> 'PT3H30M' (ou None)."""
    if not txt:
        return None
    t = str(txt).lower()
    if re.fullmatch(r"\s*\d+\s*", t):
        m = int(t)
    else:
        h = re.search(r"(\d+)\s*h", t)
        mn = re.search(r"(\d+)\s*(?:min|$)", t.split("h")[-1] if "h" in t else t)
        m = (int(h.group(1)) * 60 if h else 0) + (int(mn.group(1)) if mn else 0)
    return f"PT{m // 60}H{m % 60}M" if m else None


def page(slug, r):
    url = f"{BASE}/{slug}/"
    img = f"{BASE}/{slug}/{slug}.jpg"
    steps = [re.sub(r"^\d+\.\s*", "", s) for s in r["instructions"]]
    ld = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": r["title"],
        "description": r.get("description", ""),
        "image": [img],
        "url": url,
        "recipeYield": r.get("quantity", ""),
        "prepTime": iso_minutes(r.get("preparationTime")),
        "cookTime": iso_minutes(r.get("cookingTime")),
        "totalTime": iso_minutes(r.get("totalTime")),
        "recipeCategory": ", ".join(r.get("categories", [])),
        "keywords": ", ".join(r.get("keywords", [])),
        "recipeIngredient": r["ingredients"],
        "recipeInstructions": [{"@type": "HowToStep", "text": s} for s in steps],
        "isBasedOn": r.get("url", ""),
    }
    ld = {k: v for k, v in ld.items() if v}
    # « < » échappé : un texte de recette contenant </script> ne peut pas injecter de code dans la page.
    ld_json = json.dumps(ld, ensure_ascii=False, indent=1).replace("<", "\\u003c")
    e = html.escape
    times = " · ".join(
        f"{lab} : {e(r[k])}" for lab, k in
        [("Portions", "quantity"), ("Préparation", "preparationTime"), ("Cuisson", "cookingTime")] if r.get(k)
    )
    return f"""<!doctype html>
<html lang="fr"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{e(r['title'])}</title>
<meta name="description" content="{e(r.get('description', ''))}">
<meta property="og:type" content="article">
<meta property="og:title" content="{e(r['title'])}">
<meta property="og:description" content="{e(r.get('description', ''))}">
<meta property="og:image" content="{img}">
<meta property="og:url" content="{url}">
<script type="application/ld+json">
{ld_json}
</script>
<style>
body{{font:17px/1.55 system-ui,sans-serif;max-width:680px;margin:0 auto;padding:16px;color:#222;background:#fffdf8}}
img{{width:100%;max-height:420px;object-fit:cover;border-radius:12px}}
h1{{margin:.6em 0 .2em}} .meta{{color:#666}} li{{margin:.3em 0}}
@media (prefers-color-scheme:dark){{body{{color:#eee;background:#1b1a18}} .meta{{color:#aaa}}}}
</style>
</head><body>
<img src="{slug}.jpg" alt="{e(r['title'])}">
<h1>{e(r['title'])}</h1>
<p class="meta">{times}</p>
<p>{e(r.get('description', ''))}</p>
<h2>Ingrédients</h2>
<ul>{''.join(f'<li>{e(i)}</li>' for i in r['ingredients'])}</ul>
<h2>Préparation</h2>
<ol>{''.join(f'<li>{e(s)}</li>' for s in steps)}</ol>
{f"<h2>Notes</h2><p>{e(r['notes'])}</p>" if r.get('notes') else ''}
{f'<p class="meta">Source : <a href="{e(r["url"])}">{e(r["url"])}</a></p>' if r.get('url') else ''}
</body></html>
"""


OUT.mkdir(exist_ok=True)
(OUT / ".nojekyll").write_text("")
(OUT / "robots.txt").write_text("User-agent: *\nDisallow: /\n")
items = []
recipes = [(f.stem, json.load(open(f, encoding="utf-8"))) for f in SRC.glob("*.json")]
recipes.sort(key=lambda x: x[1].get("added", ""), reverse=True)  # plus récentes en premier
for slug, r in recipes:
    d = OUT / slug
    d.mkdir(exist_ok=True)
    (d / "index.html").write_text(page(slug, r), encoding="utf-8")
    if (SRC / f"{slug}.jpg").exists():
        shutil.copy(SRC / f"{slug}.jpg", d / f"{slug}.jpg")
    items.append(f'<li><a href="{slug}/">{html.escape(r["title"])}</a></li>')
(OUT / "index.html").write_text(
    '<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="robots" content="noindex,nofollow">'
    '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Recettes</title>'
    '<style>body{font:17px/1.6 system-ui,sans-serif;max-width:680px;margin:0 auto;padding:16px}</style>'
    f'</head><body><h1>Recettes</h1><p><a href="ajouter/">+ Ajouter une recette</a></p><ul>{"".join(items)}</ul></body></html>', encoding="utf-8")
print(f"{len(items)} recette(s) générée(s) dans {OUT}")
