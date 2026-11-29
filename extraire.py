#!/usr/bin/env python3
"""Extrait une recette d'un post / reel Instagram et l'écrit dans recettes/<code>.json + .jpg.

Usage : python extraire.py https://www.instagram.com/reel/XXXX/

Étapes : téléchargement (yt-dlp) -> images de la vidéo (ffmpeg) -> transcription du son
(faster-whisper) -> rédaction de la recette par Claude (légende + transcription + images)
-> photo du plat fini extraite de la vidéo.
Nécessite ANTHROPIC_API_KEY dans l'environnement.
"""
import base64, datetime, glob, html, json, os, re, subprocess, sys, tempfile, urllib.request

import anthropic

ROOT = os.path.dirname(os.path.abspath(__file__))
CATEGORIES = ["Entrée", "Plat", "Dessert", "Sauce", "Végétarien", "Weight Watcher", "Faible calories"]
MAX_FRAMES = 24
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


def log(*a):
    print("•", *a, flush=True)


def shortcode(url):
    m = re.search(r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", url)
    if not m:
        sys.exit(f"Lien Instagram non reconnu : {url}")
    return m.group(1)


def download(url, work):
    """Renvoie (légende, auteur, chemin vidéo ou None, url image ou None)."""
    try:
        import yt_dlp
        opts = {"outtmpl": f"{work}/video.%(ext)s", "format": "best[ext=mp4]/best",
                "quiet": True, "no_warnings": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
        if info.get("_type") == "playlist" and info.get("entries"):  # carrousel
            info = {**info["entries"][0], "description": info.get("description") or info["entries"][0].get("description")}
        vids = glob.glob(f"{work}/video.*")
        return (info.get("description") or "", info.get("uploader") or info.get("channel") or "",
                vids[0] if vids else None, info.get("thumbnail"))
    except Exception as e:  # repli : métadonnées publiques de la page
        log(f"yt-dlp a échoué ({e.__class__.__name__}: {e}) – repli sur la page publique")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR,fr"})
    page = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
    meta = lambda p: html.unescape((re.search(rf'<meta property="{p}" content="([^"]*)"', page) or [None, ""])[1])
    caption = meta("og:title") or meta("og:description")
    video = None
    m = re.search(r'"(?:video_url|url)":"(https:[^"]+?\.mp4[^"]*)"', page)
    if m:
        vurl = m.group(1).replace("\\u0026", "&").replace("\\/", "/")
        video = f"{work}/video.mp4"
        urllib.request.urlretrieve(vurl, video)
    return caption, "", video, meta("og:image") or None


def duration(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                         capture_output=True, text=True).stdout.strip()
    return float(out or 0)


def frames(video, work, dur):
    step = max(2.0, dur / MAX_FRAMES)
    os.makedirs(f"{work}/f", exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-vf", f"fps=1/{step},scale=480:-2", "-q:v", "4",
                    f"{work}/f/%03d.jpg"], check=True)
    files = sorted(glob.glob(f"{work}/f/*.jpg"))
    return [(round(i * step + step / 2, 1), f) for i, f in enumerate(files)]


def transcribe(video):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return ""
    model = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
    segs, info = model.transcribe(video, vad_filter=True)
    lines = [f"[{s.start:.0f}s] {s.text.strip()}" for s in segs]
    log(f"transcription : {len(lines)} segments, langue {info.language}")
    return "\n".join(lines)


SCHEMA = {
    "type": "object",
    "properties": {
        "is_recipe": {"type": "boolean"},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "quantity": {"type": "string"},
        "preparationTime": {"type": "string"},
        "cookingTime": {"type": "string"},
        "totalTime": {"type": "string"},
        "ingredients": {"type": "array", "items": {"type": "string"}},
        "instructions": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
        "categories": {"type": "array", "items": {"type": "string", "enum": CATEGORIES}},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "hero_frame": {"type": "integer"},
    },
    "required": ["is_recipe", "title", "description", "quantity", "preparationTime", "cookingTime", "totalTime",
                 "ingredients", "instructions", "notes", "categories", "keywords", "hero_frame"],
    "additionalProperties": False,
}

SYSTEM = """Tu transformes une vidéo de recette Instagram en fiche recette claire, en français.
Tu reçois la légende du post, la transcription horodatée de ce qui est dit, et des images numérotées de la vidéo.

- Ingrédients : un par ligne, avec quantité et unité (« 1,2 kg de paleron de bœuf »). Reprends les quantités de la légende ou de la transcription ; ajoute les ingrédients vus ou cités mais absents de la liste (beurre, sel…) sans inventer de quantité.
- Instructions : étapes numérotées (« 1. … »), dans l'ordre de la vidéo, avec les détails utiles qui y sont dits ou montrés (feu, durée, texture attendue, astuces du chef).
- Temps : préparation et cuisson lisibles (« 30 min », « 3 h ») ; totalTime en minutes, chiffres seuls (« 210 »). Chaîne vide si inconnu.
- quantity : nombre de personnes ou de pièces (« 4 personnes »), vide si inconnu.
- description : une phrase qui présente le plat et cite l'auteur.
- notes : ce qui est incertain ou déduit (et d'où vient l'info), conseils de service, variantes évoquées. Pas de promotion (livres, abonnements).
- categories : parmi la liste autorisée, seulement celles qui s'appliquent.
- hero_frame : numéro de l'image qui montre le mieux le plat fini, net, sans visage si possible.
- is_recipe : false si le post n'est pas une recette (remplis alors le reste au mieux)."""


def ask_claude(caption, author, transcript, frame_list):
    client = anthropic.Anthropic()
    content = [{"type": "text", "text": f"Auteur : {author or 'inconnu'}\n\nLégende du post :\n{caption or '(vide)'}\n\n"
                                       f"Transcription :\n{transcript or '(pas de son exploitable)'}"}]
    for i, (t, f) in enumerate(frame_list, 1):
        with open(f, "rb") as fh:
            data = base64.standard_b64encode(fh.read()).decode()
        content.append({"type": "text", "text": f"Image {i} (≈{t:.0f} s)"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}})
    content.append({"type": "text", "text": "Rédige la fiche recette."})

    resp = client.beta.messages.create(
        model="claude-opus-5-5",
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": content}],
    )
    if resp.stop_reason == "refusal":
        sys.exit("Claude a refusé la demande.")
    if resp.stop_reason == "max_tokens":
        sys.exit("Réponse tronquée (max_tokens).")
    text = next(b.text for b in resp.content if b.type == "text")
    log(f"Claude : {resp.usage.input_tokens} jetons en entrée, {resp.usage.output_tokens} en sortie")
    return json.loads(text)


def main():
    url = sys.argv[1].strip()
    code = shortcode(url)
    url = f"https://www.instagram.com/p/{code}/"
    work = tempfile.mkdtemp()
    log("téléchargement", url)
    caption, author, video, thumb = download(url, work)
    log(f"légende : {len(caption)} caractères, vidéo : {'oui' if video else 'non'}")

    frame_list, transcript = [], ""
    if video:
        dur = duration(video)
        frame_list = frames(video, work, dur)
        log(f"{len(frame_list)} images extraites ({dur:.0f} s)")
        transcript = transcribe(video)
    elif thumb:
        urllib.request.urlretrieve(thumb, f"{work}/thumb.jpg")
        frame_list = [(0, f"{work}/thumb.jpg")]

    r = ask_claude(caption, author, transcript, frame_list)
    if not r.pop("is_recipe"):
        log("attention : Claude estime que ce post n'est pas une recette")

    out_img = os.path.join(ROOT, "recettes", f"{code}.jpg")
    hero = min(max(r.pop("hero_frame"), 1), len(frame_list)) if frame_list else 0
    if video and hero:
        t = frame_list[hero - 1][0]
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", video, "-frames:v", "1", "-q:v", "3",
                        out_img], check=True)
    elif frame_list:
        os.replace(frame_list[0][1], out_img)

    r["url"] = url
    r["added"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with open(os.path.join(ROOT, "recettes", f"{code}.json"), "w", encoding="utf-8") as fh:
        json.dump(r, fh, ensure_ascii=False, indent=2)
    log(f"recette « {r['title']} » écrite : recettes/{code}.json")


if __name__ == "__main__":
    main()
