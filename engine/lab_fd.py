"""
PreBetPro Lab – modelli calcio sperimentali su dati football-data.co.uk (gratuito, nessuna chiamata API a pagamento).
 - Prova B: pi-rating (Constantinou & Fenton, 2013) -> probabilità 1X2 con regressione logistica ordinata.
 - Prova C: rating di attacco/difesa su tiri, corner e xG (sul modello dei GAP rating di Wheatcroft, 2020)
            -> probabilità Over 2,5 con regressione logistica.
I rating si aggiornano partita dopo partita, senza usare informazioni successive alla data della previsione.
"""
import csv, io, math, os, datetime as dt
import numpy as np
import requests
from scipy.optimize import minimize

FD_LEAGUES = "E0 E1 E2 E3 EC SC0 SC1 SC2 SC3 D1 D2 I1 I2 SP1 SP2 F1 F2 N1 B1 P1 T1 G1".split()
FD_URL = "https://www.football-data.co.uk/mmz4281/{s}/{l}.csv"
# campionato API-Football -> codice football-data (solo leghe coperte da entrambe le fonti)
AF2FD = {39: "E0", 40: "E1", 41: "E2", 42: "E3", 43: "EC", 179: "SC0", 180: "SC1", 183: "SC2", 184: "SC3", 78: "D1", 79: "D2",
         135: "I1", 136: "I2", 140: "SP1", 141: "SP2", 61: "F1", 62: "F2", 88: "N1", 144: "B1", 94: "P1", 203: "T1", 197: "G1"}


def seasons(today):
    y = today.year % 100 if today.month >= 7 else today.year % 100 - 1
    return [f"{y-1:02d}{y:02d}", f"{y:02d}{y+1:02d}"]


def load_fd(today, cache=None):
    """Partite delle ultime due stagioni, in ordine di data. cache: cartella locale opzionale."""
    rows = []
    for s in seasons(today):
        for l in FD_LEAGUES:
            txt = None
            p = os.path.join(cache, f"{s}_{l}.csv") if cache else None
            if p and os.path.exists(p) and s != seasons(today)[-1]:
                txt = open(p, encoding="utf-8-sig", errors="ignore").read()
            if txt is None:
                try:
                    r = requests.get(FD_URL.format(s=s, l=l), timeout=60)
                    if r.status_code != 200 or len(r.content) < 500:
                        continue
                    txt = r.content.decode("utf-8-sig", errors="ignore")
                    if p:
                        os.makedirs(cache, exist_ok=True); open(p, "w", encoding="utf-8").write(txt)
                except Exception:
                    continue
            for r in csv.DictReader(io.StringIO(txt)):
                try:
                    d = dt.datetime.strptime(r["Date"], "%d/%m/%Y").date()
                    hg, ag = int(r["FTHG"]), int(r["FTAG"])
                except Exception:
                    continue
                f = lambda k: float(r[k]) if r.get(k) not in (None, "") else None
                rows.append(dict(d=d, lg=l, h=r["HomeTeam"], a=r["AwayTeam"], hg=hg, ag=ag,
                                 hs=f("HS"), as_=f("AS"), hc=f("HC"), ac=f("AC"), hxg=f("HxG"), axg=f("AxG"),
                                 oh=f("AvgH"), od=f("AvgD"), oa=f("AvgA"), oo=f("Avg>2.5"), ou=f("Avg<2.5"),
                                 hk=(f("HY") or 0) + (f("HR") or 0) if f("HY") is not None else None,
                                 ak=(f("AY") or 0) + (f("AR") or 0) if f("AY") is not None else None))
    rows.sort(key=lambda x: (x["d"], x["lg"]))
    return rows


# ---------------- Prova B: pi-rating ----------------
class Pi:
    LAM, GAM, C = 0.035, 0.7, 3.0

    def __init__(self):
        self.h, self.a = {}, {}

    def gd(self, r):
        return math.copysign(10 ** (abs(r) / self.C) - 1, r)

    def pred(self, H, A):
        return self.gd(self.h.get(H, 0.0)) - self.gd(self.a.get(A, 0.0))

    def update(self, H, A, hg, ag):
        e = (hg - ag) - self.pred(H, A)
        psi = math.copysign(self.C * math.log10(1 + abs(e)), e)
        rh, ra = self.h.get(H, 0.0), self.a.get(A, 0.0)
        nh, na = rh + psi * self.LAM, ra - psi * self.LAM
        self.a[H] = self.a.get(H, 0.0) + (nh - rh) * self.GAM
        self.h[A] = self.h.get(A, 0.0) + (na - ra) * self.GAM
        self.h[H], self.a[A] = nh, na


def fit_ordered(x, y):
    """Logistica ordinata: y=0 trasferta, 1 pareggio, 2 casa. Restituisce (beta, t1, t2)."""
    x = np.asarray(x); y = np.asarray(y)
    def probs(w, x):
        b, t1, d = w; t2 = t1 + math.exp(d)
        s1 = 1 / (1 + np.exp(-(t1 - b * x))); s2 = 1 / (1 + np.exp(-(t2 - b * x)))
        return np.stack([s1, s2 - s1, 1 - s2], 1)
    def nll(w):
        p = probs(w, x); return -np.mean(np.log(np.clip(p[np.arange(len(y)), y], 1e-9, 1)))
    w = minimize(nll, np.array([1.0, -0.5, 0.0]), method="Nelder-Mead", options={"maxiter": 4000}).x
    return lambda xx: probs(w, np.atleast_1d(np.asarray(xx, dtype=float)))


# ---------------- Prova C: rating di tiri, corner e xG ----------------
class Gap:
    """Medie mobili esponenziali per squadra (casa/trasferta, attacco/difesa) di tiri+corner e di xG."""
    K = 0.10

    def __init__(self):
        self.r = {}; self.n = {}

    def g(self, k, default):
        return self.r.get(k, default)

    def feats(self, H, A):
        sc = (self.g((H, "h", "att", "sc"), 17) + self.g((A, "a", "def", "sc"), 17)) / 2 + \
             (self.g((A, "a", "att", "sc"), 14) + self.g((H, "h", "def", "sc"), 14)) / 2
        xg = (self.g((H, "h", "att", "xg"), 1.4) + self.g((A, "a", "def", "xg"), 1.4)) / 2 + \
             (self.g((A, "a", "att", "xg"), 1.1) + self.g((H, "h", "def", "xg"), 1.1)) / 2
        gl = (self.g((H, "h", "att", "gl"), 1.5) + self.g((A, "a", "def", "gl"), 1.5)) / 2 + \
             (self.g((A, "a", "att", "gl"), 1.2) + self.g((H, "h", "def", "gl"), 1.2)) / 2
        return [sc / 10, xg, gl]

    def feats_cc(self, H, A):
        co = (self.g((H, "h", "att", "co"), 5.5) + self.g((A, "a", "def", "co"), 5.5)) / 2 + (self.g((A, "a", "att", "co"), 4.5) + self.g((H, "h", "def", "co"), 4.5)) / 2
        ca = (self.g((H, "h", "att", "ca"), 2.0) + self.g((A, "a", "def", "ca"), 2.0)) / 2 + (self.g((A, "a", "att", "ca"), 2.2) + self.g((H, "h", "def", "ca"), 2.2)) / 2
        return [co], [ca]

    def ready(self, H, A):
        return min(self.n.get(H, 0), self.n.get(A, 0)) >= 5

    def _u(self, k, v, default):
        if v is None:
            return
        o = self.r.get(k, default); self.r[k] = o + self.K * (v - o)

    def update(self, m):
        H, A = m["h"], m["a"]
        hsc = (m["hs"] or 0) + (m["hc"] or 0) if m["hs"] is not None else None
        asc = (m["as_"] or 0) + (m["ac"] or 0) if m["as_"] is not None else None
        for k, v, df in (((H, "h", "att", "sc"), hsc, 17), ((A, "a", "def", "sc"), hsc, 17),
                         ((A, "a", "att", "sc"), asc, 14), ((H, "h", "def", "sc"), asc, 14),
                         ((H, "h", "att", "xg"), m["hxg"], 1.4), ((A, "a", "def", "xg"), m["hxg"], 1.4),
                         ((A, "a", "att", "xg"), m["axg"], 1.1), ((H, "h", "def", "xg"), m["axg"], 1.1),
                         ((H, "h", "att", "gl"), m["hg"], 1.5), ((A, "a", "def", "gl"), m["hg"], 1.5),
                         ((A, "a", "att", "gl"), m["ag"], 1.2), ((H, "h", "def", "gl"), m["ag"], 1.2),
                         ((H, "h", "att", "co"), m["hc"], 5.5), ((A, "a", "def", "co"), m["hc"], 5.5),
                         ((A, "a", "att", "co"), m["ac"], 4.5), ((H, "h", "def", "co"), m["ac"], 4.5),
                         ((H, "h", "att", "ca"), m.get("hk"), 2.0), ((A, "a", "def", "ca"), m.get("hk"), 2.0),
                         ((A, "a", "att", "ca"), m.get("ak"), 2.2), ((H, "h", "def", "ca"), m.get("ak"), 2.2)):
            self._u(k, v, df)
        self.n[H] = self.n.get(H, 0) + 1; self.n[A] = self.n.get(A, 0) + 1


class AttDef:
    """Variante V1 del modello del sito: stessa media pesata (1.5/1.0/0.7, ultime 15), ma attacco e difesa separati:
    lambda casa = (gol fatti in casa + gol subiti in trasferta dall'avversario) / 2, e viceversa. Poisson 0-10."""
    def __init__(self):
        self.h = {}

    def add(self, t, side, gf, ga):
        d = self.h.setdefault(t, {"home": [], "away": []}); d[side].insert(0, (gf, ga))
        while len(d["home"]) + len(d["away"]) > 15:
            (d["home"] if len(d["home"]) > len(d["away"]) else d["away"]).pop()

    @staticmethod
    def _w(L, k):
        s = w = 0.0
        for i, g in enumerate(L):
            wi = 1.5 if i < 5 else 1.0 if i < 10 else 0.7; s += g[k] * wi; w += wi
        return s / w

    def probs(self, H, A):
        h, a = self.h.get(H), self.h.get(A)
        if not h or not a or len(h["home"]) + len(h["away"]) < 8 or len(a["home"]) + len(a["away"]) < 8 or not h["home"] or not a["away"]:
            return None
        lh = (self._w(h["home"], 0) + self._w(a["away"], 1)) / 2; la = (self._w(a["away"], 0) + self._w(h["home"], 1)) / 2
        ph = [math.exp(-lh) * lh ** i / math.factorial(i) for i in range(11)]; pa = [math.exp(-la) * la ** j / math.factorial(j) for j in range(11)]
        hw = sum(ph[i] * pa[j] for i in range(11) for j in range(11) if i > j); dr = sum(ph[i] * pa[i] for i in range(11))
        aw = sum(ph[i] * pa[j] for i in range(11) for j in range(11) if i < j); t = hw + dr + aw
        return [hw / t, dr / t, aw / t]


def fit_logit(X, y):
    X = np.column_stack([np.ones(len(X)), np.asarray(X)]); y = np.asarray(y)
    def nll(w):
        p = 1 / (1 + np.exp(-(X @ w))); return -np.mean(y * np.log(p + 1e-9) + (1 - y) * np.log(1 - p + 1e-9)) + 1e-3 * np.sum(w[1:] ** 2)
    w = minimize(nll, np.zeros(X.shape[1]), method="BFGS").x
    return lambda F: float(1 / (1 + np.exp(-(np.r_[1.0, F] @ w))))


def build(rows, train_until, warm=None):
    """Scorre le partite: addestra le funzioni di probabilità sulle partite fino a train_until, poi aggiorna i rating su tutto."""
    pi, gap, ad = Pi(), Gap(), AttDef()
    xs, ys, Fs, Os, Cf, Cy, Kf, Ky = [], [], [], [], [], [], [], []
    for m in rows:
        ok = warm is None or m["d"] >= warm
        if ok and m["d"] <= train_until and m["h"] in pi.h and m["a"] in pi.a:
            xs.append(pi.pred(m["h"], m["a"])); ys.append(2 if m["hg"] > m["ag"] else 1 if m["hg"] == m["ag"] else 0)
        if ok and m["d"] <= train_until and gap.ready(m["h"], m["a"]):
            Fs.append(gap.feats(m["h"], m["a"])); Os.append(1 if m["hg"] + m["ag"] >= 3 else 0)
            fc, fk = gap.feats_cc(m["h"], m["a"])
            if m["hc"] is not None and m["ac"] is not None:
                Cf.append(fc); Cy.append(1 if m["hc"] + m["ac"] >= 10 else 0)
            if m.get("hk") is not None and m.get("ak") is not None:
                Kf.append(fk); Ky.append(1 if m["hk"] + m["ak"] >= 5 else 0)
        pi.update(m["h"], m["a"], m["hg"], m["ag"]); gap.update(m)
        ad.add(m["h"], "home", m["hg"], m["ag"]); ad.add(m["a"], "away", m["ag"], m["hg"])
    build.attdef = ad
    return pi, gap, fit_ordered(xs, ys), fit_logit(Fs, Os), fit_logit(Cf, Cy), fit_logit(Kf, Ky)


def make_predictor(today, cache=None):
    """Funzione fx -> {"x": [casa, pareggio, trasferta] dal pi-rating, "ov": probabilità Over 2,5} oppure None."""
    from lab_fb import _toks
    rows = load_fd(today, cache)
    if not rows:
        return None
    y0 = int(seasons(today)[0][:2]) + 2000
    pi, gap, p1x2, pou, pco, pca = build(rows, dt.date(y0 + 1, 6, 30), dt.date(y0, 12, 1))
    for m in rows:
        if m["d"] > dt.date(y0 + 1, 6, 30):
            break
    # stato aggiornato a tutte le partite disponibili (build ha già scorso tutte le righe)
    teams = {}
    for m in rows:
        teams.setdefault(m["lg"], set()).update((m["h"], m["a"]))
    T = [(lg, t, {{"utd": "united"}.get(x, x) for x in _toks(t)}) for lg, S in teams.items() for t in S]

    def score(a, b):
        n = 0
        for x in a:
            for y in b:
                if x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x))):
                    n += 1; break
        return n

    ALIAS = {"athletic club": "ath bilbao", "atletico madrid": "ath madrid", "borussia monchengladbach": "m gladbach", "borussia mönchengladbach": "m gladbach",
             "paris saint germain": "paris sg", "paris saint-germain": "paris sg", "bayer leverkusen": "leverkusen", "real sociedad": "sociedad",
             "rayo vallecano": "vallecano", "celta vigo": "celta", "sporting cp": "sp lisbon", "fc porto": "porto", "inter": "inter", "ac milan": "milan"}
    SYN = {"utd": "united", "fc": "", "afc": "", "sc": ""}

    def find(name):
        n = str(name or "").lower().strip(); n = ALIAS.get(n, n)
        k = {SYN.get(t, t) for t in _toks(n)} - {""}; best = {}
        for lg, t, tk in T:
            s = score(k, tk)
            if s:
                best.setdefault(lg, []).append((s, t))
        return {lg: sorted(v, reverse=True) for lg, v in best.items()}

    def fd(fx):
        try:
            want = AF2FD.get(int(fx["league"]["id"]))
            H, A = find(fx["teams"]["home"]["name"]), find(fx["teams"]["away"]["name"])
        except Exception:
            return None
        if not want:
            return None                               # campionato non coperto da football-data
        hits = []
        for lg in set(H) & set(A) & {want}:
            h, a = H[lg], A[lg]
            if (len(h) > 1 and h[0][0] == h[1][0]) or (len(a) > 1 and a[0][0] == a[1][0]):
                continue                              # nome ambiguo nello stesso campionato
            hits.append((h[0][0] + a[0][0], lg, h[0][1], a[0][1]))
        if not hits:
            return None
        hits.sort(reverse=True)
        if len(hits) > 1 and hits[0][0] == hits[1][0]:
            return None
        _, lg, h, a = hits[0]
        out = {"fd": [lg, h, a]}
        if h in pi.h and a in pi.a:
            p = p1x2(pi.pred(h, a))[0]; out["x"] = [round(float(p[2]), 4), round(float(p[1]), 4), round(float(p[0]), 4)]
        if gap.ready(h, a):
            out["ov"] = round(pou(gap.feats(h, a)), 4)
            fc, fk = gap.feats_cc(h, a)
            out["co"] = round(pco(fc), 4); out["ca"] = round(pca(fk), 4)
        v1 = build.attdef.probs(h, a)
        if v1:
            out["v1"] = [round(x, 4) for x in v1]
        return out

    byp = {}
    for m in rows:
        byp.setdefault((m["lg"], m["h"], m["a"]), []).append(m)

    def res(fx):
        """Corner e cartellini totali della partita giocata (da football-data, con qualche giorno di ritardo) oppure None."""
        r = fd(fx)
        if not r:
            return None
        lg, h, a = r["fd"]
        try:
            d = dt.datetime.fromisoformat(fx["fixture"]["date"]).date()
        except Exception:
            return None
        for m in byp.get((lg, h, a), []):
            if abs((m["d"] - d).days) <= 1:
                return {"co": None if m["hc"] is None or m["ac"] is None else m["hc"] + m["ac"],
                        "ca": None if m.get("hk") is None or m.get("ak") is None else m["hk"] + m["ak"]}
        return None
    fd.res = res
    return fd
