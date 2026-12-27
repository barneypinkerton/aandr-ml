"""Offline tests for the daily blind-test email (src/daily_email.py): fake SMTP and IMAP, no network."""
import sys
from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default as default_policy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent))
import daily  # noqa: E402
import daily_email as de  # noqa: E402
from test_daily import env, q  # noqa: E402,F401  (env is a fixture)

ME = de.EmailSettings("me@example.com", "app-pass", "me@example.com")


class FakeSMTP:
    sent: list = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, password):
        assert (user, password) == (ME.sender, ME.password)

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


class FakeIMAP:
    def __init__(self, messages):
        self.messages = [m.as_bytes() if isinstance(m, EmailMessage) else m for m in messages]

    def login(self, *a):
        pass

    def select(self, box, readonly=False):
        assert readonly
        return "OK", [b"1"]

    def search(self, charset, criteria):
        assert de.SUBJECT in criteria
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.messages)))]

    def fetch(self, num, what):
        raw = self.messages[int(num) - 1]
        return "OK", [(num + b" (RFC822 {%d}" % len(raw), raw), b")"]

    def logout(self):
        pass


def smtp():
    return FakeSMTP()


def run_with_email(env, date="2027-01-01", log=None):
    FakeSMTP.sent = []
    lines = []
    p = env.make(date, email=ME, smtp_factory=smtp, imap_factory=lambda s: FakeIMAP([]),
                 log=lambda *a: lines.append(" ".join(map(str, a))))
    p.run()
    return p, lines


def reply_to(original: EmailMessage, body: str, sender="me@example.com") -> EmailMessage:
    r = EmailMessage()
    r["Subject"], r["From"], r["To"] = "Re: " + original["Subject"], sender, ME.sender
    r["Message-ID"], r["In-Reply-To"] = "<reply-1@example.com>", original["Message-ID"]
    quoted = "\n".join("> " + line for line in original.get_body(("plain",)).get_content().splitlines())
    r.set_content(f"{body}\n\nOn Fri, 1 Jan 2027 at 08:30, Me <me@example.com>\nwrote:\n{quoted}\n")
    return r


# --- reply parsing ------------------------------------------------------------------------------

def test_parse_reply_reads_common_ways_of_writing_a_rating():
    text = "1: 4 y great riffs\n2 2 n\n3) 5/5 yes\n4 - 3\n5: 4 nice\nThanks!\n9: 4"
    ratings, picks, unread = de.parse_reply(text, 6)
    assert ratings[1] == (4, 1, "great riffs")
    assert ratings[2] == (2, 0, None)
    assert ratings[3] == (5, 1, None)
    assert ratings[4] == (3, None, None)
    assert ratings[5] == (4, None, "nice")             # "nice" is a note, not a "no"
    assert picks == set() and unread == ["Thanks!", "9: 4"]


def test_parse_reply_reads_a_list_of_preferred_artists():
    for line in ("liked: 2, 5", "Liked 2 and 5", "picks: 2 5", "prefer 2 & 5"):
        ratings, picks, unread = de.parse_reply(line, 6)
        assert (ratings, picks, unread) == ({}, {2, 5}, []), line


def test_reply_text_drops_the_quoted_original():
    orig = EmailMessage()
    orig["Subject"], orig["Message-ID"] = "A&R blind test [daily-2027-01-01]", "<o@x>"
    orig.set_content("1. Someone\nFor example a line reading  1: 4 y")
    text = de.reply_text(reply_to(orig, "2: 3 n"))
    assert text == "2: 3 n"


# --- the email ----------------------------------------------------------------------------------

def test_daily_run_emails_the_blind_test_without_giving_anything_away(env):
    p, log = run_with_email(env)
    assert len(FakeSMTP.sent) == 1
    msg = FakeSMTP.sent[0]
    assert "[daily-2027-01-01]" in msg["Subject"] and msg[de.KIND_HEADER] == "blind"
    body = msg.get_body(("plain",)).get_content() + msg.get_body(("html",)).get_content()
    for leak in ("flagged", "random", "shortlist", "profile", "score", "similar", "chartmetric", "test-v1"):
        assert leak not in body.lower()
    names = [r[0] for r in q(env.conn, "SELECT a.name FROM blind_items b JOIN artists a USING (cm_id)")]
    assert all(n in body for n in names) and "https://music.apple.com/us/song/" in body
    assert [a.get_filename() for a in msg.iter_attachments()] == ["daily-2027-01-01.xlsx"]
    shortlisted = [r[0] for r in q(env.conn, "SELECT a.name FROM shortlist s JOIN artists a USING (cm_id)")]
    assert not any(n in line for n in shortlisted for line in log)      # the run log doesn't reveal them
    p.run(["email"])
    assert len(FakeSMTP.sent) == 1                                      # never sent twice


def test_inbox_records_a_reply_confirms_it_and_reads_it_only_once(env):
    run_with_email(env)
    original = FakeSMTP.sent[0]
    n = q(env.conn, "SELECT COUNT(*) FROM blind_items")[0][0]
    reply = reply_to(original, "1: 4 y love it\n2: 1 n\nliked: 3")
    FakeSMTP.sent = []
    box = FakeIMAP([original, reply])
    out = de.check_inbox(env.conn, ME, lambda s: box, smtp)
    assert out == {"replies": 1, "ratings": 2, "ignored": 0}
    got = {r["position"]: (r["rating"], r["follow"], r["notes"]) for r in q(
        env.conn, "SELECT b.position, r.* FROM ratings r JOIN blind_items b USING (item_id)")}
    assert got[1] == (4, 1, "love it") and got[2] == (1, 0, None) and got[3] == (None, 1, None)
    assert all(got[k] == (None, 0, None) for k in range(4, n + 1))
    confirm = FakeSMTP.sent[0].get_content()
    assert "Recorded 2 rating(s)" in confirm and "Preferred: 3" in confirm
    assert "Still to rate 1-5: " + ", ".join(map(str, range(3, n + 1))) in confirm
    assert FakeSMTP.sent[0]["In-Reply-To"] == reply["Message-ID"]
    box.messages.append(FakeSMTP.sent[0].as_bytes())                    # our confirmation lands in the inbox
    FakeSMTP.sent = []
    assert de.check_inbox(env.conn, ME, lambda s: box, smtp)["replies"] == 0 and FakeSMTP.sent == []


def test_a_later_reply_overwrites_and_picks_keep_existing_ratings(env):
    run_with_email(env)
    original = FakeSMTP.sent[0]
    de.record_reply(env.conn, "daily-2027-01-01", "1: 2 n", "<a>")
    de.record_reply(env.conn, "daily-2027-01-01", "liked: 1", "<b>")
    assert tuple(q(env.conn, "SELECT rating, follow FROM ratings WHERE item_id='daily-2027-01-01-1'")[0]) == (2, 1)
    de.record_reply(env.conn, "daily-2027-01-01", "1: 5 y", "<c>")
    assert tuple(q(env.conn, "SELECT rating, follow FROM ratings WHERE item_id='daily-2027-01-01-1'")[0]) == (5, 1)
    assert original is not None


def test_replies_from_other_addresses_are_ignored(env):
    run_with_email(env)
    stranger = reply_to(FakeSMTP.sent[0], "1: 5 y", sender="someone@else.com")
    out = de.check_inbox(env.conn, ME, lambda s: FakeIMAP([stranger]), smtp)
    assert out["ignored"] == 1 and q(env.conn, "SELECT COUNT(*) FROM ratings")[0][0] == 0


def test_two_unanswered_days_add_the_weekly_batch_notice(env):
    run_with_email(env, "2027-01-01")
    run_with_email(env, "2027-01-02")
    assert "weekly batch" not in FakeSMTP.sent[0].get_body(("plain",)).get_content()
    FakeSMTP.sent = []
    de.send_blind(env.conn, "daily-2027-01-02", ME, env.cfg.BLIND_DIR, smtp, force=True)   # 2 unanswered so far
    assert "since the last 2 tests" in FakeSMTP.sent[0].get_body(("plain",)).get_content()


def test_emailed_spreadsheet_can_be_filled_in_and_imported(env, tmp_path):
    from openpyxl import load_workbook
    run_with_email(env)
    path = env.cfg.BLIND_DIR / "daily-2027-01-01.xlsx"
    wb = load_workbook(path)
    ws = wb.active
    head = [c.value for c in ws[1]]
    ws.cell(2, head.index("Rating (1-5)") + 1, 4)
    ws.cell(2, head.index("Follow? (y/n)") + 1, "y")
    wb.save(tmp_path / "filled.xlsx")
    assert daily.import_ratings(env.conn, tmp_path / "filled.xlsx") == 1
    assert tuple(q(env.conn, "SELECT rating, follow FROM ratings")[0]) == (4, 1)


def test_failure_email_says_what_happened(tmp_path):
    log = tmp_path / "daily.log"
    log.write_text("line\n" * 50 + "Traceback: boom\n")
    msg = de.build_failure_email("daily-2027-01-05", "stopped", "day budget reached", log, ME)
    assert "stopped" in msg["Subject"] and "day budget reached" in msg.get_content()
    assert "Traceback: boom" in msg.get_content()


def test_no_email_settings_means_the_steps_skip(env):
    out = env.make().run(["inbox", "pull", "screen", "resolve", "embed", "score", "shortlist", "blind", "email"])
    assert "skipped" in out["inbox"]["email"] and "playlist" not in out["inbox"] and "skipped" in out["email"]


def test_settings_come_from_env(monkeypatch):
    monkeypatch.setenv("GMAIL_ADDRESS", "a@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh")
    monkeypatch.delenv("AANDR_EMAIL_TO", raising=False)
    assert de.email_settings() == de.EmailSettings("a@example.com", "abcdefgh", "a@example.com")
    monkeypatch.delenv("GMAIL_APP_PASSWORD")
    assert de.email_settings() is None
