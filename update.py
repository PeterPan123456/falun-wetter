#!/usr/bin/env python3
"""Sammelt Wetterdaten aus vielen Quellen und rechnet eine kalibrierte Vorhersage
für Falun (SMHI-Station Falun-Lugnet). Nur Python-Standardbibliothek."""
import concurrent.futures as cf, csv, datetime as dt, hashlib, io, json, math, os, re, sys, time
import urllib.error, urllib.parse, urllib.request
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE, DATA = os.path.join(HERE, "cache"), os.path.join(HERE, "data")
LAT, LON, STATION = 60.6185, 15.6574, "105370"
T0, T1 = dt.date(2027, 1, 1), dt.date(2027, 1, 10)
# Gerechnet wird ab heute, damit die Mini-Seite immer die nächsten Tage hat; die große Seite zeigt nur T0 bis T1
TODAY = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).date()  # Ortszeit Falun im Winter
START, END = min(TODAY, T0), max(TODAY + dt.timedelta(3), T1)
DAYS = [START + dt.timedelta(i) for i in range((END - START).days + 1)]
UTC = dt.timezone.utc
UA = "falun-weather-tool/1.0"
H = 3600

# Deterministische Modelle mit archivierten Vorhersagen (Basis der Kalibrierung)
MODELS = {
    "ecmwf_ifs025": "ECMWF IFS", "ecmwf_aifs025_single": "ECMWF AIFS (KI)", "gfs_seamless": "NOAA GFS",
    "icon_seamless": "DWD ICON", "gem_seamless": "Kanada GEM", "ukmo_seamless": "UK Met Office",
    "jma_seamless": "Japan JMA",
    "google_weathernext2_ensemble_mean": "Google WeatherNext 2 (KI)",
    "google_weathernext3_ensemble_mean": "Google WeatherNext 3 (KI)",
}
# Ensemble -> (Antwort-Suffix, zugehöriges Hauptmodell, Name)
ENS = {
    "ecmwf_ifs025": ("ecmwf_ifs025_ensemble", "ecmwf_ifs025", "ECMWF IFS-ENS"),
    "ecmwf_aifs025": ("ecmwf_aifs025_ensemble", "ecmwf_aifs025_single", "ECMWF AIFS-ENS (KI)"),
    "gfs_seamless": ("ncep_gefs_seamless", "gfs_seamless", "NOAA GEFS"),
    "icon_seamless": ("icon_seamless_eps", "icon_seamless", "DWD ICON-EPS"),
    "gem_global": ("gem_global_ensemble", "gem_seamless", "Kanada GEPS"),
    "ukmo_global_ensemble_20km": ("ukmo_global_ensemble_20km", "ukmo_seamless", "UK MOGREPS-G"),
    "google_weathernext2_ensemble": ("google_weathernext2_ensemble", "google_weathernext2_ensemble_mean", "Google WeatherNext 2 (KI)"),
}
WN2 = "google_weathernext2_ensemble_mean"
WN3 = "google_weathernext3_ensemble_mean"  # noch ohne Archiv: nicht prüfbar, daher nur Vergleich
STATUS = {}


# ---------- Abruf ----------
def get(url, ttl, tries=4):
    """HTTP mit Datei-Cache; bei Ausfall wird der letzte Stand benutzt und als alt markiert."""
    p = os.path.join(CACHE, hashlib.sha1(url.encode()).hexdigest()[:20])
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < ttl:
        return open(p, "rb").read(), os.path.getmtime(p), False
    err = None
    for i in range(tries):
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60)
            b = r.read()
            with open(p + ".tmp%d" % os.getpid(), "wb") as f:
                f.write(b)
            os.replace(p + ".tmp%d" % os.getpid(), p)
            return b, time.time(), False
        except urllib.error.HTTPError as e:
            err = "HTTP %s %s" % (e.code, e.read()[:150])
            if e.code == 429:
                time.sleep(61)
            elif e.code < 500:
                break
            else:
                time.sleep(2 * (i + 1))
        except Exception as e:
            err = repr(e)
            time.sleep(2 * (i + 1))
    if os.path.exists(p):
        return open(p, "rb").read(), os.path.getmtime(p), True
    raise RuntimeError(err)


def source(key, name, what, fn):
    try:
        r, ts, stale = fn()
        STATUS[key] = dict(name=name, what=what, ok=True, stale=stale, fetched=int(ts))
        return r
    except Exception as e:
        print("FEHLER", key, e, file=sys.stderr)
        STATUS[key] = dict(name=name, what=what, ok=False, error=str(e)[:200])
        return None


def om(host, path, params, ttl):
    b, ts, st = get("https://%s.open-meteo.com/v1/%s?%s" % (host, path, urllib.parse.urlencode(params, safe=",")), ttl)
    return json.loads(b), ts, st


def epoch(s):
    return int(dt.datetime.fromisoformat(s).replace(tzinfo=UTC).timestamp())


# ---------- Messwerte ----------
OBS = {"tmean": "2", "tmin": "19", "tmax": "20", "precip": "5", "snow": "8"}


def fetch_obs(var):
    base = "https://opendata-download-metobs.smhi.se/api/version/1.0/parameter/%s/station/%s/period/" % (OBS[var], STATION)
    arch, _, _ = get(base + "corrected-archive/data.csv", 30 * 86400)
    out = {}
    for r in csv.reader(io.StringIO(arch.decode("utf-8-sig")), delimiter=";"):
        if not r or not re.match(r"\d{4}-\d\d-\d\d", r[0]):
            continue
        try:
            if var == "snow":
                if len(r) > 3 and len(r[0]) == 10:
                    out[r[0]] = float(r[2]) * 100
            elif len(r) > 4 and re.match(r"\d{4}-\d\d-\d\d$", r[2]):
                out[r[2]] = float(r[3])
        except ValueError:
            pass
    recent, ts, st = get(base + "latest-months/data.json", 3 * H)
    for v in json.loads(recent)["value"]:
        d = v.get("ref") or dt.datetime.fromtimestamp(v["date"] / 1000, UTC).date().isoformat()
        out[d] = float(v["value"]) * (100 if var == "snow" else 1)
    return out, ts, st


# ---------- Tageswerte in exakt denselben Zeitfenstern wie die Station ----------
def daily(times, vals, day, var):
    """times: epoch s (stündlich, lückenlos). tmean 00-24 UTC, tmin/tmax 18-18 UTC, precip 06-06 UTC."""
    m = int(dt.datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())
    a, b = {"tmean": (m, m + 24 * H), "tmin": (m - 5 * H, m + 19 * H), "tmax": (m - 5 * H, m + 19 * H),
            "precip": (m + 7 * H, m + 31 * H)}[var]
    i, j = (a - times[0]) // H, (b - times[0]) // H
    if i < 0 or j > len(times):
        return None
    v = [x for x in vals[i:j] if x is not None]
    if len(v) < 20:
        return None
    return {"tmean": sum(v) / len(v), "tmin": min(v), "tmax": max(v), "precip": sum(v)}[var]


# ---------- Kalibrierung ----------
def winters(today):
    r, y = [], 2024
    while dt.date(y, 11, 1) < today:
        a, b = max(dt.date(y, 11, 1), dt.date(2024, 11, 1)), min(dt.date(y + 1, 3, 15), today - dt.timedelta(1))
        r.append((a, b))
        y += 1
    return r


def fetch_prev(var, a, b, closed):
    p = dict(latitude=LAT, longitude=LON, models=",".join(MODELS), start_date=a, end_date=b,
             hourly=",".join("%s_previous_day%d" % (var, n) for n in range(1, 8)))
    return om("previous-runs-api", "forecast", p, 90 * 86400 if closed else 20 * H)


def mean(x):
    return sum(x) / len(x)


SHRINK = 15  # Bias wird bei wenigen Fällen Richtung 0 gezogen


def fit(rows):
    """rows: [(fold, {model: fc}, obs)] -> Bias und Gewicht je Modell."""
    s = {}
    for m in MODELS:
        e = [f[m] - o for _, f, o in rows if m in f]
        if len(e) < 25:
            continue
        bias = sum(e) / (len(e) + SHRINK)
        s[m] = dict(bias=bias, mse=mean([(x - bias) ** 2 for x in e]), n=len(e))
    # Modelle mit kurzem Archiv: Fehler auf denselben Tagen mit den übrigen vergleichen,
    # sonst hinge das Gewicht davon ab, ob ihre Wochen leicht oder schwer vorherzusagen waren.
    top = max([v["n"] for v in s.values()], default=0)
    core = [m for m in s if s[m]["n"] >= .97 * top]
    ref = lambda rs: mean([(f[c] - s[c]["bias"] - o) ** 2 for _, f, o in rs for c in core if c in f])
    for m in s:
        if m not in core:
            s[m]["mse"] *= ref(rows) / ref([x for x in rows if m in x[1]])
    return s


def combine(s, f, how):
    it = [(f[m] - (s[m]["bias"] if how != "raw" else 0), 1 / s[m]["mse"] if how == "weighted" else 1.0)
          for m in f if m in s]
    return sum(v * w for v, w in it) / sum(w for _, w in it) if it else None


def scores(err):
    return dict(mae=round(mean([abs(e) for e in err]), 2), rmse=round(math.sqrt(mean([e * e for e in err])), 2),
                bias=round(mean(err), 2), n=len(err))


def calibrate(prev, obs, clim):
    """Kreuzvalidierung: ein ganzer Monat bleibt jeweils draußen."""
    fits, ver = {}, {}
    for var in ("tmean", "tmin", "tmax"):
        for lead in range(1, 8):
            rows = []
            for (day, ld), f in prev[var].items():
                o = obs[var].get(day)
                if ld == lead and o is not None and len(f) >= 3:
                    rows.append((day, f, o))
            rows.sort()
            err = defaultdict(list)
            months = sorted({r[0][:7] for r in rows})
            for mo in months:
                s = fit([r for r in rows if r[0][:7] != mo])
                for day, f, o in (r for r in rows if r[0][:7] == mo):
                    for how in ("raw", "bias", "weighted"):
                        err[how].append(combine(s, f, how) - o)
                    for m in f:
                        err["m:" + m].append(f[m] - o)
                    err["clim"].append(clim(var, day, int(day[:4])) - o)
                    p = obs[var].get((dt.date.fromisoformat(day) - dt.timedelta(lead + 1)).isoformat())
                    if p is not None:
                        err["persist"].append(p - o)
            # Bringt WeatherNext 2 etwas? Gleiche Tage mit und ohne; halbe Monate bleiben draußen (Archiv ist kurz)
            half = lambda d: d[:7] + ("a" if d[8:] < "16" else "b")
            for h in sorted({half(r[0]) for r in rows if WN2 in r[1]}):
                s = fit([r for r in rows if half(r[0]) != h])
                if WN2 not in s:
                    continue
                for day, f, o in (r for r in rows if half(r[0]) == h and WN2 in r[1]):
                    err["wn_with"].append(combine(s, f, "weighted") - o)
                    err["wn_without"].append(combine(s, {m: x for m, x in f.items() if m != WN2}, "weighted") - o)
                    for m in f:
                        err["same:" + m].append(f[m] - o)
            fits[var, lead] = fit(rows)
            a = [abs(x) for x in err["weighted"]]
            v = {k: scores(e) for k, e in err.items()}
            v["q80"] = round(sorted(a)[int(.8 * len(a))], 2)
            ver.setdefault(var, {})[lead] = v
    return fits, ver


def precip_skill(prev, obs):
    out = {}
    for lead in range(1, 8):
        P, O = [], []
        for (day, ld), f in prev["precip"].items():
            o = obs["precip"].get(day)
            if ld == lead and o is not None and len(f) >= 3:
                P.append(mean([1.0 if x >= 1 else 0.0 for x in f.values()]))
                O.append(1.0 if o >= 1 else 0.0)
        base = mean(O)
        bs = mean([(p - o) ** 2 for p, o in zip(P, O)])
        out[lead] = dict(brier=round(bs, 3), clim=round(base * (1 - base), 3), n=len(O),
                         fc_freq=round(mean(P), 2), obs_freq=round(base, 2))
    return out


# ---------- Statistik ----------
def wq(pairs, qs):
    p = sorted(pairs)
    tot, c, out, i = sum(w for _, w in p), 0, [], 0
    for q in qs:
        while i < len(p) - 1 and c + p[i][1] < q * tot:
            c += p[i][1]
            i += 1
        out.append(p[i][0])
    return out


# ---------- Karten ----------
GLAT = [35 + 2.5 * i for i in range(17)]
GLON = [-52.5 + 3.5 * i for i in range(29)]
GRID = [(a, o) for a in GLAT for o in GLON]
FIELDS = {"pressure_msl": 1, "temperature_850hPa": 1, "geopotential_height_500hPa": 0, "wind_speed_300hPa": 0,
          "wind_direction_300hPa": 0, "wind_speed_10m": 0, "wind_direction_10m": 0, "precipitation": 1}


def uv(s, d, k=1):
    if s is None or d is None:
        return None, None
    r = math.radians(d)
    return round(-s * math.sin(r) * k, 1), round(-s * math.cos(r) * k, 1)


def chunked(fn, n=125):
    parts = [GRID[i:i + n] for i in range(0, len(GRID), n)]
    out, ts, st = [], 9e12, False
    for p in parts:  # nacheinander: schont das Minutenlimit der freien API
        j, t, s = fn(p)
        out += j if isinstance(j, list) else [j]
        ts, st = min(ts, t), st or s
    return out, ts, st


def fetch_atmos(d0):
    def one(p):
        return om("api", "forecast", dict(
            latitude=",".join(str(a) for a, _ in p), longitude=",".join(str(o) for _, o in p),
            hourly=",".join(FIELDS), models="ecmwf_ifs025", start_date=d0, end_date=T1, elevation=",".join(["nan"] * len(p)),
            wind_speed_unit="ms", cell_selection="nearest"), 6 * H)
    js, ts, st = chunked(one)
    n = len(js[0]["hourly"]["time"])
    steps = list(range(0, n, 6))
    f = {k: [] for k in ("p", "t850", "z500", "ju", "jv", "u", "v", "rr")}
    for s in steps:
        c = {k: [] for k in f}
        for j in js:
            h = j["hourly"]
            r1 = lambda k, d=1: None if h[k][s] is None else (round(h[k][s], d) if d else int(round(h[k][s])))
            c["p"].append(r1("pressure_msl"))
            c["t850"].append(r1("temperature_850hPa"))
            c["z500"].append(r1("geopotential_height_500hPa", 0))
            a, b = uv(h["wind_speed_300hPa"][s], h["wind_direction_300hPa"][s])
            c["ju"].append(a), c["jv"].append(b)
            a, b = uv(h["wind_speed_10m"][s], h["wind_direction_10m"][s])
            c["u"].append(a), c["v"].append(b)
            w = [x for x in h["precipitation"][s + 1:s + 7] if x is not None]
            c["rr"].append(round(sum(w), 1) if w else 0)
        for k in f:
            f[k].append(c[k])
    return dict(times=[epoch(js[0]["hourly"]["time"][s]) for s in steps], f=f), ts, st


def fetch_ocean():
    def one(p):
        return om("marine-api", "marine", dict(
            latitude=",".join(str(a) for a, _ in p), longitude=",".join(str(o) for _, o in p), cell_selection="nearest",
            current="sea_surface_temperature,ocean_current_velocity,ocean_current_direction,wave_height"), 12 * H)
    js, ts, st = chunked(one)
    r = dict(sst=[], cu=[], cv=[], wave=[])
    for j in js:
        c = j["current"]
        r["sst"].append(c["sea_surface_temperature"])
        s, d = c["ocean_current_velocity"], c["ocean_current_direction"]
        # Strömungsrichtung = wohin das Wasser fließt; km/h -> m/s
        if s is None or d is None:
            a = b = None
        else:
            a, b = round(s / 3.6 * math.sin(math.radians(d)), 3), round(s / 3.6 * math.cos(math.radians(d)), 3)
        r["cu"].append(a), r["cv"].append(b), r["wave"].append(c["wave_height"])
    return r, ts, st


def fetch_land():
    b, ts, st = get("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_land.geojson", 3650 * 86400)
    rings = []
    inside = lambda x, y: -75 < x < 70 and 28 < y < 84
    for ft in json.loads(b)["features"]:
        g = ft["geometry"]
        for poly in ([g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]):
            for ring in poly:
                if not any(inside(p[0], p[1]) for p in ring):
                    continue
                out = []
                for i, p in enumerate(ring):
                    if inside(p[0], p[1]):
                        if not out or abs(out[-1][0] - p[0]) + abs(out[-1][1] - p[1]) > .12:
                            out.append([round(p[0], 2), round(p[1], 2)])
                    elif i % 25 == 0:
                        out.append([round(p[0], 1), round(p[1], 1)])
                if len(out) > 3:
                    rings.append(out)
    return rings, ts, st


# ---------- Klimaindizes ----------
def fetch_index(name):
    u = dict(nao="norm.daily.nao.cdas.z500.19500101_current.csv", ao="norm.daily.ao.cdas.z1000.19500101_current.csv")[name]
    b, ts, st = get("https://ftp.cpc.ncep.noaa.gov/cwlinks/" + u, 12 * H)
    r = [l.split(",") for l in b.decode().strip().split("\n")[1:]][-45:]
    return [["%s-%02d-%02d" % (a[0], int(a[1]), int(a[2])), round(float(a[3]), 2)] for a in r if a[3].strip()], ts, st


def fetch_enso():
    b, ts, st = get("https://www.cpc.ncep.noaa.gov/data/indices/wksst9120.for", 24 * H)
    l = b.decode().rstrip().split("\n")[-1]
    v = re.findall(r"-?\d+\.\d", l)
    return dict(week=l.split()[0], sst=float(v[4]), anom=float(v[5])), ts, st


def fetch_vortex(d0):
    lons = list(range(-180, 180, 30))
    j, ts, st = om("api", "forecast", dict(latitude=",".join(["60"] * 12), longitude=",".join(map(str, lons)),
                   hourly="wind_speed_10hPa,wind_direction_10hPa", models="gfs_global", start_date=d0, end_date=T1,
                   wind_speed_unit="ms"), 6 * H)
    out = []
    for i in range(0, len(j[0]["hourly"]["time"]), 24):
        u = [uv(x["hourly"]["wind_speed_10hPa"][i], x["hourly"]["wind_direction_10hPa"][i])[0] for x in j]
        u = [x for x in u if x is not None]
        if len(u) == 12:
            out.append([j[0]["hourly"]["time"][i][:10], round(mean(u), 1)])
    return out, ts, st


# ---------- Offizielle Vergleichsvorhersagen ----------
def official(series):
    """series: [(epoch, temp)] ggf. 1-12-stündlich -> stündlich interpoliert -> Tageswerte"""
    series.sort()
    t0, t1 = series[0][0], series[-1][0]
    ts = list(range(t0 - t0 % H, t1 + 1, H))
    vals, k = [], 0
    for t in ts:
        while k < len(series) - 2 and series[k + 1][0] < t:
            k += 1
        (a, x), (b, y) = series[k], series[k + 1]
        vals.append(x + (y - x) * min(1, max(0, (t - a) / (b - a))))
    return {d.isoformat(): {v: round(x, 1) for v in ("tmean", "tmin", "tmax") for x in [daily(ts, vals, d, v)] if x is not None}
            for d in DAYS}


def fetch_metno():
    b, ts, st = get("https://api.met.no/weatherapi/locationforecast/2.0/complete?lat=%.4f&lon=%.4f" % (LAT, LON), H)
    return official([(epoch(x["time"].rstrip("Z")), x["data"]["instant"]["details"]["air_temperature"])
                     for x in json.loads(b)["properties"]["timeseries"]]), ts, st


def fetch_smhi():
    b, ts, st = get("https://opendata-download-metfcst.smhi.se/api/category/snow1g/version/1/geotype/point/lon/%.4f/lat/%.4f/data.json" % (LON, LAT), H)
    return official([(epoch(x["time"].rstrip("Z")), x["data"]["air_temperature"])
                     for x in json.loads(b)["timeSeries"] if "air_temperature" in x["data"]]), ts, st


# ---------- Mini-Seite und SMS-Text ----------
def write_mini(days, now):
    """mini.txt passt in eine einzige SMS (160 Zeichen, nur ASCII); mini.html ist dieselbe Tabelle als kleinste Webseite."""
    loc = now + dt.timedelta(hours=1)
    rows = []
    for d in days:
        if TODAY.isoformat() <= d["date"] <= (TODAY + dt.timedelta(3)).isoformat() and "tmax" in d:
            day = dt.date.fromisoformat(d["date"])
            z = lambda x: "%d" % round(x)
            rows.append(("Mo Di Mi Do Fr Sa So".split()[day.weekday()] + str(day.day), z(d["tmax"]["best"]), z(d["tmin"]["best"]),
                         z(d["tmin"]["p10"]), z(100 * (d["p_precip"] or 0)), z(d["snow"][1] if d["snow"] else 0), z(d["wind"][1] if d["wind"] else 0)))
    if not rows:
        return
    sms = "Falun %s %sh\n" % (loc.strftime("%d.%m."), loc.strftime("%H")) + "\n".join("%s %s/%s(%s) N%s%% S%s W%s" % x for x in rows)
    if len(sms) > 160 or not sms.isascii():
        raise RuntimeError("SMS-Text passt nicht in eine SMS: %r" % sms)
    head = ("", "max", "min", "kalt", "nass", "cm", "m/s")
    line = lambda c: c[0].ljust(4) + "".join(x.rjust(5) for x in c[1:])
    page = ("<!DOCTYPE html><html lang=de><meta charset=utf-8><meta name=viewport content=width=device-width><link rel=icon href=data:,>"
            "<title>Falun</title><pre>Falun %s Uhr\n\n%s\n%s\n\nkalt = kaelteste Nacht 1:10\nnass = %% ab 1 mm, cm = Schnee</pre><a href=../r/>Radar</a>"
            % (loc.strftime("%d.%m. %H:%M"), line(head), "\n".join(line(x) for x in rows)))
    for name, t in (("mini.txt", sms), ("mini.html", page)):
        with open(os.path.join(DATA, name), "w") as f:
            f.write(t)


# ---------- Hauptlauf ----------
def run():
    os.makedirs(CACHE, exist_ok=True), os.makedirs(DATA, exist_ok=True)
    now = dt.datetime.now(UTC)
    today = TODAY
    d0 = min(today, T0)
    ex = cf.ThreadPoolExecutor(10)
    J = {}
    for v in OBS:
        J["obs_" + v] = ex.submit(source, "obs_" + v, "SMHI Falun-Lugnet", "Messwerte: " + v, lambda v=v: fetch_obs(v))
    ws = winters(today)
    for i, (a, b) in enumerate(ws):
        for var in ("temperature_2m", "precipitation"):
            J["prev", var, i] = ex.submit(source, "prev_%s_%d" % (var, i), "Open-Meteo Previous Runs",
                                          "Frühere Vorhersagen %s, Winter %d/%d" % (var, a.year, a.year + 1),
                                          lambda a=a, b=b, var=var: fetch_prev(var, a, b, b < today - dt.timedelta(10)))
    s0 = d0 - dt.timedelta(1)
    J["det"] = ex.submit(source, "det", "Open-Meteo", "%d Wettermodelle" % len(MODELS), lambda: om("api", "forecast", dict(
        latitude=LAT, longitude=LON, models=",".join(MODELS), hourly="temperature_2m,precipitation", start_date=s0,
        end_date=END + dt.timedelta(1)), H))
    J["sun"] = ex.submit(source, "sun", "Open-Meteo", "Sonnenzeiten", lambda: om("api", "forecast", dict(
        latitude=LAT, longitude=LON, daily="sunrise,sunset,daylight_duration", start_date=T0, end_date=T1,
        timezone="Europe/Stockholm"), 24 * H))
    for e, (_, _, nm) in ENS.items():
        J["ens", e] = ex.submit(source, "ens_" + e, nm, "Ensemble", lambda e=e: om("ensemble-api", "ensemble", dict(
            latitude=LAT, longitude=LON, models=e, start_date=s0, end_date=END + dt.timedelta(1), wind_speed_unit="ms",
            hourly="temperature_2m,precipitation,wind_speed_10m,cloud_cover"), 2 * H))
    J["metno"] = ex.submit(source, "metno", "MET Norway (yr.no)", "Offizielle Vorhersage", fetch_metno)
    J["smhi"] = ex.submit(source, "smhi", "SMHI", "Offizielle Vorhersage", fetch_smhi)
    for x in ("nao", "ao"):
        J[x] = ex.submit(source, x, "NOAA CPC", x.upper() + "-Index", lambda x=x: fetch_index(x))
    J["enso"] = ex.submit(source, "enso", "NOAA CPC", "El Niño: Niño-3.4", fetch_enso)
    J["vortex"] = ex.submit(source, "vortex", "NOAA GFS", "Polarwirbel 10 hPa", lambda: fetch_vortex(d0))
    J["land"] = ex.submit(source, "land", "Natural Earth", "Küstenlinien", fetch_land)
    J["atmos"] = ex.submit(source, "atmos", "ECMWF IFS via Open-Meteo", "Druck, Höhenwind, Luftmassen (Karte)", lambda: fetch_atmos(d0))
    J["ocean"] = ex.submit(source, "ocean", "Copernicus/Open-Meteo Marine", "Meeresströmung, Wassertemperatur, Wellen", fetch_ocean)
    R = {k: f.result() for k, f in J.items()}

    obs = {v: R["obs_" + v] or {} for v in OBS}
    if not R["det"] or not obs["tmean"]:
        raise RuntimeError("Kernquellen (Modelle oder SMHI-Messwerte) nicht erreichbar")

    # Klimatologie: ±7 Tage um das Datum, 1991-2020 (Station)
    memo = {}

    def clim(var, day, _=None):
        k = var, day[5:]
        if k not in memo:
            c, b = [], dt.date.fromisoformat("2001-" + (day[5:] if day[5:] != "02-29" else "02-28"))
            for y in range(1991, 2021):
                for o in range(-7, 8):
                    q = b + dt.timedelta(o)
                    x = obs[var].get("%d-%s" % (y + q.year - 2001, q.isoformat()[5:]))
                    if x is not None:
                        c.append(x)
            memo[k] = mean(c)
        return memo[k]

    # Archivierte Vorhersagen -> Tageswerte
    prev = defaultdict(lambda: defaultdict(dict))
    for i, (a, b) in enumerate(ws):
        for var, outs in (("temperature_2m", ("tmean", "tmin", "tmax")), ("precipitation", ("precip",))):
            j = R["prev", var, i]
            if not j:
                continue
            h = j["hourly"]
            tt = [epoch(h["time"][0]) + H * k for k in range(len(h["time"]))]
            for m in MODELS:
                for ld in range(1, 8):
                    vals = h.get("%s_previous_day%d_%s" % (var, ld, m))
                    if not vals:
                        continue
                    d = a
                    while d <= b:
                        for o in outs:
                            x = daily(tt, vals, d, o)
                            if x is not None:
                                prev[o][d.isoformat(), ld][m] = x
                        d += dt.timedelta(1)
    fits, ver = calibrate(prev, obs, clim)
    pskill = precip_skill(prev, obs)

    # Aktuelle Läufe
    h = R["det"]["hourly"]
    dt_t = [epoch(x) for x in h["time"]]
    det = {m: h["temperature_2m_" + m] for m in MODELS if any(x is not None for x in h.get("temperature_2m_" + m, []))}
    ens = {}
    for e, (suf, parent, nm) in ENS.items():
        j = R["ens", e]
        if not j:
            continue
        hh = j["hourly"]
        pick = lambda v: [hh[k] for k in sorted(hh) if re.match(r"%s(_member\d+)?(_%s)?$" % (v, re.escape(suf)), k)]
        ens[e] = dict(t=[epoch(x) for x in hh["time"]], parent=parent, name=nm, T=pick("temperature_2m"),
                      P=pick("precipitation"), W=pick("wind_speed_10m"), C=pick("cloud_cover"))

    out_days, hourly = [], []
    for day in DAYS:
        iso = day.isoformat()
        raw_lead = (day - today).days
        lead = min(7, max(1, raw_lead))
        rec = dict(date=iso, lead=raw_lead, models={}, clim={}, official={})
        shift = {}
        for var in ("tmean", "tmin", "tmax"):
            s = fits[var, lead]
            f = {}
            for m, vals in det.items():
                x = daily(dt_t, vals, day, var)
                if x is not None:
                    f[m] = x
            for m, x in f.items():
                rec["models"].setdefault(m, {})[var] = round(x - (s[m]["bias"] if m in s else 0), 1)
            cdet = combine(s, f, "weighted") if len(f) >= 3 and any(m in s for m in f) else None
            mem = []
            for e, E in ens.items():
                xs = [x for x in (daily(E["t"], v, day, var) for v in E["T"]) if x is not None]
                if len(xs) < 8:
                    continue
                st = dict(s.get(E["parent"], dict(bias=0, mse=12)))
                if E["parent"] == WN2 and WN2 in f:
                    # Geeicht ist hier das Ensemblemittel; dessen Tagesgang ist glatter als der der Einzelläufe
                    st["bias"] += mean(xs) - f[E["parent"]]
                mem += [(x - st["bias"], 1 / st["mse"] / len(xs), e) for x in xs]
            if not mem and cdet is None:
                continue
            tw = sum(w for _, w, _ in mem) or 1
            cens = sum(x * w for x, w, _ in mem) / tw if mem else cdet
            # Hauptläufe zählen kurzfristig mehr, ab Tag 8 nur noch das Ensemble
            wd = 0 if cdet is None else min(.7, max(0, (8 - raw_lead) * .14))
            center = wd * (cdet if cdet is not None else 0) + (1 - wd) * cens
            sd = math.sqrt(sum(w * (x - cens) ** 2 for x, w, _ in mem) / tw) if mem else 0
            rm = ver[var][lead]["weighted"]["rmse"]
            target = max(sd, rm * (1 + .06 * max(0, raw_lead - 7)))
            k = target / sd if sd > .1 else 1
            shift[var] = (center, cens, k)
            adj = [(center + (x - cens) * k, w) for x, w, _ in mem] or [(center + z * rm, 1) for z in (-1.3, -.8, -.4, 0, .4, .8, 1.3)]
            q = wq(adj, (.1, .25, .5, .75, .9))
            rec[var] = dict(best=round(center, 1), p10=round(q[0], 1), p25=round(q[1], 1), p75=round(q[3], 1), p90=round(q[4], 1),
                            sd_ens=round(sd, 2), sd=round(target, 2))
            if var == "tmean":
                tot = sum(w for _, w in adj)
                rec["p_colder10"] = round(sum(w for x, w in adj if x < -10) / tot, 2)
            if var == "tmax":
                rec["p_thaw"] = round(sum(w for x, w in adj if x > 0) / sum(w for _, w in adj), 2)
            rec["clim"][var] = round(clim(var, iso), 1)
            if obs[var].get(iso) is not None:
                rec.setdefault("obs", {})[var] = obs[var][iso]
        # Ränder dürfen sich nicht kreuzen
        if "tmin" in rec and rec["tmin"]["best"] > rec["tmean"]["best"]:
            rec["tmin"]["best"] = rec["tmean"]["best"]
        if "tmax" in rec and rec["tmax"]["best"] < rec["tmean"]["best"]:
            rec["tmax"]["best"] = rec["tmean"]["best"]

        # Kalendertag Ortszeit (UTC+1) für Niederschlag, Wind, Wolken
        m0 = int(dt.datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()) - H
        pr, sn, wi, cl = [], [], [], []
        for e, E in ens.items():
            i = (m0 - E["t"][0]) // H
            w = 1 / fits["tmean", lead].get(E["parent"], dict(mse=12))["mse"] / max(1, len(E["T"]))
            bias = fits["tmean", lead].get(E["parent"], dict(bias=0))["bias"]
            for T, P, W, C in zip(E["T"], E["P"], E["W"], E["C"]):
                seg = [(p, t) for p, t in zip(P[i + 1:i + 25], T[i + 1:i + 25]) if p is not None and t is not None]
                if len(seg) < 20:
                    continue
                pr.append((sum(p for p, _ in seg), w))
                sn.append((sum(p * min(1, max(0, (2 - (t - bias)) / 1.5)) for p, t in seg), w))  # ~1 cm je mm
                x = [v for v in W[i:i + 24] if v is not None]
                if x:
                    wi.append((max(x), w))
                x = [v for v in C[i:i + 24] if v is not None]
                if x:
                    cl.append((mean(x), w))
        P = lambda a, t: round(sum(w for x, w in a if x >= t) / sum(w for _, w in a), 2) if a else None
        Q = lambda a: [round(x, 1) for x in wq(a, (.1, .5, .9))] if a else None
        rec.update(precip=Q(pr), p_precip=P(pr, 1), p_heavy=P(pr, 5), snow=Q(sn), p_snow=P(sn, 1), wind=Q(wi), cloud=Q(cl))
        for k in ("metno", "smhi"):
            if R[k] and R[k].get(iso):
                rec["official"][k] = R[k][iso]
        out_days.append(rec)

        # Stundenkurve (gleiche Verschiebung/Streckung wie Tagesmittel)
        c, ce, k = shift.get("tmean", (0, 0, 1))
        for hr in range(0, 24, 3):
            t = m0 + hr * H
            v = []
            for e, E in ens.items():
                i = (t - E["t"][0]) // H
                st = fits["tmean", lead].get(E["parent"], dict(bias=0, mse=12))
                xs = [T[i] for T in E["T"] if 0 <= i < len(T) and T[i] is not None]
                v += [(x - st["bias"], 1 / st["mse"] / len(xs)) for x in xs]
            if v:
                mu = sum(x * w for x, w in v) / sum(w for _, w in v)
                q = wq([(mu + c - ce + (x - mu) * k, w) for x, w in v], (.1, .25, .5, .75, .9))
                hourly.append([t] + [round(x, 1) for x in q])

    # NAO-Näherung aus der Karte: Azoren minus Island
    pdiff = None
    if R["atmos"]:
        ia, ii = GRID.index((37.5, -24.5)), GRID.index((65.0, -21.0))
        pdiff = [[t, round(p[ia] - p[ii], 1)] for t, p in zip(R["atmos"]["times"], R["atmos"]["f"]["p"])]
    jan = []
    for y in range(1991, today.year + 1):
        x = [obs["tmean"].get("%d-01-%02d" % (y, d)) for d in range(1, 8)]
        x = [a for a in x if a is not None]
        if len(x) >= 6:
            jan.append([y, round(mean(x), 1)])
    rows = lambda f, v: [(x[v], y) for y in obs[v] for x in [{v: obs[v][y]}] if y[5:7] == "01" and "01" <= y[8:] <= "07"]
    lo, hi = min(rows(0, "tmin")), max(rows(0, "tmax"))
    lastday = max(obs["tmean"])
    snowday = max(obs["snow"]) if obs["snow"] else None
    write_mini(out_days, now)
    keep = lambda d: T0.isoformat() <= d <= T1.isoformat()
    out_days = [d for d in out_days if keep(d["date"])]
    hourly = [x for x in hourly if keep(dt.datetime.fromtimestamp(x[0] + H, UTC).date().isoformat())]
    data = dict(
        generated=int(now.timestamp()), station=dict(name="Falun-Lugnet", lat=LAT, lon=LON, height=161),
        days=out_days, hourly=hourly, verification=ver, precip_skill=pskill,
        weights={str(l): {m: round(1 / v["mse"] / sum(1 / z["mse"] for z in fits["tmean", l].values()), 3)
                          for m, v in fits["tmean", l].items()} for l in range(1, 8)},
        bias={str(l): {m: round(v["bias"], 2) for m, v in fits["tmean", l].items()} for l in range(1, 8)},
        models=MODELS, ensembles={e: dict(name=E["name"], n=len(E["T"])) for e, E in ens.items()},
        jan_history=jan, records=dict(low=lo, high=hi),
        recent=[[d, obs["tmin"].get(d), obs["tmean"][d], obs["tmax"].get(d), obs["precip"].get(d), obs["snow"].get(d)]
                for d in sorted(obs["tmean"])[-14:]],
        snow_now=[snowday, obs["snow"].get(snowday)], last_obs=lastday,
        sun=R["sun"]["daily"] if R["sun"] else None, nao=R["nao"], ao=R["ao"], enso=R["enso"], vortex=R["vortex"], pdiff=pdiff,
        grid=dict(lat=GLAT, lon=GLON), atmos=R["atmos"], ocean=R["ocean"], land=R["land"],
        sources=STATUS)

    # Verlauf der eigenen Vorhersage mitschreiben
    hp = os.path.join(DATA, "history.json")
    hist = json.load(open(hp)) if os.path.exists(hp) else []
    if not hist or now.timestamp() - hist[-1]["t"] > 2 * H:
        hist.append(dict(t=int(now.timestamp()), d=[[r["date"], r["tmean"]["best"], r["tmean"]["p10"], r["tmean"]["p90"]] for r in out_days if "tmean" in r]))
        json.dump(hist, open(hp, "w"))
    data["history"] = hist
    tmp = os.path.join(DATA, "data.js.tmp")
    with open(tmp, "w") as f:
        f.write("window.DATA=" + json.dumps(data, separators=(",", ":"), ensure_ascii=False) + ";")
    os.replace(tmp, os.path.join(DATA, "data.js"))
    return data


if __name__ == "__main__":
    t = time.time()
    d = run()
    print("fertig in %.0f s, %d/%d Quellen ok" % (time.time() - t, sum(s["ok"] for s in STATUS.values()), len(STATUS)))
    for r in d["days"]:
        print(r["date"], {v: (r[v]["best"], r[v]["p10"], r[v]["p90"], r[v]["sd_ens"], r[v]["sd"]) for v in ("tmin", "tmean", "tmax")},
              "RR", r["precip"], r["p_precip"], "S", r["snow"], r["p_snow"], "W", r["wind"], r["cloud"], r["clim"], r["official"])
