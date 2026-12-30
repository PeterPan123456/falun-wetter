#!/usr/bin/env python3
"""Niederschlagskarte mit minimaler Datenmenge: heute und die nächsten zwei Tage.

Bis jetzt SMHI-Radar, dann bis 2 Stunden Kurzfristprognose (verschobenes Radarbild), danach das SMHI-Modell.
Alles auf 8-km-Kacheln mit 3 Stufen, adaptiv arithmetisch kodiert und in kleine, einzeln geprüfte Dateien geteilt,
die der Browser nach einem Verbindungsabbruch nicht noch einmal laden muss. Braucht h5py und numpy."""
import concurrent.futures as cf, datetime as dt, gzip, io, json, math, os, sys, threading, time, urllib.error, urllib.request
import h5py
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://opendata-download-radar.smhi.se/api/version/latest/area/sweden/product/comp/"
MODEL = "https://opendata-download-metfcst.smhi.se/api/category/snow1g/version/1/"
LIVE = "https://peterpan123456.github.io/falun-wetter/r/"
OUT = os.path.join(HERE, "data", "r")
UTC = dt.timezone.utc
BLOCK = 12                      # Stunden je Datei
H, CELL, N = 112, 4, 56        # halbe Kantenlänge in 2-km-Pixeln, Pixel je Kachel, Kacheln je Seite
STEP, FRAMES, AHEAD = 15, 9, 8  # Minuten je Bild, gemessene Bilder, Prognosebilder
LEVELS = (.1, .5, 2)            # mm/h
MIN_HIT = .35                   # ab dieser Trefferquote in der letzten Stunde wird die Prognose gezeigt
# Küste, große Seen (Natural Earth) als SVG-Pfad in Pixelkoordinaten, dann Grenze
MAP = "M228 134l-4-8 3-4 0 4 2 0 0-5-2-2 2-4M181 180l4 0 12-5 2 4-6 2-3 10-36 28-22 2 17 2 4 5M167 -5l3 4-5 5-7 4-4-3-1 2 2 7 6 6-3 4-3 16 3 10-7-2-1 9 6 48 3 3 6 0 3 5 7-3 7 10 11 7 0 6 7 3 7 14 0 4-10 11-17 13 1 2M71 198l-4 4 1 3-2 7-2 1-1 4-5 4-2-2-7 4-5 7-2-2 1-4-6 0-1 2-2-1 2 2-1 3M22 230l5-8-3-3 0-6-2 1-1-2 3 0-2-8 3 4-1 3 2 1 4-14 1 1 4-2 0 2 6 2-1 3 2 3 2 2 2-2-5-21 1 0 2-5 0 4 3 0-2-2 2-2 5 1 6-3 0 2 3-1-1 4 2 0 0-2 3 3 1-3 2 3 1-1 0 6-4 7 1 2 3-1 0-3 2 3M94 212l0 11-2 2 4 1-1 4M82 230l2-8 9-10 1-3 2 2-2 1M135 184l-14 6 1 2-2 1-7-1 2-2-3-3-4 1-6-2 6 0 4-3 7 4 1-4 0 2 7 1 8-2M15 12l-3 18 1 9-2-8-3-3 1-3 2 1 1-2 2-7-1-5 2 0M12 1l-9-5 9 1-3 1 3 3M158 122l-4 5-1-3-1 1-2 4-4 0-1 8-4-3-4 2-1-2 8 0 0-5 16-11-1-2 1-1 1 3-3 4M49 56l3 5 5 2 0-1 3 6-1-3-9-6-3-5 2 2M96 97l-2 4 0 5-3-2 2-1-1-3-5 3-7-9 3-3 8 8 5-2M112 230l3-3 10 1-5 1M16 199l-1 2-1-6-7-8-1-5-1 8 2 16-2-5 1-7-4-14 3 3 1-9 2 5 0-3 3 2-2 1-2 6 8 9 1 5M104 11l-1 1-7 2 1 9-5-7 3 3 0-3-4-4 1-2 3 3 4-1-1-3 4 2-3-4 5 4M74 204l-4 0 4-2-2-2 3 0 2-2 0 8-3 1 0-3M81 227l0 2-1 1 0-2-3-6-2 3-2-1 4-4 4 7M184 180l-3 0-3 6-1-3-3 1 2 0-2 1-4-2 0 3-4-4-3-1 2 4-6 0 2-1-1-2 2-2-8 0-6-7-4 1 5 3-1 1-5-4-2 1-12 1-4-3 6 1 1-1 1 2 2-3 2 1 0-2 2 0 0-4 6 4 2-4 7 2-2-2 2-1 2 3 8 4-2-8 1-2 0 2 5 3 0 3 3 0 2 3 2-6-7-6 1-4-2 0-1 2 1 7-2-6 1-3-4-1 5 0 1-3 3 4-2 4 3 2 0-5 3 7 0 11 9 3"
BORDER = "M20 -5l-1 7 5 17-5 31 11 10 8 11-5 16-12 3 8 31-4 19-9 10-7 3-7 15 2 17-5 20-5 1"


def pixel(lon, lat):
    """Geografisch -> Pixel im SMHI-Komposit (polarstereografisch, Bessel-Ellipsoid)."""
    e = math.sqrt(.006674372230614)
    t = lambda p: math.tan(math.pi / 4 - p / 2) / ((1 - e * math.sin(p)) / (1 + e * math.sin(p))) ** (e / 2)
    k = math.radians(60)
    def xy(lo, la):
        r = 6377397.155 * math.cos(k) / math.sqrt(1 - (e * math.sin(k)) ** 2) * t(math.radians(la)) / t(k)
        return r * math.sin(math.radians(lo - 14)), -r * math.cos(math.radians(lo - 14))
    (x, y), (x0, y0) = xy(lon, lat), xy(5.32395848573793, 69.80737478474711)
    return (x - x0) / 2000, (y0 - y) / 2000


FX, FY = (round(v) for v in pixel(15.6355, 60.6065))


gate, slot = threading.Lock(), [0.0]


def get(url):
    for i in range(3):
        with gate:  # höchstens 3 Abrufe pro Sekunde, SMHI erlaubt 40 in 10 Sekunden
            time.sleep(max(0, slot[0] - time.time()))
            slot[0] = time.time() + .33
        try:
            q = urllib.request.Request(url, headers={"User-Agent": "falun-weather-tool/1.0", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(q, timeout=30) as f:
                b = f.read()
                return gzip.decompress(b) if f.headers.get("Content-Encoding") == "gzip" else b
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise
            time.sleep(32 if e.code == 429 else 3)
        except OSError:
            time.sleep(3)
    raise RuntimeError("Nicht erreichbar: " + url)


def rate(a):
    """Rohwerte -> mm/h (Marshall-Palmer), nan = keine Messung"""
    r = (10 ** ((a * .4 - 30) / 10) / 200) ** (1 / 1.6)
    r = np.where((a == 0) | (a * .4 - 30 < 0), 0, np.minimum(r, 30))
    return np.where(a == 255, np.nan, r)


def fetch(now):
    """Neueste 9 Bilder im Abstand von 15 Minuten und die vollen Stunden der letzten 24 Stunden"""
    links = {}
    for d in {now.date(), (now - dt.timedelta(hours=24)).date()}:
        for f in json.loads(get(API + d.strftime("%Y/%m/%d.json")))["files"]:
            for x in f["formats"]:
                if x["key"] == "h5":
                    links[dt.datetime.strptime(f["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)] = x["link"]
    last = max(links)
    top = last.replace(minute=0)
    hours = [top - dt.timedelta(hours=i) for i in range(23, -1, -1)]
    fine = [last - dt.timedelta(minutes=STEP * i) for i in range(FRAMES - 1, -1, -1)]

    def one(want):
        t = min(links, key=lambda x: abs(x - want))
        if abs(t - want) > dt.timedelta(minutes=5):
            return None
        a = h5py.File(io.BytesIO(get(links[t])), "r")["dataset1/data3/data"][()]
        if a.shape != (881, 458):
            raise RuntimeError("Unerwartetes Radarformat %s" % (a.shape,))
        return rate(a[FY - H:FY + H, FX - H:FX + H].astype(float))
    with cf.ThreadPoolExecutor(4) as ex:
        got = list(ex.map(one, hours + fine))
    if any(a is None for a in got[-FRAMES:]):
        raise RuntimeError("Radarbilder fehlen um %s" % last)
    got = declutter(np.array([a if a is not None else np.full((2 * H, 2 * H), np.nan) for a in got]))
    return last, got[-FRAMES:], dict(zip(hours, got))


def fetch_model(times):
    """SMHI-Modell: mm je Stunde für die Stunde vor dem Zeitpunkt, auf Kacheln gemittelt"""
    pts = np.array(json.loads(get(MODEL + "geotype/multipoint.json?downsample=3"))["coordinates"])
    xy = np.array([pixel(*p) for p in pts])
    x, y = (xy[:, 0] - FX + H) // CELL, (xy[:, 1] - FY + H) // CELL
    use = (x >= 0) & (x < N) & (y >= 0) & (y < N)
    cell = (y * N + x)[use].astype(int)
    steps = sorted(dt.datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) for t in json.loads(get(MODEL + "times.json"))["time"])
    need = {t: next((q for q in steps if q >= t), None) for t in times}

    def one(q):
        p = "precipitation_amount_mean_deterministic"
        d = json.loads(get(MODEL + q.strftime("geotype/multipoint/time/%Y%m%dT%H%M%SZ/parameter/") + p + "/data.json?with-geo=false&downsample=3"))["timeSeries"][0]
        a = np.array(d["data"][p], float)
        if len(a) != len(pts):
            raise RuntimeError("Modellraster passt nicht: %d statt %d" % (len(a), len(pts)))
        # Bei groben Zeitschritten ist der Wert die Summe über das ganze Intervall
        span = (q - dt.datetime.strptime(d["intervalParametersStartTime"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)).total_seconds() / 3600
        a = a[use]
        ok = a < 9000
        n = np.bincount(cell[ok], minlength=N * N)
        s = np.bincount(cell[ok], a[ok], minlength=N * N) / max(1, span)
        return np.where(n > 0, s / np.maximum(n, 1), np.nan).reshape(N, N)
    with cf.ThreadPoolExecutor(4) as ex:
        uniq = sorted({q for q in need.values() if q})
        val = dict(zip(uniq, ex.map(one, uniq)))
    return {t: val[q] if q else np.full((N, N), np.nan) for t, q in need.items()}


def box(a, k):
    """Mittel über (2k+1)² Pixel"""
    c = np.pad(np.pad(a, k, mode="edge").cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    w = 2 * k + 1
    return (c[w:, w:] - c[:-w, w:] - c[w:, :-w] + c[:-w, :-w]) / w ** 2


def declutter(R):
    """Feste Störechos (z. B. Windparks): an derselben Stelle fast immer Echo, rundherum trocken -> Umgebungswert"""
    often = (np.nan_to_num(R) > LEVELS[0]).mean(0)
    bad = (often >= .4) & (often - (box(often, 8) * 289 - box(often, 3) * 49) / 240 >= .35)
    bad = box(bad.astype(float), 2) > 0
    out = R.copy()
    for a in out:
        z = np.where(bad, 0, np.nan_to_num(a))
        fill = box(z, 5) / np.maximum(box((~bad).astype(float), 5), .05)
        a[bad & ~np.isnan(a)] = fill[bad & ~np.isnan(a)]
    return out


# ---------- Zugrichtung und Prognose ----------
def motion(R, t, lag=2, pairs=3, mx=16):
    """Verschiebung (y, x) in Pixeln je 15 min: normierte Kreuzkorrelation über den Überlappungsbereich"""
    n, s = 2 * H, (4 * H, 4 * H)
    F, one = lambda a: np.fft.rfft2(a, s), np.fft.rfft2(np.ones((n, n)), s)
    xc = lambda u, v: np.fft.irfft2(np.conj(u) * v, s)
    c = p = q = 0
    for i in range(max(lag, t - pairs + 1), t + 1):
        a, b = np.log1p(5 * R[i - lag]), np.log1p(5 * R[i])
        c, p, q = c + xc(F(a), F(b)), p + xc(F(a * a), one), q + xc(one, F(b * b))
    m = mx * lag
    w = np.fft.fftshift(c / np.sqrt(np.maximum(p * q, 1e-6)))[n - m:n + m + 1, n - m:n + m + 1]
    j, i = np.unravel_index(w.argmax(), w.shape)
    return np.array([j - m, i - m]) / lag


def shift(a, d):
    dy, dx = (int(round(v)) for v in d)
    o, n = np.zeros_like(a), a.shape[0]
    if max(abs(dy), abs(dx)) < n:
        o[max(0, dy):n + min(0, dy), max(0, dx):n + min(0, dx)] = a[max(0, -dy):n - max(0, dy), max(0, -dx):n - max(0, dx)]
    return o


def tiles(a):
    return a.reshape(N, CELL, N, CELL).mean((1, 3))


def hit(p, o):
    """Trefferquote (CSI) im inneren Bereich"""
    p, o = (tiles(x)[12:-12, 12:-12] > LEVELS[0] for x in (p, o))
    return (p & o).sum() / max(1, (p | o).sum())


def nowcast(R):
    """Zug und ob ihm zu trauen ist: Hätte er vor 1 Stunde das jetzige Bild besser getroffen als Stillstand?"""
    t = len(R) - 1
    test, still = hit(shift(R[t - 4], motion(R, t - 4) * 4), R[t]), hit(R[t - 4], R[t])
    return motion(R, t), bool(test >= max(MIN_HIT, still)), test, still


# ---------- Kodierung ----------
def encode(Q):
    """Adaptive binäre arithmetische Kodierung; Kontext: Nachbarkacheln und voriges Bild. Muss zum JS unten passen."""
    lo, hi, out, C, q = 0, 0xffffffff, bytearray(), {}, [int(v) for v in Q.ravel()]
    g = lambda p: q[p] if p >= 0 else 0
    for p, v in enumerate(q):
        k = "%d%d%d%d%d" % (g(p - 1), g(p - N), g(p - N + 1), g(p - N * N), g(p - N * N + 1))
        for b in range(4):
            c = C.setdefault(k + str(b), [.4, .4])
            bit = int(v > b)
            mid = lo + math.floor((hi - lo) * (c[1] / (c[0] + c[1])))
            if bit:
                hi = mid
            else:
                lo = mid + 1
            c[bit] += 1
            while lo >> 24 == hi >> 24:
                out.append(hi >> 24)
                lo, hi = lo << 8 & 0xffffffff, (hi << 8 & 0xffffffff) | 255
            if not bit:
                break
    return bytes(out + bytes([hi >> 24]))


def classes(a):
    """Kacheln mit mm/h -> Stufe 0 bis 3, 4 = keine Daten"""
    return np.where(np.isnan(a), 4, np.digitize(np.nan_to_num(a), LEVELS))


def tiles_nan(a):
    v = tiles(np.nan_to_num(a))
    return np.where(tiles(np.isnan(a)) > .5, np.nan, v)


def seal(b):
    """4 Byte Prüfsumme voran, damit halb geladene Dateien auffallen"""
    h = 7
    for c in b:
        h = (h * 31 + c) & 0xffffffff
    return h.to_bytes(4, "big") + b


def falun_text(last, R, mv, ok):
    clock = lambda k: (last + dt.timedelta(minutes=STEP * k, hours=1)).strftime("%H:%M")  # Winterzeit
    mid = np.s_[H - 4:H + 4, H - 4:H + 4]
    if np.isnan(R[-1][mid]).mean() > .5:
        return "Keine Radarmessung in Falun."
    now = np.nan_to_num(R[-1])
    wet = [shift(now, mv * k)[mid].mean() > LEVELS[0] for k in range((AHEAD if ok else 0) + 1)]
    text = "%s Uhr in Falun: %s" % (clock(0), "Niederschlag" if wet[0] else "trocken")
    if not ok:
        return text + "."
    if (not wet[0]) in wet:
        text += (", Ende etwa %s." if wet[0] else ", Niederschlag ab etwa %s.") % clock(wet.index(not wet[0]))
    else:
        text += ", vermutlich noch 2 Stunden."
    kmh = math.hypot(*mv) * 2 * 60 / STEP
    if kmh >= 5:
        text += " Zug %d km/h nach %s." % (round(kmh / 5) * 5, ("O", "SO", "S", "SW", "W", "NW", "N", "NO")[round(math.degrees(math.atan2(mv[0], mv[1])) / 45) % 8])
    return text


def build(last, R, hours, model_fn, now):
    """-> Dateiname: Inhalt"""
    mv, ok, test, still = nowcast(np.nan_to_num(R))
    ahead = AHEAD if ok else 0
    fine = np.array([classes(tiles_nan(a)) for a in R])
    head = int(last.timestamp()).to_bytes(4, "big") + bytes([FRAMES, ahead] + [int(round(v * 2)) & 255 for v in (mv[1], mv[0])])
    files = {"n.bin": seal(head + encode(fine))}
    loc = now + dt.timedelta(hours=1)
    start = loc.replace(hour=0, minute=0, second=0, microsecond=0) - dt.timedelta(hours=1)  # Mitternacht in Falun
    times = [start + dt.timedelta(hours=i) for i in range(72)]
    model = model_fn([t for t in times if t not in hours])
    first = (int(start.timestamp()) + 3600) // (BLOCK * 3600)
    sums = [files["n.bin"][:4].hex()]
    for b in range(72 // BLOCK):
        part = times[b * BLOCK:(b + 1) * BLOCK]
        seen = sum(t in hours for t in part)
        Q = np.array([classes(tiles_nan(hours[t]) if t in hours else model[t]) for t in part])
        f = files["%d.bin" % (first + b)] = seal(bytes([seen]) + encode(Q))
        sums.append(f[:4].hex())
    files["i.txt"] = ("%d %d %s|%s" % (now.timestamp(), first, " ".join(sums), falun_text(last, R, mv, ok))).encode()
    for name in ("index.html", "sw.js"):
        with open(os.path.join(HERE, "radar", name), "rb") as f:
            files[name] = f.read().replace(b"@MAP@", MAP.encode()).replace(b"@BORDER@", BORDER.encode())
    return files, dict(prognose=ok, test=round(float(test), 2), still=round(float(still), 2), zug=mv.tolist())


def mirror():
    """Notfall: die zuletzt veröffentlichten Dateien übernehmen"""
    i = get(LIVE + "i.txt")
    first, n = int(i.split()[1]), len(i.split(b"|")[0].split()) - 3
    names = ["index.html", "sw.js", "n.bin"] + ["%d.bin" % (first + k) for k in range(n)]
    return {"i.txt": i, **{x: get(LIVE + x) for x in names}}


if __name__ == "__main__":
    t = time.time()
    try:
        last, R, hours = fetch(dt.datetime.now(UTC))
        files, info = build(last, R, hours, fetch_model, dt.datetime.now(UTC))
        print("Radar bis", last, info)
    except Exception as e:
        print("::warning::Radar nicht erneuert: %r" % e)
        files = mirror()
    os.makedirs(OUT, exist_ok=True)
    for x in os.listdir(OUT):
        if x.endswith(".bin") and x not in files:
            os.remove(os.path.join(OUT, x))
    for x, b in files.items():
        with open(os.path.join(OUT, x), "wb") as f:
            f.write(b)
    print({x: len(b) for x, b in files.items()}, "%.0f s" % (time.time() - t))
