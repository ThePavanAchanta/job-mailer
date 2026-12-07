"""Turn the text of a LinkedIn post into email leads."""
import re

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# "name [at] company [dot] com", "name (at) company.com"
OBFUSCATED_RE = re.compile(
    r"([A-Za-z0-9._%+-]+)\s*(?:\[at\]|\(at\)|\{at\})\s*"
    r"([A-Za-z0-9-]+(?:(?:\s*(?:\[dot\]|\(dot\)|\{dot\})\s*|\s+dot\s+|\.)[A-Za-z0-9-]+)+)",
    re.IGNORECASE,
)
# "name at company dot com" — the plain word "at" only counts when "dot" is spelled out too,
# so ordinary sentences like "join us at acme.ai" are not turned into addresses.
SPELLED_RE = re.compile(
    r"([A-Za-z0-9._%+-]+)\s+at\s+([A-Za-z0-9-]+(?:\s+dot\s+[A-Za-z0-9-]+)+)\b",
    re.IGNORECASE,
)
DOT_RE = re.compile(r"\s*(?:\[dot\]|\(dot\)|\{dot\}|\s+dot\s+)\s*", re.IGNORECASE)

BAD_EMAIL_PARTS = (
    "noreply", "no-reply", "donotreply", "example.", "linkedin.com", "sentry",
    "@2x", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", "wixpress", "domain.com",
)
FREE_MAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com",
    "live.com", "icloud.com", "rediffmail.com", "proton.me", "protonmail.com", "zoho.com",
}
GENERIC_LOCAL = {
    "hr", "careers", "career", "jobs", "job", "recruit", "recruitment", "recruiting", "recruiter",
    "talent", "talentacquisition", "ta", "info", "hiring", "contact", "admin", "people", "resume",
    "resumes", "cv", "apply", "hrd", "work", "team", "support", "hello",
}
VALID_TLD = re.compile(r"\.(com|in|io|ai|co|org|net|tech|dev|app|us|uk|de|sg|ae|me|xyz|club|co\.in|org\.in)$")


def _clean(e):
    e = e.strip(".-_").lower()
    if any(b in e for b in BAD_EMAIL_PARTS) or not VALID_TLD.search(e):
        return None
    return e


def email_mentions(text):
    """[(email, start_index)] for every address in the text, including disguised ones."""
    out = []
    for m in EMAIL_RE.finditer(text):
        e = _clean(m.group(0))
        if e:
            out.append((e, m.start()))
    for rx in (OBFUSCATED_RE, SPELLED_RE):
        for m in rx.finditer(text):
            e = _clean(f"{m.group(1)}@{DOT_RE.sub('.', m.group(2)).replace(' ', '')}")
            if e:
                out.append((e, m.start()))
    return sorted(out, key=lambda x: x[1])


def find_emails(text):
    seen = []
    for e, _ in email_mentions(text):
        if e not in seen:
            seen.append(e)
    return seen


# Words just before an address that mean "send applications here" ...
INVITE_WORDS = ("resume to", "resumes to", "cv to", "cvs to", "profile to", "profiles to", "send", "share",
                "mail", "email", "e mail", "drop", "reach out", "write to", "forward", "apply", "contact",
                "dm or", "reach")
# ... and words that mean a commenter is talking about themselves.
SEEKER_WORDS = ("interested", "my email", "my mail", "my e mail", "my id", "my mail id", "my email id",
                "my cv", "my resume", "my profile", "please consider", "kindly consider", "consider me",
                "consider my", "here is my", "i have applied", "applied", "fresher", "open to work",
                "opentowork", "looking for job", "looking for a job", "looking for opportunities",
                "please refer", "refer me", "years of experience i", "yrs of exp")


def invited(text, start, window=90):
    """True if the words right before the address invite applications and don't sound like a commenter."""
    before = norm(text[max(0, start - window):start])
    if any(f" {w} " in before for w in SEEKER_WORDS):
        return False
    return any(f" {w} " in before for w in INVITE_WORDS)


def norm(text):
    """Lowercase, turn every non-alphanumeric run into one space, pad with spaces.
    So "AI/ML Engineer", "ai-ml  engineer" and "AI ML Engineer" all become " ai ml engineer "."""
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "


HIRING_SIGNALS = ("hiring", "we are looking for", "we re looking for", "looking for a", "looking for an",
                  "opening", "openings", "vacancy", "vacancies", "join our team", "join us",
                  "immediate joiner", "immediate joiners", "notice period", "share your resume",
                  "send your resume", "send your cv", "share your cv", "apply now", "position")


def post_outcome(text, cfg):
    """Return None if the post is a usable hiring post, else the reason to skip it."""
    n = norm(text)
    f = cfg.get("filters", {})
    if any(norm(k) in n for k in f.get("exclude_keywords", [])):
        return "job_seeker"
    if any(norm(k) in n for k in f.get("skip_if_mentions", [])):
        return "skipped_words"
    if not any(f" {w} " in n for w in HIRING_SIGNALS):
        return "not_hiring"
    return None


def _company_keys(cfg):
    return [(c, norm(c).strip()) for c in cfg.get("filters", {}).get("exclude_companies", []) if norm(c).strip()]


def excluded_company_in_text(text, cfg):
    """The excluded company named anywhere in the text, else None. Matches inside hashtags and
    joined words too ("#DentsuIndia"), but never across separate words ("debug amazing" is not "Ugam")."""
    n = norm(text)
    for name, key in _company_keys(cfg):
        if key in n:
            return name
    return None


def excluded_company_domain(email, cfg):
    """The excluded company whose name is part of the email's domain, else None."""
    domain = re.sub(r"[^a-z0-9]", "", email.split("@")[-1].lower())
    for name, key in _company_keys(cfg):
        if key.replace(" ", "") in domain:
            return name
    return None


def target_domains(cfg):
    """{domain: company name} from filters.target_companies. Empty = no allowlist (old behaviour)."""
    out = {}
    for name, domains in (cfg.get("filters", {}).get("target_companies") or {}).items():
        for d in domains or []:
            d = d.strip().lower().lstrip("@")
            if d:
                out[d] = name
    return out


def target_company(email, cfg):
    """The target company this address belongs to, judged only by its domain, else None.
    "x@google.com" and "x@in.ibm.com"-style subdomains match; "x@gmail.com" or
    "x@google-careers-hiring.com" never do, so a post that only *mentions* a company can't get through."""
    domain = email.split("@")[-1].lower()
    for d, name in target_domains(cfg).items():
        if domain == d or domain.endswith("." + d):
            return name
    return None


def allowlist_active(cfg):
    return bool(target_domains(cfg))


def detect_role(text, cfg, default_key):
    """(role_key, role_title): the longest configured title variant found in the post.
    Longest wins so "Machine Learning Engineer" beats "ML Engineer" and "AI/ML Engineer" beats "ML Engineer"."""
    n = norm(text)
    best = None
    for key, role in cfg["search"]["roles"].items():
        for t in role["match_titles"]:
            nt = norm(t)
            if nt in n and (best is None or len(nt) > best[0] or (len(nt) == best[0] and key == default_key)):
                best = (len(nt), key, t)
    if best:
        return best[1], best[2]
    return default_key, cfg["search"]["roles"][default_key]["query_titles"][0]


def detect_city(text, cfg):
    """The configured city whose name or area appears in the post (any spelling listed), else None.
    If several match, the one mentioned most often wins."""
    n = norm(text)
    counts = {}
    for city, loc in cfg["search"]["locations"].items():
        names = set(loc.get("match_names", [])) | set(loc.get("query_names", [])) | {city}
        c = sum(n.count(norm(name)) for name in names)
        if c:
            counts[city] = c
    return max(counts, key=counts.get) if counts else None


OTHER_CITIES = ("chennai", "madras", "mumbai", "bombay", "navi mumbai", "thane", "gurgaon", "gurugram",
                "noida", "delhi", "new delhi", "ncr", "kolkata", "ahmedabad", "kochi", "cochin",
                "coimbatore", "chandigarh", "mohali", "jaipur", "indore", "trivandrum", "pune", "poona",
                "hinjewadi", "hinjawadi", "kharadi",
                "thiruvananthapuram", "mysore", "mysuru", "vizag", "visakhapatnam", "bhubaneswar",
                "nagpur", "lucknow", "vadodara", "mangalore", "mangaluru")


def names_other_city(text):
    n = norm(text)
    return any(f" {c} " in n for c in OTHER_CITIES)


def author_first_name(post_url):
    """linkedin.com/posts/priya-sharma-12ab34_hiring-... -> 'Priya'."""
    m = re.search(r"linkedin\.com/posts/([^_/]+)_", post_url)
    if not m:
        return ""
    first = m.group(1).split("-")[0]
    return first.capitalize() if first.isalpha() and len(first) > 1 else ""


def greeting_for(email, post_url):
    local = email.split("@")[0]
    first_token = re.split(r"[._\-+0-9]", local)[0]
    if local in GENERIC_LOCAL or first_token in GENERIC_LOCAL:
        return "Hiring Team"
    author = author_first_name(post_url)
    if re.search(r"[._\-]", local) and first_token.isalpha() and len(first_token) > 2:
        return first_token.capitalize()
    if author and author.lower() in local:
        return author
    return "Hiring Team"


def company_key(email):
    """Key used for the company cooldown: the domain, or the address itself for free webmail."""
    domain = email.split("@")[1]
    return email if domain in FREE_MAIL else domain


def pick_emails(post, cfg):
    """Return (emails, source, comment_emails_seen).

    Only the author's own post text is trusted. Comments are never read from the post page.
    When LinkedIn blocks the post page, Google's snippet is the only text; it can contain
    comments, so an address from a snippet is used only when the words before it invite
    applications ("resume to", "mail") and don't sound like a commenter ("interested",
    "my email"), and only if email_source allows snippets at all.
    """
    if post.get("post_text"):
        emails = find_emails(post["post_text"])
        elsewhere = set(find_emails(post.get("snippet", ""))) - set(emails)
        return emails, "post", bool(elsewhere)
    snippet = post.get("snippet", "")
    mentions = email_mentions(snippet)
    if cfg["search"].get("email_source", "post_or_snippet") == "post_only":
        return [], "blocked", bool(mentions)
    ok, rejected = [], False
    for e, start in mentions:
        if invited(snippet, start):
            if e not in ok:
                ok.append(e)
        else:
            rejected = True
    return ok, "snippet", rejected


def analyse_post(post, cfg):
    """Return (outcome, city, emails_found, leads).
    outcome is 'leads' when there is something to send, otherwise the reason it was skipped.
    Every check reads the author's post text when we have it, so comments can't change the result."""
    text = post["title"] + "\n" + (post.get("post_text") or post.get("snippet", ""))
    emails, source, comment_emails = pick_emails(post, cfg)
    found_emails = len(emails)
    emails = [e for e in emails if not excluded_company_domain(e, cfg)]
    reason = post_outcome(text, cfg)
    if reason is None and (excluded_company_in_text(text + " " + post["url"], cfg)
                           or (found_emails and not emails)):
        reason = "excluded_company"
    if allowlist_active(cfg):
        before = len(emails)
        emails = [e for e in emails if target_company(e, cfg)]
        if reason is None and before and not emails:
            reason = "not_target_company"
    city = detect_city(text, cfg)
    if reason is None and city is None:
        # No query_city means the search wasn't limited to a city, so the post text must name one.
        if (cfg["search"].get("strict_location", False) or names_other_city(text)
                or not post.get("query_city")):
            reason = "wrong_city"
        else:
            city = post.get("query_city")  # the search engine matched the city somewhere on the page
    max_emails = cfg["search"].get("max_emails_per_post", 3)
    if reason is None and len(emails) > max_emails:
        reason = "too_many_emails"   # a long list of addresses is almost always a comment thread
    if reason is None and not emails:
        if source == "blocked":
            reason = "page_blocked" if comment_emails else "no_email"
        else:
            reason = "comment_emails_only" if comment_emails else "no_email"
    if reason:
        return reason, city, len(emails), []
    role_key, role_title = detect_role(text, cfg, post["role_key"])
    leads = [{"email": e, "role_key": role_key, "role_title": role_title, "city": city,
              "greeting": greeting_for(e, post["url"]), "post_url": post["url"],
              "company_key": company_key(e), "source": source} for e in emails]
    return "leads", city, len(emails), leads
