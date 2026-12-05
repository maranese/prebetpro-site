"""
PreBetPro Lab – pick sperimentali CALCIO (studio, non consiglio).

Usa le stesse previsioni che il sito calcola già (campo `predictions` e `confidence` di /api/day):
nessuna chiamata API-Football in più, quindi nessun costo sul budget giornaliero.

Regola approvata (02/12/2026), in prova nel Laboratorio e separata dal tennis:
 - confidenza alta con probabilità del mercato >= 70%;
 - confidenza media con probabilità del mercato >= 76%;
 - un solo pick per partita, sul mercato più probabile tra 1X2, doppia chance, over/under 2,5 e gol di entrambe (over/under 1,5 esclusi).
Il pick viene registrato UNA volta, prima del fischio d'inizio, e non viene più modificato.
L'esito si valuta sul risultato dei 90 minuti (score.fulltime).
"""
import datetime as dt
import re, unicodedata
from zoneinfo import ZoneInfo
import requests

TZ = ZoneInfo("Europe/Rome")
FB_MIN = {"high": 70, "medium": 76}          # soglie in percentuale, per confidenza
FB_FINISHED = ("FT", "AET", "PEN")
FB_VOID = ("PST", "CANC", "ABD", "SUSP", "INT", "AWD", "WO")  # rinviata, annullata, sospesa, assegnata: esito non verificabile


def fb_markets(p):
    """Probabilità (in %) di tutti i mercati considerati, per chiave interna."""
    # Over/Under 1,5 esclusi per scelta del 04/12: restano 1X2, doppia chance, O/U 2,5 e GG/NG
    out = {"home_win": p.get("home_win"), "draw": p.get("draw"), "away_win": p.get("away_win"),
           "over_25": p.get("over_25"), "under_25": p.get("under_25"),
           "btts": p.get("btts"), "no_btts": p.get("no_btts")}
    for k, v in (p.get("double_chance") or {}).items():   # chiavi "12", "1x", "x2"
        out[k] = v
    return {k: v for k, v in out.items() if isinstance(v, (int, float))}


def fb_grade(m, H, A):
    """True se il mercato m si è verificato con il risultato H-A."""
    return {
        "home_win": H > A, "draw": H == A, "away_win": A > H,
        "12": H != A, "1x": H >= A, "x2": A >= H,
        "over_15": H + A >= 2, "under_15": H + A < 2,
        "over_25": H + A >= 3, "under_25": H + A < 3,
        "btts": H > 0 and A > 0, "no_btts": not (H > 0 and A > 0),
    }.get(m)


ESPN_SOCCER = ["eng.1", "eng.2", "eng.3", "eng.4", "ita.1", "ita.2", "esp.1", "esp.2", "ger.1", "ger.2", "fra.1", "fra.2", "por.1",
               "ned.1", "bel.1", "tur.1", "sco.1", "gre.1", "uefa.champions", "uefa.europa", "uefa.europa.conf",
               "eng.fa", "eng.league_cup", "esp.copa_del_rey", "ita.coppa_italia"]
ESPN_STOP = {"fc", "cf", "afc", "sc", "ac", "as", "ss", "us", "club", "de", "calcio", "1909", "1907", "fk", "sk"}
_ESPN_IDX = {}


def _toks(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return {t for t in re.sub(r"[^a-z0-9 ]", " ", s).split() if t not in ESPN_STOP and len(t) > 1}


def _same_team(A, B):
    """Squadre uguali se condividono un token o un prefisso lungo (es. Hamburger / Hamburg)."""
    for x in A:
        for y in B:
            if x == y or (min(len(x), len(y)) >= 5 and (x.startswith(y) or y.startswith(x))):
                return True
    return False


def _espn_index(d):
    """Partite ESPN del giorno (un giro per campionato), in cache per giorno."""
    key = d.isoformat()
    if key in _ESPN_IDX:
        return _ESPN_IDX[key]
    out = []
    for slug in ESPN_SOCCER:
        try:
            r = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={d.strftime('%Y%m%d')}", timeout=30)
            if r.status_code != 200:
                continue
            for ev in r.json().get("events", []):
                cp = (ev.get("competitions") or [{}])[0].get("competitors", [])
                h = [x for x in cp if x.get("homeAway") == "home"]; a = [x for x in cp if x.get("homeAway") == "away"]
                if h and a:
                    out.append((slug, ev["id"], _toks((h[0].get("team") or {}).get("displayName")), _toks((a[0].get("team") or {}).get("displayName"))))
        except Exception:
            continue
    _ESPN_IDX[key] = out
    return out


def _ml(x):
    """Quota americana -> probabilità implicita (con margine)."""
    if x is None:
        return None
    return 100 / (x + 100) if x > 0 else -x / (-x + 100)


def espn_market(fx):
    """Probabilità 1X2 di mercato (DraftKings via ESPN), senza margine: [casa, pareggio, trasferta] oppure None."""
    try:
        d = dt.datetime.fromisoformat(fx["fixture"]["date"]).astimezone(TZ).date()
        H = _toks(fx["teams"]["home"]["name"]); A = _toks(fx["teams"]["away"]["name"])
        if not H or not A:
            return None
        hit = None
        for slug, eid, eh, ea in _espn_index(d):
            if _same_team(eh, H) and _same_team(ea, A):
                hit = (slug, eid); break
        if not hit:
            return None
        s = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{hit[0]}/summary?event={hit[1]}", timeout=30).json()
        pc = (s.get("pickcenter") or [{}])[0]
        h = _ml(((pc.get("homeTeamOdds") or {}).get("moneyLine"))); a = _ml(((pc.get("awayTeamOdds") or {}).get("moneyLine")))
        dr = _ml(((pc.get("drawOdds") or {}).get("moneyLine")))
        if None in (h, a, dr):
            return None
        t = h + a + dr
        out = {"x": [round(h / t, 4), round(dr / t, 4), round(a / t, 4)],
               "o": {"h": _dec((pc.get("homeTeamOdds") or {}).get("moneyLine")), "d": _dec((pc.get("drawOdds") or {}).get("moneyLine")),
                     "a": _dec((pc.get("awayTeamOdds") or {}).get("moneyLine"))}}
        if pc.get("overUnder") == 2.5 and pc.get("overOdds") is not None and pc.get("underOdds") is not None:
            ov, un = _ml(pc["overOdds"]), _ml(pc["underOdds"])
            out["ou"] = round(ov / (ov + un), 4); out["o"]["ov"] = _dec(pc["overOdds"]); out["o"]["un"] = _dec(pc["underOdds"])
        return out
    except Exception:
        return None


def _dec(x):
    """Quota americana -> decimale."""
    if x is None:
        return None
    x = float(x); return round(1 + x / 100, 3) if x > 0 else round(1 + 100 / -x, 3)


def fb_best(fx):
    """(mercato più probabile, probabilità in %) per ogni partita con previsioni, senza soglia."""
    p = fx.get("predictions") or {}
    if "double_chance" not in p:
        return None
    mk = fb_markets(p)
    if not mk:
        return None
    return max(mk.items(), key=lambda kv: kv[1])


def fb_pick(fx):
    """(mercato, probabilità in %) se la partita supera la regola, altrimenti None."""
    p = fx.get("predictions") or {}
    need = FB_MIN.get(fx.get("confidence"))
    if need is None or "double_chance" not in p:
        return None
    mk = fb_markets(p)
    if not mk:
        return None
    m, v = max(mk.items(), key=lambda kv: kv[1])
    return (m, v) if v >= need else None


EXP_MIN = {"A": 0.55, "B": 0.75, "C": 0.65, "D_co": 0.65, "D_ca": 0.75, "E": 0.70, "F": 0.65}   # soglie delle prove (approvate il 04/12)
X_KEY = {0: ("home_win", "h"), 1: ("draw", "d"), 2: ("away_win", "a")}


def fb_experiments(fx, rec, mk, fd):
    """Prove calcio: A = modello del sito + mercato (1X2), B = pi-rating + mercato (1X2), C = tiri/corner/xG (Over/Under 2,5)."""
    X = {}
    mx = (mk or {}).get("x"); od = (mk or {}).get("o") or {}
    if rec.get("x12") and mx:
        b = [(rec["x12"][i] + mx[i]) / 2 for i in range(3)]; i = max(range(3), key=lambda k: b[k])
        X["A"] = {"m": X_KEY[i][0], "p": round(b[i], 4), "q": mx[i], "o": od.get(X_KEY[i][1]), "pick": b[i] >= EXP_MIN["A"]}
    pr = fd(fx) if fd else None
    if pr and pr.get("x") and mx:
        b = [(pr["x"][i] + mx[i]) / 2 for i in range(3)]; i = max(range(3), key=lambda k: b[k])
        X["B"] = {"m": X_KEY[i][0], "p": round(b[i], 4), "q": mx[i], "o": od.get(X_KEY[i][1]), "pm": round(pr["x"][i], 4), "pick": b[i] >= EXP_MIN["B"]}
    if pr and pr.get("ov") is not None:
        po = pr["ov"]; over = po >= 0.5; p = po if over else 1 - po
        q = (mk or {}).get("ou"); q = (q if over else 1 - q) if q is not None else None
        X["C"] = {"m": "over_25" if over else "under_25", "p": round(p, 4), "q": q, "o": od.get("ov" if over else "un"), "pick": p >= EXP_MIN["C"]}
    if pr and pr.get("co") is not None and pr.get("ca") is not None:   # prova D: corner O/U 9,5 e cartellini O/U 4,5
        cand = []
        for kind, key, need in (("co", "co_", EXP_MIN["D_co"]), ("ca", "ca_", EXP_MIN["D_ca"])):
            po = pr[kind]; over = po >= 0.5; p = po if over else 1 - po
            cand.append((p >= need, p, key + ("o" if over else "u")))
        ok, p, m = max(cand)
        X["D"] = {"m": m, "p": round(p, 4), "q": None, "o": None, "pick": ok}
    if pr and pr.get("v1"):   # prove E ed F: variante del modello del sito con attacco e difesa separati
        v = pr["v1"]; i = max(range(3), key=lambda k: v[k])
        X["E"] = {"m": X_KEY[i][0], "p": round(v[i], 4), "q": mx[i] if mx else None, "o": od.get(X_KEY[i][1]), "pick": v[i] >= EXP_MIN["E"]}
        if mx:
            b = [(v[k] + mx[k]) / 2 for k in range(3)]; j = max(range(3), key=lambda k: b[k])
            X["F"] = {"m": X_KEY[j][0], "p": round(b[j], 4), "q": mx[j], "o": od.get(X_KEY[j][1]), "pm": round(v[j], 4), "pick": b[j] >= EXP_MIN["F"]}
    return X


def fb_update(docs, now, get_day, offsets, fd=None):
    """Registra i nuovi pick e valuta quelli conclusi. Modifica `docs` (date -> documento del Lab)."""
    n_new = n_done = 0
    for off in offsets:
        d = (now.astimezone(TZ).date() + dt.timedelta(days=off)).isoformat()
        day = get_day(d) or {}
        for fx in day.get("fixtures", []):
            try:
                fid = str(fx["fixture"]["id"]); short = fx["fixture"]["status"]["short"]
                kick = dt.datetime.fromisoformat(fx["fixture"]["date"])
            except (KeyError, TypeError, ValueError):
                continue
            ddoc = kick.astimezone(TZ).date().isoformat()
            doc = docs.setdefault(ddoc, {"date": ddoc, "preds": {}})
            fbm = doc.setdefault("fb", {})
            rec = fbm.get(fid)
            if rec is None:
                if now >= kick:
                    continue                      # già iniziata senza pick registrato: resta fuori
                pk = fb_pick(fx)
                obs = fb_best(fx)
                if not obs:
                    continue
                rec = {"st": kick.isoformat(), "lg": (fx.get("league") or {}).get("name", ""),
                       "a": fx["teams"]["home"]["name"], "b": fx["teams"]["away"]["name"],
                       "conf": fx.get("confidence"), "m": obs[0], "p": round(obs[1] / 100, 4),
                       "pick": bool(pk), "res": None, "at": now.isoformat()}
                p1 = fx.get("predictions") or {}
                if all(isinstance(p1.get(k), (int, float)) for k in ("home_win", "draw", "away_win")):
                    rec["x12"] = [round(p1["home_win"] / 100, 4), round(p1["draw"] / 100, 4), round(p1["away_win"] / 100, 4)]
                    mk = espn_market(fx)
                    if mk:
                        rec["mk"] = mk["x"]
                    xp = fb_experiments(fx, rec, mk, fd)
                    if xp:
                        rec["x"] = xp
                fbm[fid] = rec; n_new += 1
            elif not rec.get("rec") and now < kick and "x" in rec and ({"D", "E", "F"} - set(rec["x"])):
                miss = {"D", "E", "F"} - set(rec["x"])           # solo le prove mancanti: quelle già registrate restano invariate
                mk = espn_market(fx) if miss & {"E", "F"} else None
                new = fb_experiments(fx, rec, mk, fd)
                for k in miss:
                    if k in new:
                        rec["x"][k] = new[k]
            elif "x" not in rec and not rec.get("rec") and now < kick:
                p1 = fx.get("predictions") or {}      # prove A/B/C/D aggiunte una sola volta, prima del fischio
                if "x12" not in rec and all(isinstance(p1.get(k), (int, float)) for k in ("home_win", "draw", "away_win")):
                    rec["x12"] = [round(p1["home_win"] / 100, 4), round(p1["draw"] / 100, 4), round(p1["away_win"] / 100, 4)]
                mk = espn_market(fx)
                if mk and "mk" not in rec:
                    rec["mk"] = mk["x"]
                rec["x"] = fb_experiments(fx, rec, mk, fd)
            dx = (rec.get("x") or {}).get("D")
            if dx and dx.get("res") is None and short in FB_FINISHED and fd is not None and getattr(fd, "res", None):
                rr = fd.res(fx); k = dx["m"][:2]; v = (rr or {}).get(k)
                if v is not None:
                    line = 9.5 if k == "co" else 4.5
                    dx["res"] = 1 if ((v > line) == dx["m"].endswith("o")) else 0; dx["val"] = v
            elif dx and dx.get("res") is None and short in FB_VOID:
                dx["res"] = "null"
            if rec["res"] is None:
                if short in FB_FINISHED:
                    sc = (fx.get("score") or {}).get("fulltime") or {}
                    H, A = sc.get("home"), sc.get("away")
                    if H is None or A is None:
                        H, A = (fx.get("goals") or {}).get("home"), (fx.get("goals") or {}).get("away")
                    if H is None or A is None:
                        continue
                    rec["res"] = 1 if fb_grade(rec["m"], H, A) else 0
                    for kx, e in (rec.get("x") or {}).items():
                        if kx != "D":
                            e["res"] = 1 if fb_grade(e["m"], H, A) else 0
                    rec["out"] = "h" if H > A else ("d" if H == A else "a")
                    rec["score"] = f"{H}-{A}"; n_done += 1
                elif short in FB_VOID:
                    for e in (rec.get("x") or {}).values():
                        e["res"] = "null"
                    rec["res"] = "null"; rec["null"] = {"PST": "post", "CANC": "canc", "ABD": "susp", "SUSP": "susp", "INT": "susp", "AWD": "wo", "WO": "wo"}.get(short, "canc"); n_done += 1
    print("calcio lab: nuovi pick", n_new, "esiti", n_done)


BANDS = [(0.5, 0.6), (0.6, 0.7), (0.7, 0.75), (0.75, 0.8), (0.8, 1.01)]


def bands(items):
    """items: dict(p=probabilità dell'evento previsto, hit=bool, mkt=bool|None). Restituisce le fasce e il totale >=75%."""
    out = []
    for lo, hi in BANDS:
        L = [x for x in items if lo <= x["p"] < hi]
        out.append(band_row(lo, hi, L))
    over = [x for x in items if x["p"] >= 0.75]
    return {"bands": out, "over75": band_row(0.75, 1.01, over)}


def band_row(lo, hi, L):
    if not L:
        return {"lo": lo, "hi": min(hi, 1.0), "n": 0}
    row = {"lo": lo, "hi": min(hi, 1.0), "n": len(L), "hit": round(sum(x["hit"] for x in L) / len(L), 4)}
    M = [x for x in L if x.get("mkt") is not None]
    if M:
        row["mkt_n"] = len(M); row["mkt_hit"] = round(sum(x["mkt"] for x in M) / len(M), 4)
    return row


def fb_stats(recs):
    """Statistiche calcio: pick (pick=True, anche i record storici senza campo) e fasce su tutte le partite con previsione."""
    G = [r for r in recs if r.get("res") in (0, 1)]
    P_ = [r for r in G if r.get("pick", True)]
    out = {"n_obs": len(G), "all": bands([dict(p=r["p"], hit=bool(r["res"]), mkt=None) for r in G])}
    out["n_rec"] = sum(1 for r in G if r.get("rec"))   # ricostruiti dopo la partita (storico 20/11–04/12)
    if not P_:
        out["n"] = 0; return out
    H = [r["res"] for r in P_]; P = [r["p"] for r in P_]
    bym = {}
    for r in P_:
        bym.setdefault(r["m"], [0, 0]); bym[r["m"]][0] += 1; bym[r["m"]][1] += r["res"]
    out.update({"n": len(P_), "hit": round(sum(H) / len(H), 4), "avg_p": round(sum(P) / len(P), 4),
                "brier": round(sum((p - h) ** 2 for p, h in zip(P, H)) / len(P), 4), "by_market": bym})
    M = [r for r in G if r.get("mk") and r.get("x12") and r.get("out")]
    if M:
        k = {"h": 0, "d": 1, "a": 2}
        am = lambda v: max(range(3), key=lambda i: v[i])
        bri = lambda v, o: sum((v[i] - (1 if i == k[o] else 0)) ** 2 for i in range(3))
        out["mkt"] = {"n": len(M),
                      "model_hit": round(sum(am(r["x12"]) == k[r["out"]] for r in M) / len(M), 4),
                      "market_hit": round(sum(am(r["mk"]) == k[r["out"]] for r in M) / len(M), 4),
                      "brier_model": round(sum(bri(r["x12"], r["out"]) for r in M) / len(M), 4),
                      "brier_market": round(sum(bri(r["mk"], r["out"]) for r in M) / len(M), 4)}
    return out


def exp_stats(recs, k):
    """Statistiche di una prova: pick valutati, azzeccati, probabilità media, rendimento sulla quota registrata, mercato, fasce."""
    E = [r["x"][k] for r in recs if (r.get("x") or {}).get(k) and r["x"][k].get("res") in (0, 1)]
    P = [e for e in E if e.get("pick")]
    out = {"n_obs": len(E), "all": bands([dict(p=e["p"], hit=bool(e["res"]), mkt=None) for e in E])}
    if not P:
        out["n"] = 0; return out
    out.update({"n": len(P), "hit": round(sum(e["res"] for e in P) / len(P), 4), "avg_p": round(sum(e["p"] for e in P) / len(P), 4)})
    Q = [e for e in P if e.get("q") is not None]
    if Q:
        out["avg_q"] = round(sum(e["q"] for e in Q) / len(Q), 4)
    O = [e for e in P if e.get("o")]
    if O:
        out["roi"] = round(sum((e["o"] - 1) if e["res"] == 1 else -1 for e in O) / len(O), 4); out["n_odds"] = len(O)
        out["avg_odds"] = round(sum(e["o"] for e in O) / len(O), 3)
    bym = {}
    for e in P:
        bym.setdefault(e["m"], [0, 0]); bym[e["m"]][0] += 1; bym[e["m"]][1] += e["res"]
    out["by_market"] = bym
    return out
