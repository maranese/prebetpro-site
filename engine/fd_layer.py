"""
PreBetPro – strato aggiuntivo football-data.co.uk (come ESPN: facoltativo, disattivabile, mai necessario al modello base).

Produce due documenti per il Worker:
 - fd:teams  statistiche delle ultime partite di ogni squadra abbinata (gol, tiri, tiri in porta, corner, cartellini, xG),
             indicizzate con l'id squadra di API-Football. Usi: storico aggiuntivo per il modello (punto 2),
             statistiche nella scheda partita (punto 1), mercati corner/cartellini (punto 4).
 - fd:calib  calibrazione delle probabilità 1X2 pubblicate dal sito contro le quote medie di chiusura (punto 3).
Se football-data non risponde, il programma termina senza scrivere: il Worker continua con i dati che ha.
"""
import csv, io, os, sys, json, datetime as dt
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lab_fd import FD_LEAGUES, FD_URL, AF2FD, seasons
from lab_fb import _toks

WORKER = os.environ.get("WORKER_URL", "https://prebetpro.com/api")
TOKEN = os.environ.get("ADMIN_TOKEN", "")
DATA = os.environ.get("LAB_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "lab_data"))
DRY = os.environ.get("FD_DRY") == "1"
TODAY = dt.datetime.now(dt.timezone.utc).date()
N_LAST = 10


def num(r, k):
    v = r.get(k)
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def load(today):
    rows, cur = [], seasons(today)[-1]
    for s in seasons(today):
        for l in FD_LEAGUES:
            p = os.path.join(DATA, "fd", f"{s}_{l}.csv"); txt = None
            if s != cur and os.path.exists(p):
                txt = open(p, encoding="utf-8", errors="ignore").read()
            if txt is None:
                try:
                    r = requests.get(FD_URL.format(s=s, l=l), timeout=60)
                    if r.status_code != 200 or len(r.content) < 500:
                        continue
                    txt = r.content.decode("utf-8-sig", errors="ignore")
                    os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w", encoding="utf-8").write(txt)
                except Exception:
                    continue
            for r in csv.DictReader(io.StringIO(txt)):
                try:
                    d = dt.datetime.strptime(r["Date"], "%d/%m/%Y").date(); hg, ag = int(r["FTHG"]), int(r["FTAG"])
                except Exception:
                    continue
                rows.append({"d": d, "lg": l, "h": r["HomeTeam"], "a": r["AwayTeam"], "hg": hg, "ag": ag,
                             "hs": num(r, "HS"), "as": num(r, "AS"), "hst": num(r, "HST"), "ast": num(r, "AST"),
                             "hc": num(r, "HC"), "ac": num(r, "AC"), "hy": num(r, "HY"), "ay": num(r, "AY"),
                             "hr": num(r, "HR"), "ar": num(r, "AR"), "hxg": num(r, "HxG"), "axg": num(r, "AxG"),
                             "ch": num(r, "AvgCH") or num(r, "AvgH"), "cd": num(r, "AvgCD") or num(r, "AvgD"), "ca": num(r, "AvgCA") or num(r, "AvgA")})
    rows.sort(key=lambda x: (x["d"], x["lg"]))
    return rows


ALIAS = {"athletic club": "ath bilbao", "atletico madrid": "ath madrid", "borussia monchengladbach": "m gladbach",
         "borussia mönchengladbach": "m gladbach", "paris saint germain": "paris sg", "paris saint-germain": "paris sg",
         "bayer leverkusen": "leverkusen", "real sociedad": "sociedad", "rayo vallecano": "vallecano", "celta vigo": "celta",
         "sporting cp": "sp lisbon", "fc porto": "porto", "ac milan": "milan"}


def mapper(rows):
    """(id campionato API-Football, nome squadra) -> nome football-data, solo se l'abbinamento è univoco nella stessa lega."""
    teams = {}
    for m in rows:
        teams.setdefault(m["lg"], set()).update((m["h"], m["a"]))
    T = {lg: [(t, {{"utd": "united"}.get(x, x) for x in _toks(t)}) for t in S] for lg, S in teams.items()}

    def score(a, b):
        n = 0
        for x in a:
            for y in b:
                if x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x))):
                    n += 1; break
        return n

    def f(league_id, name):
        lg = AF2FD.get(int(league_id))
        if not lg or lg not in T:
            return None
        n = str(name or "").lower().strip(); n = ALIAS.get(n, n)
        k = {{"utd": "united", "fc": "", "afc": "", "sc": ""}.get(t, t) for t in _toks(n)} - {""}
        c = sorted(((score(k, tk), t) for t, tk in T[lg]), reverse=True)
        if not c or not c[0][0] or (len(c) > 1 and c[1][0] == c[0][0]):
            return None
        return lg, c[0][1]
    return f


def worker_get(path):
    try:
        r = requests.get(WORKER + path, timeout=60); return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def main():
    rows = load(TODAY)
    if len(rows) < 1000:
        sys.exit(f"football-data: solo {len(rows)} partite lette, nessuna scrittura")
    fmap = mapper(rows)
    days = [(TODAY + dt.timedelta(days=o)).isoformat() for o in range(-30, 3)]
    fixtures = []
    for d in days:
        doc = worker_get(f"/day?date={d}") or {}
        fixtures += doc.get("fixtures") or []
    # 1) abbinamento squadre (id API-Football -> football-data)
    idmap = {}
    for fx in fixtures:
        for side in ("home", "away"):
            t = fx["teams"][side]; m = fmap(fx["league"]["id"], t["name"])
            if m:
                idmap[str(t["id"])] = m
    # 2) ultime partite per squadra
    by = {}
    for m in rows:
        by.setdefault((m["lg"], m["h"]), []).append(("h", m)); by.setdefault((m["lg"], m["a"]), []).append(("a", m))
    teams = {}
    for tid, (lg, name) in idmap.items():
        L = by.get((lg, name), [])[-N_LAST:]
        if not L:
            continue
        out = []
        for side, m in L:
            o = "a" if side == "h" else "h"
            out.append([m["d"].isoformat(), side, m["a"] if side == "h" else m["h"],
                        m["hg"] if side == "h" else m["ag"], m["ag"] if side == "h" else m["hg"],
                        m["hs"] if side == "h" else m["as"], m["as"] if side == "h" else m["hs"],
                        m["hst"] if side == "h" else m["ast"], m["hc"] if side == "h" else m["ac"], m["ac"] if side == "h" else m["hc"],
                        m["hy"] if side == "h" else m["ay"], m["hr"] if side == "h" else m["ar"],
                        m["hxg"] if side == "h" else m["axg"], m["axg"] if side == "h" else m["hxg"]])
        teams[tid] = {"lg": lg, "n": name, "m": out}
    # storico compatto per il modello del sito (solo gol, ultime 15 partite): usato dal Worker solo per squadre con meno di 8 partite
    hist = {}
    for tid, (lg, name) in idmap.items():
        L = by.get((lg, name), [])[-15:]
        if L:
            hist[tid] = [[m["d"].isoformat(), side, m["hg"] if side == "h" else m["ag"], m["ag"] if side == "h" else m["hg"]] for side, m in L]
    fd_hist = {"upd": dt.datetime.now(dt.timezone.utc).isoformat(), "src": "football-data.co.uk", "t": hist}
    fd_teams = {"upd": dt.datetime.now(dt.timezone.utc).isoformat(), "src": "football-data.co.uk", "last_match": rows[-1]["d"].isoformat(),
                "cols": ["data", "casa/trasf", "avversario", "gf", "gs", "tiri", "tiri_sub", "tiri_porta", "corner", "corner_sub", "gialli", "rossi", "xg", "xg_sub"],
                "teams": teams}
    # 3) calibrazione delle nostre probabilità 1X2 contro le quote medie di chiusura
    idx = {(m["d"], m["lg"], m["h"], m["a"]): m for m in rows}
    C = []
    for fx in fixtures:
        p = fx.get("predictions") or {}
        if fx["fixture"]["status"]["short"] not in ("FT", "AET", "PEN") or p.get("home_win") is None:
            continue
        h, a = fmap(fx["league"]["id"], fx["teams"]["home"]["name"]), fmap(fx["league"]["id"], fx["teams"]["away"]["name"])
        if not h or not a:
            continue
        d = dt.datetime.fromisoformat(fx["fixture"]["date"]).date()
        m = next((idx.get((d + dt.timedelta(days=o), h[0], h[1], a[1])) for o in (0, -1, 1) if idx.get((d + dt.timedelta(days=o), h[0], h[1], a[1]))), None)
        if not m or not (m["ch"] and m["cd"] and m["ca"]):
            continue
        i = [1 / m["ch"], 1 / m["cd"], 1 / m["ca"]]; s = sum(i); q = [x / s for x in i]
        y = 0 if m["hg"] > m["ag"] else 1 if m["hg"] == m["ag"] else 2
        ours = [p["home_win"] / 100, p["draw"] / 100, p["away_win"] / 100]
        C.append((ours, q, y, fx.get("confidence")))
    def br(v, y): return sum((v[i] - (1 if i == y else 0)) ** 2 for i in range(3))
    calib = {"upd": fd_teams["upd"], "n": len(C)}
    if C:
        am = lambda v: max(range(3), key=lambda i: v[i])
        calib.update({"model_hit": round(sum(am(o) == y for o, q, y, c in C) / len(C), 4), "market_hit": round(sum(am(q) == y for o, q, y, c in C) / len(C), 4),
                      "brier_model": round(sum(br(o, y) for o, q, y, c in C) / len(C), 4), "brier_market": round(sum(br(q, y) for o, q, y, c in C) / len(C), 4)})
        B = []
        for lo, hi in ((0.33, 0.45), (0.45, 0.55), (0.55, 0.65), (0.65, 0.75), (0.75, 1.01)):
            S = [(o, q, y) for o, q, y, c in C if lo <= max(o) < hi]
            if S:
                B.append({"lo": lo, "hi": min(hi, 1.0), "n": len(S), "avg_p": round(sum(max(o) for o, q, y in S) / len(S), 4),
                          "hit": round(sum(am(o) == y for o, q, y in S) / len(S), 4), "mkt_p": round(sum(q[am(o)] for o, q, y in S) / len(S), 4)})
        calib["bands"] = B
        calib["by_conf"] = {k: {"n": len(S), "model_hit": round(sum(am(o) == y for o, q, y, c in S) / len(S), 4), "market_hit": round(sum(am(q) == y for o, q, y, c in S) / len(S), 4)}
                            for k in ("high", "medium", "low") for S in [[x for x in C if x[3] == k]] if S}
    print("squadre abbinate", len(teams), "| partite calibrazione", calib["n"], {k: v for k, v in calib.items() if k not in ("bands", "by_conf", "upd")})
    if DRY:
        json.dump({"fd:hist": fd_hist, "fd:teams": fd_teams, "fd:calib": calib}, open(os.path.join(DATA, "fd_out.json"), "w"), default=str); return
    for key, doc in (("fd:hist", fd_hist), ("fd:teams", fd_teams), ("fd:calib", calib)):
        r = requests.post(WORKER + "/admin/fd", json={"key": key, "doc": doc}, headers={"x-admin-token": TOKEN}, timeout=60)
        print("POST", key, r.status_code, r.text[:120])
        if r.status_code != 200:
            sys.exit("scrittura fallita: " + key)


if __name__ == "__main__":
    main()
