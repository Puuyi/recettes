#!/usr/bin/env python3
"""Extrait une recette d'un post / reel Instagram et l'écrit dans recettes/<code>.json + .jpg.

Usage : python extraire.py https://www.instagram.com/reel/XXXX/

Étapes : téléchargement (yt-dlp) -> images de la vidéo (ffmpeg) -> transcription du son
(faster-whisper) -> rédaction de la recette par Claude (légende + transcription + images)
-> photo du plat fini extraite de la vidéo.
Nécessite Claude Code (commande claude) connecté à un abonnement Claude (CLAUDE_CODE_OAUTH_TOKEN).
"""
import datetime, glob, html, json, os, re, shutil, subprocess, sys, tempfile, unicodedata, urllib.request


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


def slugify(title):
    t = title.lower().replace("œ", "oe").replace("æ", "ae")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")[:60]


def find_slug(url, title, code):
    """Réutilise le nom d'une recette déjà extraite du même post, sinon dérive un nom du titre."""
    for f in glob.glob(os.path.join(ROOT, "recettes", "*.json")):
        try:
            if json.load(open(f, encoding="utf-8")).get("url") == url:
                return os.path.splitext(os.path.basename(f))[0]
        except (OSError, ValueError):
            pass
    return slugify(title) or code


def duration(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                         capture_output=True, text=True).stdout.strip()
    return float(out or 0)


def frames(video, work, dur):
    step = max(2.0, dur / MAX_FRAMES)
    os.makedirs(f"{work}/f", exist_ok=True)
    # Chaque image est extraite à un instant précis : la photo finale (même instant, pleine taille)
    # est ainsi exactement celle que Claude a choisie.
    out, t, i = [], step / 2, 1
    while t < dur:
        f = f"{work}/f/{i:03d}.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1",
                        "-vf", "scale=480:-2", "-q:v", "4", f], check=True)
        if os.path.exists(f):
            out.append((round(t, 2), f))
        t, i = t + step, i + 1
    return out


def transcribe(video):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return ""
    import numpy as np
    # Décodage du son par ffmpeg (16 kHz mono) : évite la dépendance de faster-whisper à PyAV.
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    if not raw:
        log("pas de piste audio")
        return ""
    audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    try:
        model = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
        segs, info = model.transcribe(audio, vad_filter=True)
        lines = [f"[{s.start:.0f}s] {s.text.strip()}" for s in segs]
    except Exception as e:  # la recette peut se faire sans le son
        log(f"transcription impossible ({e.__class__.__name__}: {e})")
        return ""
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


def ask_claude(caption, author, transcript, frame_list, work):
    """Appelle Claude Code (claude -p) avec l'abonnement Claude : aucun coût par recette."""
    imgs = []
    for i, (t, f) in enumerate(frame_list, 1):
        dst = os.path.join(work, f"image_{i:02d}_{t:.0f}s.jpg")
        shutil.copyfile(f, dst)
        imgs.append(f"- Image {i} (≈{t:.0f} s) : {os.path.basename(dst)}")
    with open(os.path.join(work, "post.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"Auteur : {author or 'inconnu'}\n\nLégende du post :\n{caption or '(vide)'}\n\n"
                 f"Transcription :\n{transcript or '(pas de son exploitable)'}\n")
    prompt = (SYSTEM + "\n\nDans le dossier courant : post.txt (légende et transcription) et les images de la vidéo :\n"
              + "\n".join(imgs) + "\n\nLis post.txt puis regarde toutes les images, et rédige la fiche recette.")
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
           # Sécurité : la légende d'un post est un texte inconnu qui pourrait contenir des instructions.
           # Claude ne peut donc que lire, et seulement les fichiers du dossier de travail (pas /proc, pas ~).
           "--tools", "Read", "--allowedTools", "Read(./**)",
           "--disallowedTools", "Read(/proc/**)", "Read(/home/**)", "Read(~/**)", "Read(/etc/**)",
           "--permission-prompts", "none",
           "--model", os.environ.get("CLAUDE_MODEL", "opus"),
           "--max-turns", "60", "--no-session-persistence"]
    # Environnement minimal : seul le jeton Claude est transmis (nettoyé des retours à la ligne).
    token = "".join(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").split())
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ}
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    p = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=900)
    leak = re.compile(r"sk-ant-|github_pat_|gh[pousr]_[A-Za-z0-9]{20}")
    if (token and token[-12:] in p.stdout) or leak.search(p.stdout):
        sys.exit("Réponse bloquée : elle semble contenir un jeton secret. Rien n'est publié.")
    if p.returncode != 0:
        sys.exit(f"Claude Code a échoué :\n{p.stderr[-2000:]}\n{p.stdout[-2000:]}")
    out = json.loads(p.stdout)
    data = out.get("structured_output")
    if data is None:  # repli : JSON dans le texte de la réponse
        m = re.search(r"\{.*\}", out.get("result", ""), re.S)
        if not m:
            sys.exit(f"Réponse inattendue de Claude :\n{p.stdout[-2000:]}")
        data = json.loads(m.group(0))
    log(f"Claude : {out.get('num_turns', '?')} tours")
    return data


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

    r = ask_claude(caption, author, transcript, frame_list, work)
    if not r.pop("is_recipe"):
        log("attention : Claude estime que ce post n'est pas une recette")

    slug = find_slug(url, r["title"], code)
    out_img = os.path.join(ROOT, "recettes", f"{slug}.jpg")
    hero = min(max(r.pop("hero_frame"), 1), len(frame_list)) if frame_list else 0
    if video and hero:
        t = frame_list[hero - 1][0]
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", "-q:v", "3",
                        out_img], check=True)
    elif frame_list:
        os.replace(frame_list[0][1], out_img)

    r["url"] = url
    r["added"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with open(os.path.join(ROOT, "recettes", f"{slug}.json"), "w", encoding="utf-8") as fh:
        json.dump(r, fh, ensure_ascii=False, indent=2)
    log(f"recette « {r['title']} » écrite : recettes/{slug}.json")
    if os.environ.get("GITHUB_OUTPUT"):  # pour que le workflow connaisse l'adresse de la page
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"slug={slug}\ntitle={r['title']}\n")


if __name__ == "__main__":
    main()
