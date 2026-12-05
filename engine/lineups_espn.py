"""
Formazioni calcio da ESPN (strato facoltativo, gratuito).

Scopo: la scheda partita mostrava gli indisponibili ma raramente le formazioni, perché API-Football (piano Free)
consente 1 chiamata di dettaglio per ciclo. Qui si leggono le formazioni da ESPN e si inviano al Worker
(POST /admin/lineups), che le inserisce SOLO dove API-Football non le ha già fornite.

Regole:
- finestra: partite che iniziano entro 80 minuti, in corso, o finite da meno di 5 ore (le ufficiali escono ~1 ora prima);
- nessuna chiamata se non ci sono partite candidate; al massimo 15 chiamate di dettaglio ESPN per esecuzione;
- si invia solo se ESPN dà 11 titolari per squadra e la formazione; una sola scrittura KV per giorno e solo se cambia qualcosa;
- se qualcosa fallisce il programma esce senza errore: il sito resta com'è (interruttore: /admin/layers con espn_lu=off).
"""
import os, sys, datetime as dt
import requests
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lab_fb import _toks, _same_team, _espn_index   # abbinamento squadre già collaudato nel Lab

WORKER = os.environ.get("WORKER_URL", "https://prebetpro.com/api").rstrip("/")
TOKEN = os.environ.get("ADMIN_TOKEN", "")
NOW = dt.datetime.now(dt.timezone.utc)
TZ = ZoneInfo("Europe/Rome")
MAX_SUMMARY = 15
LIVE_OR_DONE = {"1H", "HT", "2H", "ET", "BT", "P", "LIVE", "FT", "AET", "PEN"}
NOT_STARTED = {"NS", "TBD"}


def wget(path):
    try:
        r = requests.get(WORKER + path, timeout=30)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def pos_code(p):
    a = str(((p.get("position") or {}).get("abbreviation")) or "").upper()
    if a.startswith("G"):
        return "G"
    if "D" in a or a in ("SW", "LB", "RB", "CB"):
        return "D"
    if "M" in a:
        return "M"
    return "F"


def one_team(ro, afid):
    starters, subs = [], []
    for p in ro.get("roster", []):
        ath = p.get("athlete") or {}
        try:
            num = int(p.get("jersey")) if p.get("jersey") not in (None, "") else None
        except ValueError:
            num = None
        row = [num, ath.get("displayName") or ath.get("fullName") or "", pos_code(p), None]
        (starters if p.get("starter") else subs).append(row)
    if len(starters) != 11 or not ro.get("formation"):
        return None
    return {"team": afid, "formation": ro.get("formation"), "coach": None, "col": None, "xi": starters, "subs": subs}


def main():
    if not TOKEN:
        print("ADMIN_TOKEN assente: esco"); return
    lo, hi = NOW - dt.timedelta(hours=5), NOW + dt.timedelta(minutes=80)
    days = sorted({(lo + dt.timedelta(minutes=k)).astimezone(TZ).date().isoformat() for k in range(0, 5 * 60 + 81, 30)})
    todo = {}   # data -> [fixture]
    for d in days:
        day = wget(f"/day?date={d}")
        if not day:
            continue
        det = wget(f"/details?date={d}") or {}
        for f in day.get("fixtures", []):
            ko = dt.datetime.fromisoformat(f["fixture"]["date"]).astimezone(dt.timezone.utc)
            st = f["fixture"]["status"]["short"]
            if not (lo <= ko <= hi) or (st not in LIVE_OR_DONE and st not in NOT_STARTED):
                continue
            o = det.get(str(f["fixture"]["id"])) or {}
            if (o.get("lineups") or []) and o.get("lsrc") != "espn":
                continue                      # ci sono già quelle di API-Football
            if o.get("lsrc") == "espn":
                continue                      # già inserite da qui
            todo.setdefault(d, []).append((f, ko))
    n = sum(len(v) for v in todo.values())
    print("candidate:", n)
    if not n:
        return
    used = 0
    for d, fx in todo.items():
        items = {}
        for f, ko in fx:
            if used >= MAX_SUMMARY:
                break
            H, A = _toks(f["teams"]["home"]["name"]), _toks(f["teams"]["away"]["name"])
            hit = None
            for k in {ko.date(), (ko + dt.timedelta(hours=3)).date()}:
                for slug, eid, eh, ea in _espn_index(k):
                    if _same_team(H, eh) and _same_team(A, ea):
                        hit = (slug, eid); break
                if hit:
                    break
            if not hit:
                continue
            used += 1
            try:
                s = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{hit[0]}/summary?event={hit[1]}", timeout=30).json()
            except Exception:
                continue
            ros = {r.get("homeAway"): r for r in s.get("rosters", [])}
            h, a = ros.get("home"), ros.get("away")
            if not h or not a:
                continue
            lh, la = one_team(h, f["teams"]["home"]["id"]), one_team(a, f["teams"]["away"]["id"])
            if lh and la:
                items[str(f["fixture"]["id"])] = {"lineups": [lh, la]}
        if items:
            try:
                r = requests.post(WORKER + "/admin/lineups", json={"date": d, "items": items}, headers={"x-admin-token": TOKEN}, timeout=60)
                print("POST lineups", d, len(items), r.status_code, r.text[:80])
            except Exception as e:
                print("POST errore", e)
    print("chiamate dettaglio ESPN:", used)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("formazioni ESPN non disponibili:", e)
