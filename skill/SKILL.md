---
name: meme-referans
description: Meme Referans — Kullanıcının attığı Instagram/TikTok videosunun (veya ekran görüntüsünün) "üstte beyaz şerit + yazı, altta film/dizi sahnesi" konseptinin YouTube Shorts'ta son 6 ayda (180 gün) yapılıp yapılmadığını, abd-le-saat.vercel.app'teki kanallardan toplanan kapak arşiviyle karşılaştırarak bulur ve eşleşen videoların linkini verir. Kullanıcı bir video/reel/link atıp "bu yapılmış mı", "bunu yapan var mı", "referanslarda var mı", "meme referans", "YouTube'da var mı" dediğinde ya da /meme-referans yazdığında kullan.
---

# Meme Referans

Arşiv, `abd-le-saat.vercel.app` sitesinin takip ettiği kanallardan bu konsepti yapanların (her hafta yeniden
kontrol edilir) **son 6 aydaki (180 gün) bütün Shorts kapaklarıdır**. Videolar indirilmez, yalnızca kapaklar
indirilir. Pencere 1 Aralık 2026'da 30 günden 90 güne, 14 Aralık 2026'da 90 günden 180 güne çıkarıldı; eksik
aylar her seferinde `backfill` ile geriye dönük dolduruldu. GitHub'daki kopyada kapaklar en fazla 360x640'tır
(yazı okunur kalsın diye küçültülmez); pencere sabit olduğu için depo ~6 aylık boyutta (~800 MB) durur. Shorts sekmesi tarih vermediği için geri doldurulan videoların bir kısmının tarihi, gerçek tarihli
komşu videolar arasında enterpolasyonla bulunur (`date_estimated: true`, hata genelde ±1–2 gün). Raporda
kapsamı söylerken `status` çıktısındaki `oldest` tarihini kullan.

## Her ortamda çalışır (iki mod)

- **Ana bilgisayar (publisher):** arşivin sahibi olan tek Windows PC (`~/MemeReferans/publisher.json` var).
  Windows Görev Zamanlayıcı → `MemeReferans-Gunluk`, her gün 17:00 `update` çalıştırır: yeni kapakları indirir,
  okur, 180 günü geçenleri siler, sonra arşivi public GitHub deposuna yükler
  (`github.com/sinsnato97-collab/meme-referans-data`).
- **Yansı (mirror):** başka her bilgisayar ve cloud ortamı. Script `index.json` dosyasını GitHub'dan otomatik
  indirir (30 dakikada bir yeniler), kapakları gerektikçe indirir. Güncelleme yapmaz; `update/backfill/reocr/publish`
  burada reddedilir, bu normaldir. Arşivin tazeliği ana bilgisayarın açık olmasına bağlıdır.
  **Klip eşleştirme burada da ana bilgisayardaki veriyle çalışır:** kapaklar yeniden işlenmez, hazır veri GitHub'dan iner
  (aşağıda "İkinci bilgisayarda ilk kurulum").

## İkinci bilgisayarda ilk kurulum (bir kez)

`status` çıktısında `mode: mirror` ve `clip_matching.kapak: 0` (ya da `error`) ise klip verisi henüz yoktur. Kullanıcının kendi
bilgisayarındaysan kur, geçici bir cloud ortamındaysan kurma (~1,2 GB iner) ve klip eşleştirmenin orada olmadığını raporda söyle.

1. Boş disk en az 6 GB olmalı (kurulu veri ~3 GB). Python 3.11 ve üstü önerilir.
2. `pip install numpy pillow "opencv-python-headless<5" torch imageio-ffmpeg yt-dlp` (OpenCV'nin 5 sürümü bazı bilgisayarlarda hata veriyor, 4 sürümü kurulur.)
3. `python "<script>" clip-setup` → arka planda çalıştır. Yarıda kesilirse aynı komut kaldığı yerden devam eder.
4. `python "<script>" status` → `clip_matching.kapak`, `thumbnails` sayısına çok yakın olmalı.

Sonrası kendiliğinden yürür: her arama yeni veri var mı diye bakar, varsa yalnızca onu indirir (günde bir kez, yaklaşık 1 dakika).

Script: bu skillin klasöründeki `scripts/memeref.py` (yükleme sırasında verilen "Base directory" + `/scripts/memeref.py`).
Aşağıda `<script>` bu tam yol demektir. Python 3 ile `-I` kullanarak çalıştır: `python -I "<script>" ...`
(Linux/macOS'ta `python3`). `numpy`/`PIL` eksik diyorsa: `pip install numpy pillow`, sonra yeniden dene
(pip `--user` ile kurduysan `-I` olmadan çalıştır). Videodan kare çıkarmak için ffmpeg gerekir; yoksa
`pip install imageio-ffmpeg` yeterli. Link indirmek için `pip install yt-dlp`.

## Akış

1. **Durum:** `python -I "<script>" status`. Çıktıda `mode`, `ocr_engine`, `index_file`, `thumbnails`, `oldest`,
   `last_update` var.
   - `mode: publisher` ve `last_update` 26 saatten eskiyse önce `python -I "<script>" update` çalıştır
     (güncelleme + GitHub'a yükleme 11–20 dk sürer: arka planda çalıştır, 10 dk zaman aşımı yüklemeyi yarıda keser).
   - `mode: mirror` ve `last_update` 26 saatten eskiyse: güncelleme burada yapılamaz; raporda "arşiv en son
     <tarih> güncellendi (ana bilgisayar kapalı olabilir)" diye belirt ve devam et.
   - Arşiv indirilemezse (ağ hatası): ortamın ağ ayarı GitHub'ı engelliyor olabilir; kullanıcıya
     `raw.githubusercontent.com` ve `github.com` erişimine izin vermesini söyle.

2. **Girdi:**
   - Video dosyası (mp4/mov) ya da görsel → yolunu doğrudan ver.
   - Instagram/TikTok linki → script yt-dlp ile indirmeyi dener. Instagram giriş isterse ya da ortam siteye
     erişemezse başarısız olur; o zaman kullanıcıdan videoyu dosya olarak (ya da ekran görüntüsü) atmasını iste.
   - Yalnızca metin verildiyse → `--text "caption"`.

3. **Arama — yazı ve sahne AYRI ayrı aranır:** `python -I "<script>" search "<girdi>"` (ya da
   `search --text "..."`). Video/görselin üstteki yazısı ile alttaki klibi birbirinden bağımsız iki aramayla
   karşılaştırılır. Çıktı JSON:
   - `query_caption`: videonun üst yazısı (OCR). **OCR olmayan ortamlarda (`ocr_engine: none`, ör. Linux
     cloud) boş gelir ve `note` alanı bunu söyler:** `workdir/frames/` içinden birkaç kareyi Read ile aç,
     üstteki yazıyı kendin oku ve `search "<girdi>" --text "okuduğun yazı"` ile tekrar ara (girdiyi de ver ki
     sahne araması da yapılsın). OCR yanlış/eksik okuduysa da aynısını yap.
   - `by_clip_match` (**klip eşleştirme, en güvenilir klip araması**): klibi görüntüsündeki
     ayrıntılardan bulur. Ters çevrilmiş, kırpılmış, rengi değişmiş ya da üstüne yazı binmiş klibi de, aynı sahnenin yakın bir
     anını da tanır; film ya da karakter adı gerekmez. Her adayda `nokta` (eşleşen ayrıntı) ve `durum` var: `guclu` → testlerde
     hepsi aynı klipti; `bak` → karışık, gözle karar ver (aynı mekânda geçen başka sahne de olabilir); `zayif` → alakasız.
     `clip_match_sheet`: solda aranan videonun karesi, sağda kapağın klibi, yan yana. **Read ile aç.** Kullanıcıdan klibin
     adını isteme. `clip_match_error` varsa klip eşleştirme çalışmamıştır: raporda söyle, `by_scene` ve ad aramasıyla devam et.
     `clip_data_warning` varsa en yeni kapaklar alınamamış, eldeki veriyle aranmıştır; bunu da söyle.
   - `by_caption` (**yazı araması**): yalnızca üst yazıya göre (`text_score`) en yakın kapaklar, sahne ne
     olursa olsun. `caption_sheet`: sorgu karesi (kırmızı "SORGU") + bu adayların tam kapakları. **Read ile aç.**
   - `by_scene` (**sahne araması**): yalnızca alttaki klibe göre (`scene_score`; beyaz şerit ve yazı kesilip
     atılarak) en yakın kapaklar, yazı ne olursa olsun. `scene_sheet`: sorgunun klibi (kırmızı "SORGU",
     `query_clip`) + adayların yalnızca klip kısımları. **Read ile aç.**
   - `both`: iki listede birden çıkan id'ler (aynı yazı + aynı sahne).
   - Her adayın `thumb` alanı diskteki kapak dosyasıdır.
   - `workdir/frames/`: videonun tamamına yayılmış ~30 kare (YouTube kapağı videonun herhangi bir
     anı olabilir; sahne araması bütün karelerle yapılır). Girdi görselse burada tek kare (`f_001.jpg`) olur.

4. **İki parçayı ayrı ayrı incele:**
   - **Yazı:** esprinin ne olduğunu tek cümleyle çıkar (durum + punchline).
   - **Klip:** alttaki sahnenin hangi film/dizi/animasyondan, hangi karakter/an olduğunu belirle.

5. **Anlamsal tarama (OCR/parmak izi yetmeyebilir), yine iki ayrı tarama:**
   - **Yazı için:** aynı espri farklı kelimelerle yazılmış olabilir. Esprinin anahtar kelimeleri ve
     eşanlamlılarıyla `status` çıktısındaki `index_file` içinde Grep yap (`"caption"` ve `"yt_title"`).
   - **Klip için:** aynı sahne kapakta başka bir anından alınmış olabilir (parmak izi tutmaz). Çoğu kanal
     açıklamaya klibin adını yazar ("x Breaking Bad…", "Transformers - Megatron…"). 4. adımda bulduğun film/dizi
     ve karakter adlarıyla, girdiyi de vererek **mutlaka** ara:
     `python -I "<script>" search "<girdi>" --clip "Breaking Bad|Walter White"` (`|` = veya; İngilizce adlar).
     Çıktıda `by_clip_name`: başlığı, açıklaması ya da üst yazısı bu adı taşıyan videolar, sahne benzerliğine göre
     sıralı (`found_in`, `found_text`: adın nerede geçtiği); `clip_name_total`: toplam sayı; `clip_name_sheet`:
     kapakları, **Read ile aç**. Toplam çoksa `--top 40` ver ya da adı daralt (bölüm/sahne/karakter). Bir videoda
     birden çok klip olabilir, kapak başka klibi gösterebilir. Ad geçmemesi klibin kullanılmadığını kanıtlamaz:
     her kanal yazmaz. Sahnenin tarifini `"yt_desc"` alanında Grep ile de arayabilirsin.
   Bulduğun ek adayların kapaklarını `python -I "<script>" thumbs <id> <id> ...` ile al (yansıda indirir,
   yollarını yazar) ve Read ile aç.

6. **Karar — önce iki parçayı ayrı ayrı değerlendir, sonra birleştir:**
   - **Yazı eşleşmesi:** `caption_sheet`'teki ve yazı Grep'indeki her adayın üst yazısı aynı espri mi
     (kelimeler farklı olabilir)? `text_score` nadir kelimeleri ağırlıklı sayar ve kök eşler
     (licence~license, sliming~slime): ≥ 0.6 → büyük olasılıkla aynı yazı; 0.25–0.6 → farklı kelimelerle
     aynı espri OLABİLİR (gerçek testte doğru eşleşme 0.27 ile 3. sıradaydı). `by_caption`'ın ilk 8'ini gözle
     kontrol et.
   - **Klip eşleşmesi:** önce `clip_match_sheet`: `guclu` ve gözle aynı sahne olan `bak` adayları aynı kliptir. Orada bulunursa
     `scene_sheet`'e gerek yok. Bulunmazsa `scene_sheet` ve ad aramasına da bak. `scene_sheet`'teki her adayın klibi aynı film/sahne mi? `scene_score` ≥ 0.80 →
     neredeyse kesin aynı sahne (aynı sahnenin başka anı da çıkabilir, testte 0.81); 0.60–0.70 alakasız
     kliplerin olağan gürültüsü. Puan düşük olsa da gözle aynı sahneyse eşleşmedir; `by_scene`'in ilk 8'ini
     gözle kontrol et.
   - **Birleştir:** **Aynısı yapılmış** = aynı espri + aynı/çok benzer sahne aynı kapakta (`both` iyi bir
     başlangıç). **Kısmen** = yalnız yazı tuttu (aynı espri, başka sahne) ya da yalnız klip tuttu (aynı sahne,
     başka espri). **Yok** = ikisi de yok.
   Puana körü körüne güvenme; son karar gözle karşılaştırmadır.

7. **Rapor (Türkçe, kısa), yazı ve klip ayrı başlıklarla:**
   - **Sonuç:** Yapılmış / Kısmen / Bulunamadı.
   - **Yazı:** videodaki üst yazı → bu esprinin yapıldığı videolar (yoksa "yazı yapılmamış").
   - **Klip:** sahnenin kaynağı (film/dizi, karakter) → bu klibin kullanıldığı videolar ve onlardaki yazı
     (yoksa "klip kullanılmamış").
   - Her eşleşmede: kanal, tarih (`date_estimated: true` ise "~" koy, tahmini), YouTube linki
     (`https://www.youtube.com/shorts/<id>`), neden eşleştiği (bir cümle). İkisinde birden çıkan video
     "Yapılmış" sonucunun dayanağıdır; bunu en üstte ver.
   - Bulunamadıysa "%100 yapılmamış" deme: bilinen 22 klibin 19'u bulundu (kapak klipte olmayan bir an gösteriyorsa kaçabilir).
     Arşivin kapsamını söyle (kaç kapak, hangi tarih aralığı, kaç kanal).

## Bakım komutları (yalnızca ana bilgisayar)

- `status` → arşiv özeti (yansıda `status --sync` hemen yeniden indirir). `update --reclassify` → tüm
  kanalların konsept kontrolünü hemen yenile. `publish` → arşivi GitHub'a hemen yükle (normalde `update` yapar).
- `backfill [--part 1/2]` → pencereyi geriye dönük doldur (kanalları parçalara bölerek de olur; YouTube 429 verirse
  durur ve aynı komutla kaldığı yerden devam eder). Tarihleri `~/MemeReferans/youtube_api_key.txt` varsa resmî
  YouTube Data API'den alır; bu anahtarı yalnızca backfill kullanır ve backfill bitince dosya silinir. Günlük
  `update` API kullanmaz.
- Başlık ve açıklamalar (`yt_title`, `yt_desc`) günlük güncellemede RSS'ten gelir; RSS dışından bulunanlarınki her
  çalışmada en fazla 60 tane olmak üzere izleme sayfasından tamamlanır.
- Klip eşleştirme `scripts/klip_arama.py` içinde. Günlük `update` sonunda yeni kapakları kendisi ekler, süresi dolanları atar
  (`update.log` içinde `clip index:` satırı), sonra yeni veriyi depodaki `klip` sürümüne (Releases) yükler (`clip share:` satırı; `gh`
  girişi gerekir). Verisi `~/MemeReferans/klip/` (~2 GB; ana bilgisayarda silinirse `python -P "<klasör>/klip_arama.py" update`
  ~10 dakikada baştan kurar, ardından `paylas` bütün veriyi yeniden yükler ve öteki bilgisayarlar da baştan indirir).
- `reocr` → bütün kapakların yazısını yeniden oku (ör. Windows'a İngilizce OCR paketi kurulduktan sonra).
- Kanal listesi her güncellemede siteden yenilenir. Konsepti yapan kanal: son 8 Shorts'unun en az yarısında
  üstte beyaz şerit + yazı olan kanal (çıkması için oranın %25'in altına düşmesi gerekir).
  Ölçümün tanıyamadığı ama gözle doğrulanan kanallara `~/MemeReferans/channels.json` içinde `"pinned": true`
  yazılır; bunlar her zaman konsept sayılır.
- Sorun olursa `~/MemeReferans/update.log` dosyasına bak.
- Skill değişirse: GitHub'daki `skill/` klasörü her yayında otomatik güncellenir; claude.ai'deki kopyanın da
  güncel kalması için skill zip'ini claude.ai → Ayarlar → Yetenekler → Skills'e yeniden yükle.
