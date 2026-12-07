#!/usr/bin/env python3
"""LinkedIn hiring-post mailer.

  python run.py run        # find new posts, email new leads, rebuild the dashboard (what the schedule runs)
  python run.py find       # only search and save leads
  python run.py send       # only email leads already saved
  python run.py preview    # print the next emails without sending anything
  python run.py usage      # free-tier usage and how much is left
  python run.py dashboard  # rebuild data/dashboard.html
  python run.py status     # lead counts by status
  python run.py export     # write data/leads.csv
  python run.py recheck    # throw away unsent leads and re-read their posts with the current rules
"""
import argparse
import csv
import os
import random
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from jobmailer.dashboard import collect, summary_markdown, write_dashboard  # noqa: E402
from jobmailer.extract import (analyse_post, allowlist_active, excluded_company_domain,  # noqa: E402
                               excluded_company_in_text, target_company)
from jobmailer.guard import BudgetExceeded, Guard, on_github_actions  # noqa: E402
from jobmailer.mailer import GmailSender, compose, compose_digest  # noqa: E402
from jobmailer.radar import careers_radar, referral_radar  # noqa: E402
from jobmailer.search import build_queries, find_posts  # noqa: E402
from jobmailer.store import Store  # noqa: E402

DB_PATH = ROOT / "data" / "leads.db"
DASHBOARD = ROOT / "data" / "dashboard.html"
BLOCKLIST = ROOT / "blocklist.txt"
GMAIL_HARD_CAP = 450  # Gmail's own limit is 500/day; never configure close to it
T0 = time.monotonic()


def log(*a):
    print(*a, flush=True)


def minutes_elapsed():
    return (time.monotonic() - T0) / 60


def load_config():
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if cfg["sending"]["daily_limit"] > GMAIL_HARD_CAP:
        sys.exit(f"sending.daily_limit {cfg['sending']['daily_limit']} is above the safe cap of {GMAIL_HARD_CAP}.")
    return cfg


def blocklist():
    if not BLOCKLIST.exists():
        return set()
    return {l.strip().lower() for l in BLOCKLIST.read_text().splitlines()
            if l.strip() and not l.startswith("#")}


def env(name):
    val = os.environ.get(name, "").strip()
    if not val:
        sys.exit(f"Missing {name}. Put it in .env (see .env.example) or your environment.")
    return val


def check_ready_to_send(cfg):
    """Fully automatic sending must never go out with template placeholders or no resume."""
    problems = []
    s = cfg["sender"]
    if s["name"].strip() in ("", "Your Name"):
        problems.append("sender.name is still 'Your Name'")
    if "XXXX" in s.get("phone", ""):
        problems.append("sender.phone is still a placeholder (set it, or make it \"\")")
    if "your-profile" in s.get("linkedin", ""):
        problems.append("sender.linkedin is still a placeholder")
    if "your-username" in s.get("github", ""):
        problems.append("sender.github is still a placeholder (set it, or make it \"\")")
    for k, pitch in cfg["email"]["role_pitch"].items():
        if "<X>" in pitch or "<stack>" in pitch:
            problems.append(f"email.role_pitch.{k} still has <X>/<stack>")
    if not Path(s["resume_path"]).exists():
        problems.append(f"resume not found at {s['resume_path']}")
    if problems:
        sys.exit("Not sending — fix config.yaml first:\n  - " + "\n  - ".join(problems))


# ------------------------------------------------------------------ commands
def save_leads(leads, store, run):
    me = os.environ.get("GMAIL_ADDRESS", "").lower()
    blocked = blocklist()
    for lead in leads:
        if lead["email"] == me or lead["email"] in blocked or lead["company_key"] in blocked:
            continue
        if store.add_lead(lead):
            run["new_leads"] += 1
            log(f"  + {lead['email']:<40} {lead['role_title']} · {lead['city']}")


def cmd_find(cfg, store, guard, run):
    log("Searching for hiring posts...")
    for post in find_posts(cfg, guard, store.seen_post, log):
        run["posts_checked"] += 1
        outcome, city, n_emails, leads = analyse_post(post, cfg)
        store.add_post(post, city, outcome, n_emails)
        save_leads(leads, store, run)
    run["search_calls"] = guard.run_calls
    log(f"Checked {run['posts_checked']} new posts with {guard.run_calls} search calls; "
        f"saved {run['new_leads']} new leads.")
    per_run = min(len(build_queries(cfg)) * cfg["search"]["pages_per_query"],
                  cfg["budgets"]["per_run"]["max_search_calls"])
    left = cfg["budgets"]["serper"]["stop_at"] - guard.serper_used()
    if 0 < left < 10 * per_run:
        guard.warn(f"Serper: {left} credits left before the guard stops searching (about {left // per_run} runs). "
                   "Top up at serper.dev or lower pages_per_query.")


def next_batch(cfg, store, mark_skips=True):
    snd = cfg["sending"]
    room = max(0, snd["daily_limit"] - store.sent_today())
    batch, used_companies = [], set()
    for lead in store.pending_leads(snd["max_lead_age_days"]):
        if len(batch) >= room:
            break
        ck = lead["company_key"]
        # Second safety net for the exclude_companies list: checked again right before sending,
        # so leads queued before a company was added to the list are never emailed either.
        post = store.post_info(lead["post_url"])
        company = excluded_company_domain(lead["email"], cfg) or excluded_company_in_text(
            " ".join([post.get("title") or "", post.get("excerpt") or "", lead["post_url"]]), cfg)
        if company:
            if mark_skips:
                store.mark(lead["email"], "skipped", f"excluded company: {company}")
            continue
        # Allowlist safety net: nobody outside filters.target_companies is ever emailed,
        # even a lead that was queued before the allowlist existed.
        if allowlist_active(cfg) and not target_company(lead["email"], cfg):
            if mark_skips:
                store.mark(lead["email"], "skipped", "not a target company")
            continue
        if store.company_contacted_recently(ck, snd["company_cooldown_days"]):
            if mark_skips:
                store.mark(lead["email"], "skipped", "company contacted recently")
            continue
        if ck in used_companies:  # same company twice in one run: the cooldown will skip it later
            continue
        used_companies.add(ck)
        batch.append(lead)
    return batch, room


def cmd_send(cfg, store, guard, run):
    check_ready_to_send(cfg)
    address, password = env("GMAIL_ADDRESS"), env("GMAIL_APP_PASSWORD")
    batch, room = next_batch(cfg, store)
    if not batch:
        log(f"Nothing to send (room left today: {room}).")
        return
    snd = cfg["sending"]
    max_minutes = cfg["budgets"]["per_run"]["max_run_minutes"]
    log(f"Sending {len(batch)} emails (daily limit {snd['daily_limit']})...")
    with GmailSender(address, password) as gmail:
        for i, lead in enumerate(batch):
            if minutes_elapsed() > max_minutes - 1.5:
                guard.warn(f"Run reached the {max_minutes}-minute cap; {len(batch) - i} emails wait for the next run.")
                break
            try:
                gmail.send(compose(lead, cfg, address))
                store.mark(lead["email"], "sent")
                run["sent"] += 1
                log(f"  sent -> {lead['email']}")
            except Exception as e:  # one bad address shouldn't stop the run
                store.mark(lead["email"], "failed", str(e)[:200])
                run["failed"] += 1
                log(f"  FAILED -> {lead['email']}: {e}")
                if "5.4.5" in str(e) or "quota" in str(e).lower():
                    guard.warn("Gmail says the daily sending quota is used up; stopped sending.")
                    break
            if i < len(batch) - 1:
                time.sleep(random.uniform(snd["min_delay_seconds"], snd["max_delay_seconds"]))


def cmd_radar(cfg, store, guard, run):
    """Careers-site openings + referral posts at the target companies, emailed to you as one digest."""
    log("Opportunity radar: careers sites...")
    run["radar_jobs"] = careers_radar(cfg, store, guard, log)
    log("Opportunity radar: referral posts...")
    run["radar_referrals"], leads = referral_radar(cfg, store, guard, store.seen_post, log)
    save_leads(leads, store, run)
    run["search_calls"] = guard.run_calls
    items = store.radar_unnotified()
    log(f"Radar: {run['radar_jobs']} new openings, {run['radar_referrals']} new referral posts, "
        f"{len(items)} to send in your digest.")
    if not items or not cfg.get("radar", {}).get("digest_email", True):
        return
    address = os.environ.get("GMAIL_ADDRESS", "").strip()
    password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    if not (address and password):
        log("No Gmail credentials; the digest will go out on the next run that has them.")
        return
    try:
        with GmailSender(address, password) as gmail:
            gmail.send(compose_digest(items, address, cfg["sender"]["name"]))
        store.radar_mark_notified([i["key"] for i in items])
        log(f"Digest with {len(items)} items emailed to {address}.")
    except Exception as e:
        guard.warn(f"Radar digest email failed: {str(e)[:150]}. It will be retried next run.")


def cmd_preview(cfg, store, guard, run):
    batch, room = next_batch(cfg, store, mark_skips=False)
    if not batch:
        log(f"No pending leads (room left today: {room}).")
        return
    for lead in batch[:5]:
        msg = compose(lead, cfg, os.environ.get("GMAIL_ADDRESS", "you@gmail.com"))
        log("=" * 70)
        log(f"To: {msg['To']}\nSubject: {msg['Subject']}\n")
        log(msg.get_body(("plain",)).get_content())
    log(f"=== {len(batch)} would be sent now (showing up to 5) ===")


def cmd_usage(cfg, store, guard, run):
    calls_per_run = len(build_queries(cfg)) * cfg["search"]["pages_per_query"]
    log(f"{'':24}{'used':>8}{'stops at':>10}{'free':>8}  period")
    for k, u in guard.usage().items():
        log(f"{k:<24}{u['used']:>8}{u['stop_at']:>10}{u['limit']:>8}  {u['period']}")
    log(f"\nA full search run uses at most {calls_per_run} search calls "
        f"(capped at {cfg['budgets']['per_run']['max_search_calls']}).")


def cmd_dashboard(cfg, store, guard, run):
    write_dashboard(DASHBOARD, collect(store, guard, cfg))
    log(f"Dashboard written to {DASHBOARD}")


def cmd_status(cfg, store, guard, run):
    s = store.stats()
    log("Leads by status: " + (", ".join(f"{k}={v}" for k, v in s.items()) or "none yet"))
    log(f"Sent today: {store.sent_today()} / {cfg['sending']['daily_limit']}")


def cmd_recheck(cfg, store, guard, run):
    n = store.requeue_unsent_leads()
    store.add_event("info", f"Re-check: {n} unsent leads removed; their posts will be read again.")
    log(f"Removed {n} unsent leads. Their posts will be read again (with the current rules) on the next search.")


def cmd_export(cfg, store, guard, run):
    out = ROOT / "data" / "leads.csv"
    rows = store.all_leads()
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(rows[0].keys() if rows else ["email"])
        for r in rows:
            w.writerow(list(r))
    log(f"Wrote {len(rows)} leads to {out}")


def radar_markdown(store, limit=30):
    rows = store.q("SELECT * FROM radar_items ORDER BY found_at DESC LIMIT ?", (limit,))
    if not rows:
        return ""
    out = ["", "### Opportunity radar (latest)", "", "| Kind | Company | Role / post | City | Link |", "|---|---|---|---|---|"]
    for r in rows:
        kind = "Opening" if r["kind"] == "job" else "Referral post"
        title = (r["title"] or "").replace("|", "/")
        out.append(f"| {kind} | {r['company']} | {title} | {r['city']} | [open]({r['url']}) |")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ main
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["run", "find", "send", "radar", "preview", "usage", "dashboard", "status",
                                      "export", "recheck"])
    args = p.parse_args()
    cfg = load_config()
    DB_PATH.parent.mkdir(exist_ok=True)
    store = Store(DB_PATH)
    guard = Guard(cfg, store)
    if store.needs_recheck:
        n = store.requeue_unsent_leads()
        guard.warn(f"Updated to the comment-safe version: {n} unsent leads from the old version were removed "
                   "and their posts will be re-read, so no commenter gets emailed.")
    run = {"posts_checked": 0, "new_leads": 0, "sent": 0, "failed": 0, "search_calls": 0}

    if args.command not in ("run", "find", "send", "radar"):
        globals()[f"cmd_{args.command}"](cfg, store, guard, run)
        return

    where = "github" if on_github_actions() else "local"
    run_id = store.start_run(where, args.command)
    outcome = "ok"
    try:
        guard.check_github_minutes()
        if args.command in ("run", "find"):
            cmd_find(cfg, store, guard, run)
        if args.command in ("run", "radar"):
            try:
                cmd_radar(cfg, store, guard, run)
            except BudgetExceeded:
                raise
            except Exception as e:  # the radar must never stop the normal sending
                guard.warn(f"Radar failed: {str(e)[:150]}")
        if args.command in ("run", "send"):
            cmd_send(cfg, store, guard, run)
        if guard.warnings:
            outcome = "ok, with warnings"
    except BudgetExceeded as e:
        guard.warn(str(e))
        outcome = "skipped: free-tier guard"
        log(str(e))
    except SystemExit as e:
        outcome = f"stopped: {str(e).splitlines()[0]}"
        raise
    except Exception as e:
        outcome = f"error: {e}"[:200]
        store.add_event("error", outcome)
        raise
    finally:
        billed = 0.0
        if where == "github":  # GitHub bills each job rounded up to the minute, plus start-up time
            billed = int(minutes_elapsed()) + 1 + cfg["budgets"]["github_actions"]["overhead_minutes_per_run"]
        run["search_calls"] = guard.run_calls
        radar_counts = {k: run.pop(k) for k in ("radar_jobs", "radar_referrals") if k in run}
        store.finish_run(run_id, billed_minutes=billed, outcome=outcome, **run)
        run.update(radar_counts)
        write_dashboard(DASHBOARD, collect(store, guard, cfg))
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(summary_markdown(collect(store, guard, cfg), {**run, "warnings": guard.warnings}))
                f.write(radar_markdown(store))
        for w in guard.warnings:
            log(f"WARNING: {w}")
        log(f"Dashboard: {DASHBOARD}")


if __name__ == "__main__":
    main()
