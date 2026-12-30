#!/usr/bin/env python3
"""Regenradar mit minimaler Datenmenge: 2 Stunden SMHI-Radar plus Kurzfristprognose in einer Seite von wenigen KB.

Das Radarbild (2 km) wird auf 8-km-Kacheln mit 3 Stufen verkleinert und mit adaptiver arithmetischer Kodierung
gepackt. Die Prognose kostet nur zwei Zahlen: Der Browser verschiebt das letzte Bild in Zugrichtung.
Braucht h5py und numpy."""
import base64, datetime as dt, io, json, math, os, sys, time, urllib.error, urllib.request
import h5py
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://opendata-download-radar.smhi.se/api/version/latest/area/sweden/product/comp/"
UTC = dt.timezone.utc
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


def get(url):
    for i in range(3):
        try:
            time.sleep(.3)  # erlaubt sind 40 Abrufe in 10 Sekunden
            return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "falun-weather-tool/1.0"}), timeout=30).read()
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise
            time.sleep(32 if e.code == 429 else 3)
        except OSError:
            time.sleep(3)
    raise RuntimeError("Radar nicht erreichbar: " + url)


def rate(a):
    """Rohwerte -> mm/h (Marshall-Palmer), nan = keine Messung"""
    r = (10 ** ((a * .4 - 30) / 10) / 200) ** (1 / 1.6)
    r = np.where((a == 0) | (a * .4 - 30 < 0), 0, np.minimum(r, 30))
    return np.where(a == 255, np.nan, r)


def fetch(now):
    """Neuestes Bild und 8 Vorgänger im Abstand von 15 Minuten"""
    links = {}
    for d in {now.date(), (now - dt.timedelta(hours=22)).date()}:
        for f in json.loads(get(API + d.strftime("%Y/%m/%d.json")))["files"]:
            for x in f["formats"]:
                if x["key"] == "h5":
                    links[dt.datetime.strptime(f["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)] = x["link"]
    last, out = max(links), []
    # 7 ältere Bilder (alle 3 Stunden) nur zum Erkennen fester Störechos, dann die 9 Bilder der Animation
    for back in [180 * i for i in range(7, 0, -1)] + [STEP * i for i in range(FRAMES - 1, -1, -1)]:
        want = last - dt.timedelta(minutes=back)
        t = min(links, key=lambda x: abs(x - want))
        if abs(t - want) > dt.timedelta(minutes=5):
            if back > STEP * FRAMES:
                continue
            raise RuntimeError("Radarbilder fehlen um %s" % want)
        a = h5py.File(io.BytesIO(get(links[t])), "r")["dataset1/data3/data"][()]
        if a.shape != (881, 458):
            raise RuntimeError("Unerwartetes Radarformat %s" % (a.shape,))
        out.append(rate(a[FY - H:FY + H, FX - H:FX + H].astype(float)))
    return last, declutter(np.array(out))[-FRAMES:]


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


PAGE = """<!DOCTYPE html><html lang=de><meta charset=utf-8><meta name=viewport content=width=device-width><link rel=icon href=data:,><title>Radar Falun</title><style>body{margin:8px;font:16px sans-serif}canvas,input{display:block;width:100%;max-width:560px}</style><b id=t>Radar Falun</b><canvas id=c width=672 height=672></canvas><input id=s type=range min=0 aria-label=Zeit><p>@TEXT@<p>Blau: leicht, mittel, stark. Grau: keine Messung. Antippen: Pause. 450 x 450 km. Daten: SMHI<script>
D=atob("@DATA@");T=@TIME@;F=@FRAMES@;A=@AHEAD@;U=@DX@;V=@DY@;i=x=l=0;h=2**32-1;Q=[];C={};n=56;m=n*n;B=_=>D.charCodeAt(i++)||0;for(j=4;j--;)x=(x<<8|B())>>>0;g=p=>Q[p]|0
for(p=0;p<F*m;Q[p++]=v)for(k=""+g(p-1)+g(p-n)+g(p-n+1)+g(p-m)+g(p-m+1),v=0;v<4;v++){q=C[k+v]||(C[k+v]=[.4,.4]);M=l+Math.floor((h-l)*(q[1]/(q[0]+q[1])));b=x<=M?1:0;b?h=M:l=M+1;q[b]++;for(;l>>>24==h>>>24;x=(x<<8|B())>>>0)l=l<<8>>>0,h=(h<<8|255)>>>0;if(!b)break}
c=document.getElementById("c").getContext("2d");s=document.getElementById("s");t=document.getElementById("t");s.max=F+A-1
P=[...Array(F)].map((_,f)=>[0,1].map(z=>{o=document.createElement("canvas");o.width=o.height=n;e=o.getContext("2d");for(p=0;p<m;p++)if(v=Q[f*m+p],z?v>3:v&&v<4)e.fillStyle=["","#8cf","#27e","#008","#bbb"][v],e.fillRect(p%n,p/n|0,1,1);return o}))
R=_=>{f=+s.value;a=Math.max(0,f-F+1);f-=a;c.setTransform(3,0,0,3,0,0);c.fillStyle=a?"#f4efe2":"#fff";c.fillRect(0,0,224,224);c.drawImage(P[f][1],0,0,224,224);c.drawImage(P[f][0],a*U,a*V,224,224);c.lineWidth=.7;c.strokeStyle="#555";c.stroke(new Path2D("@MAP@"));c.setLineDash([3,3]);c.stroke(new Path2D("@BORDER@"));c.setLineDash([]);c.fillStyle="#c00";c.fillRect(110,110,4,4);c.font="9px sans-serif";"Falun,116,111,Mora,82,91,G\\u00e4vle,153,106,Stockholm,176,180,\\u00d6rebro,102,187,Sundsvall,146,14,Karlstad,46,181,Sveg,77,34".replace(/([^,]+),(\\d+),(\\d+)/g,(_,w,X,Y)=>{c.fillText(w,X,Y);c.fillStyle="#333"});w=T+(f+a)*900-(F-1)*900;t.textContent=new Date(w*1e3).toLocaleTimeString("de",{timeZone:"Europe/Stockholm",hour:"2-digit",minute:"2-digit"})+(a?" Prognose":" gemessen")+(Date.now()/1e3-T>5400?" (Daten veraltet)":"")}
z=1;W=0;s.oninput=_=>{z=0;R()};document.getElementById("c").onclick=_=>z=!z;s.value=0;R();setInterval(_=>{if(z){if(+s.value==s.max&&W++<4)return;W=0;s.value=(+s.value+1)%(F+A);R()}},350)
</script>"""


def build(last, R):
    miss = np.isnan(R)
    R = np.nan_to_num(R)
    Q = np.array([np.digitize(tiles(a), LEVELS) for a in R])
    Q[np.array([tiles(m) for m in miss]) > .5] = 4
    mv, ok, test, still = nowcast(R)
    ahead = AHEAD if ok else 0
    clock = lambda k: (last + dt.timedelta(minutes=STEP * k, hours=1)).strftime("%H:%M")  # Winterzeit
    wet = [shift(R[-1], mv * k)[H - 4:H + 4, H - 4:H + 4].mean() > LEVELS[0] for k in range(ahead + 1)]
    if miss[-1][H - 4:H + 4, H - 4:H + 4].mean() > .5:
        text = "Falun: keine Radarmessung."
    elif wet[0]:
        text = "Falun %s: Niederschlag" % clock(0) + ("" if not ok else ", Ende etwa %s." % clock(wet.index(False)) if False in wet else ", hält 2 Stunden an.")
    else:
        text = "Falun %s: trocken" % clock(0) + ("" if not ok else ", Niederschlag ab etwa %s." % clock(wet.index(True)) if True in wet else ", bleibt 2 Stunden so.")
    if ok:
        kmh = math.hypot(*mv) * 2 * 60 / STEP
        if kmh >= 5:
            text += " Zug mit %d km/h nach %s." % (round(kmh / 5) * 5, ("O", "SO", "S", "SW", "W", "NW", "N", "NO")[round(math.degrees(math.atan2(mv[0], mv[1])) / 45) % 8])
    else:
        text = text.rstrip(".") + ". Keine Prognose: Zugrichtung gerade zu unsicher oder kaum Niederschlag."
    code = encode(Q)
    page = PAGE
    for k, v in dict(TEXT=text, DATA=base64.b64encode(code).decode(), TIME=int(last.timestamp()), FRAMES=len(R), AHEAD=ahead,
                     DX="%g" % mv[1], DY="%g" % mv[0], MAP=MAP, BORDER=BORDER).items():
        page = page.replace("@%s@" % k, str(v))
    return page, Q, dict(text=text, bytes=len(code), ok=ok, test=round(float(test), 2), still=round(float(still), 2), motion=mv.tolist())


if __name__ == "__main__":
    last, R = fetch(dt.datetime.now(UTC))
    page, _, info = build(last, R)
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    with open(os.path.join(HERE, "data", "radar.html"), "w", encoding="utf-8") as f:
        f.write(page)
    print(last, info, len(page), "Byte")
