"""
Edit AI - backend gratuito.
Pedido -> Gemini planeja -> busca clipes -> baixa -> corta -> junta (+ música) -> MP4 vertical.
"""
import glob
import json
import os
import random
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

import requests
import yt_dlp
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

# ---------- Configuração (variáveis de ambiente) ----------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "")
APP_TOKEN = os.getenv("APP_TOKEN", "")  # opcional: protege o servidor
MAX_VIDEO_SECONDS = int(os.getenv("MAX_VIDEO_SECONDS", "45"))

BASE = Path(__file__).parent
WORK = Path("/tmp/work")
OUT = Path("/tmp/outputs")
MUSIC_DIR = BASE / "music"
WORK.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

JOBS: dict = {}
LOCK = threading.Semaphore(1)  # 1 edit por vez (servidor grátis é fraco)

app = FastAPI(title="Edit AI")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class JobIn(BaseModel):
    prompt: str


# ---------- Ferramentas ----------
def log(job, msg):
    job["log"].append(msg)
    print(msg, flush=True)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-400:])
    return r.stdout


def tool_plan(prompt: str, job=None) -> dict:
    """Cérebro: Gemini decide buscas, quantidade e tamanho dos cortes."""
    default = {
        "title": prompt,
        "queries": [f"{prompt} skills", f"{prompt} goals", f"{prompt} highlights"],
        "clips": 8,
        "clip_seconds": 3.0,
    }
    if not GEMINI_API_KEY:
        if job:
            log(job, "Sem GEMINI_API_KEY: usando plano padrão")
        return default

    instr = (
        "Você é um editor de vídeo profissional de edits (estilo TikTok/Reels). "
        "Dado o pedido, responda SOMENTE um JSON com: "
        '"title" (string curta), '
        '"queries" (lista de 3 a 4 buscas de YouTube em inglês, variadas, para achar '
        "os melhores momentos/clipes de alta qualidade), "
        '"clips" (inteiro 6 a 12, quantidade de cortes), '
        '"clip_seconds" (número 2 a 4, duração de cada corte).'
    )
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )
    body = {
        "contents": [{"parts": [{"text": f"{instr}\n\nPedido: {prompt}"}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    try:
        r = requests.post(url, json=body, timeout=40)
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        data = json.loads(text)
        queries = [str(q) for q in data.get("queries", [])][:4] or default["queries"]
        return {
            "title": str(data.get("title", prompt))[:80],
            "queries": queries,
            "clips": max(4, min(int(data.get("clips", 8)), 14)),
            "clip_seconds": max(1.5, min(float(data.get("clip_seconds", 3)), 5)),
        }
    except Exception as e:
        if job:
            log(job, f"Gemini falhou ({str(e)[:150]}). Usando plano padrão.")
        return default


def tool_search_youtube(query: str, n: int = 6) -> list:
    opts = {"quiet": True, "extract_flat": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(f"ytsearch{n}:{query}", download=False)
    urls = []
    for e in (info or {}).get("entries", []):
        dur = e.get("duration")
        if e.get("url") and (dur is None or dur <= 900):
            urls.append(e["url"])
    return urls


def tool_download_youtube(url: str, folder: Path):
    opts = {
        "format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720]/b",
        "outtmpl": str(folder / "%(id)s.%(ext)s"),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "max_filesize": 150 * 1024 * 1024,
        "socket_timeout": 20,
        "retries": 2,
    }
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=True)
    files = glob.glob(str(folder / f"{info['id']}.*"))
    return files[0] if files else None


def tool_pexels(query: str, folder: Path, n: int = 3) -> list:
    if not PEXELS_API_KEY:
        return []
    r = requests.get(
        "https://api.pexels.com/videos/search",
        params={"query": query, "per_page": n, "orientation": "portrait"},
        headers={"Authorization": PEXELS_API_KEY},
        timeout=20,
    )
    r.raise_for_status()
    paths = []
    for v in r.json().get("videos", []):
        files = [f for f in v["video_files"] if f.get("width") and f["width"] <= 1080]
        if not files:
            continue
        best = max(files, key=lambda f: f["width"])
        p = folder / f"pexels_{v['id']}.mp4"
        with requests.get(best["link"], stream=True, timeout=60) as dl:
            dl.raise_for_status()
            with open(p, "wb") as fh:
                for chunk in dl.iter_content(1 << 20):
                    fh.write(chunk)
        paths.append(str(p))
    return paths


def duration_of(path: str) -> float:
    out = run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", path,
    ])
    return float(out.strip())


def tool_cut(src: str, dst: str, seconds: float):
    """Corta um trecho e formata em 1080x1920 (vertical) com fundo desfocado."""
    d = duration_of(src)
    if d <= seconds + 1:
        start = 0.0
    else:
        start = random.uniform(d * 0.1, max(d * 0.1, d * 0.9 - seconds))
    vf = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=25:5,setsar=1[bg];"
        "[0:v]scale=1080:-2:force_original_aspect_ratio=decrease,setsar=1[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=30,"
        f"fade=t=in:st=0:d=0.15,fade=t=out:st={max(seconds - 0.15, 0):.2f}:d=0.15[v]"
    )
    run([
        "ffmpeg", "-y", "-ss", f"{start:.2f}", "-i", src, "-t", f"{seconds:.2f}",
        "-filter_complex", vf, "-map", "[v]", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
        "-pix_fmt", "yuv420p", dst,
    ])


def tool_join(segments: list, dst: str, folder: Path):
    lst = folder / "list.txt"
    lst.write_text("".join(f"file '{s}'\n" for s in segments))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", dst])


def tool_add_music(video: str, dst: str):
    tracks = [p for p in MUSIC_DIR.glob("*") if p.suffix.lower() in (".mp3", ".m4a", ".wav")]
    if not tracks:
        shutil.copy(video, dst)
        return False
    total = duration_of(video)
    run([
        "ffmpeg", "-y", "-i", video, "-stream_loop", "-1", "-i", str(random.choice(tracks)),
        "-map", "0:v", "-map", "1:a", "-t", f"{total:.2f}",
        "-af", f"afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", dst,
    ])
    return True


# ---------- Agente (orquestra as ferramentas) ----------
def download_sources(job, plan, prompt, folder):
    sources = []
    job["status"] = "baixando"
    for q in plan["queries"]:
        if len(sources) >= 6:
            break
        try:
            urls = tool_search_youtube(q, 4)
        except Exception as e:
            log(job, f"Busca falhou ({q}): {str(e)[:120]}")
            continue
        for u in urls[:2]:
            try:
                p = tool_download_youtube(u, folder)
                if p:
                    sources.append(p)
                    log(job, f"Baixado {len(sources)}")
            except Exception as e:
                log(job, f"Download falhou: {str(e)[:120]}")
            if len(sources) >= 6:
                break
    if len(sources) < 2:
        log(job, "YouTube bloqueou ou falhou. Tentando Pexels...")
        try:
            sources += tool_pexels(prompt, folder, 5)
        except Exception as e:
            log(job, f"Pexels falhou: {str(e)[:120]}")
    return sources


def run_job(job_id: str, prompt: str, uploaded=None):
    job = JOBS[job_id]
    folder = WORK / job_id
    folder.mkdir(parents=True, exist_ok=True)
    with LOCK:
        try:
            job["status"] = "planejando"
            plan = tool_plan(prompt, job)
            log(job, f"Plano: {plan['clips']} cortes de {plan['clip_seconds']}s")

            if uploaded:
                sources = list(uploaded)
                log(job, f"Usando {len(sources)} vídeo(s) enviado(s) por você")
            else:
                log(job, "Buscas: " + " | ".join(plan["queries"]))
                sources = download_sources(job, plan, prompt, folder)

            if not sources:
                raise RuntimeError(
                    "Não consegui baixar nenhum vídeo. O YouTube bloqueia servidores. "
                    "Envie seus próprios vídeos pelo botão de enviar."
                )

            job["status"] = "editando"
            seconds = plan["clip_seconds"]
            n = min(plan["clips"], int(MAX_VIDEO_SECONDS // seconds))
            segments = []
            for i in range(n):
                src = sources[i % len(sources)]
                seg = str(folder / f"seg_{i}.mp4")
                try:
                    tool_cut(src, seg, seconds)
                    segments.append(seg)
                except Exception as e:
                    log(job, f"Corte {i} falhou: {str(e)[:120]}")
            if not segments:
                raise RuntimeError("Falha ao cortar os vídeos.")

            job["status"] = "finalizando"
            joined = str(folder / "joined.mp4")
            tool_join(segments, joined, folder)
            final = OUT / f"{job_id}.mp4"
            with_music = tool_add_music(joined, str(final))
            log(job, "Música adicionada" if with_music else "Sem música (pasta music/ vazia)")

            job["video"] = f"/videos/{job_id}.mp4"
            job["status"] = "pronto"
        except Exception as e:
            job["status"] = "erro"
            job["error"] = str(e)[:400]
            log(job, f"ERRO: {job['error']}")
        finally:
            shutil.rmtree(folder, ignore_errors=True)


# ---------- API ----------
def check_token(token):
    if APP_TOKEN and token != APP_TOKEN:
        raise HTTPException(401, "Token inválido")


@app.get("/health")
def health():
    return {
        "ok": True,
        "gemini": bool(GEMINI_API_KEY),
        "pexels": bool(PEXELS_API_KEY),
        "ffmpeg": shutil.which("ffmpeg") is not None,
    }


@app.post("/jobs")
def create_job(body: JobIn, x_token: str = Header(default="")):
    check_token(x_token)
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(400, "Prompt vazio")
    job_id = uuid.uuid4().hex[:10]
    JOBS[job_id] = {"id": job_id, "status": "na fila", "log": [], "video": None,
                    "error": None, "created": time.time()}
    threading.Thread(target=run_job, args=(job_id, prompt), daemon=True).start()
    return {"id": job_id}


@app.post("/jobs/upload")
def create_job_upload(
    prompt: str = Form(...),
    files: list[UploadFile] = File(...),
    x_token: str = Header(default=""),
):
    check_token(x_token)
    job_id = uuid.uuid4().hex[:10]
    folder = WORK / job_id
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for i, f in enumerate(files[:8]):
        ext = Path(f.filename or "").suffix.lower() or ".mp4"
        dest = folder / f"up_{i}{ext}"
        with open(dest, "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved.append(str(dest))
    if not saved:
        raise HTTPException(400, "Nenhum vídeo enviado")
    JOBS[job_id] = {"id": job_id, "status": "na fila", "log": [], "video": None,
                    "error": None, "created": time.time()}
    threading.Thread(target=run_job, args=(job_id, prompt.strip() or "edit", saved),
                     daemon=True).start()
    return {"id": job_id}


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job não encontrado")
    return job


@app.get("/videos/{name}")
def get_video(name: str):
    p = OUT / Path(name).name
    if not p.exists():
        raise HTTPException(404, "Vídeo não encontrado")
    return FileResponse(p, media_type="video/mp4", filename=p.name)


@app.get("/", response_class=HTMLResponse)
def home():
    return (BASE / "index.html").read_text(encoding="utf-8")
