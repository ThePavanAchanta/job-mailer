"""Find public LinkedIn hiring posts through the Serper.dev Google Search API.

No LinkedIn login is used anywhere, so your LinkedIn account is never at risk.
Every Serper call goes through the Guard, which counts it and refuses calls past the free tier.
"""
import os
import random
import time

import requests
from bs4 import BeautifulSoup

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/129.0 Safari/537.36")
RECENCY = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m"}
GOOGLE_WORD_LIMIT = 32


class ProviderExhausted(Exception):
    """Serper itself says the account is out of credit, the key is wrong, or it is rate-limiting."""


def hint_groups(cfg):
    """The email-hint part of each query.

    With search.hints_from_target_companies on, the hints are the target companies' email
    domains ("@google.com" OR "@microsoft.com" ...), split into groups of
    search.companies_per_query so each query stays under Google's word limit. Only each
    company's first domain is searched; every listed domain is still accepted when filtering.
    Otherwise the plain email_hints are used, as before."""
    s = cfg["search"]
    companies = (cfg.get("filters", {}).get("target_companies") or {})
    if s.get("hints_from_target_companies") and companies:
        domains = [ds[0].strip().lower().lstrip("@") for ds in companies.values() if ds]
        n = max(1, int(s.get("companies_per_query", 6)))
        return [" OR ".join(f'"@{d}"' for d in domains[i:i + n]) for i in range(0, len(domains), n)]
    return [" OR ".join(s["email_hints"])]


def build_queries(cfg):
    """Return [(role_key, city, query), ...] — one per role group per city per hint group.

    With search.city_in_query: false, cities are left out of the query (city is None) and
    every post must name one of your cities in its text instead. That halves the searches
    and leaves room for more company domains per query."""
    s = cfg["search"]
    if s.get("city_in_query", True):
        cities = [(city, "(" + " OR ".join(f'"{n}"' for n in loc["query_names"]) + ")")
                  for city, loc in s["locations"].items()]
    else:
        cities = [(None, "")]
    queries = []
    for role_key, role in s["roles"].items():
        titles = " OR ".join(f'"{t}"' for t in role["query_titles"])
        for city, names in cities:
            for hints in hint_groups(cfg):
                q = f"site:linkedin.com/posts hiring ({titles}) ({hints}) {names}".strip()
                queries.append((role_key, city, q))
    return queries


def query_word_count(q):
    return len(q.replace("(", " ").replace(")", " ").split())


# ------------------------------- providers -------------------------------
def serper_search(query, page, cfg):
    key = os.environ.get("SERPER_API_KEY", "").strip()
    if not key:
        raise ProviderExhausted("SERPER_API_KEY not set")
    resp = requests.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": key, "Content-Type": "application/json"},
        json={"q": query, "tbs": RECENCY[cfg["search"]["recency"]], "page": page,
              "num": 10, "gl": cfg["search"].get("country", "in")},
        timeout=30)
    if resp.status_code in (401, 402, 403, 429):
        raise ProviderExhausted(f"Serper returned {resp.status_code}: {resp.text[:120]}")
    resp.raise_for_status()
    return resp.status_code, [
        {"url": r.get("link", ""), "title": r.get("title", ""), "snippet": r.get("snippet", "")}
        for r in resp.json().get("organic", [])]


# ------------------------------- post pages -------------------------------
# Containers LinkedIn uses for the comment thread on a public post page. Class selectors match
# whole class names, so ".comment" does not touch the post's "...__commentary" element.
COMMENT_SELECTORS = (".comments, .comment, .comment__text, .comment__body, .comment-item, "
                     ".comments-comment-item, .comments-section, section.comments, "
                     "[data-test-id='comments-section'], [data-id='comments']")
MAIN_POST_SELECTORS = ("[data-test-id='main-feed-activity-card__commentary']",
                       "article[data-test-id='main-feed-activity-card'] .attributed-text-segment-list__content",
                       "[data-test-id='main-feed-activity-card'] .attributed-text-segment-list__content",
                       ".main-feed-activity-card .attributed-text-segment-list__content")


def fetch_post_text(url):
    """The author's own post text from the public post page — never the comments.
    Returns '' if LinkedIn blocks the request or the post text can't be found."""
    try:
        resp = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
                            timeout=20)
    except requests.RequestException:
        return ""
    if resp.status_code != 200:  # LinkedIn answers 999 when it rate-limits guests
        return ""
    soup = BeautifulSoup(resp.text, "html.parser")
    for el in soup.select(COMMENT_SELECTORS):
        el.decompose()

    main = None
    for sel in MAIN_POST_SELECTORS:
        main = soup.select_one(sel)
        if main:
            break
    if main is None:
        # Unknown layout: with comments removed, the first text block on the page is the post.
        main = soup.select_one(".attributed-text-segment-list__content")

    parts = []
    if main is not None:
        parts.append(main.get_text(" ", strip=True))
        parts += [a["href"][len("mailto:"):] for a in main.select('a[href^="mailto:"]')]
    # og:description is LinkedIn's own summary of the post (never comments); it fills gaps.
    og = soup.select_one('meta[property="og:description"]')
    if og and og.get("content") and og["content"] not in " ".join(parts):
        parts.append(og["content"])
    return "\n".join(p for p in parts if p)


# ------------------------------- main loop -------------------------------
def find_posts(cfg, guard, already_seen, log=print):
    """Yield one dict per new LinkedIn post: role_key, query_city, url, title, text, provider."""
    s = cfg["search"]
    if not os.environ.get("SERPER_API_KEY", "").strip():
        guard.warn("SERPER_API_KEY is not set; search skipped (queued leads are still sent).")
        return
    seen_this_run = set()

    for role_key, city, query in build_queries(cfg):
        if query_word_count(query) > GOOGLE_WORD_LIMIT:
            guard.warn(f"Query for {role_key}/{city or 'any city'} has {query_word_count(query)} words; "
                       f"Google ignores words past {GOOGLE_WORD_LIMIT}. Trim query_titles or email_hints.")
        for page in range(1, s.get("pages_per_query", 1) + 1):
            ok, reason = guard.search_allowed()
            if not ok:
                guard.warn(reason + " Search stopped for this run (queued leads are still sent).")
                return

            call_id = guard.record_call("serper", query, page)
            try:
                status, results = serper_search(query, page, cfg)
                guard.store.finish_api_call(call_id, status, len(results))
            except ProviderExhausted as e:
                guard.store.finish_api_call(call_id, 0, 0)
                guard.warn(f"{e} Search stopped for this run (queued leads are still sent).")
                return
            except requests.RequestException as e:
                guard.store.finish_api_call(call_id, 0, 0)
                log(f"  Serper error ({e}); skipping the rest of this query")
                break
            log(f"  {role_key}/{city or 'any city'} p{page}: {len(results)} results")
            if not results:
                break

            for r in results:
                url = r["url"].split("?")[0]
                if "linkedin.com/posts/" not in url and "linkedin.com/feed/update/" not in url:
                    continue
                if url in seen_this_run or already_seen(url):
                    continue
                seen_this_run.add(url)
                post_text = ""
                if s.get("fetch_post_pages", True):
                    post_text = fetch_post_text(url)
                    time.sleep(random.uniform(2, 4))
                yield {"role_key": role_key, "query_city": city, "url": url, "title": r["title"],
                       "post_text": post_text, "snippet": r["snippet"],
                       "body": post_text or r["snippet"], "full_text": bool(post_text),
                       "provider": "serper"}
            time.sleep(1)
