#!/usr/bin/env python3
"""
Weekly lookahead lock-screen wallpaper (1290x2796).

Top: one card per football team (Lions, Vikings, Michigan, Minnesota, WMU) with
record, AP rank for college teams, last result, and the next game (or BYE).
Bottom: a Mon-Sun strip for the nightly teams (Red Wings, Pistons, college
hockey and hoops). A strip row only appears in a week that team plays, so the
screen stays tidy in the off-season and fills in as seasons start.

Content sits between the lock-screen clock and the flashlight/camera buttons.

Data sources (all free):
    NFL           nflverse games.csv on GitHub (no key)
    College FB    CollegeFootballData (CFBD_API_KEY secret) - 3 calls per run
    NHL           api-web.nhle.com (no key)
    NBA           cdn.nba.com schedule JSON (no key)
    College hockey/hoops   ESPN site API (no key; rows are skipped if ESPN blocks)
Every team is fetched on its own, so one bad feed never kills the image.

    python render_lookahead.py           # live data
    python render_lookahead.py --mock    # sample data, no network (layout check)

Env:
    CFBD_API_KEY      CollegeFootballData key (college football cards)
    LOOKAHEAD_DATE    pretend today is YYYY-MM-DD (testing)
"""

import os, sys, io, csv, json, math, random, datetime as dt
from zoneinfo import ZoneInfo
import requests
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageChops

HERE     = os.path.dirname(os.path.abspath(__file__))
FONTS    = os.path.join(HERE, "assets", "fonts")
LOGODIR  = os.path.join(HERE, "assets", "logos")
OUTDIR   = os.path.join(HERE, "output")
BG_IMAGE = os.path.join(HERE, "assets", "bg-lookahead.png")
ET       = ZoneInfo("America/New_York")

W, H = 1290, 2796
BAND_TOP, BAND_BOT = 655, 2425      # under the clock / above the lock-screen buttons
# iOS enlarges this wallpaper ~1.15x when the Shortcut sets it; we pre-compensate (see build()).
# Set LOOKAHEAD_ZOOM=1 if the phone ever stops zooming.
ZOOM_COMP = float(os.environ.get("LOOKAHEAD_ZOOM", "1.15"))
X0, X1 = 58, 1232

WHITE = (255, 255, 255)
DIM   = (165, 165, 172)
ICE = (110, 225, 235)         # accent: today, standings
PANEL = (24, 44, 52)          # what sits behind logos (for the dark-logo halo test)
GOLD  = (242, 193, 78)
WINC  = (120, 222, 150)
LOSSC = (240, 125, 112)

CFBD_KEY = os.environ.get("CFBD_API_KEY", "").strip()
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
      "Accept": "application/json,text/csv,*/*"}

# ------------------------------------------------------------------ teams
# Order here is the order on screen. kind: "card" = football card, "strip" = Mon-Sun row.
TEAMS = [
    # Football cards (kind="card") are off for the winter; add them back here when wanted.
    dict(key="DET-NHL",  kind="strip", league="nhl",   name="RED WINGS",   code="DET",              color=(206, 17, 38)),
    dict(key="MIN-NHL",  kind="strip", league="nhl",   name="WILD",        code="MIN",              color=(26, 120, 78)),
    dict(key="GR-AHL",   kind="strip", league="ahl",   name="GRIFFINS",    code="GR",               color=(166, 25, 46)),
    dict(key="MICH-HKY", kind="strip", league="ncaah", name="MICHIGAN",    espn="130",  color=(255, 203, 5)),
    dict(key="WMU-HKY",  kind="strip", league="ncaah", name="W. MICHIGAN", espn="2711", color=(181, 161, 103)),
    dict(key="DET-NBA",  kind="strip", league="nba",   name="PISTONS",     code="DET", espn="8",    color=(29, 66, 186)),
    dict(key="MIN-NBA",  kind="strip", league="nba",   name="TIMBERWOLVES", code="MIN", espn="16",  color=(35, 97, 146)),
]

# ESPN logo-CDN abbreviations that differ from each league's own codes.
NFL_ESPN = {"LA": "lar", "WAS": "wsh", "LV": "lv", "LAC": "lac"}
NHL_ESPN = {"TBL": "tb", "NJD": "nj", "LAK": "la", "SJS": "sj", "UTA": "utah", "WSH": "wsh"}
NBA_ESPN = {"GSW": "gs", "NYK": "ny", "SAS": "sa", "NOP": "no", "UTA": "utah", "WAS": "wsh"}
LOGO_OVERRIDE = {"ncaa-130": os.path.join(HERE, "assets", "cfb-logos", "MICH.png")}


def espn_logo(path):
    return f"https://a.espncdn.com/i/teamlogos/{path}.png"


def game(start, home, opp, opp_logo_key, opp_logo_url, us=None, them=None,
         final=False, tbd=False, tv=None, reg=True, opp_rank=None, conf=False, ot=False):
    return dict(dt=start, home=home, opp=opp, logo_key=opp_logo_key, logo_url=opp_logo_url,
                us=us, them=them, final=final, tbd=tbd, tv=tv, reg=reg,
                opp_rank=opp_rank, conf=conf, ot=ot)


def wl(games, ties=False):
    fin = [g for g in games if g["final"] and g["reg"] and g["us"] is not None]
    w = sum(g["us"] > g["them"] for g in fin)
    l = sum(g["us"] < g["them"] for g in fin)
    t = sum(g["us"] == g["them"] for g in fin)
    return f"{w}-{l}-{t}" if (ties and t) else f"{w}-{l}"


def ordinal(n):
    n = int(n)
    suf = "TH" if 10 <= n % 100 <= 20 else {1: "ST", 2: "ND", 3: "RD"}.get(n % 10, "TH")
    return f"{n}{suf}"


def tidy_standing(text):
    """'2nd in Central Division' -> '2ND CENTRAL'; '1st in Big Ten' -> '1ST BIG TEN'."""
    if not text:
        return None
    t = str(text).replace(" in ", " ").replace(" Division", "").replace(" Conference", "")
    t = t.upper().replace("NULL", "").strip()
    return t if " " in t else None      # ESPN gives "1st in null" for college hockey; skip that


def get_json(url, **params):
    r = requests.get(url, params=params or None, headers=UA, timeout=45)
    r.raise_for_status()
    return r.json()


def football_season(today):
    return today.year if today.month >= 3 else today.year - 1


# ------------------------------------------------------------------- NFL
_nfl_rows = None


def fetch_nfl(t, today):
    global _nfl_rows
    if _nfl_rows is None:
        r = requests.get("https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv",
                         headers=UA, timeout=60)
        r.raise_for_status()
        _nfl_rows = list(csv.DictReader(io.StringIO(r.text)))
    season, code, games = str(football_season(today)), t["code"], []
    for g in _nfl_rows:
        if g.get("season") != season or code not in (g.get("home_team"), g.get("away_team")):
            continue
        home = g["home_team"] == code
        opp = g["away_team"] if home else g["home_team"]
        gt = (g.get("gametime") or "").strip()
        hh, mm = (int(x) for x in gt.split(":")[:2]) if gt else (13, 0)
        start = dt.datetime.strptime(g["gameday"], "%Y-%m-%d").replace(hour=hh, minute=mm, tzinfo=ET)
        hs, as_ = g.get("home_score", ""), g.get("away_score", "")
        final = hs not in ("", "NA") and as_ not in ("", "NA")
        us = them = None
        if final:
            us, them = (int(float(hs)), int(float(as_))) if home else (int(float(as_)), int(float(hs)))
        games.append(game(start, home, opp, f"nfl-{opp}", espn_logo(f"nfl/500/{NFL_ESPN.get(opp, opp.lower())}"),
                          us, them, final, tbd=not gt, tv=(g.get("network") or None),
                          reg=g.get("game_type") == "REG", ot=g.get("overtime") == "1"))
    return dict(record=wl(games, ties=True), rank=None,
                logo=("nfl-" + code, espn_logo(f"nfl/500/{code.lower()}")), games=games)


# ------------------------------------------------------------ College FB
_cfbd_cache = {}


def cfbd(path, **params):
    if not CFBD_KEY:
        raise RuntimeError("CFBD_API_KEY is not set")
    k = (path, tuple(sorted(params.items())))
    if k not in _cfbd_cache:
        r = requests.get("https://api.collegefootballdata.com" + path, params=params, timeout=60,
                         headers={"Authorization": f"Bearer {CFBD_KEY}", "Accept": "application/json"})
        if r.status_code == 401:
            raise RuntimeError("CFBD rejected the key (401)")
        if r.status_code == 429:
            raise RuntimeError("CFBD monthly limit reached (429)")
        r.raise_for_status()
        _cfbd_cache[k] = r.json() or []
    return _cfbd_cache[k]


def _g(d, *names, default=None):
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


_ranks = None


def ap_ranks(season):
    """Most recent AP Top 25, whichever seasonType CFBD files it under."""
    global _ranks
    if _ranks is not None:
        return _ranks
    entries = []
    for st in (None, "preseason", "regular", "postseason"):
        try:
            entries += cfbd("/rankings", year=season, **({"seasonType": st} if st else {}))
        except Exception as e:
            print(f"  ! rankings {st or 'all'}: {e}", file=sys.stderr)
        if any("AP" in str(_g(p, "poll", default="")) for w in entries for p in _g(w, "polls", default=[]) or []):
            break
    order = {"preseason": 0, "regular": 1, "postseason": 2}
    best, out = None, {}
    for w in entries:
        key = (order.get(str(_g(w, "seasonType", "season_type", default="regular")).lower(), 1),
               _g(w, "week", default=0) or 0)
        for p in _g(w, "polls", default=[]) or []:
            if "AP" in str(_g(p, "poll", default="")) and (best is None or key >= best):
                best = key
                out = {_g(r, "school", "team"): _g(r, "rank") for r in _g(p, "ranks", default=[]) or []}
    _ranks = out
    print(f"  AP poll: {len(out)} ranked")
    return out


CFB_CACHE = os.path.join(HERE, "assets", "cache", "cfbd.json")
CFB_CACHE_HOURS = 3          # hourly runs x 3 calls would blow the free 1,000/month; this keeps it ~750
_cfb_bundle = None


def cfb_bundle(season):
    """Games/TV/AP poll for our college teams, cached on disk so the hourly runs only
    call CollegeFootballData every few hours. A stale cache is still used if CFBD fails."""
    global _cfb_bundle
    if _cfb_bundle is not None:
        return _cfb_bundle
    cached = None
    try:
        with open(CFB_CACHE) as fh:
            cached = json.load(fh)
    except Exception:
        pass
    now = dt.datetime.now(dt.timezone.utc)
    if cached and cached.get("season") == season:
        age = now - dt.datetime.fromisoformat(cached["fetched"])
        if age < dt.timedelta(hours=CFB_CACHE_HOURS):
            print(f"  CFBD cache: {int(age.total_seconds() // 60)} min old, reusing")
            _cfb_bundle = cached
            return cached
    try:
        names = {t["code"] for t in TEAMS if t["league"] == "cfb"}
        games = [g for g in cfbd("/games", year=season, seasonType="both")
                 if _g(g, "homeTeam", "home_team") in names or _g(g, "awayTeam", "away_team") in names]
        ids = {_g(g, "id") for g in games}
        try:
            media = [m for m in cfbd("/games/media", year=season, seasonType="both")
                     if _g(m, "id", "gameId", "game_id") in ids]
        except Exception as e:
            print(f"  ! media: {e}", file=sys.stderr)
            media = []
        bundle = dict(season=season, fetched=now.isoformat(), games=games, media=media, ranks=ap_ranks(season))
        os.makedirs(os.path.dirname(CFB_CACHE), exist_ok=True)
        with open(CFB_CACHE, "w") as fh:
            json.dump(bundle, fh)
        print(f"  CFBD: fetched {len(games)} games, cache saved")
    except Exception as e:
        if not cached:
            raise
        print(f"  ! CFBD fetch failed ({e}); using older cache", file=sys.stderr)
        bundle = cached
    _cfb_bundle = bundle
    return bundle


def fetch_cfb(t, today):
    season = football_season(today)
    b = cfb_bundle(season)
    allg, ranks, media = b["games"], b.get("ranks") or {}, b.get("media") or []
    tv = {}
    for m in media:
        gid, outlet = _g(m, "id", "gameId", "game_id"), _g(m, "outlet")
        if gid and outlet and gid not in tv:
            tv[gid] = str(outlet).upper()
    name, games = t["code"], []
    for g in allg:
        ht, at = _g(g, "homeTeam", "home_team"), _g(g, "awayTeam", "away_team")
        if name not in (ht, at):
            continue
        home = ht == name
        opp = at if home else ht
        oid = _g(g, "awayId", "away_id") if home else _g(g, "homeId", "home_id")
        raw = _g(g, "startDate", "start_date")
        if not raw:
            continue
        start = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(ET)
        tbd = bool(_g(g, "startTimeTbd", "start_time_tbd", default=False)) or (start.hour == 0 and start.minute == 0)
        hp, ap = _g(g, "homePoints", "home_points"), _g(g, "awayPoints", "away_points")
        final = bool(_g(g, "completed", default=False)) and hp is not None and ap is not None
        us, them = ((hp, ap) if home else (ap, hp)) if final else (None, None)
        games.append(game(start, home, str(opp).upper(), f"ncaa-{oid}", espn_logo(f"ncaa/500/{oid}") if oid else None,
                          us, them, final, tbd=tbd, tv=tv.get(_g(g, "id")), opp_rank=ranks.get(opp),
                          conf=bool(_g(g, "conferenceGame", "conference_game", default=False))))
    rec = wl(games)
    conf = wl([g for g in games if g["conf"]])
    return dict(record=f"{rec} ({conf})", rank=ranks.get(name),
                logo=(f"ncaa-{t['espn']}", espn_logo(f"ncaa/500/{t['espn']}")), games=games)


# ------------------------------------------------------------------- NHL
_nhl_standings = None


def fetch_nhl(t, today):
    global _nhl_standings
    code, games = t["code"], []
    d = get_json(f"https://api-web.nhle.com/v1/club-schedule-season/{code}/now")
    for g in d.get("games", []):
        if g.get("gameType") not in (2, 3):              # regular season + playoffs
            continue
        home = g["homeTeam"]["abbrev"] == code
        me, op = (g["homeTeam"], g["awayTeam"]) if home else (g["awayTeam"], g["homeTeam"])
        start = dt.datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00")).astimezone(ET)
        final = g.get("gameState") in ("OFF", "FINAL")
        nat = [b.get("network") for b in g.get("tvBroadcasts", []) if b.get("market") == "N"]
        oa = op["abbrev"]
        games.append(game(start, home, oa, f"nhl-{oa}", espn_logo(f"nhl/500/{NHL_ESPN.get(oa, oa.lower())}"),
                          me.get("score") if final else None, op.get("score") if final else None, final,
                          tv=nat[0] if nat else None, reg=g.get("gameType") == 2,
                          ot=(g.get("gameOutcome") or {}).get("lastPeriodType") in ("OT", "SO")))
    record, standing = "", None
    try:
        if _nhl_standings is None:
            _nhl_standings = get_json("https://api-web.nhle.com/v1/standings/now").get("standings", [])
        for s in _nhl_standings:
            if (s.get("teamAbbrev") or {}).get("default") == code:
                record = f"{s.get('wins', 0)}-{s.get('losses', 0)}-{s.get('otLosses', 0)}"
                div = (s.get("divisionName") or "").upper()
                if s.get("divisionSequence") and div:
                    standing = f"{ordinal(s['divisionSequence'])} {div}"
    except Exception as e:
        print(f"  ! NHL standings: {e}", file=sys.stderr)
    return dict(record=record, rank=None, standing=standing,
                logo=(f"nhl-{code}", espn_logo(f"nhl/500/{code.lower()}")), games=games)


# ------------------------------------------------------------------- NBA
_nba = None


def fetch_nba(t, today):
    global _nba
    if _nba is None:
        _nba = get_json("https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json")
    code, games = t["code"], []
    for day in _nba["leagueSchedule"]["gameDates"]:
        for g in day["games"]:
            gid = str(g.get("gameId", ""))
            if not gid.startswith(("002", "004")):       # regular season + playoffs
                continue
            ht, at = g["homeTeam"], g["awayTeam"]
            if code not in (ht.get("teamTricode"), at.get("teamTricode")):
                continue
            home = ht["teamTricode"] == code
            me, op = (ht, at) if home else (at, ht)
            start = dt.datetime.fromisoformat(g["gameDateTimeUTC"].replace("Z", "+00:00")).astimezone(ET)
            final = g.get("gameStatus") == 3
            nat = [b.get("broadcasterDisplay") for b in
                   (g.get("broadcasters") or {}).get("nationalBroadcasters", []) or []]
            oa = op.get("teamTricode", "?")
            games.append(game(start, home, oa, f"nba-{oa}", espn_logo(f"nba/500/{NBA_ESPN.get(oa, oa.lower())}"),
                              me.get("score") if final else None, op.get("score") if final else None,
                              final, tv=nat[0] if nat else None, reg=gid.startswith("002")))
    return dict(record=wl(games), rank=None, logo=(f"nba-{code}", espn_logo(f"nba/500/{code.lower()}")), games=games)


# ---------------------------------------------- College hockey / hoops (ESPN)
def _score(c):
    s = c.get("score")
    if isinstance(s, dict):
        s = s.get("value", s.get("displayValue"))
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def fetch_nba_any(t, today):
    """ESPN first (cdn.nba.com returns 403 to GitHub's runners); NBA's own feed as a fallback.
    seasontype=2 asks ESPN for the regular season even while preseason is on."""
    try:
        info = fetch_espn_college(t, today, "basketball/nba", pro="nba", seasontype=2)
        if info["games"]:
            return info
        raise RuntimeError("ESPN returned no NBA games")
    except Exception as e:
        print(f"  ! NBA via ESPN: {e}; trying cdn.nba.com", file=sys.stderr)
        return fetch_nba(t, today)


def fetch_espn_college(t, today, sport, pro=None, **params):
    """ESPN team schedule. pro="nba" files logos under nba-<ABBR> (ESPN reuses the same
    numeric ids for pro teams and colleges: Pistons 8 = Arkansas 8) and takes the record
    from regular-season games instead of ESPN's summary, which counts preseason."""
    d = get_json(f"https://site.api.espn.com/apis/site/v2/sports/{sport}/teams/{t['espn']}/schedule", **params)
    games, rank = [], None
    for ev in d.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        cs = comp.get("competitors", [])
        me = next((c for c in cs if str(c.get("team", {}).get("id")) == t["espn"]), None)
        op = next((c for c in cs if c is not me), None)
        if not me or not op:
            continue
        start = dt.datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone(ET)
        st = ((comp.get("status") or ev.get("status") or {}).get("type") or {})
        final = bool(st.get("completed"))
        ot_ = op.get("team", {})
        logo = (ot_.get("logos") or [{}])[0].get("href") or ot_.get("logo")
        bc = comp.get("broadcasts") or []
        tv = (bc[0].get("media") or {}).get("shortName") if bc else None
        r = (me.get("curatedRank") or {}).get("current")
        if r and r <= 25:
            rank = r
        okey = f"{pro}-{ot_.get('abbreviation', '?')}" if pro else f"ncaa-{ot_.get('id')}"
        games.append(game(start, me.get("homeAway") == "home", ot_.get("abbreviation", "?"),
                          okey, logo, _score(me) if final else None,
                          _score(op) if final else None, final,
                          tbd=comp.get("timeValid") is False, tv=tv))
        games[-1]["raw"] = ev.get("date")
    if pro:
        own = (f"{pro}-{t['code']}", espn_logo(f"{pro}/500/{t['code'].lower()}"))
        return dict(record=wl(games), rank=None, logo=own, games=games,
                    standing=tidy_standing((d.get("team") or {}).get("standingSummary")))
    record = (d.get("team") or {}).get("recordSummary") or wl(games)
    return dict(record=record, rank=rank, logo=(f"ncaa-{t['espn']}", espn_logo(f"ncaa/500/{t['espn']}")), games=games,
                standing=tidy_standing((d.get("team") or {}).get("standingSummary")))


AHL_KEY = "50c2cd9b5e18e390"          # public key the AHL's own site uses for its feed
AHL_FEED = "https://lscluster.hockeytech.com/feed/"
AHL_LOGO = "https://assets.leaguestat.com/ahl/logos/{}.png"   # fallback; the feed gives team_logo_url


def _ahl(view, **params):
    d = get_json(AHL_FEED, feed="modulekit", view=view, key=AHL_KEY, client_code="ahl",
                 fmt="json", lang="en", **params)
    kit = d.get("SiteKit") or d
    for v in kit.values():                 # payload sits under a view-named key
        if isinstance(v, list):
            return v
    return []


def fetch_ahl(t, today):
    seasons = _ahl("seasons")
    regs = [x for x in seasons if str(x.get("career")) == "1" and str(x.get("playoff")) == "0"]
    cur = [x for x in regs if str(x.get("start_date", "")) <= today.isoformat() <= str(x.get("end_date", "9999"))]
    season = (cur or sorted(regs, key=lambda x: int(x.get("season_id", 0)))[-1:] or [None])[0]
    if not season:
        raise RuntimeError("no AHL regular season found")
    sid = season["season_id"]
    teams = _ahl("teamsbyseason", season_id=sid)
    me = next((x for x in teams if str(x.get("code", "")).upper() == t["code"]
               or "grand rapids" in str(x.get("name", "")).lower()), None)
    if not me:
        raise RuntimeError(f"team {t['code']} not in AHL season {sid}")
    tid = str(me.get("id"))
    sched = _ahl("schedule", season_id=sid, team_id=tid)
    codes = {str(x.get("id")): str(x.get("code") or x.get("team_code") or "?").upper() for x in teams}
    logos = {str(x.get("id")): x.get("team_logo_url") or AHL_LOGO.format(x.get("id")) for x in teams}
    games = []
    for g in sched:
        hid, vid = str(g.get("home_team")), str(g.get("visiting_team"))
        if tid not in (hid, vid):
            continue
        home = hid == tid
        oid = vid if home else hid
        iso = g.get("GameDateISO8601") or g.get("date_time_played")
        try:
            start = dt.datetime.fromisoformat(str(iso)).astimezone(ET)
        except Exception:
            start = dt.datetime.combine(dt.date.fromisoformat(g["date_played"]), dt.time(19)).replace(tzinfo=ET)
        status = str(g.get("game_status", ""))
        final = str(g.get("final", "")) == "1" or status.lower().startswith("final")
        hg, vg = g.get("home_goal_count"), g.get("visiting_goal_count")
        us = them = None
        if final:
            us, them = (int(hg), int(vg)) if home else (int(vg), int(hg))
        opp = codes.get(oid) or str(g.get("visiting_team_code" if home else "home_team_code", "?")).upper()
        games.append(game(start, home, opp, f"ahl-{oid}", logos.get(oid, AHL_LOGO.format(oid)), us, them, final,
                          ot=str(g.get("overtime")) == "1" or str(g.get("shootout")) == "1"))
    w = sum(1 for g in games if g["final"] and g["us"] > g["them"])
    l = sum(1 for g in games if g["final"] and g["us"] < g["them"] and not g["ot"])
    otl = sum(1 for g in games if g["final"] and g["us"] < g["them"] and g["ot"])
    standing = None
    try:
        r = requests.get(AHL_FEED.replace("/feed/", "/feed/index.php"), headers=UA, timeout=45, params=dict(
            feed="statviewfeed", view="teams", groupTeamsBy="division", context="overall", site_id=0,
            season=sid, special="false", key=AHL_KEY, client_code="ahl", league_id=4, lang="en"))
        r.raise_for_status()
        txt = r.text.strip()
        if txt.startswith("(") and txt.endswith(")"):
            txt = txt[1:-1]
        blob = json.loads(txt)
        for grp in (blob if isinstance(blob, list) else [blob]):
            for sec in grp.get("sections", []):
                rows_ = [x.get("row", x) for x in sec.get("data", [])]
                for i, row in enumerate(rows_):
                    if str(row.get("team_code", "")).upper() == t["code"] or "grand rapids" in str(row.get("name", "")).lower():
                        hdr = ((sec.get("headers") or {}).get("team_code") or {}).get("properties") or {}
                        title = str(sec.get("title") or hdr.get("title") or "").replace(" Division", "").upper()
                        place = row.get("rank") or i + 1
                        standing = f"{ordinal(place)} {title}".strip()
    except Exception as e:
        print(f"  ! AHL standings: {e}", file=sys.stderr)
    return dict(record=f"{w}-{l}-{otl}", rank=None, standing=standing,
                logo=(f"ahl-{tid}", logos.get(tid, AHL_LOGO.format(tid))), games=games)


FETCH = {
    "nfl": fetch_nfl, "cfb": fetch_cfb, "nhl": fetch_nhl, "ahl": fetch_ahl, "nba": lambda t, d: fetch_nba_any(t, d),
    "ncaah": lambda t, d: fetch_espn_college(t, d, "hockey/mens-college-hockey"),
    "ncaab": lambda t, d: fetch_espn_college(t, d, "basketball/mens-college-basketball"),
    "ncaaw": lambda t, d: fetch_espn_college(t, d, "basketball/womens-college-basketball"),
}


# ------------------------------------------------------------- mock data
def mock_data(today):
    ws = today - dt.timedelta(days=today.weekday())

    def at(day, h, m=0):
        return dt.datetime.combine(ws + dt.timedelta(days=day), dt.time(h, m)).replace(tzinfo=ET)

    IDS = {"MINNESOTA": "135", "MICHIGAN": "130", "IOWA": "2294", "PENN STATE": "213", "TOLEDO": "2649",
           "BALL STATE": "2050"}

    def G(start, home, opp, us=None, them=None, tv=None, rank=None, tbd=False):
        key = f"ncaa-{IDS[opp]}" if opp in IDS else f"x-{opp}"
        return game(start, home, opp, key, None, us, them, us is not None, tbd=tbd, tv=tv, opp_rank=rank)

    def L(code):
        return ({"MICH": "ncaa-130", "MINN": "ncaa-135", "WMU": "ncaa-2711"}.get(code, f"x-{code}"), None)

    return {
        "DET-NFL":  dict(record="4-1", rank=None, logo=L("DET"), games=[
            G(at(-1, 13), True, "GB", 27, 20), G(at(6, 13), False, "KC", tv="CBS")]),
        "MIN-NFL":  dict(record="3-2", rank=None, logo=L("MIN"), games=[
            G(at(-1, 13), False, "CHI", 17, 24), G(at(6, 16, 25), True, "PHI", tv="FOX")]),
        "MICH-CFB": dict(record="3-2 (0-2)", rank=None, logo=L("MICH"), games=[
            G(at(-2, 15, 30), False, "MINNESOTA", 14, 20), G(at(12, 12), True, "PENN STATE", tv="FOX", rank=14)]),
        "MINN-CFB": dict(record="4-1 (2-0)", rank=None, logo=L("MINN"), games=[
            G(at(-2, 15, 30), True, "MICHIGAN", 20, 14), G(at(5, 15, 30), False, "IOWA", tv="BTN", rank=18)]),
        "WMU-CFB":  dict(record="3-2 (1-0)", rank=None, logo=L("WMU"), games=[
            G(at(-2, 15, 30), True, "BALL STATE", 31, 17), G(at(5, 15, 30), False, "TOLEDO", tv="ESPN+")]),
        "DET-NHL":  dict(record="1-0-0", rank=None, standing="2ND ATLANTIC", logo=L("DET"), games=[
            G(at(1, 19), True, "MTL", 4, 2), G(at(3, 19), False, "TOR"), G(at(5, 19), True, "BOS"),
            G(at(6, 17), False, "NYR")]),
        "GR-AHL":   dict(record="12-6-2", rank=None, standing="1ST CENTRAL", logo=L("GR"), games=[
            G(at(1, 19), True, "TEX", 3, 2), G(at(4, 19), False, "CHI"), G(at(5, 19), True, "MIL")]),
        "DET-NBA":  dict(record="0-0", rank=None, standing="1ST CENTRAL", logo=L("DET"), games=[
            G(at(2, 19), True, "CHI"), G(at(4, 19, 30), False, "NYK")]),
        "MICH-HKY": dict(record="2-0-0", rank=4, standing="3RD BIG TEN", logo=L("MICH"), games=[
            G(at(4, 19), True, "BC"), G(at(5, 19), True, "BC")]),
        "MINN-HKY": dict(record="1-1-0", rank=9, logo=L("MINN"), games=[
            G(at(4, 20), False, "UND"), G(at(5, 19), False, "UND")]),
        "WMU-HKY":  dict(record="2-0-0", rank=2, standing="1ST NCHC", logo=L("WMU"), games=[
            G(at(4, 19), True, "NMU", ), G(at(5, 18), True, "NMU")]),
    }


# --------------------------------------------------------------- drawing
# Everything is laid out in 1290x2796 "design" units but drawn RS times larger, so the
# phone has extra pixels to work with (the home screen's copy of the wallpaper was soft).
RS = float(os.environ.get("LOOKAHEAD_SCALE", "1"))   # 2x made iOS zoom the wallpaper; keep 1


def font(n, s):
    f = ImageFont.truetype(os.path.join(FONTS, n), max(1, round(s * RS)))
    f.lsize = s                      # size in design units, for fit_font()
    return f


def _sc(xy):
    """Scale design-unit coordinates (flat list or list of points) to pixels."""
    if xy and isinstance(xy[0], (tuple, list)):
        return [(px * RS, py * RS) for px, py in xy]
    return [v * RS for v in xy]


class SDraw:
    """ImageDraw that takes design units and draws at RS x resolution."""
    def __init__(self, im):
        self._d = ImageDraw.Draw(im)

    def rounded_rectangle(self, xy, radius=0, fill=None, outline=None, width=1):
        self._d.rounded_rectangle(_sc(xy), radius=radius * RS, fill=fill, outline=outline,
                                  width=max(1, round(width * RS)))

    def line(self, xy, fill=None, width=1):
        self._d.line(_sc(xy), fill=fill, width=max(1, round(width * RS)))

    def ellipse(self, xy, fill=None, outline=None, width=1):
        self._d.ellipse(_sc(xy), fill=fill, outline=outline, width=max(1, round(width * RS)))

    def text(self, xy, text, font=None, fill=None):
        self._d.text((xy[0] * RS, xy[1] * RS), text, font=font, fill=fill)

    def textbbox(self, xy, text, font=None):
        b = self._d.textbbox((xy[0] * RS, xy[1] * RS), text, font=font)
        return tuple(v / RS for v in b)


BIG, MONO, MONOR = "BigShoulders-Bold.ttf", "GeistMono-Bold.ttf", "GeistMono-Regular.ttf"


def tsize(d, s, f):
    b = d.textbbox((0, 0), s, font=f)
    return b[2] - b[0], b


def text_at(d, x, y, s, f, fill, anchor="l"):
    w, b = tsize(d, s, f)
    if anchor == "r":
        x -= w
    elif anchor == "c":
        x -= w // 2
    d.text((x - b[0], y), s, font=f, fill=fill)
    return w


def get_logo(key, url):
    if not key:
        return None
    path = LOGO_OVERRIDE.get(key) or os.path.join(LOGODIR, f"{key}.png")
    if key.startswith("ncaa-") and not os.path.exists(path):
        cached = os.path.join(HERE, "assets", "cfb-logos", key[5:] + ".png")   # from the Michigan wallpaper
        if os.path.exists(cached):
            path = cached
    if not os.path.exists(path) and url:
        os.makedirs(LOGODIR, exist_ok=True)
        try:
            r = requests.get(url, headers=UA, timeout=30)
            r.raise_for_status()
            with open(path, "wb") as fh:
                fh.write(r.content)
        except Exception as e:
            print(f"  ! logo {key}: {e}", file=sys.stderr)
            return None
    try:
        return Image.open(path).convert("RGBA") if os.path.exists(path) else None
    except Exception:
        return None


def fit(im, box):
    bb = im.getbbox()
    if bb:
        im = im.crop(bb)
    s = min(box / im.width, box / im.height)
    return im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))), Image.LANCZOS)


def mean_rgb(im):
    sm = im.resize((24, 24)).load()
    tot, n = [0, 0, 0], 0
    for y in range(24):
        for x in range(24):
            r, g, b, a = sm[x, y]
            if a > 80:
                tot[0] += r; tot[1] += g; tot[2] += b; n += 1
    return tuple(v / n for v in tot) if n else (255, 255, 255)


def paste_logo(layer, im, cx, cy, box, bg=PANEL):
    """Centered logo; dark marks (Vikings purple, Penn State navy) get a soft light halo."""
    lg = fit(im, box * RS)
    x, y = int(cx * RS - lg.width / 2), int(cy * RS - lg.height / 2)
    r, g, b = mean_rgb(lg)
    if math.dist((r, g, b), bg) < 95:
        pad = int(12 * RS)
        halo = Image.new("RGBA", (lg.width + pad * 2, lg.height + pad * 2), (0, 0, 0, 0))
        shape = Image.new("RGBA", lg.size, (235, 240, 250, 0))
        shape.putalpha(lg.getchannel("A"))
        halo.alpha_composite(shape, (pad, pad))
        halo = halo.filter(ImageFilter.GaussianBlur(8 * RS))
        layer.alpha_composite(halo, (x - pad, y - pad))
        layer.alpha_composite(halo, (x - pad, y - pad))
    layer.alpha_composite(lg, (x, y))


def badge(d, cx, cy, size, label, color=(62, 62, 68)):
    r = size // 2
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color + (255,), outline=(255, 255, 255, 70), width=2)
    f = font(MONO, max(12, int(size * (0.34 if len(label) <= 3 else 0.26))))
    w, b = tsize(d, label, f)
    d.text((cx - w / 2 - b[0], cy - (b[3] - b[1]) / 2 - b[1]), label, font=f, fill=WHITE + (255,))


def logo_or_badge(layer, d, key, url, label, cx, cy, box, color=(62, 62, 68)):
    im = get_logo(key, url)
    if im:
        paste_logo(layer, im, cx, cy, box)
    else:
        badge(d, cx, cy, int(box * 0.9), label[:4], color)


# ------------------------------------------------------------ background
def team_wash(layer, box, color, radius=24):
    """Row background in the team's colour, fading in across the row. Bright colours
    (Michigan maize) are toned down so they don't overpower the text."""
    x0, y0, x1, y1 = [int(v * RS) for v in box]
    w, h = x1 - x0, y1 - y0
    lum = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
    amax = 0.42 * min(1.0, 120 / max(lum, 1))
    a = Image.linear_gradient("L").rotate(90, expand=True).resize((w, h)).point(lambda v: int((255 - v) * amax))   # strongest at the logo, fading right
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=int(radius * RS), fill=255)
    wash = Image.new("RGBA", (w, h), color + (0,))
    wash.putalpha(Image.composite(a, Image.new("L", (w, h), 0), m))
    layer.alpha_composite(wash, (x0, y0))


def make_background():
    """Team-neutral night backdrop: deep navy fade, two cool light pools, faint
    stadium-light streaks, pinstripes and grain. Generated, so nothing to license."""
    top, bot = (18, 38, 46), (6, 13, 17)        # deep ice blue to near-black
    grad = Image.linear_gradient("L").resize((W, H))
    img = Image.composite(Image.new("RGB", (W, H), bot), Image.new("RGB", (W, H), top), grad).convert("RGBA")

    def glow(cx, cy, rx, ry, rgb, alpha):
        g = Image.radial_gradient("L").resize((rx * 2, ry * 2))
        # PIL's radial gradient hits 181 at the edge midpoints, so fade to 0 by 178
        # (smoothstep) or the pool leaves a hard line where its box ends.
        g = g.point(lambda v: int(alpha * (lambda u: u * u * (3 - 2 * u))(max(0.0, 1 - v / 178))))
        layer = Image.new("RGBA", (W, H), rgb + (0,))
        mask = Image.new("L", (W, H), 0)
        mask.paste(g, (cx - rx, cy - ry))          # paste handles off-canvas offsets cleanly
        layer.putalpha(mask)
        return layer

    img = Image.alpha_composite(img, glow(W // 2, 250, 1150, 900, (60, 140, 160), 60))

    # stadium-light streaks fanning down from the top-left corner
    rays = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rays)
    random.seed(7)
    for i in range(9):
        ang = math.radians(28 + i * 6.5 + random.uniform(-1.5, 1.5))
        x2, y2 = -200 + math.cos(ang) * 4200, -300 + math.sin(ang) * 4200
        rd.line([(-200, -300), (x2, y2)], fill=(220, 220, 225, random.randint(6, 12)),
                width=random.randint(40, 110))
    img = Image.alpha_composite(img, rays.filter(ImageFilter.GaussianBlur(40)))

    # fine diagonal pinstripes
    pin = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pin)
    for k in range(-H, W, 16):
        pd.line([(k, 0), (k + H, H)], fill=(255, 255, 255, 7), width=1)
    img = Image.alpha_composite(img, pin)

    # vignette
    vig = Image.radial_gradient("L").resize((int(W * 1.6), int(H * 1.25)))
    vig = vig.crop(((vig.width - W) // 2, (vig.height - H) // 2,
                    (vig.width - W) // 2 + W, (vig.height - H) // 2 + H))
    vig = vig.point(lambda v: int(max(0, v - 120) * 1.3))
    img = Image.alpha_composite(img, Image.merge("RGBA", (*[Image.new("L", (W, H), 0)] * 3, vig)))

    # grain
    # (no film grain: it made every render a ~3.3 MB PNG; without it ~0.5 MB)
    return img


def backdrop():
    if os.path.exists(BG_IMAGE):
        im = Image.open(BG_IMAGE).convert("RGBA")
        if im.size != (W, H):
            s = max(W / im.width, H / im.height)
            im = im.resize((int(im.width * s) + 1, int(im.height * s) + 1), Image.LANCZOS)
            ox, oy = (im.width - W) // 2, (im.height - H) // 2
            im = im.crop((ox, oy, ox + W, oy + H))
        return im
    return make_background()


# ---------------------------------------------------------------- render
MON = ["", "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
DOW = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def clock(t, short=False):
    h = t.strftime("%-I")
    m = t.strftime("%M")
    ap = t.strftime("%p")
    if short:
        return f"{h}{'' if m == '00' else ':' + m}{ap[0]}"
    return f"{h}:{m} {ap}"


def when(g, today):
    d = g["dt"].date()
    delta = (d - today).days
    day = "TODAY" if delta == 0 else (DOW[d.weekday()] if 0 < delta < 7 else f"{MON[d.month]} {d.day}")
    return f"{day}  {'TBD' if g['tbd'] else clock(g['dt'])}"


def result(g):
    if g["us"] > g["them"]:
        return "W", WINC
    if g["us"] < g["them"]:
        return "L", LOSSC
    return "T", DIM


def opp_label(g):
    rk = f"#{g['opp_rank']} " if g.get("opp_rank") else ""
    return f"{'vs' if g['home'] else '@'} {rk}{g['opp']}"


GRID_BACK = 1      # grid shows this many days back (yesterday's results), then today and ahead

# Short labels for the grid rows; the logo already says which school/team it is.
GRID_SHORT = {"DET-NHL": "WINGS", "MIN-NHL": "WILD", "GR-AHL": "GRIFFINS", "DET-NBA": "PISTONS", "MICH-HKY": "MICH",
              "WMU-HKY": "WMU", "MICH-BB": "MICH", "MICH-WBB": "MICH", "MIN-NBA": "WOLVES"}
SUB_SHORT = {"HOCKEY": "HKY", "HOOPS": "HOOPS"}


def fit_font(d, text, face, size, room, floor=14):
    """Largest font of this face, up to `size`, that fits `text` into `room` pixels."""
    while size > floor and tsize(d, text, font(face, size))[0] > room:
        size -= 1
    return font(face, size)


def grid_window(today):
    """Rolling 7-day window for the nightly grid: yesterday, today, and the next 5 days."""
    gs = today - dt.timedelta(days=GRID_BACK)
    return gs, gs + dt.timedelta(days=6)


# Full-height band: from under the status bar to just above the dock.
HOME_BAND = (175, 2390)


def build(cards, rows, today, mock=False, band=None, card_h=116, row_max=172):
    band_top, band_bot = band or (BAND_TOP, BAND_BOT)
    SW, SH = round(W * RS), round(H * RS)
    layer = Image.new("RGBA", (SW, SH), (0, 0, 0, 0))
    d = SDraw(layer)
    ws = today - dt.timedelta(days=today.weekday())
    we = ws + dt.timedelta(days=6)

    # ---- sizing: football cards are fixed and compact; the nightly grid gets the rest
    HDR, SEC, FOOT = 150, 40, 58
    card_gap = 12
    day_h, row_gap = 0, 16
    avail = band_bot - band_top
    if not cards:
        SEC = 0
    used = HDR + FOOT + (len(cards) * (card_h + card_gap) - card_gap if cards else 0)
    row_h = 0
    if rows:
        room = avail - used - SEC - day_h
        row_h = int(min(row_max, max(92, (room + row_gap) / len(rows) - row_gap)))
    total = used + ((SEC + day_h + len(rows) * (row_h + row_gap) - row_gap) if rows else 0)
    y = band_top + max(0, (avail - total) // 2)

    # ---- header
    if cards:
        title = f"WEEK OF {MON[ws.month]} {ws.day} – " + (f"{we.day}" if we.month == ws.month else f"{MON[we.month]} {we.day}")
    else:
        a, b = grid_window(today)
        title = f"{MON[a.month]} {a.day} – " + (f"{b.day}" if b.month == a.month else f"{MON[b.month]} {b.day}")
    if cards:
        text_at(d, W // 2, y, title, font(BIG, 64), (235, 238, 244, 255), "c")
    else:
        text_at(d, W // 2, y, "THIS WEEK", font(BIG, 64), (236, 246, 248, 255), "c")
        text_at(d, W // 2, y + 76, f"{DOW[today.weekday()]} · {MON[today.month]} {today.day}", font(MONO, 24), ICE + (255,), "c")
    y += HDR

    # ---- football cards (compact)
    f_name, f_rec, f_lbl = font(BIG, 48), font(MONOR, 22), font(MONO, 17)
    f_res, f_when, f_opp, f_rank = font(MONO, 22), font(BIG, 40), font(MONO, 21), font(MONO, 25)
    OL = 34                                            # opponent logo size on the cards
    for t, info in cards:
        x, h = X0, card_h
        d.rounded_rectangle([x, y, X1, y + h], radius=18, fill=(10, 16, 30, 150), outline=(255, 255, 255, 26), width=2)
        d.rounded_rectangle([x, y + 9, x + 8, y + h - 9], radius=4, fill=t["color"] + (255,))
        lk, lu = info["logo"]
        logo_or_badge(layer, d, lk, lu, t["name"][:4], x + 66, y + h // 2, 76, t["color"])

        cy0 = y + (h - 116) // 2                       # content block is 116 tall; centre it
        nx, ny = x + 122, cy0 + 10
        if info.get("rank"):
            nx += text_at(d, nx, ny + 15, f"#{info['rank']}", f_rank, GOLD + (255,)) + 9
        nx += text_at(d, nx, ny, t["name"], f_name, WHITE + (255,)) + 14
        if info.get("record"):
            text_at(d, nx, ny + 18, info["record"], f_rec, DIM + (255,))

        games = sorted(info["games"], key=lambda g: g["dt"])
        last = next((g for g in reversed(games) if g["final"]), None)
        nxt = next((g for g in games if not g["final"] and g["dt"] >= dt.datetime.now(ET) - dt.timedelta(hours=5)), None)
        if mock:
            nxt = next((g for g in games if not g["final"]), None)

        ly = cy0 + 70                                  # second line (text top)
        lc = ly + 13                                   # its vertical centre, for logos
        lx = x + 122
        if last:
            lx += text_at(d, lx, ly + 3, "LAST", f_lbl, DIM + (200,)) + 12
            r, col = result(last)
            lx += text_at(d, lx, ly, f"{r} {last['us']}-{last['them']}", f_res, col + (255,)) + 12
            lx += text_at(d, lx, ly + 1, "vs" if last["home"] else "@", f_opp, DIM + (255,)) + 8
            logo_or_badge(layer, d, last["logo_key"], last["logo_url"], last["opp"], lx + OL // 2, lc, OL)
            text_at(d, lx + OL + 8, ly + 1, last["opp"], f_opp, (215, 222, 232, 235))

        rx = X1 - 24
        # Show the next game normally if it's this week, or if the team already played this
        # week (e.g. Sunday after a Saturday game). "BYE WEEK" only when there's no game this week.
        played_this_week = any(g["final"] and ws <= g["dt"].date() <= we for g in games)
        if nxt and (ws <= nxt["dt"].date() <= we or played_this_week):
            is_today = nxt["dt"].date() == today
            text_at(d, rx, cy0 + 10, when(nxt, today), f_when, (GOLD if is_today else WHITE) + (255,), "r")
            ox = rx
            if nxt.get("tv"):
                ox -= text_at(d, ox, ly + 1, nxt["tv"], f_opp, GOLD + (230,), "r") + 14
            rk = f"#{nxt['opp_rank']} " if nxt.get("opp_rank") else ""
            ox -= text_at(d, ox, ly + 1, rk + nxt["opp"], f_opp, WHITE + (240,), "r") + 8
            logo_or_badge(layer, d, nxt["logo_key"], nxt["logo_url"], nxt["opp"], ox - OL // 2, lc, OL)
            text_at(d, ox - OL - 8, ly + 1, "vs" if nxt["home"] else "@", f_opp, DIM + (255,), "r")
        elif nxt:
            text_at(d, rx, cy0 + 10, "BYE WEEK", f_when, (200, 208, 220, 255), "r")
            rk = f"#{nxt['opp_rank']} " if nxt.get("opp_rank") else ""
            ox = rx - text_at(d, rx, ly + 1, rk + nxt["opp"], f_opp, DIM + (255,), "r") - 8
            logo_or_badge(layer, d, nxt["logo_key"], nxt["logo_url"], nxt["opp"], ox - OL // 2, lc, OL)
            text_at(d, ox - OL - 8, ly + 1, f"{MON[nxt['dt'].month]} {nxt['dt'].day}  {'vs' if nxt['home'] else '@'}",
                    f_opp, DIM + (255,), "r")
        else:
            text_at(d, rx, cy0 + 10, "SEASON OVER", f_when, DIM + (255,), "r")
        y += h + card_gap

    # ---- design B: one row per team, a chip for each game (last result + what's next)
    if rows:
        y += SEC - card_gap
        gs, ge = grid_window(today)
        label_w, cg = 340, 12
        cx0 = X0 + label_w
        chip_w = (X1 - 14 - cx0 - 3 * cg) / 4
        SUB = (150, 185, 192)
        for t, info in rows:
            h = row_h
            top, bot = y, y + h
            mid = (top + bot) / 2
            d.rounded_rectangle([X0, top, X1, bot], radius=26, fill=(255, 255, 255, 14))
            lk, lu = info["logo"]
            logo_or_badge(layer, d, lk, lu, t["name"][:4], X0 + 64, mid, 92, t["color"])
            name = GRID_SHORT.get(t["key"], t["name"])
            room = label_w - 140
            rec = " · ".join(v for v in (f"#{info['rank']}" if info.get("rank") else None, info.get("record")) if v)
            std = info.get("standing")
            lines_h = 52 + 12 + 26 + (8 + 22 if std else 0)
            ly = mid - lines_h / 2
            text_at(d, X0 + 126, ly, name, fit_font(d, name, BIG, 52, room), (245, 250, 252, 255))
            text_at(d, X0 + 128, ly + 64, rec, fit_font(d, rec, MONOR, 24, room), SUB + (255,))
            if std:
                text_at(d, X0 + 128, ly + 98, std, fit_font(d, std, MONOR, 20, room), ICE + (230,))

            wk = sorted((g for g in info["games"] if gs <= g["dt"].date() <= ge), key=lambda g: g["dt"])
            done = [g for g in wk if g["final"]]
            show = done[-1:] + [g for g in wk if not g["final"]]
            show = show[:4]
            if not show:
                text_at(d, cx0 + 16, mid - 14, "NO GAMES THIS WEEK", font(MONOR, 24), SUB + (200,))
            for j, g in enumerate(show):
                cx = cx0 + j * (chip_w + cg)
                gd = g["dt"].date()
                is_today = gd == today
                d.rounded_rectangle([cx, top + 14, cx + chip_w, bot - 14], radius=20,
                                    fill=(255, 255, 255, 26 if is_today else 10),
                                    outline=(ICE + (200,)) if is_today else None, width=2)
                lbl = "TODAY" if is_today else f"{DOW[gd.weekday()]} {gd.day}"
                text_at(d, cx + chip_w / 2, top + 30, lbl, font(MONO, 20), (ICE if is_today else SUB) + (255,), "c")
                logo_or_badge(layer, d, g["logo_key"], g["logo_url"], g["opp"], cx + chip_w / 2, mid + 2,
                              min(66, int(h * 0.3)))
                if g["final"]:
                    r, col = result(g)
                    txt, fill = f"{r} {g['us']}-{g['them']}", col
                else:
                    tm = "TBD" if g["tbd"] else clock(g["dt"], short=True)
                    txt, fill = f"{'vs' if g['home'] else '@'} {tm}", (236, 246, 248)
                text_at(d, cx + chip_w / 2, bot - 58, txt, fit_font(d, txt, MONO, 26, chip_w - 16), fill + (255,), "c")
            y += h + row_gap
        y -= row_gap

    # ---- footer
    stamp = f"{DOW[today.weekday()]} {today.month}/{today.day}"   # date only: a minute stamp made every run a new commit
    foot_txt = "LAST RESULT + NEXT GAMES   ·   ALL TIMES ET   ·   " + ("SAMPLE DATA" if mock else f"UPDATED {stamp}")
    text_at(d, W // 2, y + 24, foot_txt, font(MONOR, 20), (255, 255, 255, 120), "c")

    if ZOOM_COMP > 1:
        # iOS zooms Shortcut-set wallpapers (measured ~1.15x, "Perspective Zoom"), which
        # cropped the edges and blurred the text. Hand it a larger canvas with the design
        # 1:1 in the middle: after iOS's zoom, the design fills the screen pixel-for-pixel.
        bw, bh = round(W * ZOOM_COMP * RS), round(H * ZOOM_COMP * RS)
        big = backdrop().resize((bw, bh), Image.LANCZOS)
        big.alpha_composite(layer, ((bw - SW) // 2, (bh - SH) // 2))
        return big.convert("RGB")
    img = backdrop().resize((SW, SH), Image.LANCZOS)
    img.alpha_composite(layer)
    return img.convert("RGB")


def active(info, today):
    """Show a football card only while that team's season is on (within 3 weeks of a game)."""
    return any(abs((g["dt"].date() - today).days) <= 21 for g in info["games"])


def main():
    mock = "--mock" in sys.argv
    today = (dt.date.fromisoformat(os.environ["LOOKAHEAD_DATE"]) if os.environ.get("LOOKAHEAD_DATE")
             else dt.datetime.now(ET).date())
    ws = today - dt.timedelta(days=today.weekday())
    we = ws + dt.timedelta(days=6)
    sample = mock_data(today) if mock else {}

    data = []
    status = []                      # one line per team, saved for troubleshooting
    for t in TEAMS:
        try:
            info = sample[t["key"]] if mock else FETCH[t["league"]](t, today)
        except KeyError:
            continue
        except Exception as e:
            print(f"  ! {t['key']}: {e}", file=sys.stderr)
            status.append(f"{t['key']:9} FAILED  {type(e).__name__}: {str(e)[:160]}")
            continue
        data.append((t, info))
        print(f"  {t['key']:9} {len(info['games']):3} games  {info.get('record', '')}")
        nxt = next((g for g in sorted(info["games"], key=lambda g: g["dt"])
                    if not g["final"] and g["dt"].date() >= today), None)
        nx = (f"  next {nxt['dt']:%a %m/%d %I:%M%p} {'@' if not nxt['home'] else 'vs'} {nxt['opp']}"
              f"{' TBD' if nxt['tbd'] else ''}{' raw=' + nxt['raw'] if nxt.get('raw') else ''}") if nxt else ""
        st = f"  [{info['standing']}]" if info.get("standing") else "  [no standing]"
        status.append(f"{t['key']:9} ok      {len(info['games']):3} games  {info.get('record', '')}{st}{nx}")

    cards = [(t, i) for t, i in data if t["kind"] == "card" and active(i, today)]
    gs, ge = grid_window(today)
    # Keep a team's row while it's in season (a game within ~2 weeks either side), so an
    # off week (e.g. Michigan hockey's bye) shows an empty row instead of vanishing.
    rows = [(t, i) for t, i in data if t["kind"] == "strip"
            and any(gs - dt.timedelta(days=14) <= g["dt"].date() <= ge + dt.timedelta(days=14)
                    for g in i["games"])]
    print(f"football week {ws} – {we}: {len(cards)} cards | grid {gs} – {ge}: {len(rows)} rows")

    os.makedirs(OUTDIR, exist_ok=True)
    out = os.path.join(OUTDIR, "lookahead.png")
    # Full-height layout (status bar to dock). Ty uses it as his home screen; on the
    # Lock Screen the clock overlaps the top of it, which he chose to accept.
    build(cards, rows, today, mock, band=HOME_BAND, card_h=140, row_max=300).save(out)
    if not mock:
        with open(os.path.join(OUTDIR, "lookahead-status.txt"), "w") as fh:
            fh.write(f"date {today}  (feeds as of this render)\n" + "\n".join(status) + "\n")
    print("->", out)


if __name__ == "__main__":
    if "--make-background" in sys.argv:
        os.makedirs(os.path.dirname(BG_IMAGE), exist_ok=True)
        make_background().convert("RGB").save(BG_IMAGE)
        print("->", BG_IMAGE)
    else:
        main()
