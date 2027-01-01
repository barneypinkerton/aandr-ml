"""The daily job (PLAN.md): growth lists -> pool -> Apple match -> embed -> score -> shortlist -> blind test.

Each step reads and writes data/aandr.db, so a run can be stopped and re-run on the same day without
paying twice: lists already pulled, artists already matched or embedded, and scores already made are
skipped. Artists seen on earlier days are not matched or embedded again.

Credits are spent only by: the growth lists (25 a day), Chartmetric IDs for name-search results that
are ambiguous or not found (the ID rule, 2026-12-18), and one ID check per artist before it is shown
(shortlist and blind test). Every call goes through chartmetric.Chartmetric's budgets and STOP file.

    python src/daily.py run                       # today's daily run
    python src/daily.py run --kind rehearsal      # a full run kept apart from the study's data
    python src/daily.py run --no-credits          # free steps only (no pull, no IDs, no blind test)
    python src/daily.py run --max-credits 150     # lower this run's credit cap
    python src/daily.py status                    # what today's run has done so far
    python src/daily.py likes                     # record likes from the "new music" playlist now
    python src/daily.py ratings data/blind/<file>.csv   # load filled-in blind-test ratings
"""
import argparse
import csv
import datetime as dt
import os
import random
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import apple_music as am  # noqa: E402
import chartmetric as cm  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
from db import dumps, loads  # noqa: E402
from embed import prune_outliers  # noqa: E402

STEPS = ["inbox", "pull", "screen", "resolve", "embed", "score", "shortlist", "blind", "email", "export"]
SCORABLE = {"ok", "genre_mismatch", "alias"}   # alias is scored but never shown (needs a human check)
LOCK = config.DATA / "ops" / "daily.lock"


class NoCredits(Exception):
    """A step needed a Chartmetric call in a --no-credits run."""


class Pipeline:
    def __init__(self, conn, run_date: str, profiles, kind: str = "daily", client_factory=None,
                 apple=am, analyser=None, cfg=config, log=print, call_log=cm.CALL_LOG,
                 email=None, smtp_factory=None, imap_factory=None, likes=None, export_dir=None):
        self.conn, self.date, self.kind, self.profiles = conn, run_date, kind, profiles
        self.email_settings, self._smtp, self._imap = email, smtp_factory, imap_factory
        self.export_dir = export_dir
        self._likes = likes  # callable(conn) -> dict: reads the "new music" playlist (new_music.check_playlist)
        self.call_log, self._counted = call_log, 0
        self._client_factory, self._client = client_factory, None
        self.apple, self._analyser, self.cfg, self.log = apple, analyser, cfg, log
        self.version = profiles.version
        self.run_id = self._start_run()
        self.in_profile = {am._artist_key(p.strip()) for ts in profiles.tracks.values() for t in ts
                           for p in am._ARTIST_SPLIT_RE.split(t.split(" - ")[0]) if p.strip()}

    # --- plumbing ---------------------------------------------------------------------------------
    @property
    def credits_allowed(self) -> bool:
        return self._client_factory is not None

    @property
    def client(self):
        if self._client is None:
            if self._client_factory is None:
                raise NoCredits("this run was started with --no-credits")
            self._client = self._client_factory(self.run_id)
        return self._client

    @property
    def analyser(self):
        if self._analyser is None:
            from embed import Analyser
            self._analyser = Analyser(self.cfg.AUDIO_CACHE, delete_after=self.cfg.DELETE_AUDIO_AFTER_EMBED)
        return self._analyser

    def _start_run(self) -> str:
        row = self.conn.execute("SELECT run_id FROM runs WHERE run_date=? AND kind=?",
                                (self.date, self.kind)).fetchone()
        if row:
            self.conn.execute("UPDATE runs SET status='running', error=NULL WHERE run_id=?", (row[0],))
            self.conn.commit()
            return row[0]
        run_id = f"{self.kind}-{self.date}"
        self.conn.execute("INSERT INTO runs (run_id, run_date, kind, started_at, status, profile_version) "
                          "VALUES (?,?,?,?,?,?)", (run_id, self.date, self.kind, db.now(), "running", self.version))
        self.conn.commit()
        return run_id

    def _set(self, **kw):
        cols = ", ".join(f"{k}=?" for k in kw)
        self.conn.execute(f"UPDATE runs SET {cols} WHERE run_id=?", (*kw.values(), self.run_id))
        self.conn.commit()

    def run(self, steps=STEPS) -> dict:
        summary = {}
        try:
            for step in steps:
                self._set(step=step)
                self.log(f"== {step}")
                summary[step] = getattr(self, step)()
                self.log(f"   {summary[step]}")
        except (cm.BudgetExceeded, cm.CreditsExhausted) as exc:
            self._finish("stopped", str(exc))
            raise
        except BaseException as exc:
            self._finish("failed", repr(exc)[:500])
            raise
        self._finish("done")
        return summary

    def _finish(self, status: str, error: str | None = None):
        spent = (self._client.used["run"] if self._client is not None else 0) - self._counted
        self._counted += spent
        prev = self.conn.execute("SELECT credits FROM runs WHERE run_id=?", (self.run_id,)).fetchone()[0] or 0
        self._set(status=status, error=error, finished_at=db.now(), credits=prev + spent)
        if self.call_log is not None:
            db.load_call_log(self.conn, cm.read_log(self.call_log))

    # --- genres -----------------------------------------------------------------------------------
    def genre_names(self) -> dict[int, str]:
        rows = self.conn.execute("SELECT tag_id, name FROM genres").fetchall()
        if not rows:
            snap = self.cfg.GENRES_SNAPSHOT
            if Path(snap).exists():
                body = loads(Path(snap).read_text())
                genres = (body.get("body", body) or {}).get("obj") or []
            else:
                genres = self.client.genres()
            self.conn.executemany("INSERT OR REPLACE INTO genres VALUES (?,?)",
                                  [(g["id"], g.get("name")) for g in genres if g.get("id") is not None])
            self.conn.commit()
            rows = self.conn.execute("SELECT tag_id, name FROM genres").fetchall()
        return {r[0]: r[1] for r in rows}

    def pool_genre_ids(self) -> dict[str, int]:
        ids = cm.genre_ids(cm.POOL_GENRES, [{"id": k, "name": v} for k, v in self.genre_names().items()])
        missing = [g for g in cm.POOL_GENRES if g not in ids]
        if missing:
            self.log(f"   WARNING: no Chartmetric genre ID for {missing}")
        return ids

    # --- step 1: growth lists (1 credit each) -----------------------------------------------------
    def pull(self) -> dict:
        gids = self.pool_genre_ids()
        done = {(r[0], r[1]) for r in self.conn.execute(
            "SELECT tag_id, metric FROM list_pulls WHERE run_id=? AND error IS NULL", (self.run_id,))}
        todo = [(tid, m) for tid in gids.values() for m in cm.GROWTH_METRICS if (tid, m) not in done]
        if todo and not self.credits_allowed:
            return {"skipped": f"{len(todo)} lists not pulled (--no-credits)", "already": len(done)}
        errors = 0
        for tid, metric in todo:
            try:
                out = self.client.growth_list(metric, tag_id=tid, limit=self.cfg.LIST_LIMIT,
                                              min_listeners=self.cfg.MIN_LISTENERS, keep_stages=None)
            except cm.ChartmetricError as exc:
                errors += 1
                self.conn.execute("INSERT OR REPLACE INTO list_pulls VALUES (?,?,?,?,?,?,?)",
                                  (self.run_id, tid, metric, db.now(), None, None, str(exc)[:300]))
                self.conn.commit()
                continue
            self.store_list(tid, metric, out["rows"], out["total"])
        return {"pulled": len(todo) - errors, "already": len(done), "errors": errors}

    def store_list(self, tag_id: int, metric: str, rows: list[dict], total=None, pulled_at=None):
        for rank, r in enumerate(rows, 1):
            cid = int(r["cm_artist"])
            stage = (r.get("career_status") or {}).get("stage")
            self.conn.execute("INSERT OR REPLACE INTO list_rows VALUES (?,?,?,?,?,?,?)",
                              (self.run_id, tag_id, metric, rank, cid, stage, dumps(r)))
            self.conn.execute(
                "INSERT INTO artists VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(cm_id) DO UPDATE SET "
                "name=excluded.name, country=excluded.country, career_stage=excluded.career_stage, "
                "genres=excluded.genres, top_genre_ids=excluded.top_genre_ids, "
                "first_seen=MIN(first_seen, excluded.first_seen), last_seen=MAX(last_seen, excluded.last_seen)",
                (cid, r.get("name"), r.get("code2"), stage, r.get("genres"),
                 dumps(cm.top_genre_ids(r, 50)), self.date, self.date))
            self.conn.executemany("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?)",
                                  [(self.date, cid, k, v) for k, v in db.numeric_fields(r).items()])
        self.conn.execute("INSERT OR REPLACE INTO list_pulls VALUES (?,?,?,?,?,?,?)",
                          (self.run_id, tag_id, metric, pulled_at or db.now(), len(rows), total, None))
        self.conn.commit()

    # --- step 2: career stage + genre screen (free) -----------------------------------------------
    def screen(self) -> dict:
        accepted = set(self.pool_genre_ids().values())
        by_artist = defaultdict(list)
        for r in self.conn.execute("SELECT cm_id, tag_id, metric, rank, career_stage, row_json FROM list_rows "
                                   "WHERE run_id=?", (self.run_id,)):
            by_artist[r["cm_id"]].append(r)
        kept = 0
        for cid, rs in by_artist.items():
            row = loads(rs[0]["row_json"])
            stage = rs[0]["career_stage"]
            ok = stage in cm.KEEP_CAREER_STAGES and cm.passes_genre_screen(row, accepted)
            kept += ok
            lists = [{"tag_id": r["tag_id"], "metric": r["metric"], "rank": r["rank"]} for r in rs]
            self.conn.execute("INSERT OR REPLACE INTO pool VALUES (?,?,?,?,?,?,?)",
                              (self.run_id, cid, len({(x["tag_id"], x["metric"]) for x in lists}),
                               min(x["rank"] for x in lists), dumps(lists), stage, int(ok)))
        self.conn.commit()
        return {"artists": len(by_artist), "in_pool": kept, "screened_out": len(by_artist) - kept}

    def candidates(self) -> list[int]:
        return [r[0] for r in self.conn.execute(
            "SELECT cm_id FROM pool WHERE run_id=? AND passes_screen=1 ORDER BY best_rank, cm_id", (self.run_id,))]

    # --- step 3: Apple Music match (name search free; IDs only by the ID rule) --------------------
    def resolve(self) -> dict:
        todo = [c for c in self.candidates() if not self.conn.execute(
            "SELECT 1 FROM matches WHERE cm_id=? AND status!='error'", (c,)).fetchone()]
        counts = defaultdict(int)
        for i, cid in enumerate(todo, 1):
            counts[self.resolve_artist(cid)] += 1
            if i % 50 == 0:
                self.log(f"   resolved {i}/{len(todo)}")
        return {"new_artists": len(todo), **dict(counts)}

    def _artist(self, cid: int):
        return self.conn.execute("SELECT * FROM artists WHERE cm_id=?", (cid,)).fetchone()

    def _ids(self, cid: int):
        return self.conn.execute("SELECT * FROM artist_ids WHERE cm_id=?", (cid,)).fetchone()

    def _match(self, cid: int):
        return self.conn.execute("SELECT * FROM matches WHERE cm_id=?", (cid,)).fetchone()

    def _find(self, a, artist_id=None) -> dict:
        names = self.genre_names()
        genres = [names.get(g, "") for g in (loads(a["top_genre_ids"]) or [])]
        try:
            return self.apple.find_artist_tracks(a["name"], n=self.cfg.SONGS_PER_ARTIST, country=a["country"],
                                                 genres=genres, artist_id=artist_id)
        except am.AppleMusicUnavailable as exc:
            return {"status": "error", "artist_id": None, "apple_artist": None, "storefront": None,
                    "tracks": [], "error": str(exc)[:200]}

    def buy_ids(self, cid: int, why: str):
        row = self._ids(cid)
        if row is not None:
            return row
        try:
            got = self.client.artist_ids(cid)
            vals = (cid, _str(got.get("itunes_artist_id")), _str(got.get("spotify_artist_id")), db.now(), why, None)
        except cm.ChartmetricError as exc:
            vals = (cid, None, None, db.now(), why, str(exc)[:300])
        self.conn.execute("INSERT OR REPLACE INTO artist_ids VALUES (?,?,?,?,?,?)", vals)
        self.conn.commit()
        return self._ids(cid)

    def resolve_artist(self, cid: int) -> str:
        a = self._artist(cid)
        if am._artist_key(a["name"] or "") in self.in_profile:
            self.save_match(cid, {"status": "in_profile", "tracks": []}, None, None)
            return "in_profile"
        ids = self._ids(cid)
        if ids is None:
            m = self._find(a)
            if m["status"] == "error" or m["status"] not in self.cfg.BUY_IDS_FOR:
                self.save_match(cid, m, "name_search", None)
                return m["status"]
            if not self.credits_allowed:
                self.save_match(cid, m, "name_search", None)
                return m["status"] + " (ID not bought)"
            ids = self.buy_ids(cid, why=m["status"])
            if not ids["itunes_artist_id"]:
                self.save_match(cid, m, "name_search", "cm_none")
                return m["status"]
        if not ids["itunes_artist_id"]:
            m = self._find(a)
            self.save_match(cid, m, "name_search", "cm_none")
            return m["status"]
        m = self._find(a, artist_id=ids["itunes_artist_id"])
        if m.get("artist_id") == ids["itunes_artist_id"]:
            self.save_match(cid, m, "chartmetric", "match")
        else:  # Chartmetric's Apple ID has no songs in these storefronts: the matcher fell back to search
            self.save_match(cid, m, "name_search", "cm_empty")
        return m["status"]

    def save_match(self, cid: int, m: dict, id_source, id_check, prev=None):
        self.conn.execute("INSERT OR REPLACE INTO matches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          (cid, m["status"], _str(m.get("artist_id")), m.get("apple_artist"), m.get("storefront"),
                           id_source, id_check, prev, dumps(m.get("candidates")), db.now(), self.run_id))
        self.conn.execute("UPDATE tracks SET active=0 WHERE cm_id=?", (cid,))
        self.conn.executemany(
            "INSERT INTO tracks (cm_id, apple_song_id, name, preview_url, storefront, position) VALUES (?,?,?,?,?,?)",
            [(cid, _str(t.get("track_id")), t.get("name"), t.get("preview_url"), m.get("storefront"), i)
             for i, t in enumerate(m.get("tracks") or [])])
        self.conn.commit()

    # --- step 4: embeddings and style labels (free, slow) -----------------------------------------
    def embed(self) -> dict:
        todo = [r[0] for r in self.conn.execute(
            "SELECT DISTINCT cm_id FROM tracks WHERE active=1 AND status IS NULL ORDER BY cm_id")]
        n = 0
        for i, cid in enumerate(todo, 1):
            n += self.embed_artist(cid)
            if i % 25 == 0:
                self.log(f"   embedded {i}/{len(todo)} artists")
        return {"artists": len(todo), "songs": n}

    def embed_artist(self, cid: int) -> int:
        n = 0
        for t in self.conn.execute("SELECT track_pk, preview_url FROM tracks WHERE cm_id=? AND active=1 "
                                   "AND status IS NULL", (cid,)).fetchall():
            emb, probs = self.analyser.analyse(t["preview_url"]) if t["preview_url"] else (None, None)
            self.conn.execute("UPDATE tracks SET status=?, embedding=?, style_probs=?, top_styles=?, embedded_at=? "
                              "WHERE track_pk=?",
                              ("ok" if emb is not None else "failed", db.to_blob(emb), db.to_blob(probs),
                               dumps(self.analyser.top_styles(probs, 4)), db.now(), t["track_pk"]))
            n += emb is not None
        rows = self._embedded(cid)
        keep, _ = prune_outliers([db.from_blob(r["embedding"]) for r in rows]) if rows else ([], None)
        for k, r in enumerate(rows):
            self.conn.execute("UPDATE tracks SET kept=? WHERE track_pk=?", (int(k in keep), r["track_pk"]))
        self.conn.commit()
        return n

    def _embedded(self, cid: int, kept_only=False):
        q = "SELECT * FROM tracks WHERE cm_id=? AND active=1 AND status='ok'" + (" AND kept=1" if kept_only else "")
        return self.conn.execute(q + " ORDER BY position", (cid,)).fetchall()

    # --- step 5: taste scores (free) --------------------------------------------------------------
    def score(self) -> dict:
        todo = [c for c in self.candidates()
                if (m := self._match(c)) is not None and m["status"] in SCORABLE
                and not self.conn.execute("SELECT 1 FROM scores WHERE cm_id=? AND profile_version=?",
                                          (c, self.version)).fetchone()]
        by = defaultdict(int)
        for cid in todo:
            by[self.score_artist(cid) or "no audio"] += 1
        return {"scored": len(todo), **dict(by)}

    def score_artist(self, cid: int):
        return score_artist(self.conn, self.profiles, self.analyser, cid)

    # --- ID check before anything is shown (1 credit per artist, once) ----------------------------
    def verify(self, cid: int):
        """Confirm the Apple match against Chartmetric's Apple ID; re-match, re-embed and re-score if
        they differ. Returns the match's id_check, or None in a --no-credits run."""
        m = self._match(cid)
        if m["id_check"] in self.cfg.CONFIRMED_ID | self.cfg.UNCONFIRMABLE_ID:
            return m["id_check"]
        if not self.credits_allowed and self._ids(cid) is None:
            return None
        ids = self.buy_ids(cid, why="check")
        x = ids["itunes_artist_id"]
        if not x:
            check = "cm_none"
        elif x == m["apple_artist_id"]:
            check = "match"
        else:
            new = self._find(self._artist(cid), artist_id=x)
            if new.get("artist_id") == x and new["status"] == "ok" and new["tracks"]:
                self.save_match(cid, new, "chartmetric", "replaced", prev=m["apple_artist_id"])
                self.embed_artist(cid)
                self.score_artist(cid)
                return "replaced"
            check = "cm_empty"
        self.conn.execute("UPDATE matches SET id_check=? WHERE cm_id=?", (check, cid))
        self.conn.commit()
        return check

    def showable(self, cid: int, require_check=True) -> bool:
        m = self._match(cid)
        s = self.conn.execute("SELECT profile FROM scores WHERE cm_id=? AND profile_version=?",
                              (cid, self.version)).fetchone()
        if m is None or s is None or s["profile"] is None or m["status"] not in self.cfg.SHOWABLE_STATUS:
            return False
        if not self.conn.execute("SELECT 1 FROM tracks WHERE cm_id=? AND active=1 AND status='ok' AND kept=1 "
                                 "AND apple_song_id IS NOT NULL", (cid,)).fetchone():
            return False   # nothing to listen to: never put it in a test
        if not require_check:
            return m["status"] == "ok" or m["id_check"] in self.cfg.CONFIRMED_ID
        return m["id_check"] in self.cfg.CONFIRMED_ID or (
            m["status"] == "ok" and m["id_check"] in self.cfg.UNCONFIRMABLE_ID)

    def main_sound(self, cid: int) -> str | None:
        """Parent of the artist's top audio-style label, e.g. "Rock" or "Folk, World, & Country"."""
        r = self.conn.execute("SELECT artist_styles FROM scores WHERE cm_id=? AND profile_version=?",
                              (cid, self.version)).fetchone()
        styles = loads(r[0]) if r and r[0] else []
        return styles[0][0].split("---")[0] if styles else None

    # --- step 6: shortlist ------------------------------------------------------------------------
    def shortlist(self) -> dict:
        if self.conn.execute("SELECT 1 FROM shortlist WHERE run_id=?", (self.run_id,)).fetchone():
            return {"already": True}
        exclude = {r[0] for r in self.conn.execute("SELECT cm_id FROM blind_items WHERE kind=?", (self.kind,))}
        if self.cfg.SHORTLIST_ONCE:
            exclude |= {r[0] for r in self.conn.execute(
                "SELECT s.cm_id FROM shortlist s JOIN runs r ON r.run_id=s.run_id "
                "WHERE r.kind=? AND r.run_date<?", (self.kind, self.date))}
        out = {}
        for p in self.profiles.names:
            cands = self.conn.execute(
                "SELECT s.cm_id, s.score FROM scores s JOIN pool ON pool.cm_id=s.cm_id AND pool.run_id=? "
                "WHERE pool.passes_screen=1 AND s.profile_version=? AND s.profile=? ORDER BY s.score DESC",
                (self.run_id, self.version, p)).fetchall()
            picked, minimum = [], self.cfg.MIN_SCORE.get(p)
            pushed = getattr(self.cfg, "PUSH_DOWN", {}).get(p, set())
            if pushed:  # pushed-down sounds go last (stable sort: score order kept within each half)
                cands = sorted(cands, key=lambda c: self.main_sound(c["cm_id"]) in pushed)
            for c in cands:
                cid = c["cm_id"]
                if cid in exclude:
                    continue
                if minimum is not None and c["score"] < minimum:
                    continue  # not break: pushed-down artists after it may still clear the minimum
                if not self.showable(cid, require_check=False):
                    continue
                check = self.verify(cid)
                s = self.conn.execute("SELECT profile, score FROM scores WHERE cm_id=? AND profile_version=?",
                                      (cid, self.version)).fetchone()
                if s["profile"] != p:
                    continue  # re-scored after its Apple ID was corrected
                if not self.showable(cid, require_check=check is not None):
                    continue
                picked.append((cid, s["score"], check or "unchecked"))
                exclude.add(cid)
                if len(picked) == self.cfg.SHORTLIST_PER_PROFILE:
                    break
            self.conn.executemany("INSERT INTO shortlist VALUES (?,?,?,?,?,?)",
                                  [(self.run_id, p, i, cid, sc, chk) for i, (cid, sc, chk) in enumerate(picked, 1)])
            out[p] = len(picked)  # counts only: the log must not reveal who was flagged
        self.conn.commit()
        return out

    # --- step 7: blind test -----------------------------------------------------------------------
    def blind(self) -> dict:
        if not self.credits_allowed:
            return {"skipped": "--no-credits (blind-test artists must have checked Apple IDs)"}
        if self.conn.execute("SELECT 1 FROM blind_items WHERE run_id=?", (self.run_id,)).fetchone():
            return {"already": True, "sheet": str(self.sheet_path())}
        tested = {r[0] for r in self.conn.execute("SELECT cm_id FROM blind_items WHERE kind=?", (self.kind,))}
        items = []
        for p in self.profiles.names:
            r = self.conn.execute("SELECT cm_id FROM shortlist WHERE run_id=? AND profile=? AND id_check!='unchecked' "
                                  "ORDER BY rank", (self.run_id, p)).fetchall()
            r = [x[0] for x in r if x[0] not in tested]
            if r:
                items.append((r[0], "flagged", p))
        shortlisted = {r[0] for r in self.conn.execute("SELECT cm_id FROM shortlist WHERE run_id=?", (self.run_id,))}
        rng = random.Random(f"{self.date}:{self.kind}")
        sounds = getattr(self.cfg, "BLIND_RANDOM_SOUNDS", None)
        pool = [c for c in self.candidates() if c not in shortlisted and c not in tested
                and self.showable(c, require_check=False) and (sounds is None or self.main_sound(c) in sounds)]
        rng.shuffle(pool)
        for cid in pool:
            if sum(g == "random" for _, g, _ in items) == self.cfg.BLIND_RANDOM:
                break
            self.verify(cid)
            if self.showable(cid):
                prof = self.conn.execute("SELECT profile FROM scores WHERE cm_id=? AND profile_version=?",
                                         (cid, self.version)).fetchone()[0]
                items.append((cid, "random", prof))
        rng.shuffle(items)
        self.conn.executemany("INSERT INTO blind_items VALUES (?,?,?,?,?,?,?,?)",
                              [(f"{self.run_id}-{i}", self.run_id, self.date, self.kind, i, cid, g, p)
                               for i, (cid, g, p) in enumerate(items, 1)])
        self.conn.commit()
        path = self.write_sheet()
        return {"items": len(items), "flagged": sum(g == "flagged" for _, g, _ in items), "sheet": str(path)}

    # --- email: read rating replies first, send the day's test last (free; skipped if not set up) ---
    def inbox(self) -> dict:
        """Likes from the "new music" playlist, then any rating replies by email (still read, optional).
        A problem with either never stops the run."""
        out = {}
        if self._likes is not None:
            try:
                out["playlist"] = self._likes(self.conn)
            except Exception as exc:
                out["playlist"] = {"error": repr(exc)[:300]}
        if self.email_settings is None:
            out["email"] = {"skipped": "email not set up (GMAIL_ADDRESS / GMAIL_APP_PASSWORD in .env)"}
            return out
        import daily_email
        try:
            out["email"] = daily_email.check_inbox(self.conn, self.email_settings, self._imap, self._smtp)
        except Exception as exc:
            out["email"] = {"error": repr(exc)[:300]}
        return out

    def email(self) -> dict:
        if self.email_settings is None:
            return {"skipped": "email not set up (GMAIL_ADDRESS / GMAIL_APP_PASSWORD in .env)"}
        import daily_email
        try:
            return daily_email.send_blind(self.conn, self.run_id, self.email_settings, self.cfg.BLIND_DIR,
                                          self._smtp)
        except Exception as exc:
            return {"error": repr(exc)[:300]}

    def export(self) -> dict:
        """Tableau extracts (src/tableau_export.py). Only when asked for (export_dir set): tests skip it."""
        if self.export_dir is None:
            return {"skipped": "no export directory"}
        import tableau_export
        try:
            out = tableau_export.export(self.conn, self.export_dir)
            return {k: sum(v.values()) if isinstance(v, dict) else v for k, v in out.items() if k != "dir"}
        except Exception as exc:  # a Tableau problem never fails the run
            return {"error": repr(exc)[:300]}

    def sheet_path(self) -> Path:
        return Path(self.cfg.BLIND_DIR) / f"{self.run_id}.csv"

    def write_sheet(self) -> Path:
        """The rating sheet: names and the Apple songs that were embedded, nothing else (no group,
        no scores, no Chartmetric numbers)."""
        path = self.sheet_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["item_id", "artist", "songs", "rating_1_to_5", "follow_y_n", "notes"])
            for it in self.conn.execute("SELECT * FROM blind_items WHERE run_id=? ORDER BY position", (self.run_id,)):
                songs = [f"{t['name']}: https://music.apple.com/{(t['storefront'] or 'us').lower()}/song/{t['apple_song_id']}"
                         for t in self._embedded(it["cm_id"], kept_only=True) if t["apple_song_id"]]
                w.writerow([it["item_id"], self._artist(it["cm_id"])["name"], " | ".join(songs), "", "", ""])
        return path



def score_artist(conn, profiles, analyser, cid: int):
    """Score one artist's stored (kept) embeddings against `profiles` and save the row. Returns the
    profile it went to (None without audio). Used by each run and by src/normalise_profiles.py."""
    q = "SELECT * FROM tracks WHERE cm_id=? AND active=1 AND status='ok'"
    rows = conn.execute(q + " AND kept=1 ORDER BY position", (cid,)).fetchall()
    E = [db.from_blob(r["embedding"]) for r in rows]
    s = profiles.score(E)
    all_rows = conn.execute(q + " ORDER BY position", (cid,)).fetchall()
    coherence = prune_outliers([db.from_blob(r["embedding"]) for r in all_rows])[1] if all_rows else None
    probs = [db.from_blob(r["style_probs"]) for r in rows if r["style_probs"] is not None]
    styles = analyser.top_styles(np.mean(probs, axis=0), 5) if probs else []
    if not styles:  # backfilled test artists have artist-level styles only: keep them across versions
        old = conn.execute("SELECT artist_styles FROM scores WHERE cm_id=? AND artist_styles IS NOT NULL "
                           "AND artist_styles!='[]' ORDER BY scored_at DESC LIMIT 1", (cid,)).fetchone()
        styles = loads(old[0]) if old else []
    sc, raw = s["scores"], s.get("raw", {})
    conn.execute(
        "INSERT OR REPLACE INTO scores (cm_id, profile_version, grit, alt, eso, profile, score, margin, "
        "sounds_like, n_tracks, coherence, artist_styles, scored_at, grit_raw, alt_raw, eso_raw) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, profiles.version, sc.get("grit"), sc.get("alt"), sc.get("eso"), s["profile"],
         s["score"], s["margin"], dumps(s["sounds_like"]), len(E), coherence,
         dumps(styles), db.now(), raw.get("grit"), raw.get("alt"), raw.get("eso")))
    conn.commit()
    return s["profile"]

def _sheet_rows(path: Path) -> list[dict]:
    """Rating rows from the CSV sheet or the emailed spreadsheet, with common keys."""
    if Path(path).suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        ws = load_workbook(path, read_only=True).active
        rows = list(ws.iter_rows(values_only=True))
        head = [str(h or "") for h in rows[0]]
        keys = {"Item ID": "item_id", "Rating (1-5)": "rating_1_to_5", "Follow? (y/n)": "follow_y_n", "Notes": "notes"}
        return [{keys.get(h, h): ("" if v is None else str(v)) for h, v in zip(head, r)} for r in rows[1:]]
    with Path(path).open(newline="") as f:
        return list(csv.DictReader(f))


def import_ratings(conn, path: Path) -> int:
    n = 0
    for r in _sheet_rows(path):
        rating = (r.get("rating_1_to_5") or "").strip().removesuffix(".0")
        if not rating:
            continue
        if not rating.isdigit() or not 1 <= int(rating) <= 5:
            raise ValueError(f"{r['item_id']}: rating must be 1-5, got {rating!r}")
        follow = (r.get("follow_y_n") or "").strip().lower()[:1]
        conn.execute("INSERT OR REPLACE INTO ratings (item_id, rating, follow, notes, rated_at, source) "
                     "VALUES (?,?,?,?,?,?)",
                     (r["item_id"], int(rating), {"y": 1, "n": 0}.get(follow), r.get("notes") or None, db.now(),
                      "sheet"))
        n += 1
    conn.commit()
    return n


def status(conn, run_id: str) -> dict:
    q = lambda sql: conn.execute(sql, (run_id,)).fetchone()[0]  # noqa: E731
    run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        return {"run": run_id, "status": "not started"}
    return {"run": run_id, "status": run["status"], "step": run["step"], "credits": run["credits"],
            "error": run["error"],
            "lists": q("SELECT COUNT(*) FROM list_pulls WHERE run_id=? AND error IS NULL"),
            "artists": q("SELECT COUNT(*) FROM pool WHERE run_id=?"),
            "in_pool": q("SELECT COUNT(*) FROM pool WHERE run_id=? AND passes_screen=1"),
            "scored": conn.execute("SELECT COUNT(*) FROM pool JOIN scores s USING (cm_id) WHERE pool.run_id=? "
                                   "AND pool.passes_screen=1 AND s.profile IS NOT NULL AND s.profile_version=?",
                                   (run_id, run["profile_version"])).fetchone()[0],
            "shortlist": q("SELECT COUNT(*) FROM shortlist WHERE run_id=?"),
            "blind_items": q("SELECT COUNT(*) FROM blind_items WHERE run_id=?")}


def _str(v):
    return None if v in (None, "") else str(v)


def _running() -> bool:
    """True if the lock belongs to a live process."""
    try:
        os.kill(int(LOCK.read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def _lock():
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    if LOCK.exists():
        try:
            os.kill(int(LOCK.read_text().strip()), 0)
            sys.exit(f"another daily run is in progress (pid {LOCK.read_text().strip()}; {LOCK})")
        except (ProcessLookupError, ValueError):
            pass  # stale lock from a crashed run
    LOCK.write_text(str(os.getpid()))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--date", default=dt.date.today().isoformat())
    r.add_argument("--kind", default="daily", choices=["daily", "rehearsal", "test"])
    r.add_argument("--steps", default=",".join(STEPS))
    r.add_argument("--no-credits", action="store_true")
    r.add_argument("--max-credits", type=int)
    r.add_argument("--if-due", action="store_true",
                   help="the scheduled check: run today's daily run only if it's due (catchup.py); "
                        "otherwise exit quietly")
    s = sub.add_parser("status")
    s.add_argument("--date", default=dt.date.today().isoformat())
    s.add_argument("--kind", default="daily")
    sub.add_parser("likes", help='record likes from the "new music" playlist in Music now')
    sub.add_parser("export", help="write the Tableau extracts to data/tableau/ now")
    g = sub.add_parser("ratings", help="load a filled-in sheet (.csv or the emailed .xlsx)")
    g.add_argument("csv")
    e = sub.add_parser("email", help="read rating replies now, or (re)send a day's blind test")
    e.add_argument("--send", action="store_true", help="send the blind test (again, with --force)")
    e.add_argument("--force", action="store_true")
    e.add_argument("--date", default=dt.date.today().isoformat())
    e.add_argument("--kind", default="daily")
    a = ap.parse_args(argv)
    conn = db.connect(config.DB_PATH)

    if a.cmd == "status":
        print(status(conn, f"{a.kind}-{a.date}"))
        return 0
    if a.cmd == "export":
        import tableau_export
        from dotenv import load_dotenv
        load_dotenv(config.ROOT / ".env")
        print(tableau_export.export(conn))
        return 0
    if a.cmd == "likes":
        import new_music
        print(new_music.check_playlist(conn))
        return 0
    if a.cmd == "ratings":
        print(f"loaded {import_ratings(conn, Path(a.csv))} ratings")
        return 0
    if a.cmd == "run" and a.if_due:
        import catchup
        now = dt.datetime.now()
        if a.kind != "daily" or _running():
            return 0
        due, why = catchup.is_due(conn, now, catchup.on_mains_power(), catchup.attempts(now.date()))
        if not due:
            return 0   # nothing to do: stay quiet, so hourly checks don't fill the log
        a.date = now.date().isoformat()
        n = catchup.record_attempt(now.date())
        print(f"{db.now()} scheduled check: {why} (attempt {n} of {config.MAX_ATTEMPTS})")
    import daily_email
    from dotenv import load_dotenv
    load_dotenv(config.ROOT / ".env")
    settings = daily_email.email_settings()
    if a.cmd == "email":
        if settings is None:
            sys.exit("email not set up: add GMAIL_ADDRESS and GMAIL_APP_PASSWORD to .env")
        if a.send:
            print(daily_email.send_blind(conn, f"{a.kind}-{a.date}", settings, config.BLIND_DIR, force=a.force))
        else:
            print(daily_email.check_inbox(conn, settings))
        return 0

    if a.kind == "daily" and a.date < config.STUDY_START:
        # the 8am job before the study: record playlist likes only (free), so the schedule and the
        # Music permission are tested before day 1
        import new_music
        print(f"{db.now()} daily (study) runs start {config.STUDY_START}; recording likes only "
              f"(use --kind rehearsal for a full run)")
        print(new_music.check_playlist(conn))
        import tableau_export
        try:
            print(f"tableau: {tableau_export.export(conn)['dir']}")
        except Exception as exc:
            print(f"WARNING: Tableau export failed: {exc!r}")
        return 0
    import new_music
    from taste import Profiles
    steps = [x.strip() for x in a.steps.split(",") if x.strip()]
    bad = [x for x in steps if x not in STEPS]
    if bad:
        sys.exit(f"unknown steps {bad}; choose from {STEPS}")
    factory = None
    if not a.no_credits:
        budgets = cm.load_budgets()
        if a.max_credits is not None:
            budgets["run"] = min(budgets["run"], a.max_credits)
        factory = lambda run_id: cm.Chartmetric(budgets=budgets, run_id=run_id, verbose=False)  # noqa: E731
    _lock()
    try:
        p = Pipeline(conn, a.date, Profiles.load(config.PROFILE_VERSION), kind=a.kind, client_factory=factory,
                     email=settings, likes=new_music.check_playlist, export_dir=config.DATA / "tableau")
        try:
            p.run(steps)
        except BaseException as exc:
            stopped = isinstance(exc, (cm.BudgetExceeded, cm.CreditsExhausted))
            if settings is not None and not isinstance(exc, KeyboardInterrupt):
                try:
                    daily_email.send(daily_email.build_failure_email(
                        p.run_id, "stopped" if stopped else "failed", str(exc)[:500],
                        config.DATA / "ops" / "daily.log", settings), settings)
                except Exception as mail_exc:
                    print(f"WARNING: failure email not sent: {mail_exc!r}")
            if stopped:
                print(f"STOPPED: {exc}\nData pulled so far is saved; re-run the same command to continue.")
                return 2
            raise
        print(status(conn, p.run_id))
        if p._client is not None:
            print(f"credits this run: {conn.execute('SELECT credits FROM runs WHERE run_id=?', (p.run_id,)).fetchone()[0]}")
    finally:
        LOCK.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
