"""
PreBetPro Lab – motore tennis SPERIMENTALE (studio, non consiglio).
Gira 3 volte al giorno su GitHub Actions. Nessuna chiamata API a pagamento:
 - storico: archivio pubblico Sackmann (mirror HuggingFace, CC BY-NC-SA 4.0, uso non commerciale);
 - risultati recenti: quelli già raccolti dal Worker (/tennis/matches);
 - partite in programma e quote: Pinnacle (pubblico), solo per confronto e scelta dei pick.
Ogni pick sperimentale viene registrato UNA volta, prima dell'inizio, e non viene più modificato.
"""
import os, sys, json, time, math, datetime as dt, urllib.request
from zoneinfo import ZoneInfo
import numpy as np
import requests
from lab_model import load_archive, build, fit_lr, sigmoid, norm, surf_code, State
from lab_fb import fb_update, fb_stats, bands, exp_stats, fb_best
from lab_fd import make_predictor

WORKER = os.environ.get("WORKER_URL", "https://prebetpro.com/api").rstrip("/")
TOKEN = os.environ.get("ADMIN_TOKEN", "")
DATA = os.environ.get("LAB_DATA", "lab_data")
HF = "https://huggingface.co/datasets/Aneeshers/tennis-sackmann-archive/resolve/main/"
PIN = "https://guest.api.arcadia.pinnacle.com/0.1"
UA = {"User-Agent": "Mozilla/5.0 (PreBetPro lab)", "Accept": "application/json"}
TZ = ZoneInfo("Europe/Rome"); NOW = dt.datetime.now(dt.timezone.utc)
COLS = [0, 1, 2, 4]                       # Elo, Elo superficie, classifica, scontri diretti (scelti col backtest 2025-26)
PICK_MIN_P, PICK_MIN_EDGE, PICK_MAX_EDGE, PICK_MIN_ODDS, PICK_MIN_N = 0.60, 0.03, 0.15, 1.50, 20   # scarto oltre 15 punti dal mercato = probabile errore del modello (dati vecchi)
LAB_START = dt.date(2026, 11, 20)
NULL_ES = {"retired": "ret", "cancelled": "canc", "walk over": "wo", "interrupted": "susp", "suspended": "susp", "postponed": "post", "abandoned": "susp"}   # partite nulle: escluse dalle metriche          # primi risultati raccolti dal Worker


def get(url, tries=3, js=True):
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=60)
            if r.status_code == 200:
                return r.json() if js else r.content
        except Exception as e:
            print("GET error", url, e)
        time.sleep(2 * (i + 1))
    return None


def ensure_archive():
    os.makedirs(DATA, exist_ok=True)
    yrs = range(2019, NOW.year + 1)
    for y in yrs:
        for f in (f"atp/atp_matches_{y}.csv", f"atp/atp_matches_qual_chall_{y}.csv", f"atp/atp_matches_futures_{y}.csv",
                  f"wta/wta_matches_{y}.csv", f"wta/wta_matches_qual_itf_{y}.csv"):
            p = os.path.join(DATA, os.path.basename(f))
            if os.path.exists(p) and os.path.getsize(p) > 1000 and y < NOW.year:
                continue
            b = get(HF + f, js=False)
            if b and len(b) > 1000:
                open(p, "wb").write(b)


def worker_get(path):
    try:
        r = requests.get(WORKER + path, timeout=30); return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def worker_post(path, body):
    if os.environ.get("LAB_DRY") == "1":
        print("DRY POST", path, len(json.dumps(body))); open("/tmp/claude-0/lab_" + body["key"].replace(":", "_") + ".json", "w").write(json.dumps(body["doc"])); return True
    for i in range(3):
        try:
            r = requests.post(WORKER + path, json=body, headers={"x-admin-token": TOKEN}, timeout=60)
            print("POST", path, body.get("key"), r.status_code, r.text[:120])
            if r.status_code == 200:
                return True
        except Exception as e:
            print("POST errore", path, e)
        time.sleep(3 * (i + 1))
    return False


def collected_results():
    """Risultati con vincitore raccolti dal Worker dal LAB_START a ieri/oggi (nessuna chiamata a pagamento)."""
    out, ranks, surf, nulls, idx, seen = [], {}, {}, {}, {}, set()
    d = LAB_START; end = NOW.astimezone(TZ).date() + dt.timedelta(days=1)
    while d <= end:
        r = worker_get(f"/tennis/matches?date={d.isoformat()}") or {}
        for x in r.get("matches", []):
            if x.get("db") or len(x.get("p", [])) != 2:
                continue
            a, b = norm(x["p"][0].get("n")), norm(x["p"][1].get("n"))
            if not a or not b:
                continue
            for p in x["p"]:
                if p.get("rk"): ranks[norm(p.get("n"))] = int(p["rk"])
            surf[(a, b)] = surf[(b, a)] = surf_code(x.get("sf"))
            nc = NULL_ES.get(str(x.get("es") or "").strip().lower())
            md = dt.date.fromisoformat(str(x.get("ts") or d.isoformat())[:10])
            ent = None
            if nc:
                nulls[(a, b)] = nulls[(b, a)] = nc
                ent = {"d": md, "tn": x.get("tn") or "", "null": nc}
            elif x.get("fin") and x.get("w") in (1, 2):
                ent = {"d": md, "tn": x.get("tn") or "", "w": a if x["w"] == 1 else b}
            mid = x.get("id")
            if ent and (mid is None or mid not in seen):
                seen.add(mid); idx.setdefault(frozenset((a, b)), []).append(ent)
            if nc:
                if nc != "ret" or x.get("w") not in (1, 2):
                    continue                      # ritiro: aggiorna il modello (sotto), ma l'esito resta nullo
            if x.get("fin") and x.get("w") in (1, 2):
                w, l = (a, b) if x["w"] == 1 else (b, a)
                out.append(dict(d=d, w=w, l=l, s=surf_code(x.get("sf")), ret=nc == "ret", ts=x.get("ts") or ""))
        d += dt.timedelta(days=1)
    out.sort(key=lambda r: r["ts"])
    return out, ranks, surf, idx


def espn_backfill():
    """Risultati ATP/WTA 03/06–19/11 da ESPN (file engine/data), per colmare il buco dell'archivio. Superficie dedotta dal torneo."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "espn_backfill_2026.json")
    if not os.path.exists(p):
        return []
    out = []
    for m in json.load(open(p, encoding="utf-8")):
        a, b = norm(m["w"]), norm(m["l"])
        if not a or not b:
            continue
        out.append(dict(d=dt.date.fromisoformat(m["ts"][:10]), w=a, l=b, s=m.get("s", "H"), ret=False, ts=m["ts"]))
    return out


def pinnacle():
    M = get(f"{PIN}/sports/33/matchups") or []
    K = get(f"{PIN}/sports/33/markets/straight?primaryOnly=false") or []
    info, allm = {}, []
    for m in M:
        if m.get("type") != "matchup" or m.get("parent") or len(m.get("participants", [])) != 2:
            continue
        n = {p["alignment"]: p["name"] for p in m["participants"]}
        lg = m["league"]["name"]; allm.append((lg, n.get("home", ""), n.get("away", "")))
        st = dt.datetime.fromisoformat(m["startTime"].replace("Z", "+00:00"))
        if m.get("isLive") or not (NOW < st < NOW + dt.timedelta(hours=30)):
            continue
        if "Doubles" in lg or "/" in (n.get("home", "") + n.get("away", "")):
            continue
        info[m["id"]] = dict(lg=lg, a=n.get("home"), b=n.get("away"), st=st)
    out = []
    for k in K:
        r = info.get(k.get("matchupId"))
        if not r or k["type"] != "moneyline" or k["period"] != 0:
            continue
        o = {p["designation"]: (1 + p["price"] / 100 if p["price"] > 0 else 1 + 100 / abs(p["price"])) for p in k["prices"] if p.get("designation")}
        if "home" in o and "away" in o:
            out.append({**r, "id": k["matchupId"], "oa": round(o["home"], 3), "ob": round(o["away"], 3)})
    return out, allm


def tour_of(lg):
    L = lg.lower()
    return "itf" if "itf" in L else "challenger" if "challenger" in L else "wta" if "wta" in L else "atp" if "atp" in L else "other"


def resolve(name, known):
    n = norm(name)
    if n in known:
        return n
    p = n.split()
    if len(p) >= 2:   # "Cognome Nome" o nomi composti: prova l'unico giocatore con stesso cognome e iniziale
        cands = [k for k in known if k.split()[-1] == p[-1] and k[0] == n[0]]
        if len(cands) == 1:
            return cands[0]
    return None


def grade(pr, idx):
    """Esito per coppia di giocatori + data (±3 giorni) + città del torneo. Più candidati = ambiguo: resta in sospeso.
    Restituisce 1/0 (vince il giocatore A/B), ("null", motivo) oppure None."""
    a, b = pr["na"], pr["nb"]
    sd = dt.datetime.fromisoformat(pr["st"]).astimezone(TZ).date()
    lg = norm(pr.get("lg"))
    def tn_ok(tn):   # stessa città del torneo: "Monastir 2 (Tunisia)" = "ATP Challenger Monastir - Final"
        t = norm(str(tn).split("(")[0]).split()
        t = [w for w in t if w not in ("qualification", "qualifying")]
        return not t or t[0] in lg.split()
    C = [e for e in idx.get(frozenset((a, b)), []) if abs((e["d"] - sd).days) <= 3 and tn_ok(e["tn"])]   # ±3 giorni: partite spostate
    if len(C) != 1:
        return None
    e = C[0]
    if "null" in e:
        return ("null", e["null"])
    return 1 if e["w"] == a else 0


class LazyFd:
    """Strato football-data caricato solo quando serve davvero (nuove partite da registrare): niente scaricamenti a vuoto ogni 30 minuti.
    Gli esiti di corner e cartellini (con giorni di ritardo) restano affidati alle esecuzioni complete del Lab."""
    def __init__(self):
        self.p = None; self.tried = False; self.allow = False
    def _build(self):
        if not self.tried and self.allow:
            self.tried = True; print("football-data: caricamento")
            try:
                self.p = make_predictor(NOW.astimezone(TZ).date(), os.path.join(DATA, "fd"))
            except Exception as e:
                print("football-data non disponibile:", e)
        return self.p
    def __call__(self, fx):
        p = self._build()
        return p(fx) if p else None
    def res(self, fx):
        return self.p.res(fx) if self.p and getattr(self.p, "res", None) else None


def main_fb():
    """Modalità leggera (ogni 30 minuti, dentro il workflow del motore): solo registro calcio.
    Nessun dato football-data da scaricare; scrive su KV soltanto i giorni cambiati e il report solo se cambia il calcio."""
    t0 = time.time()
    nr = NOW.astimezone(TZ)
    if (nr.hour in (6, 14, 22) and nr.minute >= 30) or (nr.hour in (7, 15, 23) and nr.minute < 12):
        print("finestra dell'esecuzione completa del Lab: salto per evitare scritture sovrapposte"); return
    today = nr.date()
    docs, before = {}, {}
    for off in range(-8, 2):
        d = (today + dt.timedelta(days=off)).isoformat()
        if (today + dt.timedelta(days=off)) < LAB_START:
            continue
        cur = worker_get(f"/lab?date={d}") or {}
        docs[d] = cur if cur.get("date") == d else {"date": d, "preds": {}}
        before[d] = json.dumps(docs[d], sort_keys=True)
    lfd = LazyFd(); cache = {}
    def get_day(d):
        if d not in cache:
            cache[d] = worker_get(f"/day?date={d}")
        return cache[d]
    for off in range(-8, 2):   # football-data solo se c'è almeno una partita futura non ancora registrata
        for fx in (get_day((today + dt.timedelta(days=off)).isoformat()) or {}).get("fixtures", []):
            try:
                kick = dt.datetime.fromisoformat(fx["fixture"]["date"]); fid = str(fx["fixture"]["id"])
            except (KeyError, TypeError, ValueError):
                continue
            if NOW < kick and fb_best(fx) and fid not in (docs.get(kick.astimezone(TZ).date().isoformat(), {}).get("fb") or {}):
                lfd.allow = True
    fb_update(docs, NOW, get_day, tuple(range(-8, 2)), lfd)
    changed = [d for d, doc in sorted(docs.items()) if json.dumps(doc, sort_keys=True) != before[d] and (doc.get("preds") or doc.get("fb"))]
    print("giorni cambiati:", changed)
    if not changed:
        print("nessuna modifica: nessuna scrittura"); return
    for d in changed:
        docs[d]["upd"] = NOW.isoformat()
        if not worker_post("/admin/lab", {"key": f"lab:{d}", "doc": docs[d]}):
            sys.exit("scrittura fallita per " + d)
    rep = worker_get("/lab/report")
    if not rep:
        print("report non leggibile: non aggiornato"); return
    fbrecs = []
    for i in range(60):
        d0 = today - dt.timedelta(days=i); d = d0.isoformat()
        if d0 < LAB_START:
            break
        doc = docs.get(d) or worker_get(f"/lab?date={d}") or {}
        fbrecs.extend((doc.get("fb") or {}).values())
    new_fb, new_x = fb_stats(fbrecs), {k: exp_stats(fbrecs, k) for k in ("A", "B", "C", "D", "E", "F")}
    if json.dumps(new_fb, sort_keys=True) == json.dumps(rep.get("fb"), sort_keys=True) and json.dumps(new_x, sort_keys=True) == json.dumps(rep.get("fbx"), sort_keys=True):
        print("report calcio invariato"); return
    rep["fb"], rep["fbx"], rep["upd"] = new_fb, new_x, NOW.isoformat()
    if not worker_post("/admin/lab", {"key": "lab:report", "doc": rep}):
        sys.exit("scrittura del report fallita")
    print("fatto in", round(time.time() - t0), "s")


def main():
    if os.environ.get("LAB_FB_ONLY") == "1":
        return main_fb()
    if not TOKEN:
        sys.exit("ADMIN_TOKEN mancante")
    t0 = time.time(); ensure_archive()
    rows = load_archive(DATA); print("archivio", len(rows), rows[-1]["d"] if rows else None)
    st, X, y, meta = build(rows, collect_from=dt.date(2022, 1, 1))
    w = fit_lr(X[:, COLS], y); print("pesi", np.round(w, 3))
    rec, ranks, surf, idx = collected_results()
    bf = espn_backfill(); rec = bf + rec; print('storico ESPN', len(bf), 'risultati Worker', len(rec) - len(bf))
    res_map = {}
    for r in rec:   # aggiorna il modello con i risultati raccolti (ordine temporale)
        st.update(r["w"], r["l"], r["s"], r["d"], ranks.get(r["w"]), ranks.get(r["l"]), r.get("ret", False))
        if not r.get("ret"):
            res_map[(r["w"], r["l"])] = 1
    for k, v in ranks.items(): st.rank[k] = v      # classifica attuale (dal Worker) per colmare il buco dell'archivio
    known = set(st.n.keys())
    mk, allm = pinnacle(); print("partite Pinnacle", len(mk), "risultati raccolti", len(rec))
    today = NOW.astimezone(TZ).date()
    docs = {}
    for off in (-3, -2, -1, 0, 1):
        d = (today + dt.timedelta(days=off)).isoformat()
        cur = worker_get(f"/lab?date={d}") or {}
        docs[d] = cur if cur.get("date") == d else {"date": d, "preds": {}}
    for m in mk:
        a, b = resolve(m["a"], known), resolve(m["b"], known)
        if not a or not b or a == b:
            continue
        s = surf.get((a, b), "H"); f = np.array(st.features(a, b, s, today))
        p = float(sigmoid(f[COLS] @ w))
        ia, ib = 1 / m["oa"], 1 / m["ob"]; mg = ia + ib - 1; qa = ia / (ia + ib)
        d = m["st"].astimezone(TZ).date().isoformat(); doc = docs.setdefault(d, {"date": d, "preds": {}})
        key = str(m["id"]); old = doc["preds"].get(key)
        if old:
            continue                                   # snapshot congelato al primo inserimento (pick o no)
        pr = {"st": m["st"].isoformat(), "lg": m["lg"], "tour": tour_of(m["lg"]), "a": m["a"], "b": m["b"], "na": a, "nb": b,
              "s": s, "p": round(p, 4), "q": round(qa, 4), "oa": m["oa"], "ob": m["ob"], "mg": round(mg, 3),
              "n": [st.n[a], st.n[b]], "at": NOW.isoformat()}
        side = "a" if p >= .5 else "b"; ps = p if side == "a" else 1 - p; qs = qa if side == "a" else 1 - qa
        odds = m["oa"] if side == "a" else m["ob"]
        if ps >= PICK_MIN_P and PICK_MIN_EDGE <= ps - qs <= PICK_MAX_EDGE and odds >= PICK_MIN_ODDS and min(st.n[a], st.n[b]) >= PICK_MIN_N and mg <= 0.08 and pr["tour"] != "itf":
            pr["pick"] = {"side": side, "p": round(ps, 4), "q": round(qs, 4), "odds": odds, "at": NOW.isoformat()}
        doc["preds"][key] = pr
    try:
        fdp = make_predictor(NOW.astimezone(TZ).date(), os.path.join(DATA, "fd"))   # prove B e C: dati football-data.co.uk
    except Exception as e:
        print("football-data non disponibile:", e); fdp = None
    fb_update(docs, NOW, lambda d: worker_get(f"/day?date={d}"), tuple(range(-8, 2)), fdp)   # 8 giorni indietro: esiti corner/cartellini da football-data arrivano in ritardo   # calcio: stesse previsioni del sito, nessuna chiamata extra
    # esiti
    for d, doc in docs.items():
        for key, pr in doc["preds"].items():
            if dt.datetime.fromisoformat(pr["st"]) > NOW:
                continue
            g = grade(pr, idx)
            if isinstance(g, tuple):
                if pr.get("res") != "null":
                    pr["res"] = "null"; pr["null"] = g[1]
                continue
            if pr.get("res") is not None:
                continue
            if g is not None:
                pr["res"] = g
            elif (NOW - dt.datetime.fromisoformat(pr["st"])).total_seconds() > 72 * 3600:
                pr["res"] = "nv"   # esito non verificabile con fonti gratuite
    # report (ultimi 60 giorni)
    allp = []; fbrecs = []
    for i in range(60):
        d = (today - dt.timedelta(days=i)).isoformat()
        doc = docs.get(d) or (worker_get(f"/lab?date={d}") if (today - dt.timedelta(days=i)) >= LAB_START else None) or {}
        fbrecs.extend((doc.get("fb") or {}).values())
        for pr in (doc.get("preds") or {}).values():
            if pr.get("res") in (0, 1):
                allp.append(pr)
    def stats(L, pk=False):
        if not L: return {"n": 0}
        P = np.array([(x["pick"]["p"] if pk else max(x["p"], 1 - x["p"])) for x in L])
        H = np.array([(x["res"] if (x["pick"]["side"] if pk else ("a" if x["p"] >= .5 else "b")) == "a" else 1 - x["res"]) for x in L])
        Qm = np.array([(x["pick"]["q"] if pk else (x["q"] if x["p"] >= .5 else 1 - x["q"])) for x in L])
        out = {"n": len(L), "hit": round(float(H.mean()), 4), "avg_p": round(float(P.mean()), 4), "avg_market": round(float(Qm.mean()), 4),
               "brier": round(float(np.mean((P - H) ** 2)), 4)}
        if pk:
            O = np.array([x["pick"]["odds"] for x in L]); out["roi"] = round(float(np.mean(np.where(H == 1, O - 1, -1))), 4); out["avg_odds"] = round(float(O.mean()), 3)
        mh = np.array([(x["res"] if x["q"] >= .5 else 1 - x["res"]) for x in L]); out["market_hit"] = round(float(mh.mean()), 4)
        return out
    report = {"upd": NOW.isoformat(), "since": LAB_START.isoformat(), "all": stats(allp), "picks": stats([x for x in allp if x.get("pick")], True),
              "params": {"weights": [round(float(v), 4) for v in w], "cols": ["elo", "elo_surface", "rank", "h2h"], "min_p": PICK_MIN_P, "min_edge": PICK_MIN_EDGE, "max_edge": PICK_MAX_EDGE, "min_odds": PICK_MIN_ODDS, "min_matches": PICK_MIN_N},
              "fb": fb_stats(fbrecs), "fbx": {k: exp_stats(fbrecs, k) for k in ("A", "B", "C", "D", "E", "F")}, "tn_bands": bands([dict(p=max(x["p"], 1 - x["p"]), hit=((x["p"] >= .5) == (x["res"] == 1)), mkt=((x["q"] >= .5) == (x["res"] == 1))) for x in allp]), "archive_until": rows[-1]["d"].isoformat() if rows else None, "results_collected": len(rec)}
    failed = []
    for d, doc in sorted(docs.items()):
        if doc["preds"] or doc.get("fb"):
            doc["upd"] = NOW.isoformat()
            if not worker_post("/admin/lab", {"key": f"lab:{d}", "doc": doc}):
                failed.append(d)
    if failed:   # report non aggiornato se un giorno non è stato scritto: niente dati incoerenti
        sys.exit("scrittura fallita per " + ", ".join(failed) + ": report non aggiornato")
    if not worker_post("/admin/lab", {"key": "lab:report", "doc": report}):
        sys.exit("scrittura del report fallita")
    print("fatto in", round(time.time() - t0), "s; pick oggi:", sum(1 for x in docs.get(today.isoformat(), {"preds": {}})["preds"].values() if x.get("pick")))


if __name__ == "__main__":
    main()
