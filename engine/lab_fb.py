"""
PreBetPro Lab – pick sperimentali CALCIO (studio, non consiglio).

Usa le stesse previsioni che il sito calcola già (campo `predictions` e `confidence` di /api/day):
nessuna chiamata API-Football in più, quindi nessun costo sul budget giornaliero.

Regola approvata (02/12/2026), in prova nel Laboratorio e separata dal tennis:
 - confidenza alta con probabilità del mercato >= 70%;
 - confidenza media con probabilità del mercato >= 76%;
 - un solo pick per partita, sul mercato più probabile tra 1X2, doppia chance, over/under 1,5 e 2,5, gol di entrambe.
Il pick viene registrato UNA volta, prima del fischio d'inizio, e non viene più modificato.
L'esito si valuta sul risultato dei 90 minuti (score.fulltime).
"""
import datetime as dt
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Rome")
FB_MIN = {"high": 70, "medium": 76}          # soglie in percentuale, per confidenza
FB_FINISHED = ("FT", "AET", "PEN")
FB_VOID = ("PST", "CANC", "ABD", "AWD", "WO")  # rinviata, annullata, sospesa, assegnata: esito non verificabile


def fb_markets(p):
    """Probabilità (in %) di tutti i mercati considerati, per chiave interna."""
    out = {"home_win": p.get("home_win"), "draw": p.get("draw"), "away_win": p.get("away_win"),
           "over_15": p.get("over_15"), "under_15": p.get("under_15"),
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
    }[m]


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


def fb_update(docs, now, get_day, offsets):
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
                fbm[fid] = rec; n_new += 1
            if rec["res"] is None:
                if short in FB_FINISHED:
                    sc = (fx.get("score") or {}).get("fulltime") or {}
                    H, A = sc.get("home"), sc.get("away")
                    if H is None or A is None:
                        H, A = (fx.get("goals") or {}).get("home"), (fx.get("goals") or {}).get("away")
                    if H is None or A is None:
                        continue
                    rec["res"] = 1 if fb_grade(rec["m"], H, A) else 0
                    rec["score"] = f"{H}-{A}"; n_done += 1
                elif short in FB_VOID:
                    rec["res"] = "nv"; n_done += 1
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
    if not P_:
        out["n"] = 0; return out
    H = [r["res"] for r in P_]; P = [r["p"] for r in P_]
    bym = {}
    for r in P_:
        bym.setdefault(r["m"], [0, 0]); bym[r["m"]][0] += 1; bym[r["m"]][1] += r["res"]
    out.update({"n": len(P_), "hit": round(sum(H) / len(H), 4), "avg_p": round(sum(P) / len(P), 4),
                "brier": round(sum((p - h) ** 2 for p, h in zip(P, H)) / len(P), 4), "by_market": bym})
    return out
