# SF apartment bot

Every hour from 7am to 9pm Pacific, this bot:

1. Collects new SF listings from **Craigslist** and **14 property managers' own websites** (RentSFNow, J.Wavro, Gaetani, Structure, Chandler and others; see `property_managers` in `config.yaml`). It also reads saved-search alert emails from **Zillow, Trulia, HotPads, Zumper, PadMapper and Apartments.com**, because those sites block bots.
2. Keeps the listings that are **2+ bedrooms, 1.5+ bathrooms and $4,500 to $10,000**, in Duboce Triangle, Lower Haight, Cole Valley, Castro, Noe Valley, NoPa, Haight-Ashbury, Japantown, Mission or Potrero Hill.
3. Drops anything in **SoMa, Civic Center, the Tenderloin or the Western Addition**, going by its map position first and the ad's wording second, plus anything that doesn't say where it is. Also drops anything that is **furnished, a sublet or short-term, a room share, without in-unit laundry, or with no cats allowed**. A listing that doesn't mention laundry or cats is kept, but tagged **"confirm"** and ranked lower.
4. Scores each listing for **scam or AI-generated** signals and moves high-scoring ones to a "Suspicious" tab. The signals are:
   - wire, gift-card or crypto payment requests
   - "I'm overseas" or "I'll mail you the keys"
   - a deposit asked for before a viewing
   - a price far below what similar listings cost
   - photos copied from another listing that costs more or is somewhere else
   - a map pin that doesn't match the stated neighborhood
   - WhatsApp or Telegram, disguised phone numbers or emails, deposits by payment app, or ID and personal details asked for up front
   - text that was posted before in a different neighborhood
   - stock AI phrases such as "nestled," "boasts" and "vibrant oasis"
   - no photos
5. Ranks listings higher for $6,000–7,000, parking, a dishwasher, sunlight and quiet or rear-facing units, and lower for street-facing or noisy ones.
6. Sends a **phone alert (ntfy)** for each new top match at or under $7,000, a **daily email digest** at about 6pm, and updates the **dashboard**.

Change any of these settings in [`config.yaml`](config.yaml).

## One-time setup (about 20 minutes)

### 1. Put this folder in a GitHub repo
Make a new **public** repository; GitHub Pages is free only for public repos. Upload these files to it. Your search settings and the listings, which are public ads, will be visible in the repo. Your keys and passwords will not: they go in encrypted Secrets.

### 2. Phone alerts (ntfy)
1. Install **ntfy** from the App Store or Google Play.
2. Tap **+** and subscribe to your private topic name. It works like a password, so don't post it anywhere.
3. In the repo, open **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `NTFY_TOPIC`: the topic name.
4. Your boyfriend can subscribe to the same topic too.

### 3. Email digest and the other listing sites (a Gmail account for the bot)
Create a **new Gmail account just for the bot**, for example `yourname.aptbot@gmail.com`. Its inbox receives the Zillow and other alerts, and it sends you the digest. Your personal inbox stays out of it.
1. In that account, turn on **2-Step Verification** (myaccount.google.com → Security).
2. Create an **App password** (myaccount.google.com/apppasswords) and name it "apartment bot". Copy the 16-letter password.
3. Add these repo secrets:
   - `GMAIL_USER`: the bot's Gmail address.
   - `GMAIL_APP_PASSWORD`: the 16-letter app password.
   - `DIGEST_TO`: where the digest goes. To send it to both of you, separate the addresses with commas.

### 4. Saved-search alerts on the other sites
Using the bot's Gmail address, create an account on each site below and save a search with these filters:
- Rent from $4,500 to $10,000
- 2+ beds and 1.5+ baths
- In-unit laundry
- Cats allowed
- Your neighborhoods drawn on the map, or chosen from the list

Then turn on **instant** (or "as soon as possible") email alerts.

| Site | Where |
|---|---|
| Zillow | Rent search → filters → **Save search** → email: Instantly |
| Trulia / HotPads | Same Zillow group: save a search on each → instant alerts |
| Zumper (also covers PadMapper) | Search → **Save search** → email alerts on |
| Apartments.com | Search → **Save search** → email alerts on |

The bot reads these emails every hour. The sites also send "deals" emails that ignore your filters, so the bot checks location, furnished, laundry and cats itself, and tags anything the email doesn't say as "confirm". Email layouts change sometimes. If a run log shows *"could not find listings in a … email"*, the parser for that site needs an update.

### 5. Dashboard
1. Go to **Settings → Pages** and choose **Deploy from a branch**, branch `main`, folder `/docs`.
2. Copy the site URL (`https://<you>.github.io/<repo>/`).
3. Under **Settings → Secrets and variables → Actions → Variables**, add the variable `DASHBOARD_URL` with that URL. The digest and alerts will link to it.

"Hide" and "Mark contacted" on the dashboard are saved in your browser only.

### 6. Turn it on
Open **Actions → Find apartments → Run workflow** to run it once now. The first run marks everything already posted as found and sends a single "bot is running" alert. After that, you get one alert per new top match. Hourly runs then happen on their own.

## Notes and troubleshooting
- **Property manager sites:** each one is read slowly, only where its robots.txt allows it. Listings on a manager's own site skip the scam check. A unit already found on another site at the same price is not shown twice. If a log shows "the site's layout may have changed", that site's reader needs an update.
- **Not covered, check by hand:** Goodwin Realty and ZipRent (their robots.txt says no bots), Compass (bot check), and ReLISTO, Brown Patki and RentBT (no listing data a simple bot can read).
- **Phone alerts are limited to 5 per run**, plus one summary alert.
- **Scheduled runs can start 5–30 minutes late.** GitHub delays or skips scheduled jobs when it is busy, so the workflow asks for three starts an hour and the bot ignores the extras.
- **"Craigslist blocked this run" alert:** Craigslist sometimes refuses requests from cloud servers. If it keeps happening, the bot can run from a Mac instead: `python -m bot.main` on an hourly schedule, using the same code.
- **The schedule pauses after 60 days without repo activity.** GitHub sends an email with a re-enable button when this happens.
- **Scam scoring is a filter, not a guarantee.** Check the Suspicious tab now and then for false positives. Below-market-rate (BMR) units with income limits are not counted as scams. Never pay a deposit before seeing a place in person and verifying the landlord.
- Tests: `pip install pytest && pytest tests`
