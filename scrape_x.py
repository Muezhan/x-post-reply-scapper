"""Polite X scraper for a university research project.

Commands: import, login, collect, images, drop, export. Everything is stored under data/.
"""

import argparse
import csv
import hashlib
import hmac
import json
import random
import re
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.parser import BytesHeaderParser
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
PROFILE = ROOT / "browser_profile"
DOWNLOADS = Path.home() / "Downloads"

# X changes its markup often. Fix these first when parsing returns nothing.
SELECTORS = {
    "tweet": "main article",
    "text": 'div.whitespace-pre-wrap[dir="auto"]',
    "photo": 'img[src*="pbs.twimg.com/media/"]',
    "quote": '[data-href], div[role="link"]',
    "show_more": '[data-testid="tweet-text-show-more-link"]',
    "heading": "main h2",
    # Heading that starts unrelated posts. "Probable spam" holds real replies.
    "end_heading": "discover more|more posts|temukan|postingan lainnya",
}

# Emoji may be <img alt="...">, so innerText could silently drop them.
PARSE_JS = r"""
(s) => {
  const textOf = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.textContent;
    if (node.nodeName === 'IMG') return node.alt || '';
    if (node.nodeName === 'BR') return '\n';
    return Array.from(node.childNodes, textOf).join('');
  };
  const endHeading = new RegExp(s.end_heading, 'i');
  const tweets = [];
  let end = false;
  for (const el of document.querySelectorAll(`${s.tweet}, ${s.heading}`)) {
    if (!el.matches(s.tweet)) {
      if (tweets.length && endHeading.test(el.textContent)) { end = true; break; }
      continue;
    }
    const own = (child) => {
      const q = child.closest(s.quote);
      return !q || q === el || !el.contains(q);
    };
    let match = null;
    for (const a of el.querySelectorAll('a[href*="/status/"]')) {
      if (!own(a) || a.closest(s.text)) continue;
      // Relative on the live site, absolute in saved pages.
      const path = new URL(a.getAttribute('href'), 'https://x.com').pathname;
      match = path.match(/^\/([^/]+)\/status\/(\d+)(\/analytics)?$/);
      if (match) break;
    }
    if (!match) continue;
    const text = Array.from(el.querySelectorAll(s.text)).find(own);
    // The post ID encodes its creation time.
    const millis = Number((BigInt(match[2]) >> 22n) + 1288834974657n);
    tweets.push({
      id: match[2],
      handle: match[1],
      created_at: new Date(millis).toISOString(),
      text: text ? textOf(text).trim() : '',
      truncated: Array.from(el.querySelectorAll(s.show_more)).some(own),
      images: Array.from(el.querySelectorAll(s.photo)).filter(own).map((i) => i.src),
    });
  }
  return { tweets, end };
}
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    post_id TEXT PRIMARY KEY, handle TEXT, text TEXT, created_at TEXT,
    query TEXT, replies_done INTEGER DEFAULT 0, collected_at TEXT);
CREATE TABLE IF NOT EXISTS replies (
    reply_id TEXT PRIMARY KEY, post_id TEXT, handle TEXT, text TEXT,
    created_at TEXT, truncated INTEGER, collected_at TEXT);
CREATE TABLE IF NOT EXISTS images (
    post_id TEXT, idx INTEGER, url TEXT, path TEXT, PRIMARY KEY (post_id, idx));
CREATE TABLE IF NOT EXISTS dropped (post_id TEXT PRIMARY KEY);
"""


class Blocked(Exception):
    """Rate limit, login wall or verification page: stop and resume later."""


def connect():
    DATA.mkdir(exist_ok=True)
    db = sqlite3.connect(DATA / "x_posts.db")
    db.executescript(SCHEMA)
    return db


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pause(low, high):
    time.sleep(random.uniform(low, high))


def open_browser(p):
    return p.chromium.launch_persistent_context(str(PROFILE), headless=False)


def check_blocked(page, limited):
    if limited:
        raise Blocked("X returned HTTP 429 (rate limit).")
    if any(part in page.url for part in ("/login", "/i/flow/", "/account/access")):
        raise Blocked(f"Login wall or verification page: {page.url}")


def load(page, url, limited):
    page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector(SELECTORS["tweet"], timeout=30_000)
    except PlaywrightTimeout:
        check_blocked(page, limited)
        debug = DATA / "debug"
        debug.mkdir(exist_ok=True)
        (debug / "page.html").write_text(page.content(), encoding="utf-8")
        page.screenshot(path=str(debug / "page.png"))
        print("  no tweets found; page saved to data/debug/")
        return False
    check_blocked(page, limited)
    return True


def scroll_tweets(page, limited):
    """Yield newly seen tweets, scrolling until nothing new appears."""
    seen, idle = set(), 0
    while idle < 3:
        check_blocked(page, limited)
        result = page.evaluate(PARSE_JS, SELECTORS)
        fresh = [t for t in result["tweets"] if t["id"] not in seen]
        seen.update(t["id"] for t in fresh)
        idle = 0 if fresh else idle + 1
        yield from fresh
        if result["end"]:
            return
        page.mouse.wheel(0, random.randint(1200, 2200))
        pause(3, 7)


def save_post(db, tweet, query):
    """Store a search result. Return True only if it is a new post with an image."""
    if not tweet["images"]:
        return False
    if db.execute("SELECT 1 FROM dropped WHERE post_id=?", (tweet["id"],)).fetchone():
        return False
    added = db.execute(
        "INSERT OR IGNORE INTO posts (post_id, handle, text, created_at, query, collected_at)"
        " VALUES (?,?,?,?,?,?)",
        (tweet["id"], tweet["handle"], tweet["text"], tweet["created_at"], query, now()),
    ).rowcount
    for idx, url in enumerate(tweet["images"]):
        db.execute("INSERT OR IGNORE INTO images (post_id, idx, url) VALUES (?,?,?)",
                   (tweet["id"], idx, url))
    db.commit()
    return bool(added)


def save_reply(db, post_id, tweet):
    """Store a reply. Tweets older than the post are ancestors, not replies."""
    if int(tweet["id"]) <= int(post_id):
        return False
    added = db.execute(
        "INSERT OR IGNORE INTO replies VALUES (?,?,?,?,?,?,?)",
        (tweet["id"], post_id, tweet["handle"], tweet["text"], tweet["created_at"],
         int(tweet["truncated"]), now()),
    ).rowcount
    db.commit()
    return bool(added)


def login(args):
    with sync_playwright() as p:
        context = open_browser(p)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://x.com/login")
        input("Log in in the browser window, then press Enter here... ")
        context.close()


def collect(args):
    db = connect()
    count = lambda: db.execute("SELECT COUNT(*) FROM posts WHERE query=?",
                               (args.query,)).fetchone()[0]
    with sync_playwright() as p:
        context = open_browser(p)
        if not any(c["name"] == "auth_token" for c in context.cookies("https://x.com")):
            sys.exit("Not logged in. Run: python scrape_x.py login")
        page = context.pages[0] if context.pages else context.new_page()
        limited = []
        page.on("response", lambda r: limited.append(r.url) if r.status == 429 else None)
        try:
            if count() < args.max_posts:
                print("Searching...")
                url = f"https://x.com/search?q={quote(args.query)}&src=typed_query"
                if load(page, url, limited):
                    for tweet in scroll_tweets(page, limited):
                        save_post(db, tweet, args.query)
                        if count() >= args.max_posts:
                            break
            print(f"Posts stored for this query: {count()}")

            pending = db.execute(
                "SELECT post_id, handle FROM posts WHERE query=? AND replies_done=0 LIMIT ?",
                (args.query, args.max_posts)).fetchall()
            failures = 0
            for number, (post_id, handle) in enumerate(pending, 1):
                pause(8, 20)
                if not load(page, f"https://x.com/{handle}/status/{post_id}", limited):
                    failures += 1
                    if failures == 3:
                        raise Blocked("3 pages in a row failed to load.")
                    continue
                failures = 0
                saved = db.execute("SELECT COUNT(*) FROM replies WHERE post_id=?",
                                   (post_id,)).fetchone()[0]
                for tweet in scroll_tweets(page, limited):
                    if saved >= args.max_replies:
                        break
                    saved += save_reply(db, post_id, tweet)
                db.execute("UPDATE posts SET replies_done=1 WHERE post_id=?", (post_id,))
                db.commit()
                print(f"  post {number}/{len(pending)}: {saved} replies")
        except Blocked as reason:
            print(f"STOPPED: {reason}\nWait a few hours, then run the same command to resume.")
        finally:
            context.close()


def saved_pages():
    """Yield (path, post_id) for post pages saved by hand as .mhtml."""
    for path in sorted((DATA / "saved").glob("*.mhtml")):
        with path.open("rb") as file:
            url = BytesHeaderParser().parse(file).get("Snapshot-Content-Location", "")
        match = re.match(r"https://(?:x|twitter)\.com/[^/]+/status/(\d+)", url)
        if match:
            yield path, match.group(1)
        else:
            print(f"  skipped, not a saved post page: {path.name}")


def build_extension(args=None):
    """Regenerate the extension's parser so both paths share SELECTORS and PARSE_JS."""
    (ROOT / "extension" / "parser.js").write_text(
        "// Generated by: python scrape_x.py extension. Edit scrape_x.py instead.\n"
        f"const SELECTORS = {json.dumps(SELECTORS, indent=2)};\n"
        f"const parseTweets = {PARSE_JS.strip()};\n", encoding="utf-8")
    print("Wrote extension/parser.js")


def import_saved(args):
    """Load extension exports and saved .mhtml pages, without contacting X."""
    db = connect()
    pages = []
    captures = sorted([*DOWNLOADS.glob("xcapture-*.json"), *(DATA / "saved").glob("*.json")])
    for path in captures:
        for post_id, entry in json.loads(path.read_text(encoding="utf-8")).items():
            tweets = [entry["post"]] if entry["post"] else []
            pages.append((path, post_id, tweets + list(entry["replies"].values())))

    saved = list(saved_pages())
    if saved:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_context(offline=True).new_page()
            for path, post_id in saved:
                page.goto(path.resolve().as_uri())
                pages.append((path, post_id, page.evaluate(PARSE_JS, SELECTORS)["tweets"]))
            browser.close()

    # Posts first: a snapshot saved after scrolling down may no longer hold the post.
    for _, post_id, tweets in pages:
        for tweet in tweets:
            if tweet["id"] == post_id:
                save_post(db, tweet, "manual")
    for path, post_id, tweets in pages:
        if not db.execute("SELECT 1 FROM posts WHERE post_id=?", (post_id,)).fetchone():
            print(f"  skipped (dropped, no image, or top of post never saved): {path.name}")
            continue
        added = sum(save_reply(db, post_id, tweet) for tweet in tweets)
        db.execute("UPDATE posts SET replies_done=1 WHERE post_id=?", (post_id,))
        db.commit()
        print(f"  {path.name}: {added} new replies")
    # Exports are now in the database; do not leave raw handles in Downloads.
    for path in captures:
        path.unlink()
    totals = [db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("posts", "replies")]
    print(f"Database now holds {totals[0]} posts and {totals[1]} replies.")


def get_salt():
    DATA.mkdir(exist_ok=True)
    path = DATA / "secret.salt"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip().encode()


def hashed(salt, value):
    return hmac.new(salt, value.lower().encode(), hashlib.sha256).hexdigest()[:16]


def images(args):
    db, salt = connect(), get_salt()
    folder = DATA / "images"
    folder.mkdir(exist_ok=True)
    rows = db.execute("SELECT post_id, idx, url FROM images WHERE path IS NULL").fetchall()
    for post_id, idx, url in rows:
        path = folder / f"{hashed(salt, post_id)}_{idx}.jpg"
        url = re.sub(r"name=\w+", "name=medium", url)
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                path.write_bytes(response.read())
        except urllib.error.HTTPError as error:
            if error.code == 429:
                sys.exit("STOPPED: rate limit. Run again later.")
            print(f"  failed ({error.code}): image {path.name}")
            continue
        except OSError as error:
            print(f"  failed ({error}): image {path.name}")
            continue
        db.execute("UPDATE images SET path=? WHERE post_id=? AND idx=?",
                   (path.relative_to(ROOT).as_posix(), post_id, idx))
        db.commit()
        pause(1, 3)
    print(f"Done: {len(rows)} image(s) processed.")


def drop(args):
    """Delete posts (by ID or exported hash) and never collect them again."""
    db, salt = connect(), get_salt()
    wanted = set(args.posts)
    for (post_id,) in db.execute("SELECT post_id FROM posts").fetchall():
        if post_id not in wanted and hashed(salt, post_id) not in wanted:
            continue
        for file in (DATA / "images").glob(f"{hashed(salt, post_id)}_*"):
            file.unlink()
        for file, saved_id in list(saved_pages()):
            if saved_id == post_id:
                file.unlink()
        for table in ("posts", "replies", "images"):
            db.execute(f"DELETE FROM {table} WHERE post_id=?", (post_id,))
        db.execute("INSERT OR IGNORE INTO dropped VALUES (?)", (post_id,))
        db.commit()
        print(f"Dropped post {hashed(salt, post_id)}")


def clean(text):
    """Remove mentions and links; stop spreadsheets from reading text as a formula."""
    text = re.sub(r"https?://\S+|www\.\S+", "[URL]", text or "")
    text = re.sub(r"@\w+", "[USER]", text)
    return " " + text if text.startswith(("=", "+", "-")) else text


def export(args):
    db, salt = connect(), get_salt()
    out = DATA / "labels.csv"
    if out.exists() and not args.overwrite:
        sys.exit(f"{out} exists and may hold your labels. Use --overwrite to replace it.")
    rows = db.execute(
        "SELECT p.post_id, p.handle, p.text, r.reply_id, r.handle, r.text"
        " FROM replies r JOIN posts p USING (post_id)"
        " WHERE r.text != '' ORDER BY r.reply_id").fetchall()
    # Replies by the post's own author are not audience comments.
    rows = [r for r in rows if r[1].lower() != r[4].lower()]
    rows = random.Random(42).sample(rows, min(args.sample, len(rows)))
    with out.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["post_hash", "reply_hash", "author_hash", "caption", "image_files",
                         "reply_text", "sentiment", "sexualizing", "needs_image", "notes"])
        for post_id, _, caption, reply_id, handle, text in rows:
            files = db.execute("SELECT path FROM images WHERE post_id=? AND path IS NOT NULL"
                               " ORDER BY idx", (post_id,)).fetchall()
            writer.writerow([hashed(salt, post_id), hashed(salt, reply_id),
                             hashed(salt, handle), clean(caption),
                             ";".join(f[0] for f in files), clean(text), "", "", "", ""])
    print(f"Wrote {len(rows)} replies to {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    sub.add_parser("login").set_defaults(run=login)
    c = sub.add_parser("collect")
    c.add_argument("--query", required=True)
    c.add_argument("--max-posts", type=int, default=10)
    c.add_argument("--max-replies", type=int, default=10)
    c.set_defaults(run=collect)
    sub.add_parser("import").set_defaults(run=import_saved)
    sub.add_parser("extension").set_defaults(run=build_extension)
    sub.add_parser("images").set_defaults(run=images)
    d = sub.add_parser("drop")
    d.add_argument("posts", nargs="+")
    d.set_defaults(run=drop)
    e = sub.add_parser("export")
    e.add_argument("--sample", type=int, default=600)
    e.add_argument("--overwrite", action="store_true")
    e.set_defaults(run=export)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
