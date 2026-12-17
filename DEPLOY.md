# Putting RED EYE online (always on, from an iPhone)

This guide uses **Railway**. Checked in December 2026: it is the cheapest option that keeps a Discord bot running all day **and** keeps its files.
Prices and menus change, so confirm them on railway.com before you pay.

| Plan | What you get | Good enough? |
|---|---|---|
| Free | $1 of usage a month, services **sleep**, stop when the credit runs out | No |
| Trial | One-time $5, 30 days. **Volumes are deleted 30 days after the credit ends** | Only for a practice run |
| **Hobby: $5 / month** | Always on, includes $5 of usage, Volumes up to 5 GB, a 99.9% availability target | **Yes** |

No host can promise 100% uptime. If Railway has a problem, the bot pauses and resumes by itself; no records are lost.

## Before you start
1. **Stop the bot in Codespaces** (`pkill -f bot.py`). Two copies of the same bot answer every command twice and break things. From now on, never run `python bot.py` in Codespaces while the hosted bot is live.
2. Make the GitHub repository **Private** (Settings, Danger Zone, Change visibility).
3. Commit this update to GitHub (`git add -A`, `git commit -m "Hosting"`, `git push`).
4. Make an encryption key for profile photos. In a Codespace terminal run:
   `python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`
   Copy the result somewhere private (a password manager). **If you lose this key, saved profile photos cannot be read** (members would just upload them again).

## Steps
1. Go to **railway.com** in Safari and sign in with GitHub.
2. Open **railway.com/workspace/plans** and choose **Hobby** (needs a card). Under cost controls, set a usage limit (for example $10) so a surprise can never become a big bill.
3. **New Project, Deploy from GitHub repo**, and pick `RED-EYE`. Allow Railway to access that one repository when GitHub asks. Railway reads the `Dockerfile` and `railway.json` automatically.
4. **Variables** tab (use "Raw Editor" if offered) and add:
   - `DISCORD_TOKEN` (the bot token)
   - `DISCORD_GUILD_ID` (your server ID)
   - `ID_ENCRYPTION_KEY` (the key from step 4 above)
   - Optional: `SCHOOL_EMAIL_DOMAIN` (for example `school.edu.ph`)
   - **Do not** add `DATABASE_PATH`. RED EYE finds the Volume by itself.
5. **Add a Volume** to the service and set its **mount path to `/data`**. On a phone the menu can be hard to find: try the **+ Create** button on the project page, or in Safari tap **aA, Request Desktop Website**, then right-click or long-press the project canvas and choose **Volume**. Attach it to the RED-EYE service.
6. In the service **Settings**, check that **Serverless** is **off** and the service has **1 replica**.
7. **Deploy** (or Redeploy). Open **Deployments, View logs**. Success looks like:
   `Database: /data/redeye.db` then `RED EYE online as RED EYE`.
   If you see "No Volume is attached", step 5 isn't finished. RED EYE refuses to run without a saved disk, on purpose, so records can't vanish.

## First-time setup in Discord (the live database starts empty)
Your practice data from Codespaces is not carried over. That is intended.
1. `/status`: should say **Running on: Railway with a saved disk**.
2. `/setup` (add `lockdown: True` when you are ready to hide the club channels from unverified people). It reuses roles and channels that already exist.
3. `/rules publish`: paste the club's real rules.
4. `/systemsettings text` and `/systemsettings welcome`: set the club name and welcome message. `/systemsettings cardpreview` shows the ID card.
5. `/postpanel`: posts the registration panel.
6. Test with a second account. Then **close Safari and lock your phone**: the bot should still answer.

## Keeping the data safe
- A backup is made **automatically every day** and the last 14 are kept on the saved disk. `/backup` makes one now.
- Backups on the same disk don't help if the disk is lost. About once a week run **`/backup` with `download: True`** (server Administrator only) and keep the file somewhere private. It contains student records, so never share it.
- **To restore:** `/restore` and pick a backup from the list, or attach a file you saved. RED EYE shows what is inside, asks you to confirm, and keeps a safety copy of the current database first.
- Railway says services with Volumes can have manual and automatic Volume backups. Look at your Volume's settings to see what your plan includes.

## Updating RED EYE later
1. Upload the new files to GitHub (the same zip routine as before).
2. Railway redeploys automatically, and the bot is offline for about a minute.
3. Run `python -m pytest -q` in Codespaces **before** you commit. Never run `python bot.py` there.
4. To try risky changes safely, make a second Discord application ("RED EYE Test") with its own token and a test server.

## If something goes wrong
| Symptom | Fix |
|---|---|
| Logs say "No Volume is attached" | Add the Volume with mount path `/data`, then Redeploy |
| Logs say "DATABASE_PATH points outside the Volume" | Delete the `DATABASE_PATH` variable |
| `RED EYE cannot start: DISCORD_TOKEN is missing` | Add the variable, then Redeploy |
| Commands answered twice or "Interaction already acknowledged" | A second copy is running. Stop the Codespace bot (`pkill -f bot.py`) |
| Bot goes offline after some days | Check Railway billing and the usage limit you set |
| `/status` shows "ID encryption key: Stored on the disk" | Add the `ID_ENCRYPTION_KEY` variable |

## Cost
Hobby is a flat $5 a month when the bot's real usage stays under the $5 included. A small bot like this normally does.
