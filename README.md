# X reply classification

University data science project (Universitas Terbuka, Sains Data, semester 1): collect Indonesian photo posts on X and their replies, then detect replies that sexualize or objectify the post's author.

## Setup (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu130
pip install -r requirements.txt
python -m playwright install chromium
```

## Run order

X blocked login in the automated browser (2026-12-07), so collect with the extension in your normal browser. `login` and `collect` remain in the script but are not usable.

Install once: open `chrome://extensions` (or `edge://extensions`), turn on Developer mode, choose **Load unpacked** and select the `extension/` folder.

| Step | Command | Purpose |
|---|---|---|
| 1 | Open photo posts on X, scroll through replies, click **Export** | Capture; the file lands in Downloads |
| 2 | `python scrape_x.py import` | Load exports into `data/x_posts.db`, then delete the export files |
| 3 | `python scrape_x.py images` | Download post images to `data/images/` |
| 4 | `python scrape_x.py drop <post_id or post_hash>` | Delete a post for good: possible minor, sexual content, off topic |
| 5 | `python scrape_x.py export --sample 600` | Write `data/labels.csv` for labeling |

Parser tests (offline): `python -m unittest -v test_scrape`

Then: label, train the baseline, fine-tune, test the image signal, write up.

## Rules

- Web scraping only (course requirement).
- Random delays, a few thousand posts at most, stop on rate limit or login wall and resume later.
- No proxy rotation, fingerprint evasion, CAPTCHA bypassing or automated login.
- Raw handles and URLs stay in the local database. Exports use salted-hash author IDs.
- Never commit `browser_profile/` or `data/`.
