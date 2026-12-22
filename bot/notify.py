"""Phone alerts (ntfy) and the daily email digest (Gmail)."""
import html
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests


def headline(l):
    beds = f"{l['beds']}BR" if l.get("beds") else "?BR"
    baths = f"/{l['baths']:g}BA" if l.get("baths") else ""
    where = (l.get("neighborhood") or l.get("source") or "").title()
    return f"${l['price']:,} · {beds}{baths} · {where}"


def tags(l):
    t = []
    t.append("in-unit W/D" if l.get("laundry") == "yes" else "on-site laundry" if l.get("laundry") == "onsite" else "W/D? confirm" if l.get("laundry") == "unknown" else "")
    t.append("cats OK" if l.get("cats") == "yes" else "cats? confirm" if l.get("cats") == "unknown" else "")
    t.append(f"{l['sqft']:,} sq ft" if l.get("sqft") else "")
    t.append("parking" if l.get("parking") == "yes" else "")
    t.append("dishwasher" if l.get("dishwasher") else "")
    t.append("sunny" if l.get("sunny") else "")
    t.append("quiet" if l.get("quiet") else "")
    t.append("maybe noisy" if l.get("noisy") else "")
    return [x for x in t if x]


def ntfy(topic, l, server="https://ntfy.sh"):
    if not topic:
        return False
    # Query parameters (not headers) so non-ASCII text survives.
    params = {"title": headline(l), "click": l["url"], "tags": "house", "priority": "high"}
    if l.get("images"):
        params["attach"] = l["images"][0]
    msg = f"{l.get('title', '')}\n{', '.join(tags(l))}\n{l.get('source')}"
    r = requests.post(f"{server}/{topic}", data=msg.encode("utf-8"), params=params, timeout=20)
    return r.ok


def ntfy_text(topic, title, message, server="https://ntfy.sh"):
    if topic:
        requests.post(f"{server}/{topic}", data=message.encode("utf-8"),
                      params={"title": title, "tags": "warning"}, timeout=20)


def _card(l):
    img = f'<img src="{html.escape(l["images"][0])}" width="160" style="border-radius:6px;display:block">' if l.get("images") else ""
    tg = " · ".join(tags(l))
    return f"""
<tr><td style="padding:12px 12px 12px 0;vertical-align:top;width:160px">{img}</td>
<td style="padding:12px 0;vertical-align:top;font-family:-apple-system,Segoe UI,sans-serif">
<div style="font-size:16px;font-weight:600"><a href="{html.escape(l['url'])}" style="color:#1a56db;text-decoration:none">{html.escape(headline(l))}</a></div>
<div style="font-size:14px;color:#333;margin:2px 0">{html.escape(l.get('title', ''))}</div>
<div style="font-size:13px;color:#666">{html.escape(tg)} · {html.escape(l.get('source', ''))}</div>
</td></tr>"""


def digest_html(groups, dashboard_url):
    parts = ['<meta charset="utf-8"><div style="font-family:-apple-system,Segoe UI,sans-serif;max-width:680px">']
    for title, items in groups:
        if not items:
            continue
        parts.append(f'<h2 style="font-size:18px;margin:24px 0 4px">{html.escape(title)} ({len(items)})</h2><table cellspacing="0" cellpadding="0">')
        parts.extend(_card(l) for l in items)
        parts.append("</table>")
    if dashboard_url:
        parts.append(f'<p style="margin-top:24px"><a href="{html.escape(dashboard_url)}">Open the dashboard</a> to see everything.</p>')
    parts.append("</div>")
    return "".join(parts)


def send_email(user, app_password, to, subject, body_html):
    if not (user and app_password and to):
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"SF Apartment Bot <{user}>"
    msg["To"] = to
    msg.attach(MIMEText(body_html, "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(user, app_password)
        s.sendmail(user, [a.strip() for a in to.split(",")], msg.as_string())
    return True
