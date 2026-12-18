#!/usr/bin/env python3
"""Telegram alert for new 5-room resale listings near Yishun Greenwalk / Riverwalk.

Reads the latest data/hdb.json from origin/main (refreshed daily by GitHub
Actions at no fixed hour), so it runs hourly and is silent unless there is a match.

  alert_new.py --dry-run   print matches and unseen ones; send and save nothing
  alert_new.py --seed      mark every current match as seen without sending
  alert_new.py             send unseen matches, then mark them as seen

Standard library only. The bot token and chat ID are read from the
sparkletots-scrapper .env, so there is a single copy of them.
"""
import ast, html, json, math, os, re, subprocess, sys, urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENV = Path.home() / "Developer/sparkletots-scrapper/.env"
STATE = Path.home() / "Data/hdb-tracker/alert_state.json"
FLAT_TYPE = "5-Room"
RADIUS_M = 500
ESTATES = {
    "Yishun Greenwalk": re.compile(r"^31[5-8][A-D]? YISHUN AVE(NUE)? 9\b"),
    "Yishun Riverwalk": re.compile(r"^33[3-6][A-D]? YISHUN ST(REET)? 31\b"),
}
# Block coordinates as HDB publishes them; more are learned as blocks appear.
BLOCKS = {
    "315B YISHUN AVE 9": [1.431922, 103.842546], "315C YISHUN AVE 9": [1.432371, 103.843286],
    "316B YISHUN AVE 9": [1.432864, 103.842593], "317C YISHUN AVE 9": [1.433776, 103.842923],
    "318A YISHUN AVE 9": [1.434242, 103.843589], "318C YISHUN AVE 9": [1.433443, 103.843205],
    "334B YISHUN ST 31": [1.432638, 103.845656], "334C YISHUN ST 31": [1.432629, 103.846178],
    "335A YISHUN ST 31": [1.433299, 103.844437], "335B YISHUN ST 31": [1.432842, 103.844229],
    "336A YISHUN ST 31": [1.431322, 103.844734], "336C YISHUN ST 31": [1.431946, 103.844199],
}


def log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M} {msg}", flush=True)


def git(*args):
    return subprocess.run(["/usr/bin/git", "-C", str(REPO), *args], check=True,
                          capture_output=True, text=True, timeout=120).stdout


def estate_of(addr):
    return next((n for n, rx in ESTATES.items() if rx.match(addr)), None)


def metres(a, b):
    return math.hypot((a[0] - b[0]) * 110574, (a[1] - b[1]) * 111287)


def find_matches(data, blocks):
    rows = []
    for item in data:
        p = item.get("properties") or {}
        if p.get("listingType") != "Resale":
            continue
        addr = (p.get("address") or "").upper().strip()
        c = item.get("coordinates")
        try:
            c = [float(x) for x in (ast.literal_eval(c) if isinstance(c, str) else c)]
        except (ValueError, TypeError, SyntaxError):
            c = None
        if c and estate_of(addr):
            blocks[addr.split(" S(")[0]] = c
        rows += [(addr, c, d) for d in p.get("description") or []
                 if d.get("flatType") == FLAT_TYPE and d.get("listingId")]
    if not rows:
        raise RuntimeError("no 5-room resale listings in hdb.json; has the format changed?")
    found = {}
    for addr, c, d in rows:
        est = estate_of(addr)
        dist = min(metres(c, b) for b in blocks.values()) if c else None
        if est or (dist is not None and dist <= RADIUS_M):
            found[str(d["listingId"])] = (addr, est, dist, d)
    return found


def message(lid, addr, est, dist, d):
    where = est or f"about {round(dist, -1):.0f} m from Greenwalk/Riverwalk"
    try:
        price = f"${float(d['price']):,.0f}"
    except (KeyError, ValueError, TypeError):
        price = "price not shown"
    facts = [d.get("floorArea")]
    if d.get("maxRemainingLease"):
        facts.append(f"{d['maxRemainingLease']} years lease left")
    return "\n".join([
        "🏠 <b>New 5-room listing</b>", html.escape(addr), html.escape(where),
        f"<b>{price}</b>", html.escape(" · ".join(f for f in facts if f)),
        f"Listed {str(d.get('creationDate') or '?')[:10]} · HDB listing {lid}",
        f"https://homes.hdb.gov.sg/home/resale/{lid}",
    ])


def telegram(text):
    env = {}
    for line in ENV.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.split(" #")[0].strip().strip("\"'")
    body = json.dumps({"chat_id": env["TELEGRAM_CHAT_ID"], "text": text, "parse_mode": "HTML",
                       "link_preview_options": {"is_disabled": True}}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{env['TELEGRAM_BOT_TOKEN']}/sendMessage",
        body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        if not json.load(r).get("ok"):
            raise RuntimeError("Telegram did not accept the message")


def save(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    os.replace(tmp, STATE)


def main():
    dry, seed = "--dry-run" in sys.argv, "--seed" in sys.argv
    git("fetch", "-q", "--depth", "1", "origin", "main")
    updated = git("log", "-1", "--format=%cd", "--date=format-local:%d %b %H:%M", "FETCH_HEAD").strip()
    data = json.loads(git("show", "FETCH_HEAD:data/hdb.json"))
    if not (STATE.exists() or dry or seed):
        raise RuntimeError("no saved state; run with --seed first")
    state = json.loads(STATE.read_text()) if STATE.exists() else {"seen": {}, "blocks": {}}
    blocks = {**BLOCKS, **state["blocks"]}
    found = find_matches(data, blocks)
    new = {k: v for k, v in found.items() if k not in state["seen"]}
    log(f"data from {updated}: {len(found)} matching, {len(new)} new")
    if dry:
        for k, v in found.items():
            print(("NEW  " if k in new else "seen ") + message(k, *v).replace("\n", " | "))
        return
    state["blocks"] = blocks
    for k, v in new.items():
        if not seed:
            telegram(message(k, *v))
            log(f"sent {k} {v[0]}")
        state["seen"][k] = f"{datetime.now():%Y-%m-%d}"
        save(state)
    save(state)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never print the request URL: it holds the bot token
        log(f"ERROR {type(e).__name__}: {e}")
        sys.exit(1)
