"""Meme Referans — reference library of 'white band + caption on top, meme scene below'
Shorts thumbnails from the channels tracked on abd-le-saat.vercel.app.

Two modes:
  publisher  the one PC that owns the archive (DATA/publisher.json exists). It runs the daily update and
             pushes a copy of the archive to the public GitHub repo REPO.
  mirror     every other machine / cloud sandbox. Reads index.json from GitHub (re-synced every 30 min),
             downloads thumbnails on demand. Never updates anything. `clip-setup` (once, ~1.2 GB) downloads
             the ready-made clip matching data; after that every search fetches only what is new.

Commands:
  update              [publisher] daily job: refresh channels, fetch new thumbnails, OCR, prune, publish
  backfill            [publisher] first-time fill (uses yt-dlp flat listing, dates estimated)
  reocr [--all]       [publisher] OCR pending thumbnails (or redo analysis + OCR for all)
  publish             [publisher] push the archive to GitHub now
  search <input>      compare a video / image / URL (or --text "caption") against the library
  thumbs <id> ...     make sure these thumbnails are on disk (mirror: download) and print their paths
  status              print library stats
  clip-setup          [mirror] download the clip matching data (resumes where it stopped)
"""
import argparse, concurrent.futures as cf, datetime as dt, difflib, gzip, io, json, math, os, re
import shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
except ImportError as e:
    raise SystemExit(f"Missing Python package ({e}). Install with:  pip install numpy pillow")

REPO = os.environ.get("MEMEREF_REPO", "sinsnato97-collab/meme-referans-data")
import html
REMOTE_BASES = [f"https://raw.githubusercontent.com/{REPO}/main",
                f"https://api.github.com/repos/{REPO}/contents",  # needs Accept: vnd.github.raw
                f"https://cdn.jsdelivr.net/gh/{REPO}@main"]        # CDN: may be up to 12 h stale
SYNC_MINUTES = 30

def _pick_data():
    if os.environ.get("MEMEREF_DATA"):
        return Path(os.environ["MEMEREF_DATA"])
    d = Path.home() / "MemeReferans"
    if (d / "publisher.json").exists():  # the publisher PC never falls back to a temp mirror
        return d
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / ".w").write_text("x"); (d / ".w").unlink()
        return d
    except Exception:  # read-only home (some sandboxes)
        return Path(tempfile.gettempdir()) / "MemeReferans"

DATA = _pick_data()
PUBLISHER = (DATA / "publisher.json").exists()
PUB = DATA / "publish"  # publisher: git working copy of REPO
THUMBS = DATA / "thumbs"
INDEX = DATA / "index.json"
CHANNELS = DATA / "channels.json"
STATE = DATA / "state.json"
PROGRESS = DATA / "backfill_progress.json"  # publisher: listing results of an unfinished backfill
LOG = DATA / "update.log"
SCRIPTS = Path(__file__).resolve().parent
SITE = "https://abd-le-saat.vercel.app"
WINDOW_DAYS = 180  # keep thumbnails for the last 6 months; anything older is deleted

def ingest_cutoff():
    return now_utc() - dt.timedelta(days=WINDOW_DAYS)
RECHECK_DAYS = 7
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}
YTDLP_FALLBACK = Path.home() / r"AppData\Local\Microsoft\WinGet\Packages\yt-dlp.yt-dlp_Microsoft.Winget.Source_8wekyb3d8bbwe\yt-dlp.exe"
FFMPEG_FALLBACK = Path.home() / r"AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.1-full_build\bin\ffmpeg.exe"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
if sys.stdout is None:  # pythonw (scheduled task): no console
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
    sys.stderr = sys.stdout

_run = subprocess.run
def _run_hidden(*a, **kw):
    kw.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return _run(*a, **kw)
subprocess.run = _run_hidden


# ----------------------------------------------------------------- utilities
def now_utc():
    return dt.datetime.now(dt.timezone.utc)

def iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def parse_iso(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))

def log(msg):
    line = f"[{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    DATA.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    try:  # a long job that keeps logging keeps its lock fresh, so it is never taken over as stale
        lk = DATA / ".lock"
        if lk.read_text().strip() == str(os.getpid()):
            os.utime(lk)
    except Exception:
        pass

def rotate_log(max_bytes=1_000_000):
    try:
        if LOG.exists() and LOG.stat().st_size > max_bytes:
            lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
            LOG.write_text("\n".join(lines[-3000:]) + "\n", encoding="utf-8")
    except Exception:
        pass

def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default

def load_archive(path):
    """For jobs that write the archive: a missing / unreadable file must stop the job. Going on with an
    empty one would delete every cover as an orphan and publish the empty archive over the good copy."""
    err = "missing"
    for i in range(3):
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and obj:
                return obj
            err = "empty"
        except Exception as e:
            err = e
        if not path.exists() and not any(THUMBS.glob("*.jpg")):
            return {}  # brand-new archive
        time.sleep(1 + i)
    log(f"STOPPED, nothing was changed: {path.name} could not be read ({err}). "
        f"The last published copy is in {PUB / path.name}")
    raise SystemExit(1)

def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    for i in range(5):  # a concurrent reader (search) can briefly block the replace on Windows
        try:
            os.replace(tmp, path); return
        except PermissionError:
            time.sleep(1 + i)
    os.replace(tmp, path)

def pid_alive(pid):
    """Windows: is a process with this PID still running?"""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code)); k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    except Exception:
        return True

def clean_title(t):
    return (t or "").split(" · ")[0].strip()

def http_get(url, timeout=25, tries=3, headers=None):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            if i == tries - 1:
                raise
        except Exception:
            if i == tries - 1:
                raise
        time.sleep(2 * (i + 1))

def tool(name, fallback):
    p = shutil.which(name)
    return p if p else (str(fallback) if Path(fallback).exists() else None)

def ytdlp_cmd():
    """yt-dlp as a command list: exe on PATH / winget, else the Python module (pip install yt-dlp)."""
    exe = tool("yt-dlp", YTDLP_FALLBACK)
    if exe:
        return [exe]
    try:
        import yt_dlp  # noqa: F401
        return [sys.executable, "-m", "yt_dlp"]
    except ImportError:
        return None

def ffmpeg_exe():
    exe = tool("ffmpeg", FFMPEG_FALLBACK)
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # pip install imageio-ffmpeg (bundles a static ffmpeg)
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None

def git_exe():
    return tool("git", r"C:\Program Files\Git\cmd\git.exe")


# ----------------------------------------------------------------- mirror (read-only copy from GitHub)
def remote_get(rel, timeout=20, validate=None):
    """Fetch a repo file; returns (bytes, base). `validate` rejects bodies that aren't what we expect
    (captive portals / HTML error pages) so the next base is tried."""
    last = RuntimeError("no remote")
    for base in REMOTE_BASES:
        hdr = {"Accept": "application/vnd.github.raw"} if "api.github.com" in base else None
        try:
            data = http_get(f"{base}/{rel}", timeout=timeout, tries=2, headers=hdr)
            if validate:
                validate(data)
            return data, base
        except Exception as e:
            last = e
    raise last

def write_atomic(path, data):
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)

def sync_mirror(force=False):
    """Mirror mode: refresh index/state/channels from GitHub when the local copy is >30 min old."""
    if PUBLISHER:
        return
    DATA.mkdir(parents=True, exist_ok=True)
    fresh = INDEX.exists() and time.time() - INDEX.stat().st_mtime < SYNC_MINUTES * 60
    if fresh and not force:
        return
    retry_soon = time.time() - (SYNC_MINUTES - 5) * 60  # mtime that makes the next run retry in ~5 min
    try:
        got = {}
        for f in (STATE, CHANNELS, INDEX):
            if f is INDEX:  # gzip copy first: ~5x smaller, and under jsDelivr's 20 MB file limit
                try:
                    gz, base = remote_get("index.json.gz", timeout=60,
                                          validate=lambda b: json.loads(gzip.decompress(b)))
                    got[f] = gzip.decompress(gz)
                    continue
                except Exception:
                    pass
            got[f], base = remote_get(f.name, timeout=60 if f is INDEX else 20, validate=json.loads)
            if "jsdelivr" in base and f is STATE and INDEX.exists():
                # CDN copy may be older than what we already have: keep ours
                if (json.loads(got[f]).get("published") or "") <= (load(STATE, {}).get("published") or ""):
                    os.utime(INDEX, (retry_soon, retry_soon)); return
        for f in (STATE, CHANNELS, INDEX):  # index last: its mtime marks a complete sync
            write_atomic(f, got[f])
        if "jsdelivr" in base:
            os.utime(INDEX, (retry_soon, retry_soon))
    except Exception as e:
        if not INDEX.exists():
            raise SystemExit(f"Could not download the archive from github.com/{REPO}: {e}\n"
                             "The sandbox may block GitHub; allow raw.githubusercontent.com / github.com "
                             "in its network settings.")
        os.utime(INDEX, (retry_soon, retry_soon))  # don't retry slow failures on every command
        print(f"warning: archive refresh failed, using the cached copy ({e})", file=sys.stderr)

def _check_jpeg(data):
    Image.open(io.BytesIO(data)).verify()

def ensure_thumb(vid):
    """Local path of a thumbnail; in mirror mode download it (GitHub copy, then YouTube) if missing."""
    p = THUMBS / f"{vid}.jpg"
    if p.exists() or PUBLISHER:
        return p
    THUMBS.mkdir(parents=True, exist_ok=True)
    try:
        data, _ = remote_get(f"thumbs/{vid}.jpg", validate=_check_jpeg)
    except Exception:
        data = download_thumb(vid)
        try:
            _check_jpeg(data)
        except Exception:
            data = None
    if data:
        write_atomic(p, data)
    return p

def ensure_thumbs(ids):
    ids = list(dict.fromkeys(ids))
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        return list(ex.map(ensure_thumb, ids))

def require_publisher(cmd):
    if not PUBLISHER:
        raise SystemExit(f"'{cmd}' only runs on the publisher PC (the archive owner). This machine is a "
                         f"read-only mirror of github.com/{REPO}; it is refreshed from there automatically.")


# ----------------------------------------------------------------- image analysis
def row_stats(img):
    g = np.asarray(img.convert("L").resize((108, 192)), dtype=np.int16)
    wf = (g > 225).mean(axis=1)
    df = (g < 70).mean(axis=1)
    return wf, df

def white_band(wf, df, lo, hi, max_gap=10):
    """Tallest band in rows lo..hi that starts and ends with fully white rows and only has short
    runs (<= max_gap) of caption rows (still mostly white) in between.
    Returns (height, start, fully white rows, text rows)."""
    best = (0, 0, 0, 0)
    y = lo
    while y < hi:
        if wf[y] <= 0.95:
            y += 1
            continue
        s = e = y; gap = 0; k = y + 1
        while k < hi:
            if wf[k] > 0.95:
                e = k; gap = 0
            elif wf[k] > 0.3 and gap < max_gap:
                gap += 1
            else:
                break
            k += 1
        seg = slice(s, e + 1)
        whites = int((wf[seg] > 0.95).sum())
        text = int(((df[seg] > 0.04) & (wf[seg] > 0.15)).sum())
        if e - s + 1 > best[0]:
            best = (e - s + 1, s, whites, text)
        y = e + 1
    return best

def analyze_image(img):
    """Detect the concept layout and find where the meme frame starts."""
    wf, df = row_stats(img)
    h = len(wf)
    top, bottom = slice(0, h // 2), slice(int(h * 0.65), h)
    white_top = float((wf[top] > 0.95).mean())
    text_rows = int(((df[top] > 0.04) & (wf[top] > 0.15)).sum())
    white_bottom = float((wf[bottom] > 0.95).mean())
    concept = white_top >= 0.2 and text_rows >= 2 and white_bottom < 0.3
    if not concept and white_bottom < 0.3:
        # thin strip (2-3 caption lines, often under a black bar): glyph rows are not fully white,
        # so white_top undercounts it. Measure the contiguous band incl. its text rows instead.
        bh, bs, whites, btext = white_band(wf, df, 0, int(h * 0.6))
        concept = bh >= 0.08 * h and btext >= 2 and whites >= 4 and bs < h * 0.5
    # meme start: first row after the white band where 6 consecutive rows look like a picture
    # (lots of mid-tones, little white). Caption glyph rows have only antialiasing mid-tones.
    mid = 1 - wf - df
    pic = (mid > 0.45) & (wf < 0.5)
    meme_start = None
    first_white = next((y for y in range(h) if wf[y] > 0.95), None)
    if first_white is not None and first_white < h * 0.6:
        for y in range(first_white, int(h * 0.85)):
            if pic[y:y + 6].all():
                meme_start = y
                break
    return {"concept": concept, "white_top": round(white_top, 3),
            "meme_start": round(meme_start / h, 3) if meme_start is not None else None}

def trim_uniform(a, thr=10):
    """Trim rows/cols that are nearly uniform (black/white bars)."""
    rows = np.where(a.std(axis=1) > thr)[0]
    cols = np.where(a.std(axis=0) > thr)[0]
    if len(rows) < 8 or len(cols) < 8:
        return a
    return a[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]

def dhash(arr, size=16):
    im = Image.fromarray(arr.astype(np.uint8)).resize((size + 1, size), Image.LANCZOS)
    a = np.asarray(im, dtype=np.int16)
    bits = (a[:, 1:] > a[:, :-1]).flatten()
    return "".join("1" if b else "0" for b in bits)

def meme_hash(img, info):
    g = np.asarray(img.convert("L"), dtype=np.int16)
    H = g.shape[0]
    start = int((info.get("meme_start") or 0) * H)
    crop = trim_uniform(g[start:])
    return dhash(crop)

def full_hash(img):
    return dhash(trim_uniform(np.asarray(img.convert("L"), dtype=np.int16)))

def hamming(a, b):
    if not a or not b or len(a) != len(b):
        return 1.0
    return sum(x != y for x, y in zip(a, b)) / len(a)


# ----------------------------------------------------------------- OCR (Windows.Media.Ocr via PowerShell; tesseract elsewhere)
def ocr_engine():
    if sys.platform == "win32":
        return "windows"
    return "tesseract" if shutil.which("tesseract") else "none"

def ocr_tesseract(paths):
    out = {}
    for p in paths:
        try:
            h = Image.open(p).size[1]
            r = subprocess.run(["tesseract", p, "stdout", "-l", "eng", "tsv"], capture_output=True,
                               text=True, timeout=60, encoding="utf-8", errors="replace")
        except Exception:
            continue
        lines = {}
        for row in r.stdout.splitlines()[1:]:
            c = row.split("\t")
            if len(c) < 12 or not c[11].strip() or c[10] == "-1":
                continue
            key = (c[2], c[3], c[4])  # block, paragraph, line
            lines.setdefault(key, []).append((int(c[6]), int(c[7]), int(c[9]), c[11]))
        res = []
        for words in lines.values():
            words.sort()
            y = sum(t + hh / 2 for _, t, hh, _ in words) / len(words) / h
            res.append({"text": " ".join(w for *_, w in words), "y": round(y, 4)})
        out[p] = sorted(res, key=lambda l: l["y"])
    return out

def ocr_files(paths):
    """Return {path: [ {text, y} ... ]} using Windows OCR (en-US preferred) or tesseract."""
    if not paths:
        return {}
    eng = ocr_engine()
    if eng == "tesseract":
        return ocr_tesseract(paths)
    if eng == "none":
        return {}
    with tempfile.TemporaryDirectory() as td:
        lst = Path(td) / "list.txt"; out = Path(td) / "out.json"
        lst.write_text("\n".join(str(p) for p in paths), encoding="utf-8")
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(SCRIPTS / "ocr.ps1"), "-List", str(lst), "-Out", str(out)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=120 + 5 * len(paths))
        except Exception as e:
            log(f"OCR batch failed ({len(paths)} files): {e}")
            return {}
        try:
            res = json.loads(out.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}
    if isinstance(res, dict):
        res = [res]
    outd = {}
    for r in res:
        if r.get("error"):  # failed file: leave it out so it stays pending and is retried
            continue
        lines = r.get("lines") or []
        if isinstance(lines, dict):
            lines = [lines]
        outd[r["path"]] = [{"text": l.get("text", ""), "y": float(l.get("y", 0))} for l in lines]
    return outd

def split_text(lines, meme_start, img=None):
    """Caption = OCR lines above the meme frame; rest = overlay text inside the meme.
    Big, tightly set caption rows can look like a picture to analyze_image, so meme_start may land on
    the first or second caption line. With `img`, lines right below such an early meme_start are still
    caption as long as they sit on the light strip (not on the clip)."""
    cut = meme_start if meme_start else 0.5
    if img is not None and meme_start and meme_start < 0.24:
        light = (np.asarray(img.convert("L").resize((108, 192))) > 200).mean(axis=1)
        def on_strip(y):
            r = int(y * 192)
            if light[r:r + 7].mean() >= 0.45:
                return True  # else: a logo / emoji in the line, but light rows right above and below it
            return light[max(0, r - 8):r + 1].max() >= 0.9 and light[r + 5:r + 17].max(initial=0) >= 0.9
        prev = max((l["y"] for l in lines if l["y"] < cut), default=meme_start)
        for y in sorted(l["y"] for l in lines if l["y"] >= cut):
            if y - prev > 0.13 or y >= 0.5 or not on_strip(y):
                break
            prev, cut = y, y + 1e-6
    top = [l["text"] for l in lines if l["y"] < cut]
    rest = [l["text"] for l in lines if l["y"] >= cut]
    return " ".join(top).strip(), " ".join(rest).strip()


# ----------------------------------------------------------------- text similarity
STOP = set("a an the and or but of to in on at for is are was were be been it its this that with as by i im you your he she they we me my bro his her their our when how what who just so".split())

def norm(s):
    s = s.lower().replace("’", "'")
    s = re.sub(r"[^a-z0-9' ğüşıöç]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def tokens(s):
    return {t for t in norm(s).split() if t not in STOP and len(t) > 1}

def same_word(a, b):
    """Exact or same stem: licence~license, sliming~slime (shared prefix >= max(4, shorter-2))."""
    if a == b:
        return True
    p = 0
    for x, y in zip(a, b):
        if x != y:
            break
        p += 1
    return p >= max(4, min(len(a), len(b)) - 2)

def make_idf(texts):
    df = {}
    for t in texts:
        for w in tokens(t):
            df[w] = df.get(w, 0) + 1
    n = len(texts)
    return lambda w: math.log((n + 1) / (df.get(w, 0) + 1)) + 1

def text_sim(a, b, idf=lambda w: 1.0):
    """Rare-word-weighted, stem-tolerant overlap (shared rare words like 'licence', 'slime' count most),
    plus plain character similarity when it is clearly high (near-identical captions)."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    ta, tb = tokens(a), tokens(b)
    w = 0.0
    if ta and tb:
        ma = {x for x in ta if any(same_word(x, y) for y in tb)}
        mb = {y for y in tb if any(same_word(x, y) for x in ta)}
        w = (sum(map(idf, ma)) + sum(map(idf, mb))) / (sum(map(idf, ta)) + sum(map(idf, tb)))
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    return round(max(w, seq if seq >= 0.7 else 0.0), 3)


# ----------------------------------------------------------------- channels
def fetch_site_channels():
    chans = {}
    for url in (f"{SITE}/data/monthly.json", f"{SITE}/api/weekly"):
        try:
            data = json.loads(http_get(url))
        except Exception as e:
            log(f"site fetch failed {url}: {e}")
            continue
        for c in data.get("channels", []):
            if c.get("id") and c["id"] not in chans:
                chans[c["id"]] = {"title": clean_title(c.get("title")), "shorts30": int(c.get("shortsCount") or 0)}
    return chans

# ----------------------------------------------------------------- titles + descriptions (clip names)
_GENERIC_TAGS = set("""meme memes memesdaily dankmemes shorts short youtubeshorts ytshorts shortsfeed shortsviral funny
funnymemes funnymeme funnyvideo funnyshorts comedy comedian humor viral viralmemes viralshorts viralvideo viralvideos fyp
foryou foryoupage trending tiktok reels usa relatable relatablememes relatablememe edit lol""".split())

def clean_desc(s, limit=600):
    """Video description without box art, links, e-mail addresses and generic hashtags."""
    out = []
    for line in (s or "").replace("\u200b", "").splitlines():
        line = re.sub(r"https?://\S+|\S+@\S+\.\w+", " ", line)
        line = re.sub(r"#(\w+)", lambda m: "" if m.group(1).lower() in _GENERIC_TAGS else m.group(0), line)
        line = re.sub(r"[\u2500-\u259f]+", " ", line)
        line = re.sub(r"\s+", " ", line).strip()
        if re.search(r"\w", line):
            out.append(line)
    return "\n".join(out)[:limit]

def watch_meta(vid):
    """(title, description) from the watch page; None when the page can't be read (removed, private)."""
    hdr = {"Accept-Language": "en-US,en;q=0.9", "Cookie": "CONSENT=YES+1; SOCS=CAI"}
    try:
        page = http_get(f"https://www.youtube.com/watch?v={vid}", tries=1, headers=hdr).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited("YouTube 429 Too Many Requests (description)")
        return None
    m = re.search(r'"videoDetails":\{"videoId":"[^"]+","title":("(?:[^"\\]|\\.)*")', page)
    d = re.search(r'"shortDescription":("(?:[^"\\]|\\.)*")', page)
    return (json.loads(m.group(1)), json.loads(d.group(1)) if d else "") if m else None

def fill_meta(index, limit=60):
    """Title + description for covers that came without them (listed by yt-dlp instead of RSS). Uses the
    Data API during a backfill, otherwise at most `limit` watch pages per run; the rest waits."""
    todo = [v for v, e in index.items() if "yt_desc" not in e]
    done = 0
    try:
        if yt_key():
            for i in range(0, len(todo), 50):
                chunk = todo[i:i + 50]
                got = api_meta(chunk)
                for v in chunk:
                    title, desc = got.get(v, (index[v].get("yt_title", ""), ""))
                    index[v]["yt_title"], index[v]["yt_desc"] = title, clean_desc(desc); done += 1
        else:
            for v in sorted(todo, key=lambda v: index[v]["published"], reverse=True)[:limit]:
                m = watch_meta(v) or (index[v].get("yt_title", ""), "")
                index[v]["yt_title"], index[v]["yt_desc"] = m[0], clean_desc(m[1]); done += 1
                time.sleep(1.0)
    except Exception as e:  # descriptions are an extra: never fail the update for them
        log(f"  descriptions stopped: {e}")
    if todo:
        log(f"  descriptions: {done} of {len(todo)} filled")

def _words(s):
    return re.findall(r"[^\W_]+", re.sub(r"['\u2019]", "", (s or "").lower()))

def name_match(name, text):
    """Is this film / show / character name in the text? Spacing and punctuation don't matter
    ("Spider-Man" = "spiderman" = "#spidermanmeme")."""
    q = "".join(_words(name)); ws = _words(text)
    if len(q) < 3:
        return bool(q) and q in ws
    for i in range(len(ws)):
        acc = ""
        for w in ws[i:]:
            acc += w
            if acc == q or (len(q) >= 6 and acc.startswith(q)):
                return True
            if not q.startswith(acc):
                break
    return False

def search_clip_name(names, index):
    """{id: (score, where, line)}: covers whose title / description / caption names the clip. Lines a
    channel pastes under a large share of its videos (tag dumps, credits) say nothing about the clip."""
    seen, total = {}, {}
    for e in index.values():
        c = e["channel_id"]; total[c] = total.get(c, 0) + 1
        for l in set((e.get("yt_desc") or "").split("\n")):
            seen[c, l] = seen.get((c, l), 0) + 1
    out = {}
    for v, e in index.items():
        c = e["channel_id"]
        desc = [l for l in (e.get("yt_desc") or "").split("\n") if seen.get((c, l), 0) < max(5, 0.1 * total[c])]
        fields = [("description", l, 0.8 if l.startswith("#") else 1.0) for l in desc]
        fields += [("title", e.get("yt_title", ""), 0.95), ("caption", e.get("caption", ""), 0.6)]
        best = max(((s, where, l) for where, l, s in fields if any(name_match(n, l) for n in names)),
                   key=lambda x: x[0], default=None)
        if best:
            out[v] = best
    return out

def rss_shorts(cid):
    xml = http_get(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}").decode("utf-8", "ignore")
    out = []
    for e in re.findall(r"<entry>(.*?)</entry>", xml, re.S):
        vid = re.search(r"<yt:videoId>([^<]+)", e)
        pub = re.search(r"<published>([^<]+)", e)
        link = re.search(r'<link rel="alternate" href="([^"]+)"', e)
        title = re.search(r"<title>([^<]*)", e)
        desc = re.search(r"<media:description>([^<]*)", e)
        if vid and pub and link and "/shorts/" in link.group(1):
            out.append({"id": vid.group(1), "published": iso(parse_iso(pub.group(1))),
                        "title": html.unescape(title.group(1)) if title else "",
                        "desc": clean_desc(html.unescape(desc.group(1))) if desc else ""})
    return out

def download_thumb(vid):
    for name in ("oardefault", "oar2"):
        try:
            return http_get(f"https://i.ytimg.com/vi/{vid}/{name}.jpg")
        except Exception:
            continue
    return None

def classify_channel(cid):
    shorts = rss_shorts(cid)[:8]
    n = m = 0
    for s in shorts:
        data = download_thumb(s["id"])
        if not data:
            continue
        n += 1
        m += analyze_image(Image.open(io.BytesIO(data)))["concept"]
        time.sleep(0.3)
    return n, m

def refresh_channels(force=False):
    chans = load_archive(CHANNELS)
    site = fetch_site_channels()
    for cid, c in site.items():
        chans.setdefault(cid, {}).update(c)
    todo = []
    cutoff = now_utc() - dt.timedelta(days=RECHECK_DAYS)
    for cid, c in chans.items():
        if force or "checked_at" not in c or parse_iso(c["checked_at"]) < cutoff:
            todo.append(cid)
    if todo:
        log(f"classifying {len(todo)} channels")
    def work(cid):
        try:
            return cid, classify_channel(cid)
        except Exception as e:
            return cid, e
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        for cid, res in ex.map(work, todo):
            c = chans[cid]
            if isinstance(res, Exception):
                log(f"  classify failed {c.get('title')}: {res}")
                continue
            n, m = res
            if n == 0:  # no Shorts / thumbnails right now: keep the previous decision, retry next time
                continue
            ratio = m / n
            was = c.get("concept", False)
            # hysteresis: join at >=50%, leave only below 25%. "pinned": checked by eye, always concept
            # (thin strips inside black bars / gradient strips that analyze_image undercounts)
            c["concept"] = bool(c.get("pinned")) or (ratio >= 0.5 and n >= 2) or (was and ratio >= 0.25)
            c["ratio"] = round(ratio, 2); c["sampled"] = n
            c["checked_at"] = iso(now_utc())
    save(CHANNELS, chans)
    return chans


# ----------------------------------------------------------------- listing via yt-dlp
def ytdlp_list(cid, n):
    exe = tool("yt-dlp", YTDLP_FALLBACK)
    if not exe:
        log("yt-dlp not found"); return []
    cmd = [exe, "--flat-playlist", "--print", "id", "--playlist-end", str(n),
           "--sleep-requests", "1", f"https://www.youtube.com/channel/{cid}/shorts"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180 + n, encoding="utf-8", errors="replace")
        return [l.strip() for l in r.stdout.splitlines() if re.fullmatch(r"[\w-]{11}", l.strip())]
    except Exception as e:
        log(f"yt-dlp list failed {cid}: {e}")
        return []

YT_KEY_FILE = DATA / "youtube_api_key.txt"
USE_API = False  # only `backfill` turns it on; the daily update keeps using RSS + watch pages

def yt_key():
    """YouTube Data API v3 key, used ONLY by backfill (publisher only, never published): env
    MEMEREF_YT_KEY or ~/MemeReferans/youtube_api_key.txt. With it, dates come from the official API
    (exact, 50 per request, ~1 quota unit each) instead of thousands of watch pages that trigger
    YouTube's 429. The key file is deleted when a backfill completes."""
    if not USE_API:
        return None
    k = os.environ.get("MEMEREF_YT_KEY", "").strip()
    if not k:
        try:
            k = YT_KEY_FILE.read_text(encoding="utf-8-sig").strip()
        except Exception:
            k = ""
    return k or None

def api_dates(ids):
    """{videoId: published_iso} for the given ids via videos.list; ids it doesn't return are gone."""
    key, out = yt_key(), {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        url = ("https://www.googleapis.com/youtube/v3/videos?part=snippet&fields=items(id,snippet/publishedAt)"
               f"&maxResults=50&id={','.join(chunk)}&key={key}")
        try:
            data = json.loads(http_get(url, timeout=25, tries=3))
        except urllib.error.HTTPError as e:  # never log the URL: it holds the key
            try:
                why = json.loads(e.read()).get("error", {}).get("errors", [{}])[0].get("reason", "")
            except Exception:
                why = ""
            if e.code in (403, 429) and why in ("quotaExceeded", "rateLimitExceeded", "dailyLimitExceeded"):
                raise RateLimited(f"YouTube Data API quota ({why})")
            raise RuntimeError(f"YouTube Data API HTTP {e.code} {why}".strip()) from None
        for it in data.get("items", []):
            out[it["id"]] = iso(parse_iso(it["snippet"]["publishedAt"]))
    return out

def api_meta(ids):
    """{videoId: (title, description)} via videos.list (max 50 ids)."""
    url = ("https://www.googleapis.com/youtube/v3/videos?part=snippet&fields=items(id,snippet(title,description))"
           f"&maxResults=50&id={','.join(ids)}&key={yt_key()}")
    try:
        data = json.loads(http_get(url))
    except urllib.error.HTTPError as e:  # never log the URL: it holds the key
        raise RuntimeError(f"YouTube Data API HTTP {e.code}") from None
    return {it["id"]: (it["snippet"].get("title", ""), it["snippet"].get("description", ""))
            for it in data.get("items", [])}

class RateLimited(Exception):
    """YouTube answered 429: watch pages (dates) are blocked for this IP for a while. Dating without
    them would put wrong (often too old) dates on whole channels, so the caller must stop, not guess."""

_DATE_RE = re.compile(rb'"(?:uploadDate|publishDate)":"([^"]+)"|itemprop="datePublished" content="([^"]+)"')

def exact_date(vid):
    """Real publish time of a video from its watch page (streamed; stops as soon as the date shows up)."""
    hdr = {**UA, "Accept-Language": "en-US,en;q=0.9", "Cookie": "CONSENT=YES+1; SOCS=CAI"}
    for i in range(3):
        try:
            req = urllib.request.Request(f"https://www.youtube.com/watch?v={vid}", headers=hdr)
            with urllib.request.urlopen(req, timeout=25) as r:
                buf = b""
                while len(buf) < 4_000_000:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    buf += chunk
                    m = _DATE_RE.search(buf)
                    if m:
                        s = (m.group(1) or m.group(2)).decode()
                        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
                        if d.tzinfo is None:
                            d = d.replace(tzinfo=dt.timezone.utc)
                        return iso(d)
            return None  # page without a date (removed / private)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if i == 2:
                    raise RateLimited(f"YouTube 429 Too Many Requests ({vid})")
                time.sleep(30 * (i + 1))
            else:
                time.sleep(2 * (i + 1))
        except Exception:
            time.sleep(2 * (i + 1))
    return None

def dated_listing(cid, c, index, cutoff, rss=None):
    """List a channel's Shorts back to `cutoff` and date every one of them.
    The Shorts tab is newest-first but has no dates, so: binary-search the cutoff position with real
    dates from the watch pages, add a real-dated anchor every ANCHOR_STEP positions, and interpolate
    the rest linearly between anchors. Returns [(vid, published_iso, estimated)] newer than cutoff."""
    ANCHOR_STEP = 12
    rss = {s["id"]: s["published"] for s in (rss or [])}
    known = {v: e["published"] for v, e in index.items()
             if e.get("channel_id") == cid and not e.get("date_estimated")}
    known.update(rss)
    cache = {}
    def date_at(ids, i):
        v = ids[i]
        if v in known:
            return parse_iso(known[v])
        if v not in cache:
            cache[v] = exact_date(v)
            time.sleep(1.0)  # gentle: thousands of watch pages in a backfill trigger YouTube's 429
        return parse_iso(cache[v]) if cache[v] else None
    def nearest_date(ids, i):  # a dated position at or after i (deleted videos have no page)
        for j in range(i, min(i + 5, len(ids))):
            d = date_at(ids, j)
            if d:
                return d
        return None
    # how many to list: channel's observed rate over the window, generous margin; grow if it falls short
    days_have = max(1.0, (now_utc() - min((parse_iso(e["published"]) for e in index.values()
                                           if e.get("channel_id") == cid), default=now_utc())).total_seconds() / 86400)
    have = sum(1 for e in index.values() if e.get("channel_id") == cid)
    per_day = max(c.get("shorts30", 0) / 30, have / days_have if have >= 5 else 0, 0.3)
    days = (now_utc() - cutoff).total_seconds() / 86400
    n = min(3000, math.ceil(per_day * days * 1.5) + 30)
    if yt_key():  # exact dates for every listed video from the official API: no anchors, no estimates
        dates = dict(known)
        while True:
            ids = list(dict.fromkeys(ytdlp_list(cid, n)))
            if not ids:
                return []
            dates.update(api_dates([v for v in ids if v not in dates]))
            tail = [parse_iso(dates[v]) for v in ids[-5:] if v in dates]
            if len(ids) < n or (tail and min(tail) <= cutoff) or n >= 3000:
                break
            n = min(3000, n * 2)
        return [(v, iso(parse_iso(dates[v])), False) for v in ids
                if v in dates and parse_iso(dates[v]) > cutoff]
    while True:
        ids = list(dict.fromkeys(ytdlp_list(cid, n)))
        if not ids:
            return []
        last = nearest_date(ids, len(ids) - 1) if len(ids) >= n else None
        if len(ids) < n or (last and last <= cutoff) or n >= 3000:
            break
        n = min(3000, n * 2)  # still inside the window at the end of the listing: list further
    # binary search: largest position whose date is newer than cutoff
    lo, hi = -1, len(ids)  # invariant: date(lo) > cutoff (or lo=-1), date(hi) <= cutoff (or hi=len)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        d = nearest_date(ids, mid)
        if d is None or d > cutoff:
            lo = mid
        else:
            hi = mid
    end = lo  # positions 0..end are inside the window
    if end < 0:
        return []
    # anchors: every ANCHOR_STEP positions + both ends; known dates count as anchors for free
    for i in sorted(set(range(0, end + 1, ANCHOR_STEP)) | {end}):
        date_at(ids, i)
    anchors = []
    for i, v in enumerate(ids[:end + 1]):
        s = known.get(v) or cache.get(v)
        if s:
            anchors.append((i, parse_iso(s)))
    # keep anchors monotonic (newest first); drop ones that contradict their neighbours
    mono = []
    for i, d in anchors:
        if not mono or d <= mono[-1][1]:
            mono.append((i, d))
    out = []
    k = 0
    for i, v in enumerate(ids[:end + 1]):
        s = known.get(v) or cache.get(v)
        if s:
            d, est = parse_iso(s), False
        else:
            while k + 1 < len(mono) and mono[k + 1][0] < i:
                k += 1
            if not mono:
                d = now_utc() - dt.timedelta(days=(i + 0.5) / per_day)
            elif i < mono[0][0]:
                d = mono[0][1] + dt.timedelta(days=(mono[0][0] - i) / per_day)
                d = min(d, now_utc())
            elif k + 1 >= len(mono):
                d = mono[-1][1] - dt.timedelta(days=(i - mono[-1][0]) / per_day)
            else:
                (i0, d0), (i1, d1) = mono[k], mono[k + 1]
                d = d0 + (d1 - d0) * ((i - i0) / (i1 - i0))
            est = True
        if d > cutoff:
            out.append((v, iso(d), est))
    return out


# ----------------------------------------------------------------- ingest
def ingest(items, index, chans):
    """items: list of dict(id, channel_id, published, estimated, title). Downloads + analyzes + OCR."""
    THUMBS.mkdir(parents=True, exist_ok=True)
    added = []
    def dl(it):
        data = download_thumb(it["id"])
        time.sleep(0.25)
        return it, data
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        for it, data in ex.map(dl, items):
            if not data:
                continue
            try:
                img = Image.open(io.BytesIO(data)); img.load()
                info = analyze_image(img)
                hm, hf = meme_hash(img, info), full_hash(img)
            except Exception as e:
                log(f"  bad thumbnail {it['id']}: {e}")
                continue
            (THUMBS / f"{it['id']}.jpg").write_bytes(data)
            index[it["id"]] = {
                "channel_id": it["channel_id"], "channel": chans.get(it["channel_id"], {}).get("title", ""),
                "published": it["published"], "date_estimated": it.get("estimated", False),
                "added": iso(now_utc()), "yt_title": it.get("title", ""),
                "concept": info["concept"], "meme_start": info["meme_start"],
                "hash_meme": hm, "hash_full": hf,
                "caption": "", "overlay": "",
                **({"yt_desc": it["desc"]} if "desc" in it else {}),
            }
            added.append(it["id"])
    fill_meta(index)
    save(INDEX, index)
    # OCR everything still pending (new items + anything a previous run didn't finish)
    run_ocr(index, [v for v, e in index.items() if not e.get("ocr")])
    return added

def prune(index):
    cutoff = now_utc() - dt.timedelta(days=WINDOW_DAYS)
    gone = [v for v, e in index.items() if parse_iso(e["published"]) < cutoff]
    for v in gone:
        (THUMBS / f"{v}.jpg").unlink(missing_ok=True)
        del index[v]
    # orphan files (a few after an interrupted run; a large share means the index is wrong: keep them)
    files = list(THUMBS.glob("*.jpg"))
    orphans = [f for f in files if f.stem not in index]
    if len(orphans) > max(500, 0.2 * len(files)):
        log(f"  {len(orphans)} of {len(files)} covers are not in the index: kept, check the index")
        orphans = []
    for f in orphans:
        f.unlink(missing_ok=True)
    return len(gone)


# ----------------------------------------------------------------- commands
def wait_for_network(max_wait=600):
    """After boot / wake the network may not be up yet; wait up to 10 min for YouTube to answer."""
    t0 = time.time()
    while True:
        try:
            http_get("https://www.youtube.com/feeds/videos.xml?channel_id=UCxULzGyhtIUotnMIM4G4-rw", timeout=15, tries=1)
            return True
        except Exception:
            if time.time() - t0 > max_wait:
                return False
            time.sleep(30)

def cmd_update(args):
    t0 = time.time()
    rotate_log()
    if not wait_for_network():
        log("update skipped: no network for 10 minutes")
        raise SystemExit(1)  # non-zero result so Task Scheduler shows the failure
    state = load(STATE, {})
    index = load_archive(INDEX)
    chans = refresh_channels(force=args.reclassify)
    concept = {cid: c for cid, c in chans.items() if c.get("concept")}
    cutoff = ingest_cutoff()
    items, gaps = [], 0
    for cid, c in concept.items():
        try:
            rss = rss_shorts(cid)
        except Exception as e:
            log(f"  rss failed {c.get('title')}: {e}"); continue
        last_ok = c.get("last_ok")
        new = [s for s in rss if s["id"] not in index and parse_iso(s["published"]) > cutoff]
        for s in new:
            items.append({**s, "channel_id": cid})
        rss_ids = {s["id"] for s in rss}
        per_day = max(c.get("shorts30", 0), 1) / 30
        if not last_ok:
            # channel newly joined the concept list: fill its whole window like a backfill
            gaps += 1
            try:
                listed = dated_listing(cid, c, index, cutoff, rss)
            except RateLimited as e:  # last_ok stays empty: the next run fills this channel again
                log(f"  window fill postponed {c.get('title')}: {e}"); continue
            for vid, pub, est in listed:
                if vid in rss_ids or vid in index:
                    continue
                items.append({"id": vid, "channel_id": cid, "published": pub, "estimated": est})
        elif rss and len(rss) >= 10 and parse_iso(rss[-1]["published"]) > parse_iso(last_ok):
            # gap: RSS (15 newest) doesn't reach back to the previous run -> fill with yt-dlp.
            # Size the listing by how long we've been away (PC off for days, prolific channels).
            gaps += 1
            oldest, prev = parse_iso(rss[-1]["published"]), parse_iso(last_ok)
            away_days = (now_utc() - prev).total_seconds() / 86400
            n = min(400, math.ceil(per_day * away_days * 1.5) + 20)
            gap_ids = []
            for vid in ytdlp_list(cid, n):
                if vid in rss_ids:
                    continue
                if vid in index:
                    break
                gap_ids.append(vid)
            for k, vid in enumerate(gap_ids):  # spread estimated dates evenly between prev run and oldest RSS item
                est = oldest - (oldest - prev) * (k + 1) / (len(gap_ids) + 1)
                if est > cutoff:
                    items.append({"id": vid, "channel_id": cid, "published": iso(est), "estimated": True})
        c["last_ok"] = iso(now_utc())
        time.sleep(0.4)
    save(CHANNELS, chans)
    for e in index.values():  # keep channel names tidy (site sometimes sends junk after " · ")
        e["channel"] = clean_title(chans.get(e["channel_id"], {}).get("title") or e["channel"])
        if "&" in e.get("yt_title", ""):
            e["yt_title"] = html.unescape(e["yt_title"])
    seen = set(); items = [i for i in items if not (i["id"] in seen or seen.add(i["id"]))]
    added = ingest(items, index, chans)
    removed = prune(index)
    save(INDEX, index)
    state["last_update"] = iso(now_utc())
    save(STATE, state)
    log(f"update done: concept channels={len(concept)} new={len(added)} gap-fills={gaps} pruned={removed} "
        f"total={len(index)} ({time.time() - t0:.0f}s)")
    try:
        publish()
    except Exception as e:
        log(f"publish failed: {e}")
    log(f"clip index: {run_clip('update', timeout=1500)}")
    log(f"clip share: {run_clip('paylas', timeout=1500)}")

# ----------------------------------------------------------------- clip matching (klip_arama.py)
CLIP_PACKAGES = '"opencv-python-headless<5" torch imageio-ffmpeg'

def clip_cmd(*args):
    """-P (3.11+) keeps the user's site-packages visible, unlike -I."""
    return [sys.executable, *(["-P"] if sys.version_info >= (3, 11) else []), str(SCRIPTS / "klip_arama.py"), *map(str, args)]

def clip_env():
    return {**os.environ, "MEMEREF_HOME": str(DATA), "MEMEREF_DATA": str(DATA)}

def run_clip(*args, timeout=300):
    """Clip matching lives in its own process: if it fails, everything else here keeps working."""
    try:
        r = subprocess.run(clip_cmd(*args), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=clip_env())
        if r.returncode != 0:
            err = (r.stderr or r.stdout).strip()[-400:]
            if "ModuleNotFoundError" in err:
                err += f" -> pip install {CLIP_PACKAGES}"
            return {"error": err}
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[-400:]}

def cmd_clip_setup(args):
    sync_mirror()
    try:
        import cv2, torch  # noqa: F401
    except ImportError as e:
        if not sys.flags.isolated:
            raise SystemExit(f"Missing Python package ({e}). Install with:  pip install {CLIP_PACKAGES}")
    sys.stdout.flush()  # the handles are passed on explicitly, otherwise the progress lines are lost on Windows
    raise SystemExit(subprocess.run(clip_cmd("indir"), env=clip_env(), stdout=sys.stdout, stderr=sys.stderr).returncode)


# ----------------------------------------------------------------- publish (publisher -> GitHub)
# GitHub copy: full readable size (the caption text must stay legible for the AI). The window is fixed,
# so the repo plateaus at ~6 months of covers (~31 KB each, ~800 MB at ~100 channels).
PUB_THUMB = (360, 640)
PUB_QUALITY = 82
PUB_FORMAT = f"{PUB_THUMB[0]}x{PUB_THUMB[1]}q{PUB_QUALITY}"  # changing it re-encodes every published cover

README = """# Meme Referans arşivi

Bu depo otomatik güncellenir (her gün, tek bir bilgisayardan). Elle değiştirmeyin.

- `index.json`: her Shorts kapağı için kanal, tarih, OCR'lı üst yazı, görsel parmak izleri
- `thumbs/<videoId>.jpg`: son 6 ayın (180 gün) kapakları (en fazla 360x640)
- `skill/`: `meme-referans` skillinin güncel kopyası

Son güncelleme: {when}
"""

def git(*args, check=True):
    exe = git_exe()
    if not exe:
        raise RuntimeError("git not found (winget install Git.Git)")
    r = subprocess.run([exe, "-C", str(PUB), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=1800)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout.strip()

def publish():
    """Push index + downscaled thumbs + the skill to the public repo as a single (amended) commit,
    so the repo never accumulates history: only the current WINDOW_DAYS window is stored."""
    t0 = time.time()
    if not (PUB / ".git").exists():
        PUB.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([git_exe(), "clone", "--depth", "1", f"https://github.com/{REPO}.git", str(PUB)],
                           capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            raise RuntimeError(f"git clone: {r.stderr.strip()[-400:]}")
    # a git killed mid-run (timeout, shutdown) leaves index.lock behind; our own .lock already
    # guarantees a single job, so a leftover one is always stale
    (PUB / ".git" / "index.lock").unlink(missing_ok=True)
    git("config", "user.name", "meme-referans")
    git("config", "user.email", f"{REPO.split('/')[0]}@users.noreply.github.com")
    git("config", "core.autocrlf", "false")
    index = load_archive(INDEX)
    pt = PUB / "thumbs"; pt.mkdir(exist_ok=True)
    if load(STATE, {}).get("pub_format", "360x640q82") != PUB_FORMAT:  # size/quality changed: re-encode all
        for f in pt.glob("*.jpg"):
            f.unlink()
    made = 0
    for vid in index:
        dst, src = pt / f"{vid}.jpg", THUMBS / f"{vid}.jpg"
        if dst.exists() or not src.exists():
            continue
        im = Image.open(src).convert("RGB"); im.thumbnail(PUB_THUMB, Image.LANCZOS)
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=PUB_QUALITY, optimize=True)
        write_atomic(dst, buf.getvalue()); made += 1
    for f in pt.glob("*.tmp"):  # leftovers of an interrupted run
        f.unlink(missing_ok=True)
    for f in pt.glob("*.jpg"):
        if f.stem not in index:
            f.unlink()
    slim = {v: {k: x for k, x in e.items() if k != "lines"} for v, e in index.items()}
    st = load(STATE, {}); st["published"] = iso(now_utc())
    save(PUB / "index.json", slim); save(PUB / "state.json", st)
    write_atomic(PUB / "index.json.gz", gzip.compress((PUB / "index.json").read_bytes(), 9, mtime=0))
    shutil.copyfile(CHANNELS, PUB / "channels.json")
    skill_src = SCRIPTS.parent
    skill_dst = PUB / "skill"
    shutil.rmtree(skill_dst, ignore_errors=True)
    shutil.copytree(skill_src, skill_dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                    dirs_exist_ok=True)
    (PUB / "README.md").write_text(README.format(when=st["published"]), encoding="utf-8")
    git("add", "-A")
    has_head = git("rev-parse", "--verify", "HEAD", check=False) != ""
    git("commit", "-q", "--amend" if has_head else "-q", "-m", f"archive {st['published']}")
    git("push", "-q", "--force", "origin", "HEAD:main")
    if made > 300 or datetime_weekday() == 0:  # drop the amended-away objects now and then
        git("reflog", "expire", "--expire=now", "--all", check=False)
        git("gc", "-q", "--prune=now", check=False)
    save(STATE, {**load(STATE, {}), "published": st["published"], "pub_format": PUB_FORMAT})
    log(f"published to github.com/{REPO}: thumbs={len(index)} new={made} ({time.time() - t0:.0f}s)")

def datetime_weekday():
    return dt.datetime.now().weekday()

def cmd_publish(args):
    publish()

def cmd_backfill(args):
    """Fill the whole window for every concept channel. `--part k/n` does only one share of the
    channels (balanced by how much they post), listing AND adding them, so a long backfill can be
    split over several runs/days. Listings are saved per channel (PROGRESS), so a run stopped by
    YouTube's rate limit continues where it left off with the same cutoff."""
    global USE_API
    USE_API = True
    t0 = time.time()
    k, n = 1, 1
    if getattr(args, "part", None):
        m = re.fullmatch(r"(\d+)/(\d+)", args.part.strip())
        if not m or not (1 <= int(m.group(1)) <= int(m.group(2))):
            raise SystemExit("--part must look like 1/2")
        k, n = int(m.group(1)), int(m.group(2))
    index = load_archive(INDEX)
    chans = refresh_channels(force=False)
    concept = {cid: c for cid, c in chans.items() if c.get("concept")}
    now = now_utc(); cutoff = ingest_cutoff()
    prog = load(PROGRESS, {})
    if prog.get("window_days") == WINDOW_DAYS and prog.get("cutoff") and \
            now - parse_iso(prog.get("started", iso(now))) < dt.timedelta(days=7):
        cutoff = parse_iso(prog["cutoff"])
        log(f"backfill: resuming, {len(prog.get('done', {}))} channels listed, "
            f"{len(prog.get('ingested', []))} added")
    else:
        prog = {"window_days": WINDOW_DAYS, "cutoff": iso(cutoff), "started": iso(now), "done": {}}
    prog.setdefault("ingested", [])
    # partition, fixed once per split so later runs see the same shares (new channels -> last part)
    if prog.get("nparts") != n:
        prog["nparts"], loads, part_of = n, [0.0] * n, {}
        for cid in sorted(concept, key=lambda c: (-concept[c].get("shorts30", 0), c)):
            j = min(range(n), key=lambda x: loads[x])
            part_of[cid] = j + 1; loads[j] += max(concept[cid].get("shorts30", 0), 1)
        prog["part_of"] = part_of
    part = [cid for cid in concept if prog["part_of"].get(cid, n) == k]
    save(PROGRESS, prog)
    log(f"backfill part {k}/{n}: {len(part)} of {len(concept)} concept channels, window back to {iso(cutoff)}, "
        f"dates via {'YouTube Data API' if yt_key() else 'watch pages'}")
    all_items, redated, done = [], 0, 0
    stop = threading.Event()
    def work(cid):
        if cid in prog["done"]:
            d = prog["done"][cid]
            return cid, d["rss"], [tuple(x) for x in d["res"]], True
        if stop.is_set():
            return cid, [], None, False
        c = concept[cid]
        try:
            rss = rss_shorts(cid)
        except Exception:
            rss = []
        try:
            return cid, rss, dated_listing(cid, c, index, cutoff, rss), False
        except RateLimited as e:
            stop.set()
            return cid, rss, e, False
        except Exception as e:
            return cid, rss, e, False
    skipped, listed = 0, []
    todo = [cid for cid in part if cid not in prog["ingested"]]
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        for cid, rss, res, cached in ex.map(work, todo):
            c = concept[cid]; done += 1
            if res is None or isinstance(res, RateLimited):
                skipped += 1
                if isinstance(res, RateLimited):
                    log(f"  [{done}/{len(todo)}] {c.get('title')}: stopped, {res}")
                continue
            if isinstance(res, Exception):
                log(f"  [{done}/{len(todo)}] {c.get('title')}: failed {res}"); continue
            if not cached:
                prog["done"][cid] = {"rss": [{"id": s["id"], "title": s.get("title", "")} for s in rss],
                                     "res": [list(x) for x in res]}
                save(PROGRESS, prog)
            listed.append(cid)
            titles = {s["id"]: s.get("title", "") for s in rss}
            new = 0
            for vid, pub, est in res:
                e = index.get(vid)
                if e is None:
                    all_items.append({"id": vid, "channel_id": cid, "published": pub, "estimated": est,
                                      "title": titles.get(vid, "")})
                    new += 1
                elif e.get("date_estimated") and e.get("channel_id") == cid:
                    e["published"], e["date_estimated"] = pub, est  # better (anchored) date
                    redated += 1
            c["last_ok"] = c.get("last_ok") or iso(now)
            log(f"  [{done}/{len(todo)}] {c.get('title')}: in window {len(res)}, new {new}"
                + (" (saved listing)" if cached else ""))
    if skipped:
        log(f"backfill paused: YouTube rate limit (429), {sum(1 for c in part if c in prog['done'])}/{len(part)} "
            f"channels of part {k}/{n} listed and saved. Run the same command again in a few hours; "
            f"it continues from here. Nothing was added yet.")
        raise SystemExit(2)
    save(CHANNELS, chans); save(INDEX, index)
    seen = set(); all_items = [i for i in all_items if not (i["id"] in seen or seen.add(i["id"]))]
    log(f"downloading {len(all_items)} thumbnails (re-dated {redated} existing)")
    added = ingest(all_items, index, chans)
    prune(index); save(INDEX, index)
    prog["ingested"] = sorted(set(prog["ingested"]) | set(listed))
    left = [cid for cid in concept if cid not in prog["ingested"]]
    if left:
        save(PROGRESS, prog)
        log(f"backfill part {k}/{n} done: added={len(added)} total={len(index)}, "
            f"{len(left)} channels still to do ({time.time() - t0:.0f}s)")
    else:
        st = load(STATE, {}); st["last_backfill"] = iso(now_utc()); save(STATE, st)
        PROGRESS.unlink(missing_ok=True)
        YT_KEY_FILE.unlink(missing_ok=True)  # the API was only for this backfill; daily updates don't use it
        log(f"backfill done: added={len(added)} total={len(index)} ({time.time() - t0:.0f}s)")

def run_ocr(index, ids, batch_size=100):
    """OCR the given ids in batches, saving after each batch (resumable via the 'ocr' flag)."""
    for i in range(0, len(ids), batch_size):
        batch = ids[i:i + batch_size]
        res = ocr_files([str(THUMBS / f"{v}.jpg") for v in batch])
        for v in batch:
            key = str(THUMBS / f"{v}.jpg")
            if key not in res:
                continue  # OCR failed for this file; stays pending for the next run
            index[v]["lines"] = res[key]
            with Image.open(key) as im:
                cap, ov = split_text(res[key], index[v]["meme_start"], im)
            index[v]["caption"], index[v]["overlay"], index[v]["ocr"] = cap, ov, True
        save(INDEX, index)
        print(f"  ocr {min(i + batch_size, len(ids))}/{len(ids)}", flush=True)

def cmd_reocr(args):
    index = load_archive(INDEX)
    if args.all:  # also redo layout analysis + fingerprints
        for v, e in index.items():
            img = Image.open(THUMBS / f"{v}.jpg")
            info = analyze_image(img)
            e.update(concept=info["concept"], meme_start=info["meme_start"],
                     hash_meme=meme_hash(img, info), hash_full=full_hash(img))
    ids = list(index) if args.all else [v for v, e in index.items() if not e.get("ocr")]
    run_ocr(index, ids)
    log(f"OCR done: {len(ids)} thumbnails ({'all' if args.all else 'pending only'})")

def cmd_status(args):
    sync_mirror(force=getattr(args, "sync", False))
    index = load(INDEX, {}); chans = load(CHANNELS, {}); st = load(STATE, {})
    concept = [c for c in chans.values() if c.get("concept")]
    no_cap = sum(1 for e in index.values() if not e.get("caption"))
    print(json.dumps({
        "mode": "publisher" if PUBLISHER else "mirror", "repo": f"https://github.com/{REPO}",
        "ocr_engine": ocr_engine(), **({"youtube_api_key_for_backfill": YT_KEY_FILE.exists()} if PUBLISHER else {}), "published": st.get("published"),
        "data_dir": str(DATA), "index_file": str(INDEX), "thumbnails": len(index), "concept_channels": len(concept),
        "channels_known": len(chans), "without_caption_text": no_cap,
        "last_update": st.get("last_update"), "last_backfill": st.get("last_backfill"),
        "oldest": min((e["published"] for e in index.values()), default=None),
        "newest": max((e["published"] for e in index.values()), default=None),
        "clip_matching": run_clip("status"),
    }, ensure_ascii=False, indent=1))


# ----------------------------------------------------------------- search
def get_input_frames(src, workdir):
    """Return list of PIL images from a video/image path or URL."""
    p = Path(src)
    if not p.exists() and re.match(r"https?://", src):
        yt = ytdlp_cmd()
        if not yt:
            raise SystemExit("yt-dlp is not installed (pip install yt-dlp). Send the video file instead.")
        out = Path(workdir) / "input.%(ext)s"
        r = subprocess.run([*yt, "-f", "mp4/best", "-o", str(out), src], capture_output=True, timeout=300)
        got = [g for g in Path(workdir).glob("input.*") if g.suffix not in (".part", ".ytdl", ".temp")]
        if r.returncode != 0:
            got = []
        if not got:
            raise SystemExit("Could not download the URL (Instagram may need login, or the sandbox blocks "
                             "the site). Send the video file instead.")
        p = got[0]
    if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        im = Image.open(p).convert("RGB")
        fdir = Path(workdir) / "frames"; fdir.mkdir(exist_ok=True)
        im.save(fdir / "f_001.jpg", quality=92)  # so workdir/frames is always there to look at
        return [im]
    ff = ffmpeg_exe()
    if not ff:
        raise SystemExit("ffmpeg not found. Install it (pip install imageio-ffmpeg, or apt/winget ffmpeg), "
                         "or send a screenshot of the video instead.")
    fdir = Path(workdir) / "frames"; fdir.mkdir(exist_ok=True)
    # sample ~30 frames spread over the WHOLE clip (the YouTube thumbnail may be any moment of it)
    dur = 0.0
    try:  # ffmpeg prints "Duration: hh:mm:ss.xx" for -i without output (no ffprobe needed)
        r = subprocess.run([ff, "-hide_banner", "-i", str(p)], capture_output=True, text=True, timeout=60,
                           encoding="utf-8", errors="replace")
        m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", r.stderr)
        if m:
            dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    fps = 2 if dur <= 15 else 30 / dur
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-i", str(p), "-vf", f"fps={fps:.3f}",
                    str(fdir / "f_%03d.jpg")], capture_output=True, timeout=600)
    frames = sorted(fdir.glob("f_*.jpg"))
    if not frames:
        raise SystemExit("ffmpeg produced no frames")
    return [Image.open(f).convert("RGB") for f in frames]

def crop_meme(img, meme_start):
    """Only the clip under the white caption band (whole image when no band was found)."""
    if not meme_start:
        return img
    w, h = img.size
    return img.crop((0, int(meme_start * h), w, h))

def make_sheet(query_img, cands, path, scene=False):
    """Query tile (red) + numbered candidates. scene=True: crop every tile to the clip under the caption
    band, so only the scenes are compared; otherwise full covers (caption + scene)."""
    w, h = (288, 288) if scene else (216, 384)
    cols = 5 if scene else 6
    def thumb_img(c):
        try:
            im = Image.open(THUMBS / f"{c['id']}.jpg").convert("RGB")
            return crop_meme(im, c.get("meme_start")) if scene else im
        except Exception:  # could not be downloaded
            return Image.new("RGB", (w, h), (220, 220, 220))
    def fit(im):  # letterbox, keep aspect (clips are landscape-ish, covers are portrait)
        im = im.copy(); im.thumbnail((w, h), Image.LANCZOS)
        bg = Image.new("RGB", (w, h), (235, 235, 235))
        bg.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
        return bg
    score = "scene_score" if scene else "text_score"
    tiles = [("SORGU", query_img)] + [(f"#{i+1} {c[score]:.2f} {c['channel'][:12]}", thumb_img(c))
                                      for i, c in enumerate(cands)]
    rows = math.ceil(len(tiles) / cols)
    S = Image.new("RGB", (cols * w, rows * (h + 22)), "white")
    d = ImageDraw.Draw(S)
    try:
        font = ImageFont.truetype("arial.ttf", 16)
    except Exception:
        font = ImageFont.load_default()
    for i, (label, im) in enumerate(tiles):
        x, y = (i % cols) * w, (i // cols) * (h + 22)
        S.paste(fit(im), (x, y + 22))
        d.text((x + 4, y + 2), label, fill="red" if i == 0 else "black", font=font)
    S.save(path, quality=88)

def cleanup_old_workdirs(days=2):
    for d in Path(tempfile.gettempdir()).glob("memeref_*"):
        try:
            if d.is_dir() and time.time() - d.stat().st_mtime > days * 86400:
                shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass

def cmd_thumbs(args):
    sync_mirror()
    for vid, p in zip(args.ids, ensure_thumbs(args.ids)):
        print(json.dumps({"id": vid, "thumb": str(p), "exists": p.exists(),
                          "url": f"https://www.youtube.com/shorts/{vid}"}, ensure_ascii=False))

def cmd_search(args):
    sync_mirror()
    index = load(INDEX, {})
    if not index:
        raise SystemExit("Library is empty — run backfill first." if PUBLISHER else
                         f"Mirror archive is empty — check github.com/{REPO}.")
    cleanup_old_workdirs()
    q_caption, q_overlay, q_hashes, q_full, sheet_img = args.text or "", "", [], [], None
    work = Path(tempfile.mkdtemp(prefix="memeref_"))
    if args.input:
        frames = get_input_frames(args.input, work)
        # analyze every frame; OCR a handful spread across the clip
        infos = [analyze_image(f) for f in frames]
        for f, info in zip(frames, infos):
            q_hashes.append(meme_hash(f, info)); q_full.append(full_hash(f))
        pick = sorted(set([0, len(frames) // 4, len(frames) // 2, (3 * len(frames)) // 4, len(frames) - 1]))
        paths = []
        for i in pick:
            fp = work / f"ocr_{i:03d}.png"; frames[i].save(fp); paths.append((i, fp))
        res = ocr_files([str(p) for _, p in paths])
        best, best_i = ("", ""), len(frames) // 2
        for i, fp in paths:
            cap, ov = split_text(res.get(str(fp), []), infos[i]["meme_start"], frames[i])
            if len(cap) > len(best[0]):
                best, best_i = (cap, ov), i
        if not args.text:
            q_caption, q_overlay = best
        sheet_img = frames[best_i]
        # the clip alone (under the caption band), from a frame whose band was found
        band_i = next((i for i in [best_i] + list(range(len(frames))) if infos[i]["meme_start"]), best_i)
        q_clip = crop_meme(frames[band_i], infos[band_i]["meme_start"])
        q_clip.save(work / "query_clip.jpg", quality=92)
    idf = make_idf([e.get("caption", "") for e in index.values()])
    q_scene = [int(h, 2) for h in q_hashes]  # clip-only fingerprints of every query frame
    nbits = len(q_hashes[0]) if q_hashes else 256
    def sim(qs, refs):
        return 1 - min((bin(a ^ b).count("1") for a in qs for b in refs), default=nbits) / nbits  # py<3.10 safe
    scored = []
    for vid, e in index.items():
        ts = max(text_sim(q_caption, e.get("caption", ""), idf),
                 0.8 * text_sim(q_caption, e.get("yt_title", ""), idf)) if q_caption else 0.0
        hm = [int(e["hash_meme"], 2)] if e.get("hash_meme") else []
        scored.append({"id": vid, "channel": e["channel"], "published": e["published"][:10],
                       "date_estimated": e.get("date_estimated", False),
                       "caption": e.get("caption", ""), "yt_title": e.get("yt_title", ""),
                       "text_score": ts,
                       "scene_score": round(sim(q_scene, hm), 3) if q_scene and hm else 0.0,
                       "meme_start": e.get("meme_start"),
                       "url": f"https://www.youtube.com/shorts/{vid}",
                       "thumb": str(THUMBS / f"{vid}.jpg")})
    # the clip by name (film / show / character), as channels write it in the title or description
    by_name, name_total = [], 0
    if args.clip:
        hits = search_clip_name([n for n in args.clip.split("|") if n.strip()], index)
        named = [{**c, "name_score": hits[c["id"]][0], "found_in": hits[c["id"]][1],
                  "found_text": hits[c["id"]][2][:600]} for c in scored if c["id"] in hits]
        named.sort(key=lambda c: c["published"], reverse=True)
        named.sort(key=lambda c: (c["scene_score"], c["text_score"], c["name_score"]), reverse=True)
        name_total, by_name = len(named), named[: args.top]
    # two independent searches: the caption (same joke, any scene) and the clip (same scene, any caption)
    by_caption = [c for c in sorted(scored, key=lambda x: -x["text_score"]) if c["text_score"] > 0][: args.top]
    by_scene = sorted(scored, key=lambda x: -x["scene_score"])[: args.top] if q_scene else []
    scn_ids = {c["id"] for c in by_scene}
    both = [c["id"] for c in by_caption if c["id"] in scn_ids]  # same caption AND same clip
    ensure_thumbs([c["id"] for c in by_caption + by_scene + by_name])
    caption_sheet = scene_sheet = name_sheet = None
    if by_name:
        name_sheet = str(work / "clip_name_candidates.jpg")
        make_sheet(sheet_img or Image.new("RGB", (216, 384), "white"), by_name, name_sheet)
    if by_caption:
        caption_sheet = str(work / "caption_candidates.jpg")
        make_sheet(sheet_img or Image.new("RGB", (216, 384), "white"), by_caption, caption_sheet)
    if by_scene:
        scene_sheet = str(work / "scene_candidates.jpg")
        make_sheet(q_clip, by_scene, scene_sheet, scene=True)
    clip = {}
    if args.input:  # the clip itself, found by its details (mirrored / cropped / covered by text is fine)
        src = Path(args.input) if Path(args.input).exists() else next(
            (g for g in work.glob("input.*") if g.suffix not in (".part", ".ytdl", ".temp")), None)
        clip = run_clip("search", src, "--top", max(args.top, 12), "--out", work, timeout=300 if PUBLISHER else 540) if src else {"error": "no input file"}
    note = None
    if args.input and not args.text and not q_caption:
        note = ("query_caption is empty (no OCR on this machine, or it read nothing). Look at the frames in "
                "workdir/frames, read the top caption yourself and rerun: search <input> --text \"<caption>\"")
    print(json.dumps({"mode": "publisher" if PUBLISHER else "mirror", "ocr_engine": ocr_engine(), "note": note,
                      "query_caption": q_caption, "query_overlay": q_overlay, "frames": len(q_hashes),
                      "library_size": len(index), "workdir": str(work),
                      "query_clip": str(work / "query_clip.jpg") if q_scene else None,
                      "clip_match_sheet": clip.get("clip_match_sheet"), "by_clip_match": clip.get("by_clip_match", []),
                      **({"clip_match_error": clip["error"]} if clip.get("error") else {}),
                      **({"clip_data_warning": clip["clip_data_warning"]} if clip.get("clip_data_warning") else {}),
                      "caption_sheet": caption_sheet, "scene_sheet": scene_sheet, "both": both,
                      "by_caption": by_caption, "by_scene": by_scene,
                      **({"clip_name_total": name_total, "clip_name_sheet": name_sheet, "by_clip_name": by_name}
                         if args.clip else {})}, ensure_ascii=False, indent=1))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("update"); u.add_argument("--reclassify", action="store_true")
    bf = sub.add_parser("backfill"); bf.add_argument("--part", help="do one share of the channels, e.g. 1/2")
    sub.add_parser("publish"); sub.add_parser("clip-setup")
    stp = sub.add_parser("status"); stp.add_argument("--sync", action="store_true", help="mirror: re-download now")
    ro = sub.add_parser("reocr"); ro.add_argument("--all", action="store_true")
    s = sub.add_parser("search"); s.add_argument("input", nargs="?"); s.add_argument("--text"); s.add_argument("--clip", help='film / show / character name(s), "A|B" for alternatives'); s.add_argument("--top", type=int, default=12)
    th = sub.add_parser("thumbs"); th.add_argument("ids", nargs="+")
    argv = sys.argv[1:]
    if argv[:1] == ["thumbs"] and "--" not in argv:  # video ids may start with "-" (e.g. --qrAMGzmlI)
        argv = ["thumbs", "--", *argv[1:]]
    if argv[:1] == ["search"]:  # same for --text "-something" -> --text=-something
        fixed, i = [], 0
        while i < len(argv):
            if argv[i] == "--text" and i + 1 < len(argv):
                fixed.append("--text=" + argv[i + 1]); i += 2
            else:
                fixed.append(argv[i]); i += 1
        argv = fixed
    args = ap.parse_args(argv)
    DATA.mkdir(parents=True, exist_ok=True)
    if args.cmd in ("update", "backfill", "reocr", "publish"):
        require_publisher(args.cmd)
        lock = DATA / ".lock"
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode()); os.close(fd)
        except FileExistsError:
            try:
                owner = int(lock.read_text().strip() or 0)
            except Exception:
                owner = 0
            age = time.time() - lock.stat().st_mtime
            if owner and pid_alive(owner) and age < 6 * 3600:  # refreshed on every log line
                log(f"{args.cmd}: another job (pid {owner}) is running — skipped")
                return
            lock.write_text(str(os.getpid()))  # stale lock (process gone / killed): take it over
        try:
            {"update": cmd_update, "backfill": cmd_backfill, "reocr": cmd_reocr,
             "publish": cmd_publish}[args.cmd](args)
        finally:
            lock.unlink(missing_ok=True)
        return
    {"status": cmd_status, "search": cmd_search, "thumbs": cmd_thumbs, "clip-setup": cmd_clip_setup}[args.cmd](args)

if __name__ == "__main__":
    main()
