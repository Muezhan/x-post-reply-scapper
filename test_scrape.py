"""Offline tests on mock HTML. They do not prove the selectors match the live site."""

import unittest

from playwright.sync_api import sync_playwright

from scrape_x import PARSE_JS, SELECTORS, clean


def cell(handle, tweet_id, body, extra=""):
    return f"""<li data-index="0"><article>
      <a href="/{handle}">{handle}</a><a href="/{handle}/status/{tweet_id}">2h</a>
      <div class="whitespace-pre-wrap" dir="auto">{body}</div>{extra}
      <a href="/{handle}/status/{tweet_id}/analytics">9</a></article></li>"""


PHOTO = '<img src="https://pbs.twimg.com/media/{}?name=small">'
QUOTED = f"""<div data-href="/q/status/5"><div class="whitespace-pre-wrap" dir="auto">quoted</div>
{PHOTO.format("Q")}</div>"""
PAGE = f"""<meta charset="utf-8"><main><ul>
{cell("author", 100, "Leg day duluu", PHOTO.format("A") + QUOTED)}
{cell("fan", 101, '<span>gilaa </span><img alt="💦"><img alt="💦">')}
<li data-index="2"><h2>Probable spam</h2></li>
{cell("spam", 102, "cek 🫣")}
<li data-index="4"><h2>Discover more</h2></li>
{cell("other", 103, "unrelated")}
</ul></main>"""


class ParserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())  # stay offline
            page.set_content(PAGE)
            cls.result = page.evaluate(PARSE_JS, SELECTORS)
            browser.close()

    def test_emoji_images_are_kept(self):
        self.assertEqual(self.result["tweets"][1]["text"], "gilaa 💦💦")

    def test_quoted_tweet_is_ignored(self):
        post = self.result["tweets"][0]
        self.assertEqual(post["text"], "Leg day duluu")
        self.assertEqual(len(post["images"]), 1)

    def test_stops_before_discover_more(self):
        self.assertEqual([t["id"] for t in self.result["tweets"]], ["100", "101", "102"])
        self.assertTrue(self.result["end"])

    def test_date_comes_from_id(self):
        self.assertTrue(self.result["tweets"][0]["created_at"].startswith("2010-11-04"))

    def test_clean_removes_handles_and_links(self):
        self.assertEqual(clean("@abc cek https://t.co/x"), "[USER] cek [URL]")


if __name__ == "__main__":
    unittest.main()
