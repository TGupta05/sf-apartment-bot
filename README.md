# SF apartment bot

Every hour from 7am to 9pm Pacific, this bot:

1. Collects new SF listings from **Craigslist** and **MLSListings** (places listed by brokers) and **44 property managers' own websites** (RentSFNow, J.Wavro, Gaetani, Structure, Chandler, Anchor and others) plus **large apartment buildings** (Greystar's, Venn on Market and 2000 Post; see `property_managers` in `config.yaml`). It also reads saved-search alert emails from **Zillow, Trulia, HotPads, Zumper, PadMapper and Apartments.com**, because those sites block bots.
2. Keeps the listings that are **1+ bedrooms, 1+ bathrooms and $3,500 to $10,000**, in Duboce Triangle, Lower Haight, Hayes Valley, Western Addition, Cole Valley, Castro, Noe Valley, NoPa, Haight-Ashbury, Japantown, Mission, Potrero Hill, Inner Sunset, Bernal Heights, Lower Pac Heights, Laurel Heights or Diamond Heights.
3. Drops anything in **SoMa, Civic Center or the Tenderloin**, going by its map position first and the ad's wording second, plus anything that doesn't say where it is. Also drops anything that is **furnished, a sublet or short-term, a room share, or without any laundry**. On-site laundry and "no cats" places are kept and labeled, so the dashboard can filter them. A listing that doesn't mention laundry, cats or parking is kept and tagged **"not stated"**, or **"Likely: …"** when the same place's other ad, or another place in the building, says. Places turned down for something the owner may change are looked at again once a day.
4. Can score listings for **scam or AI-generated** signs and hide the risky ones. This is **turned off**; set `enabled: true` under `scam_filter` in `config.yaml` to bring it back.
5. Ranks listings higher for $6,000–7,000, parking, a dishwasher, sunlight and quiet or rear-facing units, and lower for street-facing or noisy ones.
6. Updates the **dashboard**, a list and a map. It sends no alerts or emails.

Change any of these settings in [`config.yaml`](config.yaml).

Every run also opens each listing already on the dashboard and removes the ones that were taken down or pulled from Craigslist's search. Prices and details that changed are updated. Listings from alert emails can't be checked that way, so they leave the dashboard a week after the last email that included them.

## One-time setup (about 20 minutes)

### 1. Put this folder in a GitHub repo
Make a new **public** repository; GitHub Pages is free only for public repos. Upload these files to it. Your search settings and the listings, which are public ads, will be visible in the repo. Your keys and passwords will not: they go in encrypted Secrets.

### 2. The other listing sites (a Gmail account for the bot)
Create a **new Gmail account just for the bot**, for example `yourname.aptbot@gmail.com`. Its inbox receives the Zillow and other alerts. Your personal inbox stays out of it.
1. In that account, turn on **2-Step Verification** (myaccount.google.com → Security).
2. Create an **App password** (myaccount.google.com/apppasswords) and name it "apartment bot". Copy the 16-letter password.
3. Add these repo secrets:
   - `GMAIL_USER`: the bot's Gmail address.
   - `GMAIL_APP_PASSWORD`: the 16-letter app password.

### 3. Saved-search alerts on the other sites
Using the bot's Gmail address, create an account on each site below and save a search with these filters:
- Rent from $3,500 to $10,000
- 1+ beds and 1+ baths
- Your neighborhoods drawn on the map, or chosen from the list

Leave out laundry, cats and parking filters: they hide every place whose ad doesn't mention them. The dashboard filters those instead. Alerts cover only places listed **after** you save the search, so look through what is already there once by hand.

Then turn on **instant** (or "as soon as possible") email alerts.

| Site | Where |
|---|---|
| Zillow | Rent search → filters → **Save search** → email: Instantly |
| Trulia / HotPads | Same Zillow group: save a search on each → instant alerts |
| Zumper (also covers PadMapper) | Search → **Save search** → email alerts on |
| Apartments.com | Search → **Save search** → email alerts on |

The bot reads these emails every hour. The sites also send "deals" emails that ignore your filters, so the bot checks location, furnished, laundry and cats itself, and tags anything the email doesn't say as "not stated". Email layouts change sometimes. If a run log shows *"could not find listings in a … email"*, the parser for that site needs an update.

### 4. Dashboard
1. Go to **Settings → Pages** and choose **Deploy from a branch**, branch `main`, folder `/docs`.
2. Bookmark the site URL (`https://<you>.github.io/<repo>/`).

"Hide" is saved in your browser only.

### 5. Turn it on
Open **Actions → Find apartments → Run workflow** to run it once now. Hourly runs then happen on their own.

## Notes and troubleshooting
- **Property manager sites:** each one is read slowly, only where its robots.txt allows it. Listings on a manager's own site skip the scam check. A unit already found on another site at the same price is not shown twice. If a log shows "the site's layout may have changed", that site's reader needs an update.
- **Not covered, check by hand:** Iris, Equity, Avalon, SF Bay Rental Co. and Apartment List (their terms rule out bots), ZipRent (its robots.txt says no bots), Compass, Essex and Homes.com (bot checks), and ReLISTO and RentBT (no listing data a simple bot can read).
- **Hourly runs are started by a Google Apps Script** in the bot's Google account (`hourly-trigger.gs`), because GitHub skips most scheduled starts. It uses a GitHub token limited to this repo with Actions read/write. If runs stop, the token has probably expired: make a new one and replace `GITHUB_TOKEN` in the script's properties.
- **"Couldn't read Craigslist" on the dashboard:** Craigslist sometimes refuses requests from cloud servers. If it keeps happening, the bot can run from a Mac instead: `python -m bot.main` on an hourly schedule, using the same code.
- **The schedule pauses after 60 days without repo activity.** GitHub sends an email with a re-enable button when this happens.
- **Nothing is screened for scams while the filter is off.** Never pay anything before seeing a place in person and verifying the landlord.
- Tests: `pip install pytest && pytest tests`
