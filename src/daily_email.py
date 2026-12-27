"""The daily blind-test email (PLAN.md, "Blind test"), sent and read over Gmail with an app password.

Each morning's run emails that day's blind test: the artists, shuffled, each with the Apple Music
songs that were embedded. Nothing else: no scores, no profile, no Chartmetric numbers, and no hint
of which were flagged. A spreadsheet with Rating / Follow? / Notes columns is attached.

Liking (from 2026-12-27): add a song by any artist you like to the "new music" playlist in Apple
Music. The next run reads the playlist (src/new_music.py) and records the like. Replies still work:

To rate, reply to the email with one line per artist, in any order, e.g.

    1: 4 y great riffs
    2: 2 n
    3 5 yes

(item number, rating 1-5, follow y/n, optional notes), or just pick the ones you preferred:

    liked: 2, 5

which records 2 and 5 as "follow" and the rest as "no follow", without ratings (add those later by
replying again). The next run reads replies over IMAP,
records the ratings and replies with what it recorded. Replying again overwrites earlier ratings.
Only replies from the recipient address are read.

Credentials live in .env (gitignored; the repo is public), as in discogs-ml:

    GMAIL_ADDRESS=...         # account the email is sent from (and whose inbox is read)
    GMAIL_APP_PASSWORD=...    # Google app password, not your login
    AANDR_EMAIL_TO=...        # optional; defaults to GMAIL_ADDRESS
"""
from __future__ import annotations

import datetime as dt
import email
import html
import imaplib
import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import make_msgid, parseaddr
from pathlib import Path

SMTP_HOST, SMTP_PORT, IMAP_HOST = "smtp.gmail.com", 465, "imap.gmail.com"
SUBJECT = "A&R blind test"
KIND_HEADER = "X-Aandr-Kind"          # set on everything we send, so our own emails are never parsed
RUN_TAG = re.compile(r"\[((?:daily|rehearsal|test)-\d{4}-\d{2}-\d{2})\]")
RATING_LINE = re.compile(
    r"^\s*#?(\d{1,2})\s*[:.)=\-–]?\s*([1-5])(?:\s*/\s*5)?(?![\d.])\s*[,;:\-–]?\s*"
    r"(?:(y|yes|n|no)\b)?[\s,;:\-–]*(.*?)\s*$", re.IGNORECASE)
PICKS_LINE = re.compile(r"^\s*(?:liked?|picks?|preferred|prefer|keep|follow)\s*[:\-]?\s*((?:\d{1,2}[\s,&]*(?:and\s+)?)+)\s*$",
                        re.IGNORECASE)
_XLSX = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@dataclass
class EmailSettings:
    sender: str
    password: str
    recipient: str


def email_settings() -> EmailSettings | None:
    """Gmail settings from the environment (.env); None if email isn't set up."""
    sender = os.environ.get("GMAIL_ADDRESS", "").strip()
    password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not sender or not password:
        return None
    return EmailSettings(sender, password, os.environ.get("AANDR_EMAIL_TO", "").strip() or sender)


# --- what goes in the email -----------------------------------------------------------------------

def blind_items(conn, run_id: str) -> list[dict]:
    """The run's blind-test items: position, item_id, artist and the embedded songs' Apple links."""
    out = []
    for it in conn.execute("SELECT b.item_id, b.position, b.cm_id, a.name FROM blind_items b "
                           "JOIN artists a USING (cm_id) WHERE b.run_id=? ORDER BY b.position", (run_id,)):
        songs = [(t["name"], f"https://music.apple.com/{(t['storefront'] or 'us').lower()}/song/{t['apple_song_id']}")
                 for t in conn.execute("SELECT name, storefront, apple_song_id FROM tracks WHERE cm_id=? AND active=1 "
                                       "AND status='ok' AND kept=1 AND apple_song_id IS NOT NULL ORDER BY position",
                                       (it["cm_id"],))]
        out.append({"item_id": it["item_id"], "position": it["position"], "artist": it["name"], "songs": songs})
    return out


def _label(run_id: str) -> tuple[str, dt.date]:
    kind, date = run_id.split("-", 1)
    return ("" if kind == "daily" else f"{kind.upper()} "), dt.date.fromisoformat(date)


def write_blind_xlsx(items: list[dict], path: Path) -> Path:
    """The test as a spreadsheet: song links, and Rating / Follow? / Notes to fill in."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = "Blind test"
    n_songs = max([len(i["songs"]) for i in items] + [1])
    ws.append(["#", "Artist"] + [f"Song {k}" for k in range(1, n_songs + 1)]
              + ["Rating (1-5)", "Follow? (y/n)", "Notes", "Item ID"])
    link = Font(color="0563C1", underline="single")
    for it in items:
        ws.append([it["position"], it["artist"]] + [s[0] for s in it["songs"]]
                  + [""] * (n_songs - len(it["songs"])) + ["", "", "", it["item_id"]])
        for k, (_, url) in enumerate(it["songs"]):
            c = ws.cell(ws.max_row, 3 + k)
            c.hyperlink, c.font = url, link
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F2937")
    r_col, f_col = 3 + n_songs, 4 + n_songs
    yellow = PatternFill("solid", fgColor="FEF9C3")
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=True)
        for col in (r_col, f_col, f_col + 1):
            row[col - 1].fill = yellow
    widths = [4, 24] + [26] * n_songs + [12, 13, 34, 22]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    if ws.max_row > 1:
        for col, formula in ((r_col, '"1,2,3,4,5"'), (f_col, '"y,n"')):
            dv = DataValidation(type="list", formula1=formula, allow_blank=True)
            ws.add_data_validation(dv)
            letter = get_column_letter(col)
            dv.add(f"{letter}2:{letter}{ws.max_row}")
    ws.freeze_panes = "C2"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def _new(settings: EmailSettings, subject: str, kind: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, settings.sender, settings.recipient
    msg["Message-ID"] = make_msgid(domain="aandr-ml.local")
    msg[KIND_HEADER] = kind
    return msg


def build_blind_email(items: list[dict], run_id: str, settings: EmailSettings, *,
                      attachment: Path | None = None, notes: list[str] = ()) -> EmailMessage:
    prefix, day = _label(run_id)
    n = len(items)
    msg = _new(settings, f"{prefix}{SUBJECT}: {n} artists to rate — {day:%a %d %b} [{run_id}]", "blind")
    how = ('Like one? Add any of their songs to your "new music" playlist in Apple Music. That\'s all: '
           "the next run picks it up. (Optional: reply with ratings, one line per artist, e.g.  1: 4 y great riffs)")
    plain = [f"{n} artists to rate today. Listen without looking them up first.", ""]
    rows = []
    e = html.escape
    for it in items:
        plain.append(f"{it['position']}. {it['artist']}")
        plain += [f"   {name}: {url}" for name, url in it["songs"]] or ["   (no song links)"]
        plain.append("")
        links = "<br>".join(f'<a href="{e(url)}">▶ {e(name)}</a>' for name, url in it["songs"])
        rows.append(f"<tr><td valign='top'><b>{it['position']}</b></td><td valign='top'><b>{e(it['artist'])}</b></td>"
                    f"<td>{links}</td></tr>")
    plain += [how, *notes]
    msg.set_content("\n".join(plain))
    th = "style='text-align:left;padding:6px 8px;background:#1f2937;color:#fff'"
    extra = "".join(f"<p style='color:#92400e'>{e(x)}</p>" for x in notes)
    msg.add_alternative(
        "<div style='font-family:-apple-system,Segoe UI,sans-serif;font-size:14px;color:#111'>"
        f"<p>{n} artists to rate today. Listen without looking them up first.</p>"
        f"<table style='border-collapse:collapse' cellpadding='6'><tr><th {th}>#</th><th {th}>Artist</th>"
        f"<th {th}>Songs</th></tr>" + "".join(rows) + "</table>"
        "<p><b>Like one?</b> Add any of their songs to your <b>new music</b> playlist in Apple Music. "
        "That's all: the next run picks it up.</p>"
        "<p style='color:#6b7280'>Optional: reply with ratings, one line per artist, e.g. "
        "<code>1: 4 y great riffs</code>, or fill in the attached spreadsheet.</p>" + extra + "</div>",
        subtype="html")
    if attachment is not None and Path(attachment).is_file():
        msg.add_attachment(Path(attachment).read_bytes(), maintype=_XLSX[0], subtype=_XLSX[1],
                           filename=Path(attachment).name)
    return msg


def build_failure_email(run_id: str, status: str, error: str | None, log_path: Path | None,
                        settings: EmailSettings, lines: int = 30) -> EmailMessage:
    prefix, day = _label(run_id)
    msg = _new(settings, f"{prefix}A&R daily run {status} — {day:%a %d %b}", "failure")
    tail = Path(log_path).read_text(errors="replace").splitlines()[-lines:] if log_path and Path(log_path).is_file() else []
    msg.set_content(f"The daily run {run_id} {status} and no blind test was sent.\n\nError: {error or '?'}\n\n"
                    "Re-run it with: python src/daily.py run   (it continues where it stopped)\n\n"
                    + (f"Last {len(tail)} log lines:\n\n" + "\n".join(tail) if tail else ""))
    return msg


def send(msg: EmailMessage, settings: EmailSettings, smtp_factory=None) -> None:
    factory = smtp_factory or (lambda: smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context(),
                                                        timeout=60))
    with factory() as s:
        s.login(settings.sender, settings.password)
        s.send_message(msg)


def _record_sent(conn, msg: EmailMessage, run_id: str, kind: str) -> None:
    conn.execute("INSERT OR REPLACE INTO sent_emails VALUES (?,?,?,?)",
                 (msg["Message-ID"], run_id, kind, dt.datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def unanswered_streak(conn, kind: str = "daily") -> int:
    """How many of the most recent blind tests (of this kind) had no response: no ratings, and no song
    added to the "new music" playlist since that test was emailed (a day with no likes is normal, so
    any playlist activity counts as having listened)."""
    streak = 0
    for run_id, sent in conn.execute("SELECT run_id, MIN(sent_at) FROM sent_emails WHERE kind='blind' AND run_id LIKE ? "
                                     "GROUP BY run_id ORDER BY run_id DESC", (f"{kind}-%",)).fetchall():
        if conn.execute("SELECT 1 FROM ratings r JOIN blind_items b USING (item_id) WHERE b.run_id=?",
                        (run_id,)).fetchone():
            break
        if conn.execute("SELECT 1 FROM playlist_tracks WHERE added_at >= ?", (sent,)).fetchone():
            break
        streak += 1
    return streak


def send_blind(conn, run_id: str, settings: EmailSettings, sheet_dir: Path, smtp_factory=None,
               force: bool = False) -> dict:
    if not force and conn.execute("SELECT 1 FROM sent_emails WHERE run_id=? AND kind='blind'", (run_id,)).fetchone():
        return {"already_sent": True}
    items = blind_items(conn, run_id)
    if not items:
        return {"skipped": "no blind-test items for this run"}
    kind = run_id.split("-", 1)[0]
    notes = []
    streak = unanswered_streak(conn, kind)
    if streak >= 2:
        notes.append(f"Nothing added to new music since the last {streak} tests: the plan switches to a weekly "
                     "batch of 10 after two missed days. Earlier tests still count if you add their artists now.")
    xlsx = write_blind_xlsx(items, Path(sheet_dir) / f"{run_id}.xlsx")
    msg = build_blind_email(items, run_id, settings, attachment=xlsx, notes=notes)
    send(msg, settings, smtp_factory)
    _record_sent(conn, msg, run_id, "blind")
    return {"sent": len(items), "to": "recipient"}


# --- reading replies ------------------------------------------------------------------------------

def reply_text(msg) -> str:
    """The new text of a reply: plain-text body, with the quoted original cut off."""
    part = msg.get_body(preferencelist=("plain", "html"))
    text = part.get_content() if part is not None else ""
    if part is not None and part.get_content_subtype() == "html":
        text = html.unescape(re.sub(r"<[^>]+>", "\n", re.sub(r"(?i)<br\s*/?>", "\n", text)))
    text = re.split(r"\n\s*On [^\n]*(?:\n[^\n]*)?wrote:\s*\n", "\n" + text, maxsplit=1)[0]
    text = re.split(r"\n-{2,}\s*Original Message", text, maxsplit=1)[0]
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">")).strip()


def parse_reply(text: str, n_items: int):
    """({position: (rating, follow 1/0/None, notes)}, picks: set of positions from a "liked: 2, 5" line,
    and the non-empty lines that couldn't be read)."""
    ratings, picks, unread = {}, set(), []
    for line in text.splitlines():
        if not line.strip():
            continue
        pm = PICKS_LINE.match(line)
        if pm:
            nums = {int(x) for x in re.findall(r"\d+", pm.group(1))}
            if nums and all(1 <= x <= n_items for x in nums):
                picks |= nums
                continue
        m = RATING_LINE.match(line)
        if not m or not 1 <= int(m.group(1)) <= n_items:
            unread.append(line.strip())
            continue
        follow = m.group(3)
        ratings[int(m.group(1))] = (int(m.group(2)), None if not follow else int(follow.lower().startswith("y")),
                                    m.group(4) or None)
    return ratings, picks, unread


def _imap(settings: EmailSettings):
    return imaplib.IMAP4_SSL(IMAP_HOST)


def check_inbox(conn, settings: EmailSettings, imap_factory=None, smtp_factory=None, days: int = 21,
                confirm: bool = True) -> dict:
    """Read new replies to blind-test emails, record their ratings and confirm what was recorded."""
    box = (imap_factory or _imap)(settings)
    box.login(settings.sender, settings.password)
    try:
        box.select("INBOX", readonly=True)
        since = (dt.date.today() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
        typ, data = box.search(None, f'(SUBJECT "{SUBJECT}" SINCE {since})')
        nums = data[0].split() if typ == "OK" and data and data[0] else []
        out = {"replies": 0, "ratings": 0, "ignored": 0}
        for num in nums:
            typ, parts = box.fetch(num, "(RFC822)")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if raw is None:
                continue
            msg = email.message_from_bytes(raw, policy=default_policy)
            mid = msg.get("Message-ID") or f"<no-id-{num.decode()}>"
            if msg.get(KIND_HEADER) or conn.execute(
                    "SELECT 1 FROM sent_emails WHERE message_id=? UNION SELECT 1 FROM email_replies WHERE message_id=?",
                    (mid, mid)).fetchone():
                continue                                      # one of ours, or already read
            tag = RUN_TAG.search(msg.get("Subject", ""))
            sender = parseaddr(msg.get("From", ""))[1].lower()
            if not tag or sender != settings.recipient.lower():
                out["ignored"] += 1
                continue
            got = record_reply(conn, tag.group(1), reply_text(msg), mid)
            out["replies"] += 1
            out["ratings"] += got["recorded"]
            if confirm:
                c = build_confirmation(msg, tag.group(1), got, settings)
                send(c, settings, smtp_factory)
                _record_sent(conn, c, tag.group(1), "confirm")
        return out
    finally:
        try:
            box.logout()
        except Exception:
            pass


def record_reply(conn, run_id: str, text: str, message_id: str) -> dict:
    items = {r["position"]: r["item_id"] for r in conn.execute(
        "SELECT position, item_id FROM blind_items WHERE run_id=?", (run_id,))}
    ratings, picks, unread = parse_reply(text, len(items))
    now = dt.datetime.now().isoformat(timespec="seconds")
    if picks:  # "liked: 2, 5": follow for those, no follow for the rest; existing ratings are kept
        for pos, item_id in items.items():
            if pos in ratings:
                continue
            follow = int(pos in picks)
            if conn.execute("UPDATE ratings SET follow=?, rated_at=? WHERE item_id=?", (follow, now, item_id)).rowcount == 0:
                conn.execute("INSERT INTO ratings (item_id, rating, follow, notes, rated_at, source) "
                             "VALUES (?,?,?,?,?,?)", (item_id, None, follow, None, now, "reply"))
    for pos, (rating, follow, notes) in ratings.items():
        conn.execute("INSERT OR REPLACE INTO ratings (item_id, rating, follow, notes, rated_at, source) "
                     "VALUES (?,?,?,?,?,?)", (items[pos], rating, follow, notes, now, "reply"))
    conn.execute("INSERT OR REPLACE INTO email_replies VALUES (?,?,?,?,?)",
                 (message_id, run_id, now, len(ratings) + len(picks), "\n".join(unread) or None))
    conn.commit()
    rated = {r[0] for r in conn.execute("SELECT b.position FROM ratings r JOIN blind_items b USING (item_id) "
                                        "WHERE b.run_id=? AND r.rating IS NOT NULL", (run_id,))}
    return {"recorded": len(ratings), "ratings": ratings, "picks": sorted(picks), "n_items": len(items),
            "unread": unread, "still_to_rate": sorted(set(items) - rated)}


def build_confirmation(reply, run_id: str, got: dict, settings: EmailSettings) -> EmailMessage:
    subj = reply.get("Subject", "")
    msg = _new(settings, subj if subj.lower().startswith("re:") else f"Re: {subj}", "confirm")
    if reply.get("Message-ID"):
        msg["In-Reply-To"] = msg["References"] = reply["Message-ID"]
    lines = [f"Recorded {got['recorded']} rating(s) for {run_id}" + (":" if got["ratings"] else ".")]
    if got.get("picks"):
        lines.insert(0, f"Preferred: {', '.join(map(str, got['picks']))} (recorded as follow; the other "
                        f"{got['n_items'] - len(got['picks'])} as no follow).")
    for pos, (rating, follow, notes) in sorted(got["ratings"].items()):
        f = {1: "follow", 0: "no follow", None: "follow not given"}[follow]
        lines.append(f"  {pos}: {rating}/5, {f}" + (f" ({notes})" if notes else ""))
    if got["unread"]:
        lines += ["", "Couldn't read these lines (use: number, rating 1-5, y/n, notes):"] + [f"  {u}" for u in got["unread"]]
    lines += ["", "Still to rate 1-5: " + (", ".join(map(str, got["still_to_rate"])) or "none, all done.")]
    msg.set_content("\n".join(lines))
    return msg
