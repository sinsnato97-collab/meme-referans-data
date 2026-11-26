---
name: meme-referans
description: Meme Referans — Kullanıcının attığı Instagram/TikTok videosunun (veya ekran görüntüsünün) "üstte beyaz şerit + yazı, altta film/dizi sahnesi" konseptinin YouTube Shorts'ta son 3 ayda (90 gün) yapılıp yapılmadığını, abd-le-saat.vercel.app'teki kanallardan toplanan kapak arşiviyle karşılaştırarak bulur ve eşleşen videoların linkini verir. Kullanıcı bir video/reel/link atıp "bu yapılmış mı", "bunu yapan var mı", "referanslarda var mı", "meme referans", "YouTube'da var mı" dediğinde ya da /meme-referans yazdığında kullan.
---

# Meme Referans

Arşiv, `abd-le-saat.vercel.app` sitesinin takip ettiği kanallardan bu konsepti yapanların (her hafta yeniden
kontrol edilir) **son 3 aydaki (90 gün) bütün Shorts kapaklarıdır**. Videolar indirilmez, yalnızca kapaklar
indirilir. 1 Aralık 2026'da pencere 30 günden 90 güne çıkarıldı ve eksik aylar `backfill` ile geriye dönük
dolduruldu. Shorts sekmesi tarih vermediği için geri doldurulan videoların bir kısmının tarihi, gerçek tarihli
komşu videolar arasında enterpolasyonla bulunur (`date_estimated: true`, hata genelde ±1–2 gün). Raporda
kapsamı söylerken `status` çıktısındaki `oldest` tarihini kullan.

## Her ortamda çalışır (iki mod)

- **Ana bilgisayar (publisher):** arşivin sahibi olan tek Windows PC (`~/MemeReferans/publisher.json` var).
  Windows Görev Zamanlayıcı → `MemeReferans-Gunluk`, her gün 17:00 `update` çalıştırır: yeni kapakları indirir,
  okur, 90 günü geçenleri siler, sonra arşivi public GitHub deposuna yükler
  (`github.com/sinsnato97-collab/meme-referans-data`).
- **Yansı (mirror):** başka her bilgisayar ve cloud ortamı. Script `index.json` dosyasını GitHub'dan otomatik
  indirir (30 dakikada bir yeniler), kapakları gerektikçe indirir. Güncelleme yapmaz; `update/backfill/reocr/publish`
  burada reddedilir, bu normaldir. Arşivin tazeliği ana bilgisayarın açık olmasına bağlıdır.

Script: bu skillin klasöründeki `scripts/memeref.py` (yükleme sırasında verilen "Base directory" + `/scripts/memeref.py`).
Aşağıda `<script>` bu tam yol demektir. Python 3 ile `-I` kullanarak çalıştır: `python -I "<script>" ...`
(Linux/macOS'ta `python3`). `numpy`/`PIL` eksik diyorsa: `pip install numpy pillow`, sonra yeniden dene
(pip `--user` ile kurduysan `-I` olmadan çalıştır). Videodan kare çıkarmak için ffmpeg gerekir; yoksa
`pip install imageio-ffmpeg` yeterli. Link indirmek için `pip install yt-dlp`.

## Akış

1. **Durum:** `python -I "<script>" status`. Çıktıda `mode`, `ocr_engine`, `index_file`, `thumbnails`, `oldest`,
   `last_update` var.
   - `mode: publisher` ve `last_update` 26 saatten eskiyse önce `python -I "<script>" update` çalıştır
     (güncelleme + GitHub'a yükleme 2–5 dk sürer: komutu 10 dk zaman aşımıyla ya da arka planda çalıştır).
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
   - **Klip için:** aynı sahne kapakta başka bir anından alınmış olabilir (parmak izi tutmaz). Film/dizi/
     karakter adıyla `"caption"`, `"overlay"` ve `"yt_title"` alanlarında Grep yap.
   Bulduğun ek adayların kapaklarını `python -I "<script>" thumbs <id> <id> ...` ile al (yansıda indirir,
   yollarını yazar) ve Read ile aç.

6. **Karar — önce iki parçayı ayrı ayrı değerlendir, sonra birleştir:**
   - **Yazı eşleşmesi:** `caption_sheet`'teki ve yazı Grep'indeki her adayın üst yazısı aynı espri mi
     (kelimeler farklı olabilir)? `text_score` nadir kelimeleri ağırlıklı sayar ve kök eşler
     (licence~license, sliming~slime): ≥ 0.6 → büyük olasılıkla aynı yazı; 0.25–0.6 → farklı kelimelerle
     aynı espri OLABİLİR (gerçek testte doğru eşleşme 0.27 ile 3. sıradaydı). `by_caption`'ın ilk 8'ini gözle
     kontrol et.
   - **Klip eşleşmesi:** `scene_sheet`'teki her adayın klibi aynı film/sahne mi? `scene_score` ≥ 0.80 →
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
   - Bulunamadıysa: arşivin kapsamını söyle (kaç kapak, hangi tarih aralığı, kaç kanal).

## Bakım komutları (yalnızca ana bilgisayar)

- `status` → arşiv özeti (yansıda `status --sync` hemen yeniden indirir). `update --reclassify` → tüm
  kanalların konsept kontrolünü hemen yenile. `publish` → arşivi GitHub'a hemen yükle (normalde `update` yapar).
- `reocr` → bütün kapakların yazısını yeniden oku (ör. Windows'a İngilizce OCR paketi kurulduktan sonra).
- Kanal listesi her güncellemede siteden yenilenir. Konsepti yapan kanal: son 8 Shorts'unun en az yarısında
  üstte beyaz şerit + yazı olan kanal (çıkması için oranın %25'in altına düşmesi gerekir).
- Sorun olursa `~/MemeReferans/update.log` dosyasına bak.
- Skill değişirse: GitHub'daki `skill/` klasörü her yayında otomatik güncellenir; claude.ai'deki kopyanın da
  güncel kalması için skill zip'ini claude.ai → Ayarlar → Yetenekler → Skills'e yeniden yükle.
