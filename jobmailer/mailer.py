"""Compose and send the application email through Gmail (SMTP + app password)."""
import mimetypes
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path


class SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def compose(lead, cfg, from_addr):
    from .extract import target_company
    s, e = cfg["sender"], cfg["email"]
    fields = SafeDict(
        company=target_company(lead["email"], cfg) or "",
        greeting_name=lead["greeting"],
        role_title=lead["role_title"],
        city=lead["city"] or "",
        role_pitch=e["role_pitch"].get(lead["role_key"], "").strip(),
        post_url=lead["post_url"],
        sender_name=s["name"],
        sender_phone=s.get("phone", ""),
        sender_linkedin=s.get("linkedin", ""),
        sender_github=s.get("github", ""),
    )
    msg = EmailMessage()
    msg["Subject"] = e["subject"].format_map(fields)
    msg["From"] = formataddr((s["name"], from_addr))
    msg["To"] = lead["email"]
    msg["Reply-To"] = from_addr
    msg["Message-ID"] = make_msgid(domain=from_addr.split("@")[1])
    # Drop template lines whose only placeholder is an optional field left blank (e.g. github).
    lines = []
    for line in e["body"].splitlines():
        names = re.findall(r"{(\w+)}", line)
        if names and not any(fields.get(n) for n in names):
            continue
        lines.append(line.format_map(fields).strip(" |"))
    body = "\n".join(lines) + "\n"
    msg.set_content(body)

    resume = Path(s["resume_path"])
    if resume.exists():
        ctype, _ = mimetypes.guess_type(resume.name)
        maintype, subtype = (ctype or "application/pdf").split("/")
        msg.add_attachment(resume.read_bytes(), maintype=maintype, subtype=subtype,
                           filename=resume.name)
    return msg


class GmailSender:
    def __init__(self, address, app_password):
        self.address = address
        self.app_password = app_password.replace(" ", "")
        self.server = None

    def __enter__(self):
        self.server = smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context())
        self.server.login(self.address, self.app_password)
        return self

    def send(self, msg):
        self.server.send_message(msg)

    def __exit__(self, *exc):
        try:
            self.server.quit()
        except Exception:
            pass


def compose_digest(items, to_addr, sender_name="Job mailer"):
    """One email to yourself listing new radar items: careers-site openings to apply to,
    and employee posts to DM for a referral."""
    jobs = [i for i in items if i["kind"] == "job"]
    refs = [i for i in items if i["kind"] == "referral"]
    lines = []
    if jobs:
        lines += [f"NEW OPENINGS ON CAREERS SITES ({len(jobs)}) - apply early, ideally today", ""]
        for i in jobs:
            posted = f" · posted {i['posted_on']}" if i["posted_on"] else ""
            lines += [f"• {i['company']} — {i['title']} ({i['city']}{posted})", f"  {i['url']}", ""]
    if refs:
        lines += [f"REFERRAL CHANCES ({len(refs)}) - people at these companies posting about hiring.",
                  "Comment or DM: one line on your fit, your resume, and the role you'd like to be referred for.", ""]
        for i in refs:
            lines += [f"• {i['company']} ({i['city']}) — {i['title']}", f"  {i['url']}", ""]
    msg = EmailMessage()
    msg["Subject"] = f"Job radar: {len(jobs)} new openings, {len(refs)} referral chances"
    msg["From"] = formataddr((sender_name, to_addr))
    msg["To"] = to_addr
    msg["Message-ID"] = make_msgid(domain=to_addr.split("@")[1])
    msg.set_content("\n".join(lines) + "\n")
    return msg
