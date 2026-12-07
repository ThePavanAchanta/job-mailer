"""Opportunity radar: two ways into the target companies besides hiring posts with an email.

1. Careers radar  — fresh AI / ML / data-science openings in your cities, read straight from the
   companies' own careers APIs (Greenhouse, Lever, Amazon). Free: uses no Serper credits.
   Applying in the first day or two, before hundreds of applicants, is the point.
2. Referral radar — LinkedIn posts where people at a target company say their team is hiring or
   offer referrals. These rarely include an email, so they are listed for you to DM or comment on
   yourself. If one does include an address at a target company, it becomes a normal lead.

Nothing here emails anyone except you: new items go out as one digest to your own Gmail.
"""
import random
import time
from datetime import datetime, timedelta, timezone

import requests

from .extract import analyse_post, detect_city, excluded_company_in_text, names_other_city, norm, post_outcome
from .search import ProviderExhausted, fetch_post_text, query_word_count, serper_search, GOOGLE_WORD_LIMIT

UA = "Mozilla/5.0 (job-mailer opportunity radar)"
TIMEOUT = 25


# ------------------------------------------------------------------ helpers
def title_matches(title, rcfg):
    n = norm(title)
    if any(f" {norm(w).strip()} " in n for w in rcfg.get("exclude_title_words", [])):
        return False
    return any(f" {norm(k).strip()} " in n for k in rcfg.get("title_keywords", []))


def city_of(location, cfg):
    """One of your cities if the job's location names it, else None."""
    return detect_city(location or "", cfg)


def _from_iso(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def _from_ms(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def _from_amazon(s):
    try:
        return datetime.strptime(s.strip(), "%B %d, %Y").replace(tzinfo=timezone.utc)
    except (AttributeError, ValueError):
        return None


# ------------------------------------------------------------------ careers sources
def greenhouse_jobs(slug):
    r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", headers={"User-Agent": UA},
                     timeout=TIMEOUT)
    r.raise_for_status()
    for j in r.json().get("jobs", []):
        yield {"id": f"gh:{slug}:{j.get('id')}", "title": j.get("title", ""),
               "location": (j.get("location") or {}).get("name", ""),
               "url": j.get("absolute_url", ""),
               "posted": _from_iso(j.get("first_published") or j.get("updated_at") or "")}


def lever_jobs(slug):
    r = requests.get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"},
                     headers={"User-Agent": UA}, timeout=TIMEOUT)
    r.raise_for_status()
    for j in r.json():
        cats = j.get("categories") or {}
        locs = [cats.get("location") or ""] + list(cats.get("allLocations") or [])
        yield {"id": f"lever:{slug}:{j.get('id')}", "title": j.get("text", ""),
               "location": " / ".join(l for l in locs if l), "url": j.get("hostedUrl", ""),
               "posted": _from_ms(j.get("createdAt"))}


def amazon_jobs(_slug, cfg, rcfg):
    """amazon.jobs public JSON search: one call per search word per city, newest first."""
    seen = set()
    for city, loc in cfg["search"]["locations"].items():
        for word in rcfg.get("amazon_queries", ["machine learning"]):
            r = requests.get("https://www.amazon.jobs/en/search.json",
                             params={"base_query": word, "loc_query": f"{loc['query_names'][0]}, India",
                                     "country": "IND", "sort": "recent", "result_limit": 50, "offset": 0},
                             headers={"User-Agent": UA}, timeout=TIMEOUT)
            r.raise_for_status()
            for j in r.json().get("jobs", []):
                jid = j.get("id_icims") or j.get("id")
                if jid in seen:
                    continue
                seen.add(jid)
                path = j.get("job_path", "")
                yield {"id": f"amazon:{jid}", "title": j.get("title", ""),
                       "location": j.get("normalized_location") or j.get("location") or j.get("city", ""),
                       "url": ("https://www.amazon.jobs" + path) if path.startswith("/") else path,
                       "posted": _from_amazon(j.get("posted_date", ""))}
            time.sleep(1)


def careers_radar(cfg, store, guard, log=print):
    """New matching openings at the target companies. Returns how many were added."""
    rcfg = cfg.get("radar", {}).get("careers", {})
    if not rcfg.get("enabled"):
        return 0
    max_age = timedelta(days=rcfg.get("max_job_age_days", 14))
    now = datetime.now(timezone.utc)
    added = 0
    for company, src in (rcfg.get("sources") or {}).items():
        kind, slug = src.get("ats"), src.get("slug", "")
        try:
            if kind == "greenhouse":
                jobs = list(greenhouse_jobs(slug))
            elif kind == "lever":
                jobs = list(lever_jobs(slug))
            elif kind == "amazon":
                jobs = list(amazon_jobs(slug, cfg, rcfg))
            else:
                guard.warn(f"Radar: unknown careers source '{kind}' for {company}.")
                continue
        except (requests.RequestException, ValueError) as e:
            guard.warn(f"Radar: couldn't read {company}'s careers page ({kind}:{slug}): {str(e)[:120]}. "
                       "Check radar.careers.sources in config.yaml.")
            continue
        matched = 0
        for j in jobs:
            if not title_matches(j["title"], rcfg):
                continue
            city = city_of(j["location"], cfg)
            if city is None:
                continue
            if j["posted"] and now - j["posted"] > max_age:
                continue
            matched += 1
            if store.add_radar_item("job", company, j["title"], city, j["url"], j["id"],
                                    j["posted"].date().isoformat() if j["posted"] else None):
                added += 1
        log(f"  careers {company}: {len(jobs)} open roles, {matched} match your roles and cities")
        time.sleep(0.5)
    return added


# ------------------------------------------------------------------ referral radar
def referral_queries(cfg):
    r = cfg.get("radar", {}).get("referrals", {})
    names = r.get("company_names", [])
    n = max(1, int(r.get("companies_per_query", 8)))
    titles = " OR ".join(f'"{t}"' for t in r.get("query_titles", []))
    phrases = " OR ".join(f'"{p}"' for p in r.get("phrases", []))
    out = []
    for i in range(0, len(names), n):
        group = names[i:i + n]
        q = f"site:linkedin.com/posts ({phrases}) ({titles}) (" + " OR ".join(f'"{c}"' for c in group) + ")"
        out.append((group, q))
    return out


def company_named(text, names):
    n = norm(text)
    for c in names:
        if f" {norm(c).strip()} " in n:
            return c
    return None


SEEKER_REFERRAL = ("looking for a referral", "looking for referral", "need a referral", "need referral",
                   "can anyone refer", "can someone refer", "please refer me", "refer me", "seeking referral",
                   "seeking a referral", "requesting referral", "request for referral")


def referral_radar(cfg, store, guard, already_seen, log=print):
    """Returns (referral items added, normal leads found)."""
    r = cfg.get("radar", {}).get("referrals", {})
    if not r.get("enabled"):
        return 0, []
    added, leads = 0, []
    for group, q in referral_queries(cfg):
        if query_word_count(q) > GOOGLE_WORD_LIMIT:
            guard.warn(f"Referral query has {query_word_count(q)} words; Google ignores words past "
                       f"{GOOGLE_WORD_LIMIT}. Lower radar.referrals.companies_per_query.")
        ok, reason = guard.search_allowed()
        if not ok:
            guard.warn(reason + " Referral search stopped for this run.")
            break
        call_id = guard.record_call("serper", q, 1)
        try:
            status, results = serper_search(q, 1, cfg)
            guard.store.finish_api_call(call_id, status, len(results))
        except ProviderExhausted as e:
            guard.store.finish_api_call(call_id, 0, 0)
            guard.warn(f"{e} Referral search stopped for this run.")
            break
        except requests.RequestException as e:
            guard.store.finish_api_call(call_id, 0, 0)
            log(f"  Serper error ({e}); skipping this referral query")
            continue
        log(f"  referrals {group[0]}…: {len(results)} results")
        for res in results:
            url = res["url"].split("?")[0]
            if "linkedin.com/posts/" not in url and "linkedin.com/feed/update/" not in url:
                continue
            if already_seen(url) or store.radar_seen(url):
                continue
            text = fetch_post_text(url)
            time.sleep(random.uniform(2, 4))
            body = res["title"] + "\n" + (text or res["snippet"])
            post = {"role_key": next(iter(cfg["search"]["roles"])), "query_city": None, "url": url,
                    "title": res["title"], "post_text": text, "snippet": res["snippet"],
                    "body": text or res["snippet"], "full_text": bool(text), "provider": "serper"}
            # A target-company address in the post: treat it exactly like a normal lead.
            outcome, city, n_emails, post_leads = analyse_post(post, cfg)
            if outcome == "leads":
                store.add_post(post, city, outcome, n_emails)
                leads += post_leads
                continue
            nb = norm(body)
            if (any(f" {norm(s).strip()} " in nb for s in SEEKER_REFERRAL)
                    or post_outcome(body, cfg) == "job_seeker" or excluded_company_in_text(body + " " + url, cfg)):
                continue
            company = company_named(body, r.get("company_names", []))
            if not company:
                continue
            city = detect_city(body, cfg)
            if city is None and names_other_city(body):
                continue
            title = " ".join(res["title"].split())[:140]
            if store.add_radar_item("referral", company, title, city or "city not stated", url, url, None):
                added += 1
        time.sleep(1)
    return added, leads
