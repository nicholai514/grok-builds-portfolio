#!/usr/bin/env python3
"""Distro Bot state & bookkeeping CLI (DISTRO_TOOLS_V1 recreation).

Standard library only. All data lives next to this script (or in $DISTRO_HOME):
  state.json        settings / setup state
  metrics.jsonl     normalized ad performance rows
  playbook.jsonl    learnings
  proposals.jsonl   proposed changes + approvals
  leads.jsonl       outbound leads (one JSON object per lead)
  sites/NAME.json   saved site scans
  reports/          HTML reports
"""
import argparse
import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import tempfile
import urllib.request
import uuid
from html.parser import HTMLParser

HOME = os.path.abspath(os.environ.get("DISTRO_HOME") or os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(HOME, "state.json")
METRICS = os.path.join(HOME, "metrics.jsonl")
PLAYBOOK = os.path.join(HOME, "playbook.jsonl")
PROPOSALS = os.path.join(HOME, "proposals.jsonl")
LEADS = os.path.join(HOME, "leads.jsonl")
SITES = os.path.join(HOME, "sites")
REPORTS = os.path.join(HOME, "reports")

MAX_BUDGET_STEP = 0.20
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

DEFAULT_STATE = {
    "version": "DISTRO_TOOLS_V1",
    "setup": "step 1",
    "product": None,
    "site": None,
    "audience": None,
    "goal": None,
    "conversion": None,
    "keywords": [],
    "competitors": [],
    "ad_platforms": [],
    "monthly_cap": None,
    "currency": "USD",
    "autopilot": False,
    "media": [],
    "creative_cap": 2,
    "send_cap": 20,
    "teammates": {},
    "routines_on": [],
}
LIST_KEYS = {"keywords", "competitors", "ad_platforms", "media", "routines_on"}
INT_KEYS = {"creative_cap", "send_cap"}
FLOAT_KEYS = {"monthly_cap"}
BOOL_KEYS = {"autopilot"}
LEAD_STATUSES = ["new", "contacted", "replied", "won", "lost"]
LEARN_KINDS = ["hook", "angle", "offer", "format", "audience", "channel", "flop"]


# ---------------------------------------------------------------- helpers
def die(msg, code=1):
    print(json.dumps({"ok": False, "error": msg}), file=sys.stderr)
    sys.exit(code)


def out(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def today():
    return dt.date.today()


def atomic_write(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def read_jsonl(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                print(f"warning: skipping bad line {n} in {os.path.basename(path)}", file=sys.stderr)
    return rows


def append_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def write_jsonl(path, rows):
    atomic_write(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def load_state():
    if not os.path.exists(STATE):
        die("state.json missing; run `distro.py init` first")
    with open(STATE, encoding="utf-8") as f:
        st = json.load(f)
    for k, v in DEFAULT_STATE.items():
        st.setdefault(k, json.loads(json.dumps(v)))
    return st


def save_state(st):
    st["updated"] = now_iso()
    atomic_write(STATE, json.dumps(st, indent=2, ensure_ascii=False) + "\n")


def split_list(vals):
    items = []
    for v in vals:
        items += [x.strip() for x in v.split(",") if x.strip()]
    return items


def parse_bool(s):
    s = s.strip().lower()
    if s in ("on", "true", "yes", "1", "y"):
        return True
    if s in ("off", "false", "no", "0", "n"):
        return False
    die(f"expected on/off, got {s!r}")


def num(v):
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("$", "").replace("€", "").replace("£", "").replace("%", "")
    if s in ("", "-", "--", "—", "n/a", "N/A", "null", "None"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_date(s):
    """Accept YYYY-MM-DD, YYYY/MM/DD, MM/DD/YYYY, ISO datetimes, 'today', '+Nd'."""
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    if s.lower() == "today":
        return today()
    if s.lower() == "tomorrow":
        return today() + dt.timedelta(days=1)
    m = re.fullmatch(r"\+(\d+)d?", s)
    if m:
        return today() + dt.timedelta(days=int(m.group(1)))
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d.%m.%Y", "%b %d, %Y", "%B %d, %Y", "%Y%m%d"):
        try:
            return dt.datetime.strptime(s[:len(s)], fmt).date()
        except ValueError:
            pass
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return dt.date.fromisoformat(m.group(1))
    return None


def daily_cap(st):
    mc = st.get("monthly_cap")
    return round(mc / 30.0, 2) if mc else None


# ---------------------------------------------------------------- init/status/set
def cmd_init(a):
    os.makedirs(HOME, exist_ok=True)
    os.makedirs(SITES, exist_ok=True)
    os.makedirs(REPORTS, exist_ok=True)
    created = []
    if not os.path.exists(STATE):
        st = json.loads(json.dumps(DEFAULT_STATE))
        st["created"] = now_iso()
        save_state(st)
        created.append("state.json")
    else:
        st = load_state()  # fills any missing default keys
        save_state(st)
    for p in (METRICS, PLAYBOOK, PROPOSALS, LEADS):
        if not os.path.exists(p):
            open(p, "a").close()
            created.append(os.path.basename(p))
    out({"ok": True, "home": HOME, "created": created})


def status_dict(st):
    props = read_jsonl(PROPOSALS)
    leads = read_jsonl(LEADS)
    return {
        "setup": st["setup"],
        "product": st["product"],
        "site": st["site"],
        "audience": st["audience"],
        "goal": st["goal"],
        "conversion": st["conversion"],
        "keywords": st["keywords"],
        "competitors": st["competitors"],
        "ad_platforms": st["ad_platforms"],
        "monthly_cap": st["monthly_cap"],
        "currency": st["currency"],
        "daily_cap": daily_cap(st),
        "max_budget_step": f"{int(MAX_BUDGET_STEP * 100)}%",
        "autopilot": "on" if st["autopilot"] else "off",
        "media": st["media"],
        "creative_cap": st["creative_cap"],
        "send_cap": st["send_cap"],
        "teammates": st["teammates"],
        "routines_on": st["routines_on"],
        "pending_approvals": sum(1 for p in props if p.get("status") == "pending"),
        "leads": len(leads),
    }


def cmd_status(a):
    out(status_dict(load_state()))


def cmd_set(a):
    st = load_state()
    key = a.key.strip().lower().replace("-", "_")
    vals = a.value
    if key in ("daily_cap", "max_budget_step"):
        die(f"{key} is derived (daily_cap = monthly_cap/30, max_budget_step = 20%); set monthly_cap instead")
    if key == "routine":
        if len(vals) < 2:
            die('usage: set routine "<name>" on|off')
        name, flag = " ".join(vals[:-1]).strip(), parse_bool(vals[-1])
        r = st["routines_on"]
        if flag and name not in r:
            r.append(name)
        if not flag:
            st["routines_on"] = [x for x in r if x != name]
        save_state(st)
        out({"ok": True, "routines_on": st["routines_on"]})
        return
    if key == "teammate":
        if len(vals) < 2:
            die("usage: set teammate <role> <name-or-id>  (use 'none' to remove)")
        role, who = vals[0], " ".join(vals[1:]).strip()
        if who.lower() in ("none", "null", "-", "remove", "off"):
            st["teammates"].pop(role, None)
        else:
            st["teammates"][role] = who
        save_state(st)
        out({"ok": True, "teammates": st["teammates"]})
        return
    if key not in DEFAULT_STATE or key in ("version",):
        die(f"unknown key {key!r}; valid: " + ", ".join(k for k in DEFAULT_STATE if k != "version")
            + ", routine, teammate")
    if not vals:
        die("missing value")
    raw = " ".join(vals).strip()
    clear = raw.lower() in ("none", "null", "unset", "clear")
    if key in LIST_KEYS:
        v = [] if clear else split_list(vals)
    elif key in INT_KEYS:
        try:
            v = int(num(raw))
        except Exception:
            die(f"{key} must be an integer")
        if v < 0:
            die(f"{key} must be >= 0")
    elif key in FLOAT_KEYS:
        if clear:
            v = None
        else:
            v = num(raw)
            if v <= 0:
                die(f"{key} must be a positive number (or 'none' to clear)")
    elif key in BOOL_KEYS:
        v = parse_bool(raw)
    elif key == "currency":
        v = raw.upper()
    elif key == "teammates":
        die("use: set teammate <role> <name-or-id>")
    else:
        v = None if clear else raw
    st[key] = v
    save_state(st)
    out({"ok": True, key: v, **({"daily_cap": daily_cap(st)} if key == "monthly_cap" else {})})


# ---------------------------------------------------------------- site
class PageParser(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta = {}
        self.h1, self.h2 = [], []
        self.text = []
        self._skip = 0
        self._in_title = False
        self._hstack = None
        self._hbuf = []

    def handle_starttag(self, tag, attrs):
        ad = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            name = (ad.get("name") or ad.get("property") or "").lower()
            if name and "content" in ad:
                self.meta.setdefault(name, ad["content"].strip())
            return
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip += 1
        if tag in ("h1", "h2"):
            self._hstack, self._hbuf = tag, []
        if tag in ("br", "p", "div", "li", "section", "h1", "h2", "h3", "tr"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag in ("h1", "h2") and self._hstack == tag:
            t = re.sub(r"\s+", " ", "".join(self._hbuf)).strip()
            if t:
                (self.h1 if tag == "h1" else self.h2).append(t)
            self._hstack = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        if self._hstack:
            self._hbuf.append(data)
        self.text.append(data)


PIXELS = {
    "meta": [r"\bfbq\s*\(", r"connect\.facebook\.net/[^\"']*fbevents", r"facebook\s*pixel", r"facebook\.com/tr\?"],
    "google": [r"\bgtag\s*\(", r"\bAW-\d{6,}", r"googleadservices\.com", r"googletagmanager\.com/gtag/js\?id=AW-",
               r"googlesyndication\.com", r"doubleclick\.net"],
    "x": [r"\btwq\s*\(", r"static\.ads-twitter\.com", r"analytics\.twitter\.com"],
    "linkedin": [r"_linkedin_partner_id", r"snap\.licdn\.com", r"px\.ads\.linkedin\.com", r"lintrk\s*\("],
    "tiktok": [r"\bttq\.(load|page|track)", r"analytics\.tiktok\.com"],
    "reddit": [r"\brdt\s*\(", r"redditstatic\.com/ads", r"alb\.reddit\.com"],
}


def detect_pixels(raw):
    found, evidence = [], {}
    for plat, pats in PIXELS.items():
        flags = re.I if plat != "google" else 0
        ms = [(p, re.search(p, raw, flags)) for p in pats]
        hits = [m.group(0)[:80] for p, m in ms if m]
        if plat == "google" and [p for p, m in ms if m] == [r"\bgtag\s*\("]:
            # gtag alone may be GA4 analytics only; still report, flagged
            evidence[plat] = ["gtag (may be analytics-only; no AW- id)"]
            found.append(plat)
            continue
        if hits:
            found.append(plat)
            evidence[plat] = hits
    return found, evidence


def fetch(url, timeout=20):
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(5_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
        return r.geturl(), r.status, body.decode(charset, errors="replace")


def analyze_html(raw, url=None, final_url=None, status=None):
    p = PageParser()
    try:
        p.feed(raw)
    except Exception:
        pass
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.text))
    lines = [l.strip() for l in text.split("\n") if len(l.strip()) > 2]
    seen, uniq = set(), []
    for l in lines:
        if l not in seen:
            seen.add(l)
            uniq.append(l)
    visible = " ".join(uniq)
    pixels, evidence = detect_pixels(raw)
    return {
        "url": url,
        "final_url": final_url,
        "http_status": status,
        "fetched": now_iso(),
        "title": re.sub(r"\s+", " ", html.unescape(p.title)).strip(),
        "description": p.meta.get("description") or p.meta.get("og:description"),
        "og_title": p.meta.get("og:title"),
        "h1": p.h1[:20],
        "h2": p.h2[:40],
        "summary": visible[:1200],
        "word_count": len(visible.split()),
        "ad_platforms": pixels,
        "pixel_evidence": evidence,
    }


def cmd_site(a):
    if a.file:
        with open(a.file, encoding="utf-8", errors="replace") as f:
            raw = f.read()
        res = analyze_html(raw, url=a.url, final_url=a.url, status=None)
    else:
        try:
            final, status, raw = fetch(a.url, a.timeout)
        except Exception as e:
            die(f"fetch failed for {a.url}: {e}")
        res = analyze_html(raw, url=a.url, final_url=final, status=status)
    if a.save:
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", a.save)
        path = os.path.join(SITES, name + ".json")
        atomic_write(path, json.dumps(res, indent=2, ensure_ascii=False) + "\n")
        res["saved"] = path
        if os.path.exists(STATE):
            st = load_state()
            merged = list(st["ad_platforms"])
            for p_ in res["ad_platforms"]:
                if p_ not in merged:
                    merged.append(p_)
            st["ad_platforms"] = merged
            if not st.get("site") and name == "home":
                st["site"] = res["final_url"] or a.url
            save_state(st)
            res["state_ad_platforms"] = merged
    out(res)


# ---------------------------------------------------------------- metrics
ALIASES = {
    "date": ["date", "day", "reporting starts", "reporting_starts", "start date", "date_start", "week", "month", "time"],
    "campaign": ["campaign", "campaign name", "campaign_name"],
    "ad": ["ad", "ad name", "ad_name", "creative name", "ad group", "ad group name", "adgroup", "ad set name", "ad_set_name"],
    "spend": ["spend", "amount spent", "amount_spent", "cost", "amount spent (usd)", "spend (usd)", "cost (usd)", "spent"],
    "impressions": ["impressions", "impr.", "impr", "imps"],
    "clicks": ["clicks", "link clicks", "link_clicks", "clicks (all)", "inline_link_clicks"],
    "results": ["results", "conversions", "conv.", "purchases", "leads", "signups", "sign ups", "actions", "installs"],
    "creative": ["creative", "hook", "hook text", "primary text", "body", "headline", "ad text", "creative text", "copy", "text"],
    "audience": ["audience", "targeting", "ad set", "adset", "segment"],
    "landing": ["landing", "landing page", "final url", "url", "link", "website url", "destination"],
    "platform": ["platform", "channel", "network", "source"],
}


def _norm_key(k):
    return re.sub(r"\s+", " ", str(k).strip().lower().replace("_", " "))


def normalize_row(row, platform):
    keyed = {_norm_key(k): v for k, v in row.items() if k is not None}
    def pick(field):
        for alias in ALIASES[field]:
            a_ = _norm_key(alias)
            if a_ in keyed and str(keyed[a_]).strip() != "":
                return keyed[a_]
        # prefix match, e.g. "amount spent (cad)"
        for alias in ALIASES[field]:
            a_ = _norm_key(alias)
            for k, v in keyed.items():
                if k.startswith(a_ + " ") or k.startswith(a_ + "("):
                    if str(v).strip() != "":
                        return v
        return None
    d = parse_date(pick("date"))
    r = {
        "date": d.isoformat() if d else None,
        "platform": (platform or pick("platform") or "unknown").strip().lower(),
        "campaign": (str(pick("campaign") or "").strip() or None),
        "ad": (str(pick("ad") or "").strip() or None),
        "spend": round(num(pick("spend")), 4),
        "impressions": int(num(pick("impressions"))),
        "clicks": int(num(pick("clicks"))),
        "results": num(pick("results")),
        "creative": (str(pick("creative") or "").strip() or None),
        "audience": (str(pick("audience") or "").strip() or None),
        "landing": (str(pick("landing") or "").strip() or None),
    }
    if r["results"] == int(r["results"]):
        r["results"] = int(r["results"])
    key = json.dumps([r[k] for k in ("date", "platform", "campaign", "ad", "spend", "impressions", "clicks", "results")])
    r["row_id"] = hashlib.sha1(key.encode()).hexdigest()[:12]
    return r


def cmd_ingest(a):
    path = a.file
    if not os.path.exists(path):
        die(f"no such file: {path}")
    if path.lower().endswith((".json", ".jsonl")):
        with open(path, encoding="utf-8-sig") as f:
            txt = f.read().strip()
        if path.lower().endswith(".jsonl"):
            raw = [json.loads(l) for l in txt.splitlines() if l.strip()]
        else:
            data = json.loads(txt) if txt else []
            if isinstance(data, dict):
                data = data.get("data") or data.get("rows") or data.get("results") or [data]
            raw = data
    else:
        with open(path, encoding="utf-8-sig", newline="") as f:
            sample = f.read(4096)
            f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            raw = list(csv.DictReader(f, dialect=dialect))
    existing = {r.get("row_id") for r in read_jsonl(METRICS)}
    new, dup, skipped = [], 0, 0
    for row in raw:
        if not isinstance(row, dict):
            skipped += 1
            continue
        n = normalize_row(row, a.platform)
        if not n["date"]:
            skipped += 1
            continue
        if n["row_id"] in existing and not a.allow_dupes:
            dup += 1
            continue
        n["ingested"] = now_iso()
        n["source_file"] = os.path.basename(path)
        existing.add(n["row_id"])
        new.append(n)
    append_jsonl(METRICS, new)
    out({"ok": True, "added": len(new), "duplicates_skipped": dup, "rows_without_date_skipped": skipped,
         "platform": a.platform})


def period_rows(rows, start, end):
    return [r for r in rows if r.get("date") and start <= dt.date.fromisoformat(r["date"]) <= end]


def agg(rows):
    s = sum(r.get("spend", 0) for r in rows)
    res = sum(r.get("results", 0) for r in rows)
    imp = sum(r.get("impressions", 0) for r in rows)
    clk = sum(r.get("clicks", 0) for r in rows)
    return {
        "spend": round(s, 2),
        "results": round(res, 2) if res != int(res) else int(res),
        "cost_per_result": round(s / res, 2) if res else None,
        "impressions": imp,
        "clicks": clk,
        "ctr_pct": round(100 * clk / imp, 2) if imp else None,
        "cpc": round(s / clk, 2) if clk else None,
    }


def pct(cur, prev):
    if cur is None or prev in (None, 0):
        return None
    return round(100.0 * (cur - prev) / prev, 1)


def trend(cur, prev):
    return {k: pct(cur[k], prev[k]) for k in ("spend", "results", "cost_per_result", "ctr_pct")}


def build_report(days, end=None):
    end = end or today()
    start = end - dt.timedelta(days=days - 1)
    pend = start - dt.timedelta(days=1)
    pstart = pend - dt.timedelta(days=days - 1)
    rows = read_jsonl(METRICS)
    cur, prev = period_rows(rows, start, end), period_rows(rows, pstart, pend)
    tc, tp = agg(cur), agg(prev)
    chans = sorted({r["platform"] for r in cur + prev})
    per = {}
    for c in chans:
        a_ = agg([r for r in cur if r["platform"] == c])
        b_ = agg([r for r in prev if r["platform"] == c])
        per[c] = {**a_, "prior": b_, "trend_pct": trend(a_, b_)}
    st = load_state() if os.path.exists(STATE) else DEFAULT_STATE
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": days},
        "prior_period": {"start": pstart.isoformat(), "end": pend.isoformat()},
        "currency": st.get("currency", "USD"),
        "totals": tc,
        "prior_totals": tp,
        "trend_pct": trend(tc, tp),
        "channels": per,
        "rows_in_period": len(cur),
        "monthly_cap": st.get("monthly_cap"),
        "daily_cap": daily_cap(st),
        "avg_daily_spend": round(tc["spend"] / days, 2),
    }


def fmt(v, suffix=""):
    return "—" if v is None else f"{v:,}{suffix}" if isinstance(v, int) else f"{v:,.2f}{suffix}"


def arrow(v, good_up=True):
    if v is None:
        return "—"
    good = (v >= 0) == good_up
    color = "#1a7f37" if good else "#cf222e"
    return f'<span style="color:{color}">{"▲" if v >= 0 else "▼"} {abs(v):.1f}%</span>'


def report_html(rep):
    cur = rep["currency"]
    t, tr = rep["totals"], rep["trend_pct"]
    rows = ""
    for c, d in rep["channels"].items():
        rows += (f"<tr><td>{html.escape(c)}</td><td>{fmt(d['spend'])}</td><td>{arrow(d['trend_pct']['spend'])}</td>"
                 f"<td>{fmt(d['results'])}</td><td>{arrow(d['trend_pct']['results'])}</td>"
                 f"<td>{fmt(d['cost_per_result'])}</td><td>{arrow(d['trend_pct']['cost_per_result'], False)}</td>"
                 f"<td>{fmt(d['ctr_pct'], '%')}</td></tr>")
    try:
        w = winners_data(rep["period"]["days"], 0, 5, "ad")
    except Exception:
        w = {"top": [], "bottom": []}
    def wl(items):
        return "".join(f"<li>{html.escape(str(i['name']))} ({html.escape(i['platform'])}): "
                       f"{fmt(i['cost_per_result'])} {cur}/result, spend {fmt(i['spend'])}</li>" for i in items) or "<li>—</li>"
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Distro report {rep['period']['end']}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:900px;margin:2em auto;color:#222}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:6px 8px;text-align:right}}
td:first-child,th:first-child{{text-align:left}}.k{{display:inline-block;margin:0 2em 1em 0}}.k b{{font-size:1.5em;display:block}}</style>
</head><body><h1>Distro report</h1>
<p>{rep['period']['start']} → {rep['period']['end']} ({rep['period']['days']} days) vs {rep['prior_period']['start']} → {rep['prior_period']['end']}</p>
<div class="k">Spend ({cur})<b>{fmt(t['spend'])}</b>{arrow(tr['spend'])}</div>
<div class="k">Results<b>{fmt(t['results'])}</b>{arrow(tr['results'])}</div>
<div class="k">Cost / result<b>{fmt(t['cost_per_result'])}</b>{arrow(tr['cost_per_result'], False)}</div>
<div class="k">CTR<b>{fmt(t['ctr_pct'], '%')}</b>{arrow(tr['ctr_pct'])}</div>
<h2>By channel</h2><table><tr><th>Channel</th><th>Spend</th><th>Δ</th><th>Results</th><th>Δ</th><th>CPR</th><th>Δ</th><th>CTR</th></tr>{rows}</table>
<h2>Best ads</h2><ul>{wl(w['top'])}</ul><h2>Worst ads</h2><ul>{wl(w['bottom'])}</ul>
<p style="color:#888">Daily cap: {fmt(rep['daily_cap'])} · Avg daily spend: {fmt(rep['avg_daily_spend'])} · Generated {now_iso()}</p>
</body></html>"""


def cmd_report(a):
    end = parse_date(a.end) if a.end else None
    rep = build_report(a.days, end)
    if a.html:
        path = os.path.join(REPORTS, f"report-{(end or today()).strftime('%Y%m%d')}.html")
        atomic_write(path, report_html(rep))
        print(path)
    else:
        out(rep)


def winners_data(days, min_spend, top, by, end=None):
    end = end or today()
    start = end - dt.timedelta(days=days - 1)
    rows = period_rows(read_jsonl(METRICS), start, end)
    groups = {}
    for r in rows:
        name = (r.get("ad") or r.get("campaign") or "(unnamed)") if by == "ad" else (r.get("campaign") or "(unnamed)")
        k = (r["platform"], r.get("campaign") if by == "ad" else None, name)
        g = groups.setdefault(k, {"rows": [], "creative": None})
        g["rows"].append(r)
        g["creative"] = g["creative"] or r.get("creative")
    items, below = [], 0
    for (plat, camp, name), g in groups.items():
        s = agg(g["rows"])
        if s["spend"] < min_spend:
            below += 1
            continue
        items.append({"name": name, "platform": plat, **({"campaign": camp} if by == "ad" else {}),
                      **s, "creative": g["creative"]})
    ranked = sorted(items, key=lambda i: (i["cost_per_result"] is None,
                                          i["cost_per_result"] if i["cost_per_result"] is not None else -i["spend"]))
    # split so small sets still show both ends: top gets ceil(half), bottom the rest (no overlap)
    n = min(top, (len(ranked) + 1) // 2)
    top_l = ranked[:n]
    # bottom = worst n, never overlapping with top (fewer if not enough ranked items)
    bottom = list(reversed(ranked[max(n, len(ranked) - top):]))
    return {"period": {"start": start.isoformat(), "end": end.isoformat(), "days": days}, "by": by,
            "min_spend": min_spend, "ranked_count": len(ranked), "below_min_spend": below,
            "top": top_l, "bottom": bottom}


def cmd_winners(a):
    end = parse_date(a.end) if a.end else None
    out(winners_data(a.days, a.min_spend, a.top, a.by, end))


# ---------------------------------------------------------------- playbook
def cmd_learn(a):
    line = a.pattern.strip()
    if not line:
        die("empty learning")
    rec = {"id": "L-" + uuid.uuid4().hex[:6], "date": today().isoformat(), "kind": a.kind, "pattern": line}
    if a.evidence:
        rec["evidence"] = a.evidence
    append_jsonl(PLAYBOOK, [rec])
    out({"ok": True, **rec})


def cmd_playbook(a):
    rows = read_jsonl(PLAYBOOK)
    if a.kind:
        rows = [r for r in rows if r.get("kind") == a.kind]
    if a.json:
        out(rows)
        return
    if not rows:
        print("(playbook is empty)")
        return
    for r in rows:
        print(f"{r.get('date')}  [{r.get('kind') or '-'}]  {r.get('pattern')}" + (f"  ({r['evidence']})" if r.get("evidence") else ""))


# ---------------------------------------------------------------- proposals
def cmd_propose(a):
    st = load_state()
    auto = a.type in ("creative", "targeting") and bool(st["autopilot"])
    lane = "autopilot" if auto else "ask"
    if a.type in ("creative", "targeting"):
        why = "creative/targeting change with autopilot on" if auto else "autopilot is off"
    else:
        why = f"{a.type} changes always need explicit approval"
    rec = {
        "id": "P-" + dt.datetime.now().strftime("%m%d") + "-" + uuid.uuid4().hex[:4],
        "created": now_iso(),
        "type": a.type,
        "change": a.change,
        "lane": lane,
        "reason": why,
        "status": "auto" if auto else "pending",
    }
    if a.amount is not None:
        rec["amount"] = a.amount
    if a.current is not None:
        rec["current"] = a.current
    append_jsonl(PROPOSALS, [rec])
    out(rec)


def cap_problems(st, amount, current):
    probs = []
    dc = daily_cap(st)
    if amount is not None:
        if amount < 0:
            probs.append("amount must be >= 0")
        if dc is not None and amount > dc + 1e-9:
            probs.append(f"amount {amount:.2f}/day exceeds daily_cap {dc:.2f} (monthly_cap {st['monthly_cap']}/30)")
        if st.get("monthly_cap") and amount * 30 > st["monthly_cap"] + 1e-6:
            if not probs:
                probs.append(f"amount {amount:.2f}/day x30 exceeds monthly_cap {st['monthly_cap']}")
        if current:
            step = (amount - current) / current
            if step > MAX_BUDGET_STEP + 1e-9:
                probs.append(f"increase of {step*100:.1f}% over current {current:.2f}/day exceeds max_budget_step "
                             f"{int(MAX_BUDGET_STEP*100)}% (max {current*(1+MAX_BUDGET_STEP):.2f}/day)")
    return probs


def cmd_approve(a):
    st = load_state()
    props = read_jsonl(PROPOSALS)
    idx = next((i for i, p in enumerate(props) if p.get("id") == a.id), None)
    if idx is None:
        die(f"no proposal {a.id}")
    p = props[idx]
    if p.get("status") == "approved":
        die(f"{a.id} already approved at {p.get('approved_at')}")
    words = (a.words or "").strip()
    if not words:
        die("--words with the user's exact approval words is required")
    amount = a.amount if a.amount is not None else p.get("amount")
    current = a.current if a.current is not None else p.get("current")
    if p["type"] == "spend" and not st.get("monthly_cap"):
        die("refused: spend change but monthly_cap is not set (set monthly_cap first)")
    probs = cap_problems(st, amount, current) if p["type"] in ("spend", "launch") or amount is not None else []
    if probs:
        die("refused: " + "; ".join(probs))
    p.update({"status": "approved", "approved_at": now_iso(), "approval_words": words})
    if amount is not None:
        p["amount"] = amount
    if current is not None:
        p["current"] = current
    props[idx] = p
    write_jsonl(PROPOSALS, props)
    out({"ok": True, **p})


def cmd_proposals(a):
    rows = read_jsonl(PROPOSALS)
    if a.status:
        rows = [r for r in rows if r.get("status") == a.status]
    out(rows)


# ---------------------------------------------------------------- leads
def lead_find(leads, email):
    e = email.strip().lower()
    return next((i for i, l in enumerate(leads) if l.get("email") == e), None)


def cmd_lead(a):
    leads = read_jsonl(LEADS)
    if a.action == "add":
        if not a.email:
            die("lead add needs an email (positional or --email)")
        email = a.email.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            die(f"invalid email {email!r}")
        if lead_find(leads, email) is not None:
            die(f"lead {email} already exists; use `lead update`")
        nf = parse_date(a.next) if a.next else None
        if a.next and not nf:
            die(f"bad --next date {a.next!r}")
        st = a.status or "new"
        lt = parse_date(a.touch) if a.touch else None
        if a.touch and not lt:
            die(f"bad --touch date {a.touch!r}")
        lead = {"email": email, "name": a.name, "company": a.company, "source": a.source, "status": st,
                "last_touch": lt.isoformat() if lt else None,
                "next_followup": nf.isoformat() if nf else None, "notes": a.note, "created": now_iso()}
        leads.append(lead)
        write_jsonl(LEADS, leads)
        out({"ok": True, "lead": lead})
    elif a.action == "update":
        if not a.email:
            die("lead update needs an email")
        i = lead_find(leads, a.email)
        if i is None:
            die(f"no lead {a.email}")
        l = leads[i]
        for f in ("name", "company", "source", "status"):
            v = getattr(a, f)
            if v is not None:
                l[f] = v
        if a.touch:
            d = parse_date(a.touch)
            if not d:
                die(f"bad --touch date {a.touch!r}")
            l["last_touch"] = d.isoformat()
        if a.next:
            if a.next.lower() in ("none", "clear"):
                l["next_followup"] = None
            else:
                d = parse_date(a.next)
                if not d:
                    die(f"bad --next date {a.next!r}")
                l["next_followup"] = d.isoformat()
        if a.note:
            l["notes"] = ((l.get("notes") or "") + ("\n" if l.get("notes") else "") + a.note)
        if l.get("status") in ("won", "lost") and not a.next:
            l["next_followup"] = None
        l["updated"] = now_iso()
        write_jsonl(LEADS, leads)
        out({"ok": True, "lead": l})
    elif a.action == "due":
        t = today().isoformat()
        due = [l for l in leads if l.get("next_followup") and l["next_followup"] <= t
               and l.get("status") not in ("won", "lost")]
        due.sort(key=lambda l: l["next_followup"])
        for l in due:
            l["days_overdue"] = (today() - dt.date.fromisoformat(l["next_followup"])).days
        st = load_state() if os.path.exists(STATE) else DEFAULT_STATE
        out({"today": t, "due_count": len(due), "send_cap": st.get("send_cap"), "due": due})
    elif a.action == "stats":
        counts = {s: 0 for s in LEAD_STATUSES}
        for l in leads:
            counts[l.get("status", "new")] = counts.get(l.get("status", "new"), 0) + 1
        reached = sum(counts[s] for s in ("contacted", "replied", "won", "lost"))
        replied = counts["replied"] + counts["won"]
        out({"total": len(leads), "by_status": counts, "reached": reached, "replied_or_won": replied,
             "reply_rate": round(replied / reached, 3) if reached else None,
             "reply_rate_pct": round(100 * replied / reached, 1) if reached else None,
             "note": "reply_rate = (replied + won) / (contacted + replied + won + lost)"})
    elif a.action == "list":
        rows = [l for l in leads if not a.status or l.get("status") == a.status]
        out(rows)


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(prog="distro.py", description="Distro Bot state & bookkeeping CLI")
    sp = ap.add_subparsers(dest="cmd", required=True)

    sp.add_parser("init", help="create state + data files (idempotent)").set_defaults(fn=cmd_init)
    sp.add_parser("status", help="print state summary as JSON").set_defaults(fn=cmd_status)

    p = sp.add_parser("set", help="set <key> <value...> | set routine NAME on|off | set teammate ROLE WHO")
    p.add_argument("key")
    p.add_argument("value", nargs="*")
    p.set_defaults(fn=cmd_set)

    p = sp.add_parser("site", help="fetch & analyze a page")
    p.add_argument("url")
    p.add_argument("--save", metavar="NAME")
    p.add_argument("--file", help="analyze a local HTML file instead of fetching (url is used as a label)")
    p.add_argument("--timeout", type=int, default=20)
    p.set_defaults(fn=cmd_site)

    p = sp.add_parser("ingest", help="append normalized metrics from CSV/JSON")
    p.add_argument("file")
    p.add_argument("--platform", required=True)
    p.add_argument("--allow-dupes", action="store_true")
    p.set_defaults(fn=cmd_ingest)

    p = sp.add_parser("report", help="totals, per-channel, trend vs prior period")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--end", help="period end date (default today)")
    p.add_argument("--html", action="store_true")
    p.set_defaults(fn=cmd_report)

    p = sp.add_parser("winners", help="rank ads/campaigns by cost per result")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--min-spend", type=float, default=10.0)
    p.add_argument("--top", type=int, default=3)
    p.add_argument("--by", choices=["ad", "campaign"], default="ad")
    p.add_argument("--end")
    p.set_defaults(fn=cmd_winners)

    p = sp.add_parser("learn", help="append a learning to the playbook")
    p.add_argument("pattern")
    p.add_argument("--kind", choices=LEARN_KINDS)
    p.add_argument("--evidence")
    p.set_defaults(fn=cmd_learn)

    p = sp.add_parser("playbook", help="print learnings")
    p.add_argument("--kind", choices=LEARN_KINDS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_playbook)

    p = sp.add_parser("propose", help="record a proposed change and its lane")
    p.add_argument("--change", required=True)
    p.add_argument("--type", required=True, choices=["creative", "targeting", "spend", "launch"])
    p.add_argument("--amount", type=float, help="proposed daily budget (currency/day)")
    p.add_argument("--current", type=float, help="current daily budget, for the 20%% step check")
    p.set_defaults(fn=cmd_propose)

    p = sp.add_parser("approve", help="mark a proposal approved with the user's exact words")
    p.add_argument("id")
    p.add_argument("--words", required=True)
    p.add_argument("--amount", type=float, help="proposed daily budget (currency/day)")
    p.add_argument("--current", type=float, help="current daily budget, for the 20%% step check")
    p.set_defaults(fn=cmd_approve)

    p = sp.add_parser("proposals", help="list proposals")
    p.add_argument("--status", choices=["pending", "approved", "auto"])
    p.set_defaults(fn=cmd_proposals)

    p = sp.add_parser("lead", help="lead add|update|due|stats|list")
    p.add_argument("action", choices=["add", "update", "due", "stats", "list"])
    p.add_argument("email", nargs="?")
    p.add_argument("--email", dest="email_opt")
    p.add_argument("--name")
    p.add_argument("--company")
    p.add_argument("--source")
    p.add_argument("--status", choices=LEAD_STATUSES)
    p.add_argument("--touch", help="last touch date (YYYY-MM-DD, today)")
    p.add_argument("--next", help="next follow-up (YYYY-MM-DD, today, tomorrow, +3d, none)")
    p.add_argument("--note")
    p.set_defaults(fn=cmd_lead)

    a = ap.parse_args(argv)
    if getattr(a, "email_opt", None) and not a.email:
        a.email = a.email_opt
    if hasattr(a, "days") and a.days < 1:
        die("--days must be >= 1")
    a.fn(a)


if __name__ == "__main__":
    main()
