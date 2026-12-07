"""Build data/dashboard.html (self-contained, opens offline) and a short Markdown run summary."""
import html
import json
from datetime import timedelta

from .store import now


def status_of(used, stop_at):
    if used >= stop_at:
        return "stopped"
    if used >= 0.75 * stop_at:
        return "watch"
    return "ok"


def collect(store, guard, cfg):
    today = now().date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(29, -1, -1)]

    def per_day(sql, args=()):
        got = {r[0]: r[1] for r in store.q(sql, args)}
        return [got.get(d, 0) for d in days]

    usage = guard.usage()
    for u in usage.values():
        u["status"] = status_of(u["used"], u["stop_at"])

    posts = [dict(r) for r in store.q(
        "SELECT p.*, (SELECT GROUP_CONCAT(l.email || '|' || l.status, ';') FROM leads l WHERE l.post_url=p.url) AS lead_info "
        "FROM posts p ORDER BY found_at DESC LIMIT 1500")]
    leads = [dict(r) for r in store.q("SELECT * FROM leads ORDER BY found_at DESC LIMIT 1500")]
    runs = [dict(r) for r in store.q("SELECT * FROM runs ORDER BY id DESC LIMIT 30")]
    events = [dict(r) for r in store.q("SELECT * FROM events ORDER BY id DESC LIMIT 30")]

    week_ago = (now() - timedelta(days=7)).isoformat()
    total_posts = store.q("SELECT COUNT(*) FROM posts")[0][0]
    with_email = store.q("SELECT COUNT(*) FROM posts WHERE emails_found>0")[0][0]
    stats = store.stats()

    breakdown = [dict(r) for r in store.q(
        "SELECT COALESCE(city,'(unknown)') city, role_key, COUNT(*) leads, "
        "SUM(status='sent') sent FROM leads GROUP BY city, role_key ORDER BY city, role_key")]
    outcomes = [dict(r) for r in store.q(
        "SELECT outcome, COUNT(*) n FROM posts GROUP BY outcome ORDER BY n DESC")]

    return {
        "generated": now().strftime("%d %b %Y, %I:%M %p IST"),
        "usage": usage,
        "kpis": {
            "sent_total": stats.get("sent", 0),
            "sent_week": store.q("SELECT COUNT(*) FROM leads WHERE status='sent' AND sent_at>=?", (week_ago,))[0][0],
            "queue": len(store.pending_leads(cfg["sending"]["max_lead_age_days"])),
            "failed": stats.get("failed", 0),
            "posts": total_posts,
            "hit_rate": round(100 * with_email / total_posts) if total_posts else 0,
        },
        "days": days,
        "sent_per_day": per_day("SELECT substr(sent_at,1,10) d, COUNT(*) FROM leads WHERE status='sent' GROUP BY d"),
        "leads_per_day": per_day("SELECT substr(found_at,1,10) d, COUNT(*) FROM leads GROUP BY d"),
        "serper_per_day": per_day("SELECT substr(ts,1,10) d, COUNT(*) FROM api_calls WHERE provider='serper' GROUP BY d"),
        "breakdown": breakdown,
        "outcomes": outcomes,
        "posts": posts,
        "leads": leads,
        "runs": runs,
        "events": events,
        "role_names": {k: v.get("label", v["query_titles"][0]) for k, v in cfg["search"]["roles"].items()},
        "cities": list(cfg["search"]["locations"].keys()),
    }


def write_dashboard(path, data):
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    path.write_text(TEMPLATE.replace("__DATA__", payload), encoding="utf-8")


LABELS = {"serper": "Serper searches",
          "github": "GitHub Actions minutes", "gmail": "Gmail emails"}


def summary_markdown(data, run_info):
    u = data["usage"]
    icon = {"ok": "🟢", "watch": "🟡", "stopped": "🔴"}
    lines = [f"### Job mailer run — {data['generated']}", "",
             f"Posts checked **{run_info['posts_checked']}** · new leads **{run_info['new_leads']}** · "
             f"sent **{run_info['sent']}** · failed **{run_info['failed']}** · "
             f"search calls **{run_info['search_calls']}**", "",
             "| Free-tier guard | Used | Stops at | Free limit | Period | Status |",
             "|---|---:|---:|---:|---|---|"]
    for k, v in u.items():
        lines.append(f"| {LABELS[k]} | {v['used']} | {v['stop_at']} | {v['limit']} | {v['period']} | "
                     f"{icon[v['status']]} {v['status']} |")
    if run_info.get("warnings"):
        lines += ["", "**Warnings**"] + [f"- {html.escape(w)}" for w in run_info["warnings"]]
    lines += ["", "Full dashboard: download the **dashboard** artifact below, or open `data/dashboard.html`."]
    return "\n".join(lines) + "\n"


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Job Mailer Dashboard</title>
<style>
:root {
  color-scheme: light;
  --surface-0: #f4f3f0; --surface-1: #fcfcfb; --border: #e3e2dd; --grid: #ecebe7;
  --text-primary: #0b0b0b; --text-secondary: #52514e; --text-muted: #7a7974;
  --series-1: #2a78d6; --series-2: #eb6834;
  --good: #0ca30c; --warning: #fab219; --critical: #d03b3b;
  --track: #ecebe7; --link: #1c5cab;
}
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) {
    color-scheme: dark;
    --surface-0: #111110; --surface-1: #1a1a19; --border: #2e2e2c; --grid: #262624;
    --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #8f8e88;
    --series-1: #3987e5; --series-2: #d95926; --track: #2e2e2c; --link: #86b6ef;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --surface-0: #111110; --surface-1: #1a1a19; --border: #2e2e2c; --grid: #262624;
  --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #8f8e88;
  --series-1: #3987e5; --series-2: #d95926; --track: #2e2e2c; --link: #86b6ef;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface-0); color: var(--text-primary);
  font: 14px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
.wrap { max-width: 1180px; margin: 0 auto; padding: 24px 16px 64px; }
header { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 8px; }
h1 { font-size: 22px; margin: 0; }
h2 { font-size: 15px; margin: 0 0 12px; }
.muted { color: var(--text-muted); font-size: 12px; }
.sec { color: var(--text-secondary); }
.card { background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
.grid { display: grid; gap: 12px; margin-top: 16px; }
.g4 { grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); }
.g6 { grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); }
.g2 { grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); }
@media (max-width: 480px) { .g2 { grid-template-columns: 1fr; } }
.kpi .v { font-size: 26px; font-weight: 650; font-variant-numeric: tabular-nums; }
.kpi .l { color: var(--text-secondary); font-size: 12px; }
.meter .top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
.meter .num { font-size: 20px; font-weight: 650; font-variant-numeric: tabular-nums; }
.track { position: relative; height: 10px; background: var(--track); border-radius: 5px; margin: 10px 0 6px; }
.fill { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 5px; background: var(--series-1); }
.stopmark { position: absolute; top: -4px; bottom: -4px; width: 2px; background: var(--text-primary); }
.badge { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; font-weight: 600; color: var(--text-primary); }
.dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.legend { display: flex; gap: 16px; font-size: 12px; color: var(--text-secondary); margin-bottom: 6px; }
.sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; margin-right: 5px; vertical-align: -1px; }
svg text { fill: var(--text-muted); font-size: 11px; }
.tip { position: fixed; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 6px; padding: 6px 9px; font-size: 12px; box-shadow: 0 4px 14px rgba(0,0,0,.12); display: none; z-index: 10; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; color: var(--text-secondary); font-weight: 600; border-bottom: 1px solid var(--border); padding: 6px 8px; white-space: nowrap; }
td { border-bottom: 1px solid var(--grid); padding: 6px 8px; vertical-align: top; }
td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
.scroll { overflow-x: auto; }
.filters { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
select, input[type=search] { font: inherit; padding: 6px 8px; border-radius: 6px; border: 1px solid var(--border);
  background: var(--surface-1); color: var(--text-primary); }
input[type=search] { flex: 1; min-width: 160px; }
a { color: var(--link); }
.excerpt { color: var(--text-secondary); max-width: 460px; }
.pill { font-size: 11px; padding: 1px 7px; border-radius: 10px; border: 1px solid var(--border); white-space: nowrap; }
.tabs { display: flex; gap: 4px; margin-bottom: 12px; flex-wrap: wrap; }
.tabs button { font: inherit; border: 1px solid var(--border); background: var(--surface-0); color: var(--text-secondary);
  padding: 5px 12px; border-radius: 6px; cursor: pointer; }
.tabs button[aria-selected=true] { background: var(--surface-1); color: var(--text-primary); border-color: var(--text-muted); }
.hbar { display: grid; grid-template-columns: minmax(120px, 190px) 1fr 40px; align-items: center; gap: 8px; margin: 6px 0; font-size: 12px; }
.hbar .b { height: 10px; background: var(--series-1); border-radius: 0 4px 4px 0; }
.empty { color: var(--text-muted); padding: 12px 0; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Job mailer dashboard</h1>
    <span class="muted" id="gen"></span>
  </header>

  <section class="grid g4" id="meters" aria-label="Free-tier guardrails"></section>
  <section class="grid g6" id="kpis"></section>

  <section class="grid g2">
    <div class="card">
      <h2>Emails sent vs. new leads, last 30 days</h2>
      <div class="legend"><span><span class="sw" style="background:var(--series-1)"></span>Emails sent</span>
        <span><span class="sw" style="background:var(--series-2)"></span>New leads found</span></div>
      <div id="chart1"></div>
    </div>
    <div class="card">
      <h2>Serper search calls per day, last 30 days</h2>
      <div class="legend">&nbsp;</div>
      <div id="chart2"></div>
    </div>
  </section>

  <section class="grid g2">
    <div class="card"><h2>Leads by city and role</h2><div class="scroll" id="breakdown"></div></div>
    <div class="card"><h2>What happened to the posts checked</h2><div id="outcomes"></div></div>
  </section>

  <section class="card" style="margin-top:16px">
    <div class="tabs" role="tablist">
      <button role="tab" data-tab="posts" aria-selected="true">Posts</button>
      <button role="tab" data-tab="leads" aria-selected="false">Emails</button>
      <button role="tab" data-tab="runs" aria-selected="false">Runs</button>
      <button role="tab" data-tab="events" aria-selected="false">Warnings</button>
    </div>
    <div class="filters" id="filters">
      <input type="search" id="q" placeholder="Search text, email, company…">
      <select id="fcity"><option value="">All cities</option></select>
      <select id="frole"><option value="">All roles</option></select>
      <select id="fstat"><option value="">Any outcome</option></select>
    </div>
    <div class="scroll" id="table"></div>
  </section>
</div>
<div class="tip" id="tip"></div>

<script>
const D = __DATA__;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmtDate = s => s ? new Date(s).toLocaleString("en-IN", {day:"2-digit", month:"short", hour:"2-digit", minute:"2-digit"}) : "";
$("#gen").textContent = "Updated " + D.generated;

// ---------- guardrail meters ----------
const NAMES = {serper:"Serper searches", github:"GitHub Actions minutes", gmail:"Gmail emails today"};
const ST = {ok:["var(--good)","OK"], watch:["var(--warning)","Getting close"], stopped:["var(--critical)","Limit reached"]};
const ICON = {ok:"✓", watch:"!", stopped:"■"};
$("#meters").innerHTML = Object.entries(D.usage).map(([k,u]) => {
  const pct = Math.min(100, 100*u.used/u.limit), stop = Math.min(100, 100*u.stop_at/u.limit);
  const [col, label0] = ST[u.status]; const label = (k === "gmail" && u.status === "stopped") ? "Done for today" : label0;
  return `<div class="card meter">
    <div class="top"><span class="sec">${NAMES[k]}</span>
      <span class="badge"><span class="dot" style="background:${col}"></span>${ICON[u.status]} ${label}</span></div>
    <div class="num">${u.used.toLocaleString("en-IN")} <span class="muted">/ ${u.limit.toLocaleString("en-IN")} free</span></div>
    <div class="track" title="Stops at ${u.stop_at}"><div class="fill" style="width:${pct}%"></div><div class="stopmark" style="left:${stop}%"></div></div>
    <div class="muted">Guard stops at ${u.stop_at.toLocaleString("en-IN")} · ${esc(u.period)}</div></div>`;
}).join("");

// ---------- KPIs ----------
const K = D.kpis;
$("#kpis").innerHTML = [
  [K.sent_total, "Emails sent, all time"], [K.sent_week, "Sent in the last 7 days"],
  [K.queue, "Leads waiting to send"], [K.failed, "Failed sends"],
  [K.posts, "Posts checked"], [K.hit_rate + "%", "Posts that had an email"],
].map(([v,l]) => `<div class="card kpi"><div class="v">${v}</div><div class="l">${l}</div></div>`).join("");

// ---------- grouped bar chart with hover ----------
const tip = $("#tip");
function bars(el, a, b, names) {
  const W = 520, H = 200, L = 28, B = 22, T = 8, n = D.days.length;
  const two = b !== null, max = Math.max(4, ...a, ...(b || [])), top = Math.ceil(max / 4) * 4;
  const slot = (W - L) / n, bw = Math.max(2, two ? (slot - 4) / 2 : Math.min(10, slot - 6));
  const y = v => T + (H - T - B) * (1 - v / top);
  let s = `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${two ? names[0] + " and " + names[1] : names[0]} per day">`;
  for (let i = 0; i <= 4; i++) { const v = top * i / 4, yy = y(v);
    s += `<line x1="${L}" x2="${W}" y1="${yy}" y2="${yy}" stroke="var(--grid)"/><text x="${L-6}" y="${yy+4}" text-anchor="end">${v}</text>`; }
  D.days.forEach((d, i) => {
    const x = L + i * slot + 2;
    const bar = (v, xx, c) => { if (!v) return "";
      const y0 = y(0), y1 = y(v), r = Math.min(3, bw / 2, (y0 - y1) / 2);
      return `<path d="M${xx},${y0} V${y1 + r} Q${xx},${y1} ${xx + r},${y1} H${xx + bw - r} Q${xx + bw},${y1} ${xx + bw},${y1 + r} V${y0} Z" fill="${c}"/>`; };
    s += bar(a[i], two ? x : L + i * slot + (slot - bw) / 2, "var(--series-1)") + (two ? bar(b[i], x + bw + 1, "var(--series-2)") : "");
    s += `<rect x="${L + i*slot}" y="${T}" width="${slot}" height="${H-T-B}" fill="transparent" data-i="${i}"/>`;
    if (i % 5 === 4 || i === n - 1) s += `<text x="${x + bw}" y="${H-6}" text-anchor="${i === n - 1 ? "end" : "middle"}">${d.slice(8)}/${d.slice(5,7)}</text>`;
  });
  el.innerHTML = s + `<line x1="${L}" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="var(--text-muted)"/></svg>`;
  el.querySelectorAll("rect[data-i]").forEach(r => {
    r.addEventListener("mousemove", e => { const i = +r.dataset.i;
      tip.innerHTML = `<b>${new Date(D.days[i]).toLocaleDateString("en-IN",{day:"numeric",month:"short"})}</b><br>
        <span class="sw" style="background:var(--series-1)"></span>${names[0]}: ${a[i]}` +
        (two ? `<br><span class="sw" style="background:var(--series-2)"></span>${names[1]}: ${b[i]}` : "");
      tip.style.display = "block"; tip.style.left = Math.min(e.clientX + 12, innerWidth - 170) + "px"; tip.style.top = (e.clientY + 12) + "px"; });
    r.addEventListener("mouseleave", () => tip.style.display = "none");
  });
}
bars($("#chart1"), D.sent_per_day, D.leads_per_day, ["Emails sent", "New leads"]);
bars($("#chart2"), D.serper_per_day, null, ["Serper calls"]);

// ---------- breakdown & outcomes ----------
const roleName = k => D.role_names[k] || k;
$("#breakdown").innerHTML = D.breakdown.length ? `<table><tr><th>City</th><th>Role group</th><th class="n">Leads</th><th class="n">Sent</th></tr>${
  D.breakdown.map(r => `<tr><td>${esc(r.city)}</td><td>${esc(roleName(r.role_key))}</td><td class="n">${r.leads}</td><td class="n">${r.sent}</td></tr>`).join("")}</table>`
  : `<div class="empty">No leads yet.</div>`;
const OUT = {leads:"Had an email (lead saved)", no_email:"No email in the post",
  comment_emails_only:"Email only in comments, skipped", too_many_emails:"Too many emails (comment thread), skipped",
  page_blocked:"Post page blocked (post-only mode)",
  excluded_company:"Excluded company, skipped",
  not_target_company:"Not a target company, skipped",
  job_seeker:"Job seeker, skipped",
  not_hiring:"Not a hiring post", wrong_city:"Other city", skipped_words:"Skipped by your words"};
const omax = Math.max(1, ...D.outcomes.map(o => o.n));
$("#outcomes").innerHTML = D.outcomes.length ? D.outcomes.map(o => `<div class="hbar"><span class="sec">${OUT[o.outcome]||esc(o.outcome)}</span>
  <div><div class="b" style="width:${100*o.n/omax}%" title="${o.n}"></div></div><span class="n">${o.n}</span></div>`).join("")
  : `<div class="empty">No posts checked yet.</div>`;

// ---------- tables ----------
D.cities.forEach(c => $("#fcity").insertAdjacentHTML("beforeend", `<option>${esc(c)}</option>`));
Object.entries(D.role_names).forEach(([k,v]) => $("#frole").insertAdjacentHTML("beforeend", `<option value="${k}">${esc(v)}</option>`));
let tab = "posts", limit = 50;
const STATUS_OPTS = {posts: Object.entries(OUT), leads: [["new","Waiting"],["sent","Sent"],["failed","Failed"],["skipped","Skipped"]]};
function setStatusOptions() {
  const o = STATUS_OPTS[tab];
  $("#fstat").innerHTML = `<option value="">Any ${tab==="posts"?"outcome":"status"}</option>` + (o||[]).map(([v,l]) => `<option value="${v}">${l}</option>`).join("");
  $("#filters").style.display = (tab === "posts" || tab === "leads") ? "flex" : "none";
}
function render() {
  const q = $("#q").value.toLowerCase(), c = $("#fcity").value, r = $("#frole").value, st = $("#fstat").value;
  const match = (row, txt) => (!q || txt.toLowerCase().includes(q)) && (!c || row.city === c) && (!r || row.role_key === r);
  let h = "", total = 0;
  if (tab === "posts") {
    const all = D.posts.filter(p => match(p, [p.title, p.excerpt, p.lead_info, p.url].join(" ")) && (!st || p.outcome === st));
    const rows = all.slice(0, limit); total = all.length;
    h = `<table><tr><th>Found</th><th>Role group</th><th>City</th><th>Post</th><th>Outcome</th><th>Emails</th><th>Source</th></tr>` +
      rows.map(p => `<tr><td>${fmtDate(p.found_at)}</td><td>${esc(roleName(p.role_key))}</td><td>${esc(p.city||"")}</td>
        <td class="excerpt"><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc((p.title||"LinkedIn post").slice(0,90))}</a><br>${esc((p.excerpt||"").slice(0,220))}${(p.excerpt||"").length>220?"…":""}
        ${p.full_text ? "" : `<br><span class="muted">(search snippet only)</span>`}</td>
        <td><span class="pill">${OUT[p.outcome]||esc(p.outcome)}</span></td>
        <td>${(p.lead_info||"").split(";").filter(Boolean).map(x => { const [e,s] = x.split("|"); return `${esc(e)} <span class="muted">${s}</span>`; }).join("<br>")}</td>
        <td>${esc(p.provider||"")}</td></tr>`).join("") + `</table>`;
    if (!rows.length) h = `<div class="empty">No posts match.</div>`;
  } else if (tab === "leads") {
    const all = D.leads.filter(l => match(l, [l.email, l.role_title, l.greeting, l.note].join(" ")) && (!st || l.status === st));
    const rows = all.slice(0, limit); total = all.length;
    h = rows.length ? `<table><tr><th>Email</th><th>From</th><th>Role</th><th>City</th><th>Greeting</th><th>Status</th><th>Found</th><th>Sent</th><th>Post</th></tr>` +
      rows.map(l => `<tr><td>${esc(l.email)}</td><td>${l.source === "post" ? "Post text" : l.source === "snippet" ? "Search snippet" : ""}</td><td>${esc(l.role_title)}</td><td>${esc(l.city||"")}</td><td>${esc(l.greeting)}</td>
        <td><span class="pill">${esc(l.status)}</span>${l.note ? `<br><span class="muted">${esc(l.note)}</span>` : ""}</td>
        <td>${fmtDate(l.found_at)}</td><td>${fmtDate(l.sent_at)}</td><td><a href="${esc(l.post_url)}" target="_blank" rel="noopener">open</a></td></tr>`).join("") + `</table>`
      : `<div class="empty">No emails match.</div>`;
  } else if (tab === "runs") {
    h = D.runs.length ? `<table><tr><th>Started</th><th>Where</th><th class="n">Search calls</th><th class="n">Posts</th><th class="n">New leads</th><th class="n">Sent</th><th class="n">Failed</th><th class="n">Billed min</th><th>Result</th></tr>` +
      D.runs.map(x => `<tr><td>${fmtDate(x.started_at)}</td><td>${esc(x.where_run)}</td><td class="n">${x.search_calls}</td><td class="n">${x.posts_checked}</td>
        <td class="n">${x.new_leads}</td><td class="n">${x.sent}</td><td class="n">${x.failed}</td><td class="n">${(+x.billed_minutes).toFixed(0)}</td><td>${esc(x.outcome||"")}</td></tr>`).join("") + `</table>`
      : `<div class="empty">No runs yet.</div>`;
  } else {
    h = D.events.length ? `<table><tr><th>When</th><th>Message</th></tr>` +
      D.events.map(e => `<tr><td>${fmtDate(e.ts)}</td><td>${esc(e.message)}</td></tr>`).join("") + `</table>`
      : `<div class="empty">No warnings. Every run stayed inside the free tier.</div>`;
  }
  if (total > limit) h += `<div style="margin-top:10px"><span class="muted">Showing ${limit} of ${total}</span>
    <button id="more" style="margin-left:8px;font:inherit;padding:4px 10px;border-radius:6px;border:1px solid var(--border);background:var(--surface-0);color:var(--text-primary);cursor:pointer">Show 50 more</button></div>`;
  else if (total) h += `<div class="muted" style="margin-top:10px">${total} shown</div>`;
  $("#table").innerHTML = h;
  const m = $("#more"); if (m) m.onclick = () => { limit += 50; render(); };
}
document.querySelectorAll(".tabs button").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs button").forEach(x => x.setAttribute("aria-selected", x === b));
  tab = b.dataset.tab; limit = 50; setStatusOptions(); render();
}));
["#q","#fcity","#frole","#fstat"].forEach(s => $(s).addEventListener("input", () => { limit = 50; render(); }));
setStatusOptions(); render();
</script>
</body>
</html>
"""
