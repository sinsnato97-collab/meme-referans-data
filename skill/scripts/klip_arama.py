"""Klibi görüntüsünden bulur: ters çevrilmiş, kırpılmış, rengi değişmiş ya da üstüne yazı binmiş olsa da tanır.

memeref.py bunu kendisi çağırır; elle de çalışır:
  python -P klip_arama.py update            Yeni kapakların ayrıntı noktalarını ekler, süresi dolanları atar (yalnızca ana bilgisayar)
  python -P klip_arama.py search <video ya da görsel> [--top 12] [--out klasor]
  python -P klip_arama.py status
  python -P klip_arama.py paylas            Hazır veriyi GitHub'a yükler (yalnızca ana bilgisayar)
  python -P klip_arama.py indir             Hazır veriyi GitHub'dan indirir (öteki bilgisayarlar)

Her kapaktan ~500 ayrıntı noktası (SIFT) çıkarılır. Arananın kareleri ve aynadaki görüntüleri bu noktalarla eşleştirilir, sonra
noktaların tek bir düzgün kaydırma/ölçekleme ile üst üste gelip gelmediği denetlenir. Veriler: ~/MemeReferans/klip/

Kapakları yalnızca ana bilgisayar işler. Sonuç, parçalar hâlinde GitHub deposunun "klip" sürümüne (Releases) yüklenir: ilk parçalar
yayın tarihine göre 1000'er kapak, sonra her gün o günün yeni kapakları. İçindeki kapakların hepsinin süresi dolan parça silinir.
Öteki bilgisayarlar eksik parçaları indirip aynı dizini kurar.
"""
import argparse, hashlib, importlib.util, json, os, shutil, subprocess, sys, time, urllib.error, urllib.request
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
import cv2, numpy as np

ARSIV = Path(os.environ.get("MEMEREF_HOME") or os.environ.get("MEMEREF_DATA") or os.path.expanduser("~/MemeReferans"))
KLIP = ARSIV / "klip"
PARCALAR, LISTE, KILIT = KLIP / "parcalar", KLIP / "liste.json", KLIP / ".kilit"
ANA = (ARSIV / "publisher.json").exists()
DEPO, SURUM, PARCA_KAPAK = os.environ.get("MEMEREF_REPO", "sinsnato97-collab/meme-referans-data"), "klip", 1000
EN, NOKTA, KUTU = 440, 500, 44
GRUP, YOKLA, KOMSU, ESIK = 4096, 6, 6, .80
GIZLI = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def memeref():
    """Kapak indirme ve ffmpeg bulma işleri memeref.py içinde hazır."""
    s = importlib.util.spec_from_file_location("memeref", Path(__file__).with_name("memeref.py"))
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m


# ---------------------------------------------------------------- ayrıntı noktaları
def ayrinti(gri, nokta=NOKTA):
    """Noktalar resme eşit dağıtılır; yoksa hepsi üste binmiş yazıya toplanır ve sahne kaybolur."""
    s = cv2.SIFT_create(nfeatures=0, contrastThreshold=0.008, edgeThreshold=14)
    k, d = s.detectAndCompute(gri, None)
    if d is None:
        return np.zeros((0, 2), np.float32), np.zeros((0, 128), np.uint8)
    d = np.sqrt(d / (d.sum(1, keepdims=True) + 1e-7))
    guc = np.array([p.response for p in k]); yer = np.array([p.pt for p in k])
    kutu = (yer[:, 1] // KUTU).astype(int) * 1000 + (yer[:, 0] // KUTU).astype(int)
    o = np.lexsort((-guc, kutu)); ilk = np.r_[True, np.diff(kutu[o]) != 0]
    icsira = np.arange(len(o)) - np.maximum.accumulate(np.where(ilk, np.arange(len(o)), 0))
    sira = o[np.lexsort((-guc[o], icsira))][:nokta]
    return np.float32([k[i].pt for i in sira]), np.clip(d[sira] * 255, 0, 255).astype(np.uint8)

def klip_kismi(img, bas):
    # .55'ten aşağısı arşivde yanlış ölçülmüş oluyor, o zaman bütün kapağa bakılır
    return img[int(img.shape[0] * bas):] if bas and bas < .55 else img

def hazirla(img, bas=0):
    img = klip_kismi(img, bas)
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    r, c = np.where(g.std(1) > 10)[0], np.where(g.std(0) > 10)[0]
    if len(r) > 40 and len(c) > 40:
        g = g[r[0]:r[-1] + 1, c[0]:c[-1] + 1]
    a, b = np.percentile(g[::4, ::4], (1, 99))   # flaşla solmuş ya da karanlık görüntüyü açar
    if b - a > 12:
        g = np.clip((g.astype(np.float32) - a) * (255 / (b - a)), 0, 255).astype(np.uint8)
    o = EN / g.shape[1]
    return cv2.resize(g, (EN, max(40, int(g.shape[0] * o))), interpolation=cv2.INTER_AREA if o < 1 else cv2.INTER_LINEAR)

def kapak_oku(vid, kucuk=False):
    return cv2.imdecode(np.fromfile(ARSIV / "thumbs" / f"{vid}.jpg", np.uint8), cv2.IMREAD_REDUCED_COLOR_2 if kucuk else 1)

def kapak_isle(a):
    cv2.setNumThreads(1)
    vid, bas = a
    try:
        return vid, *ayrinti(hazirla(kapak_oku(vid, True), bas))
    except Exception:
        return vid, None, None


# ---------------------------------------------------------------- dizin
def guncel():
    p = KLIP / "guncel.txt"
    k = KLIP / p.read_text().strip() if p.exists() else None
    return k if k and (k / "tan.npy").exists() else None

def yerlestir(ad):
    """Yeni dizini geçerli yapar, eskisini siler. Yarıda kalırsa eskisi geçerli kalır."""
    (KLIP / "guncel.tmp").write_text(ad); os.replace(KLIP / "guncel.tmp", KLIP / "guncel.txt")
    for d in KLIP.glob("d*"):
        if d.is_dir() and d.name != ad: shutil.rmtree(d, ignore_errors=True)

def cmd_update(_):
    if not ANA: raise SystemExit("update yalnızca ana bilgisayarda çalışır; burada: klip_arama.py indir")
    import torch
    t0 = time.time(); KLIP.mkdir(parents=True, exist_ok=True)
    index = json.loads((ARSIV / "index.json").read_text(encoding="utf-8"))
    eski, k, mer = {}, guncel(), None
    if k:
        ids, say = np.load(k / "ids.npy"), np.load(k / "say.npy")
        yer, tan, kap = np.load(k / "yer.npy"), np.load(k / "tan.npy"), np.load(k / "kapak.npy")
        mer = torch.from_numpy(np.load(k / "mer.npy"))
        s = np.argsort(kap, kind="stable"); yer, tan = yer[s], tan[s]; son = np.r_[0, np.cumsum(say)]
        eski = {str(v): (yer[son[i]:son[i + 1]], tan[son[i]:son[i + 1]]) for i, v in enumerate(ids) if v in index}
    yeni = [(v, e.get("meme_start")) for v, e in index.items() if v not in eski and (ARSIV / "thumbs" / f"{v}.jpg").exists()]
    atilan = (len(ids) - len(eski)) if k else 0
    if k and not yeni and not atilan:
        print(json.dumps({"kapak": len(eski), "yeni": 0, "atilan": 0, "saniye": round(time.time() - t0)})); return
    if len(yeni) > 40:
        with ProcessPoolExecutor(max(2, (os.cpu_count() or 4) - 2)) as h:
            sonuc = list(h.map(kapak_isle, yeni, chunksize=32))
    else:
        sonuc = [kapak_isle(y) for y in yeni]
    eski.update({v: (p, d) for v, p, d in sonuc if p is not None})
    ids = [v for v in index if v in eski]; say = np.array([len(eski[v][0]) for v in ids])
    yer = np.concatenate([eski[v][0] for v in ids]).astype(np.float32); tan = np.concatenate([eski[v][1] for v in ids]); eski.clear()
    birim = lambda a: torch.nn.functional.normalize(torch.from_numpy(np.asarray(a).astype(np.float32)), dim=1)
    if mer is None:
        rng = np.random.default_rng(0); orn = birim(tan[np.sort(rng.choice(len(tan), min(len(tan), 60 * GRUP), replace=False))])
        mer = orn[torch.randperm(len(orn), generator=torch.Generator().manual_seed(0))[:GRUP]].clone()
        for _i in range(8):
            g = torch.cat([(p @ mer.T).argmax(1) for p in orn.split(50_000)]); n = torch.bincount(g, minlength=len(mer))
            mer = torch.where((n > 0)[:, None], torch.nn.functional.normalize(torch.zeros_like(mer).index_add_(0, g, orn), dim=1), mer)
    g = np.concatenate([(birim(tan[i:i + 100_000]) @ mer.T).argmax(1).numpy() for i in range(0, len(tan), 100_000)])
    s = np.argsort(g, kind="stable")
    ad = time.strftime("d%Y%m%d_%H%M%S"); y = KLIP / ad; y.mkdir()
    np.save(y / "tan.npy", tan[s]); np.save(y / "yer.npy", yer[s]); np.save(y / "kapak.npy", np.repeat(np.arange(len(say)), say).astype(np.int32)[s])
    np.save(y / "mer.npy", mer.numpy()); np.save(y / "bas.npy", np.r_[0, np.cumsum(np.bincount(g, minlength=len(mer)))])
    np.save(y / "ids.npy", np.array(ids)); np.save(y / "say.npy", say)
    yerlestir(ad)
    print(json.dumps({"kapak": len(ids), "yeni": len(yeni), "atilan": atilan, "saniye": round(time.time() - t0)}))


# ---------------------------------------------------------------- paylaşma: ana bilgisayar yükler, ötekiler indirir
def ozet(yol):
    with open(yol, "rb") as f: return hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(f.read()).hexdigest()

def uzak(ad, yol=None, deneme=4):
    """Sürümdeki bir dosyayı indirir; yol verilirse diske (yarım dosya varsa kaldığı yerden), verilmezse belleğe."""
    for i in range(deneme):
        try:
            var = yol.stat().st_size if yol and yol.exists() else 0
            r = urllib.request.Request(f"https://github.com/{DEPO}/releases/download/{SURUM}/{ad}", headers={"User-Agent": "meme-referans", **({"Range": f"bytes={var}-"} if var else {})})
            with urllib.request.urlopen(r, timeout=60) as g:
                if yol is None: return g.read()
                with open(yol, "ab" if g.status == 206 else "wb") as f:
                    while b := g.read(1 << 18): f.write(b)
                return yol
        except urllib.error.HTTPError as e:
            if e.code == 416: return yol   # dosyanın tamamı zaten inmiş
            if i == deneme - 1: raise
            time.sleep(3 * (i + 1))
        except Exception:
            if i == deneme - 1: raise
            time.sleep(3 * (i + 1))

def uzak_liste():
    """Aynı adla yenilenen dosyanın eski hâli indirme adresinde bir süre daha görünür; bu yüzden dosyaya numarasıyla gidilir."""
    def al(yol, tur):
        r = urllib.request.Request(f"https://api.github.com/repos/{DEPO}/releases/{yol}", headers={"User-Agent": "meme-referans", "Accept": tur})
        with urllib.request.urlopen(r, timeout=30) as g: return g.read()
    try:
        no = next(a["id"] for a in json.loads(al(f"tags/{SURUM}", "application/vnd.github+json"))["assets"] if a["name"] == "liste.json")
        return al(f"assets/{no}", "application/octet-stream")
    except Exception:   # api.github.com kapalıysa ya da saatlik sınırı dolduysa
        y = uzak("liste.json", deneme=2)
        eski = LISTE.read_bytes() if LISTE.exists() else None
        return eski if eski and json.loads(eski)["tarih"] > json.loads(y)["tarih"] else y

def gh(*a, girdi=None, hata=True):
    exe = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
    r = subprocess.run([exe, *a], input=girdi, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=GIZLI)
    if hata and r.returncode: raise SystemExit(f"gh {' '.join(a[:3])}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r

def surum_ac():
    """Sürüm etiketi boş bir kayda bağlanır; arşivin eski bir hâline bağlansa depo o hâli hep saklardı."""
    if gh("release", "view", SURUM, "-R", DEPO, hata=False).returncode == 0: return
    api = lambda yol, **v: json.loads(gh("api", f"repos/{DEPO}/git/{yol}", "--input", "-", girdi=json.dumps(v)).stdout)["sha"]
    agac = api("trees", tree=[{"path": "README.md", "mode": "100644", "type": "blob", "content": "Klip arama verisi. Otomatik güncellenir.\n"}])
    kayit = api("commits", message="klip verisi", tree=agac, parents=[])
    gh("api", f"repos/{DEPO}/git/refs", "--input", "-", girdi=json.dumps({"ref": f"refs/tags/{SURUM}", "sha": kayit}))
    gh("release", "create", SURUM, "-R", DEPO, "--verify-tag", "--title", "Klip arama verisi",
       "--notes", "Kapakların ayrıntı noktaları. meme-referans skill'i kendisi indirir, elle bir şey yapmak gerekmez.")

def cmd_paylas(_):
    if not ANA: raise SystemExit("paylas yalnızca ana bilgisayarda çalışır")
    t0 = time.time(); K = guncel()
    if not K: raise SystemExit("klip dizini yok; önce: klip_arama.py update")
    ids = [str(x) for x in np.load(K / "ids.npy")]; bas = np.load(K / "bas.npy"); kap = np.load(K / "kapak.npy")
    tan, yer = np.load(K / "tan.npy", mmap_mode="r"), np.load(K / "yer.npy", mmap_mode="r"); mer = ozet(K / "mer.npy")[:10]
    surum_ac(); var = {a["name"]: a["apiUrl"] for a in json.loads(gh("release", "view", SURUM, "-R", DEPO, "--json", "assets").stdout)["assets"]}
    liste = json.loads(gh("api", var["liste.json"], "-H", "Accept: application/octet-stream").stdout) if "liste.json" in var else {}
    canli = set(ids)
    # Merkezler değiştiyse eski parçalar yeni dizine uymaz, hepsi baştan yüklenir
    parca = [p for p in liste.get("parcalar", []) if liste.get("mer") == mer and p["ad"] in var and canli & set(p["ids"])]
    paylasilan = {v for p in parca for v in p["ids"]}; index = json.loads((ARSIV / "index.json").read_text(encoding="utf-8"))
    yeni = sorted((i for i, v in enumerate(ids) if v not in paylasilan), key=lambda i: (index.get(ids[i]) or {}).get("published", ""))
    gecici = KLIP / "yukle"; shutil.rmtree(gecici, ignore_errors=True); gecici.mkdir()
    grup = np.repeat(np.arange(len(bas) - 1), np.diff(bas))

    def hazirla_yukle(uye):
        no = np.full(len(ids), -1, np.int32); no[uye] = np.arange(len(uye)); r = np.nonzero(no[kap] >= 0)[0]; y = gecici / f"{uye[0]}.npz"
        np.savez_compressed(y, ids=np.array([ids[i] for i in uye]), kapak=no[kap[r]].astype(np.uint16), yer=yer[r], tan=tan[r],
                            bas=np.r_[0, np.cumsum(np.bincount(grup[r], minlength=len(bas) - 1))])
        o = ozet(y); ad = f"{mer}-{o[:12]}.npz"; y = y.rename(gecici / ad); boy = y.stat().st_size
        if ad not in var: gh("release", "upload", SURUM, str(y), "-R", DEPO, "--clobber")
        y.unlink(); return dict(ad=ad, sha=o, boy=boy, ids=[ids[i] for i in uye])
    try:
        with ThreadPoolExecutor(3) as h:
            eklenen = list(h.map(hazirla_yukle, [yeni[i:i + PARCA_KAPAK] for i in range(0, len(yeni), PARCA_KAPAK)]))
        silinecek = {a for a in var if a.endswith((".npz", ".npy"))} - {p["ad"] for p in parca + eklenen} - {f"{mer}.npy"}
        if eklenen or silinecek or liste.get("mer") != mer or len(parca) != len(liste.get("parcalar", [])):
            if f"{mer}.npy" not in var:
                shutil.copyfile(K / "mer.npy", gecici / f"{mer}.npy"); gh("release", "upload", SURUM, str(gecici / f"{mer}.npy"), "-R", DEPO, "--clobber")
            (gecici / "liste.json").write_text(json.dumps(dict(mer=mer, mer_sha=ozet(K / "mer.npy"), tarih=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), parcalar=parca + eklenen)), encoding="utf-8")
            gh("release", "upload", SURUM, str(gecici / "liste.json"), "-R", DEPO, "--clobber")
            for a in silinecek: gh("release", "delete-asset", SURUM, a, "-R", DEPO, "--yes", hata=False)   # liste yenilendikten sonra
    finally:
        shutil.rmtree(gecici, ignore_errors=True)
    print(json.dumps({"paylasilan_kapak": len(paylasilan & canli) + len(yeni), "yeni": len(yeni), "yuklenen_mb": round(sum(p["boy"] for p in eklenen) / 1e6),
                      "parca": len(parca) + len(eklenen), "silinen_parca": len(silinecek), "saniye": round(time.time() - t0)}))

def kilitle():
    KLIP.mkdir(parents=True, exist_ok=True)
    try:
        if not memeref().pid_alive(int(KILIT.read_text() or 0)) or time.time() - KILIT.stat().st_mtime > 3600: KILIT.unlink()   # yarıda kesilmiş eski iş
    except (OSError, ValueError): pass
    try:
        with open(KILIT, "x") as f: f.write(str(os.getpid()))
        return True
    except FileExistsError: return False

def cmd_indir(_):
    if ANA: print(json.dumps({"durum": "ana bilgisayar, indirme gerekmez"})); return
    t0 = time.time()
    if not kilitle(): raise SystemExit("klip verisi şu anda başka bir işlemde indiriliyor, bitmesini bekle")
    try:
        ham = uzak_liste(); liste = json.loads(ham); index = json.loads((ARSIV / "index.json").read_text(encoding="utf-8"))
        parca = [p for p in liste["parcalar"] if any(v in index for v in p["ids"])]; PARCALAR.mkdir(exist_ok=True)
        dosya = [dict(ad=f"{liste['mer']}.npy", sha=liste["mer_sha"], boy=0)] + parca
        eksik = [p for p in dosya if not (PARCALAR / p["ad"]).exists()]; toplam = sum(p["boy"] for p in eksik) / 1e6; biten = [0]
        def al(p):
            g = PARCALAR / (p["ad"] + ".part")
            for i in range(3):
                uzak(p["ad"], g)
                if ozet(g) == p["sha"]: break
                g.unlink()
            else: raise RuntimeError(f"{p['ad']} bozuk iniyor")
            os.replace(g, PARCALAR / p["ad"]); os.utime(KILIT); biten[0] += p["boy"] / 1e6
            print(f"indirilen {biten[0]:.0f} / {toplam:.0f} MB", file=sys.stderr, flush=True)
        with ThreadPoolExecutor(4) as h: list(h.map(al, eksik))   # yarıda kesilirse inen parçalar kalır, devamı sonra iner
        sahip = {v: p["ad"] for p in parca for v in p["ids"] if v in index}; ids = [v for v in index if v in sahip]
        K = guncel(); ayni = K and (K / "mer.npy").exists() and ozet(K / "mer.npy") == liste["mer_sha"] and [str(x) for x in np.load(K / "ids.npy")] == ids
        if not ayni: kur(ids, sahip, parca, liste["mer"])
        for f in PARCALAR.iterdir():
            if f.name not in {p["ad"] for p in dosya}: f.unlink(missing_ok=True)
        LISTE.write_bytes(ham)
        print(json.dumps({"kapak": len(ids), "arsiv": len(index), "indirilen_mb": round(toplam), "veri_tarihi": liste["tarih"], "saniye": round(time.time() - t0)}))
    finally:
        KILIT.unlink(missing_ok=True)

def kur(ids, sahip, parca, mer):
    """Parçaları tek dizinde birleştirir. Parçaların içi zaten gruplara göre sıralı; bellek az kullanılsın diye doğrudan diske yazılır."""
    no = {v: i for i, v in enumerate(ids)}; G = len(np.load(PARCALAR / f"{mer}.npy")); say = np.zeros(len(ids), np.int64); oku = []
    for p in parca:
        with np.load(PARCALAR / p["ad"]) as z:
            yeni_no = np.array([no[v] if sahip.get(v) == p["ad"] else -1 for v in map(str, z["ids"])], np.int32)
            k = yeni_no[z["kapak"]]; g = np.repeat(np.arange(G), np.diff(z["bas"]))[k >= 0]
        oku.append((p["ad"], yeni_no, np.bincount(g, minlength=G))); say += np.bincount(k[k >= 0], minlength=len(ids))
    bas = np.r_[0, np.cumsum(sum(o[2] for o in oku))]; sira = bas[:-1].copy(); N = int(bas[-1])
    ad = time.strftime("d%Y%m%d_%H%M%S"); y = KLIP / ad; shutil.rmtree(y, ignore_errors=True); y.mkdir()
    ac = lambda a, t, s: np.lib.format.open_memmap(y / f"{a}.npy", mode="w+", dtype=t, shape=s)
    kap, yer, tan = ac("kapak", np.int32, (N,)), ac("yer", np.float32, (N, 2)), ac("tan", np.uint8, (N, 128))
    for d, yeni_no, n in oku:
        with np.load(PARCALAR / d) as z:
            k = yeni_no[z["kapak"]]; m = k >= 0
            hedef = np.repeat(sira - np.r_[0, np.cumsum(n)[:-1]], n) + np.arange(n.sum())
            kap[hedef], yer[hedef], tan[hedef] = k[m], z["yer"][m], z["tan"][m]
        sira += n; os.utime(KILIT)
    for a in (kap, yer, tan): a.flush()
    del kap, yer, tan, a
    np.save(y / "bas.npy", bas); np.save(y / "ids.npy", np.array(ids)); np.save(y / "say.npy", say); shutil.copyfile(PARCALAR / f"{mer}.npy", y / "mer.npy")
    yerlestir(ad)

def tazele():
    """Öteki bilgisayarda aramadan önce: yeni kapakların verisi varsa indirir. Olmazsa eldekiyle aranır ve bu söylenir."""
    if ANA or not guncel(): return None
    try:
        if LISTE.exists() and time.time() - LISTE.stat().st_mtime < 1800: return None
        if LISTE.exists() and uzak_liste() == LISTE.read_bytes():
            index = json.loads((ARSIV / "index.json").read_text(encoding="utf-8")); var = {str(x) for x in np.load(guncel() / "ids.npy")}
            if all(v in var for p in json.loads(LISTE.read_bytes())["parcalar"] for v in p["ids"] if v in index): os.utime(LISTE); return None
        for _i in range(24):   # aynı anda başlayan başka bir arama indiriyorsa onu bekler
            r = subprocess.run([sys.executable, *(["-P"] if sys.version_info >= (3, 11) else []), __file__, "indir"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=GIZLI)
            if "başka bir işlemde" not in r.stderr: break
            time.sleep(10)
        return None if r.returncode == 0 else r.stderr.strip()[-200:]
    except Exception as e:
        return f"{type(e).__name__}: {e}"[-200:]


# ---------------------------------------------------------------- arama
def kareler(yol, fps=3, en_cok=45):
    yol = Path(yol)
    if yol.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        return cv2.imdecode(np.fromfile(yol, np.uint8), 1)[None]
    if shutil.which("ffprobe"):
        b = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                                       "-of", "json", str(yol)], capture_output=True, creationflags=GIZLI).stdout)
        s, sure = b["streams"][0], max(.5, float(b["format"]["duration"]))
    else:   # yalnızca pip ile gelen ffmpeg varsa ffprobe olmaz
        v = cv2.VideoCapture(str(yol)); s = dict(width=v.get(cv2.CAP_PROP_FRAME_WIDTH), height=v.get(cv2.CAP_PROP_FRAME_HEIGHT))
        sure = max(.5, v.get(cv2.CAP_PROP_FRAME_COUNT) / (v.get(cv2.CAP_PROP_FPS) or 30)); v.release()
        if not s["width"]: raise SystemExit(f"video açılamadı: {yol}")
    ffmpeg = shutil.which("ffmpeg") or memeref().ffmpeg_exe()
    if not ffmpeg: raise SystemExit("ffmpeg yok: pip install imageio-ffmpeg")
    en = 540; boy = int(en * s["height"] / s["width"]) // 2 * 2
    ham = subprocess.run([ffmpeg, "-v", "error", "-i", str(yol), "-vf", f"fps={min(fps, en_cok / sure):.3f},scale={en}:{boy}",
                          "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True, creationflags=GIZLI).stdout
    return np.frombuffer(ham, np.uint8).reshape(-1, boy, en, 3)

def serit_bul(a):
    """Hiç değişmeyen üst ve alt şeritleri (yazı şeridi, siyah kenar) atar; yalnızca hareket eden kısım kalır."""
    if len(a) < 3: return a
    h = a.astype(np.float32).std(0).mean(-1)
    r, c = np.where((h > 6).mean(1) > .15)[0], np.where((h > 6).mean(0) > .15)[0]
    return a[:, r[0]:r[-1] + 1, c[0]:c[-1] + 1] if len(r) > a.shape[1] * .15 and len(c) > a.shape[2] * .3 else a

def ara(yol, kac=12):
    import torch
    K = guncel()
    if not K: raise SystemExit("klip dizini yok; klip_arama.py update" if ANA else "klip verisi bu bilgisayara henüz indirilmemiş: memeref.py clip-setup")
    IDS, BAS, MER = np.load(K / "ids.npy"), np.load(K / "bas.npy"), torch.from_numpy(np.load(K / "mer.npy"))
    TAN, KAP, YER = (np.load(K / f"{a}.npy", mmap_mode="r") for a in ("tan", "kapak", "yer"))
    k = serit_bul(kareler(yol))
    griler = [g for d in map(hazirla, k) for g in (d, d[:, ::-1].copy())]
    with ThreadPoolExecutor(8) as h:
        oz = list(h.map(lambda g: ayrinti(g, 450), griler))
    q = np.concatenate([d for _, d in oz]); kare = np.repeat(np.arange(len(oz)), [len(p) for p, _ in oz]); qyer = np.concatenate([p for p, _ in oz])
    if not len(q): return k, []
    Q = torch.nn.functional.normalize(torch.from_numpy(q.astype(np.float32)), dim=1)
    is_ = defaultdict(list)
    for i, g in enumerate((Q @ MER.T).topk(min(YOKLA, len(MER)), 1).indices.numpy()):
        for j in g: is_[int(j)].append(i)

    def tara(a):
        g, qi = a; b, s = BAS[g], BAS[g + 1]
        if s <= b: return None
        D = torch.nn.functional.normalize(torch.from_numpy(np.asarray(TAN[b:s]).astype(np.float32)), dim=1)
        v, n = (Q[qi] @ D.T).topk(min(KOMSU, int(s - b)), 1); r = (v > ESIK).nonzero()
        return np.asarray(qi)[r[:, 0].numpy()], b + n[v > ESIK].numpy()
    torch.set_num_threads(1)
    with ThreadPoolExecutor(8) as h:
        cik = [c for c in h.map(tara, is_.items()) if c is not None and len(c[0])]
    if not cik: return k, []
    qi, ni = (np.concatenate([c[i] for c in cik]) for i in range(2)); kp = np.asarray(KAP)[ni]; N = len(IDS)
    # Her yerde rastlanan ayrıntı (harfler, düz köşeler) az, nadir olan çok sayılır
    agirlik = 1 / np.maximum(np.bincount(np.unique(qi.astype(np.int64) * N + kp) // N, minlength=len(q)), 1)
    anahtar = kare[qi].astype(np.int64) * N + kp
    es = np.unique(np.stack([anahtar, qi]), axis=1); a, yeri = np.unique(es[0], return_inverse=True)
    n = np.bincount(yeri.ravel(), weights=agirlik[es[1]]); aday = {}
    for x in np.argsort(-n)[:1500]: aday.setdefault(int(a[x] % N), []).append(int(a[x]))
    sira = np.argsort(anahtar, kind="stable"); sa = anahtar[sira]; yer = np.asarray(YER)

    def dogrula(cid):
        iyi = (0, 0, 0)
        for an in aday[cid][:4]:
            r = sira[np.searchsorted(sa, an):np.searchsorted(sa, an, "right")]
            if len(r) < 6: continue
            p2 = yer[ni[r]]; M, m = cv2.estimateAffine2D(qyer[qi[r]], p2, method=cv2.RANSAC, ransacReprojThreshold=7, maxIters=2000)
            if M is None: continue
            o = np.linalg.svd(M[:, :2], compute_uv=False)
            if o[1] < .35 or o[0] > 3 or o[0] / max(o[1], 1e-3) > 2.2 or np.linalg.det(M[:, :2]) < 0: continue
            ic = m.ravel().astype(bool); u = len(np.unique(np.round(p2[ic] / 6), axis=0)); y = len(np.unique((p2[ic] // 50).astype(int), axis=0))
            iyi = max(iyi, (u, y, an // N))
        return cid, *iyi
    with ThreadPoolExecutor(8) as h:
        s = sorted(h.map(dogrula, list(aday)[:500]), key=lambda x: (-x[1], -x[2]))
    durum = lambda n, y: "guclu" if n >= 24 and y >= 11 else "bak" if n >= 9 else "zayif"
    return k, [dict(id=str(IDS[c]), nokta=int(n), yayilma=int(y), durum=durum(n, y), kare=int(f // 2), ters=bool(f % 2)) for c, n, y, f in s[:kac] if n]

def yaprak(k, sonuc, index, yol):
    """Her satırda üç çift: solda aranan videonun eşleşen karesi, sağda kapağın klibi."""
    def kutu(img, w=230, h=190):
        o = min(w / img.shape[1], h / img.shape[0]); r = cv2.resize(img, (max(1, int(img.shape[1] * o)), max(1, int(img.shape[0] * o))))
        t = np.full((h, w, 3), 235, np.uint8); t[:r.shape[0], :r.shape[1]] = r; return t
    cift = []
    for i, c in enumerate(sonuc, 1):
        q = k[min(c["kare"], len(k) - 1)]; q = q[:, ::-1] if c["ters"] else q
        try: p = klip_kismi(kapak_oku(c["id"]), (index.get(c["id"]) or {}).get("meme_start"))
        except Exception: p = np.full((190, 230, 3), 200, np.uint8)
        ust = np.full((26, 460, 3), 255, np.uint8)
        cv2.putText(ust, f"#{i} {c['id']}  {c['nokta']}/{c['yayilma']} {c['durum']}", (4, 19), cv2.FONT_HERSHEY_SIMPLEX, .52, (0, 0, 200) if c["durum"] == "guclu" else (0, 0, 0), 1, cv2.LINE_AA)
        cift.append(np.concatenate([np.concatenate([ust, np.concatenate([kutu(q), kutu(p)], 1)]), np.zeros((216, 5, 3), np.uint8)], 1))
    while len(cift) % 3: cift.append(np.full_like(cift[0], 255))
    im = np.concatenate([np.concatenate(cift[i:i + 3], 1) for i in range(0, len(cift), 3)])
    cv2.imencode(".jpg", im, [1, 88])[1].tofile(str(yol)); return str(yol)

def cmd_search(a):
    uyari = tazele(); k, s = ara(a.input, a.top); index = json.loads((ARSIV / "index.json").read_text(encoding="utf-8")); s = [c for c in s if c["id"] in index]
    goster = [c for c in s if c["durum"] != "zayif"] or s[:3]
    if goster and not ANA: memeref().ensure_thumbs([c["id"] for c in goster])
    out = Path(a.out or "."); sayfa = yaprak(k, goster, index, out / "clip_match.jpg") if goster else None
    for c in s:
        e = index[c["id"]]; c.update(channel=e["channel"], published=e["published"][:10], date_estimated=e.get("date_estimated", False),
                                     caption=e.get("caption", ""), url=f"https://www.youtube.com/shorts/{c['id']}")
    print(json.dumps({"clip_match_sheet": sayfa, "by_clip_match": s, **({"clip_data_warning": f"yeni kapaklar alınamadı, eldeki veriyle arandı: {uyari}"} if uyari else {})}, ensure_ascii=False))

def cmd_status(_):
    K = guncel(); print(json.dumps({"klip_dizini": str(K) if K else None, "kapak": int(len(np.load(K / "ids.npy"))) if K else 0}))


if __name__ == "__main__":
    for c in (sys.stdout, sys.stderr):
        if c: c.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(); alt = p.add_subparsers(dest="k", required=True)
    [alt.add_parser(x) for x in ("update", "status", "paylas", "indir")]; s = alt.add_parser("search"); s.add_argument("input"); s.add_argument("--top", type=int, default=12); s.add_argument("--out")
    a = p.parse_args(); {"update": cmd_update, "status": cmd_status, "search": cmd_search, "paylas": cmd_paylas, "indir": cmd_indir}[a.k](a)
