"""In-process scheduler (no cron needed): full cycle at morning/evening IST, scouting every N hours,
mail every M minutes. Survives restarts: the last run times are read back from the runs table."""
import threading
import time
from datetime import datetime, timedelta

from . import config, db
from .agents import AtsScoutAgent, EnrichAgent, MailAgent, Orchestrator, RemoteBoardsAgent, ScoreAgent

_busy = threading.Lock()


def _last(agent):
    r = db.one("SELECT started_at FROM runs WHERE agent=? ORDER BY id DESC LIMIT 1", (agent,))
    return datetime.fromisoformat(r["started_at"]) if r else None


def run_cycle(kind="manual", **kw):
    if not _busy.acquire(blocking=False):
        return {"skipped": "a cycle is already running"}
    try:
        rid = db.log_run(f"cycle:{kind}")
        out = Orchestrator().cycle(**kw)
        db.finish_run(rid, "ok", str(out)[:500], [f"{k}: {v}" for k, v in out.items()])
        return out
    finally:
        _busy.release()


def _last_slot(now, cfg):
    """Most recent scheduled slot (morning/evening) at or before `now`, looking back up to a day."""
    slots = []
    for d in (now.date() - timedelta(days=1), now.date()):
        for label in ("morning", "evening"):
            hh, mm = map(int, cfg["schedule"][label].split(":"))
            slots.append((datetime(d.year, d.month, d.day, hh, mm, tzinfo=now.tzinfo), label))
    past = [s for s in slots if s[0] <= now]
    return max(past) if past else None


def _last_cycle():
    r = db.one("SELECT started_at FROM runs WHERE agent LIKE 'cycle:%' AND agent!='cycle:manual' "
               "ORDER BY id DESC LIMIT 1")
    return datetime.fromisoformat(r["started_at"]) if r else None


def loop(stop: threading.Event):
    """Fires each scheduled cycle once. If the machine was asleep or JobGrab was closed at the
    scheduled time, the missed cycle runs as soon as it is back (catch-up), never twice."""
    while not stop.is_set():
        try:
            _tick()
        except Exception as e:  # a bad tick must never kill the scheduler thread
            print(f"scheduler: {e!r}", flush=True)
        stop.wait(60)


def _tick():
    if True:
        cfg = config.load()
        tz = config.tz(cfg["timezone"])
        now = datetime.now(tz)
        slot = _last_slot(now, cfg)
        last = _last_cycle()
        if slot and (last is None or last.astimezone(tz) < slot[0]):
            late = (now - slot[0]).total_seconds() > 300
            threading.Thread(target=run_cycle, args=(slot[1] + ("-catchup" if late else ""),), daemon=True).start()
            time.sleep(5)  # let the cycle register its run row before the next tick
        # lightweight interim scouting (no browser) + mail
        last_ats = _last("scout:ats")
        if not last_ats or datetime.now(last_ats.tzinfo) - last_ats > timedelta(hours=cfg["schedule"]["scout_every_hours"]):
            threading.Thread(target=lambda: (AtsScoutAgent(cfg).run(), RemoteBoardsAgent(cfg).run(),
                                             EnrichAgent(cfg).run(limit=150, browser="quiet"), ScoreAgent(cfg).run()),
                             daemon=True).start()
        last_mail = _last("mail")
        if not last_mail or datetime.now(last_mail.tzinfo) - last_mail > timedelta(minutes=cfg["schedule"]["mail_every_minutes"]):
            threading.Thread(target=lambda: MailAgent(cfg).run(), daemon=True).start()
