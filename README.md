# RED EYE
Student verification and membership system (club name is editable in the settings).

> Status: **Administration, ID cards, editable branding and hosting are built.** To put the bot online, follow **DEPLOY.md**. The full README (Discord/Google/hosting setup for iPhone) is written in Phase 8.

## What exists now
- Configuration from environment variables (no secrets in code)
- SQLite database with migrations, all 12 required tables, audit log that cannot be edited or deleted
- Backup and restore (verified before use, with an automatic safety copy)
- Bot startup, `/setup` (creates the 5 roles and verification channels, optional lockdown) and `/status`
- Student registration: START REGISTRATION button or `/verify`, a details form, review and submit (no school ID photo is collected)
- Admin review in the private review channel: APPROVE, REJECT, REQUEST INFORMATION, FLAG, VIEW SCHOOL ID
- Member ID card: `/idcard` with a profile photo builds the club card (photo, name, email, join date, verified, RED EYE ID and barcode) from `assets/card/template.png`
- Editable branding: `/systemsettings text` (club name, card title, role line), `/systemsettings welcome`, `/systemsettings cardpreview`
- Profile photos are encrypted on disk, used only for the card, and deleted when membership ends
- `/applicationstatus`, `/postpanel`, join/leave tracking, duplicate-identity flagging
- Rules and Regulations: shown after approval with I AGREE / I DISAGREE; versioned; `/rules view` and `/rules publish`
- Unique random RED EYE ID (`RE-` + 8 digits) issued only after approval AND agreement; returning students get the same ID back
- `/myid`, `/myprofile`, `/acceptrules`, final **Red Pin Club Member** role
- `/dashboard` with six sections: overview, application management, member registry, identification registry, audit logs, system settings
- Member management: `/lookup`, `/memberinfo`, `/suspend`, `/reinstate`, `/revoke`, `/editmember`, student `/updateprofile`
- `/approve`, `/reject`, `/requestinformation`, `/flag`, `/auditlogs`, `/export`, `/systemsettings`, `/backup`, `/help`
- Always-on hosting on Railway (Dockerfile + railway.json), automatic daily backups, `/backup` (with download) and `/restore`
- Refuses to start on a host without a saved disk, so records cannot be lost silently
- 161 automated tests

## Try it in GitHub Codespaces (from Safari)
1. Open your repository on github.com → green **Code** button → **Codespaces** → **Create codespace**.
2. In the terminal at the bottom: `pip install -r requirements.txt`
3. Run the tests: `python -m pytest -q` (you should see `161 passed`).
4. To run the bot you need a Discord bot token. In Codespaces, add `DISCORD_TOKEN` and `DISCORD_GUILD_ID` under
   **GitHub → Settings → Codespaces → Secrets**, then run `python bot.py`.

Never commit a `.env` file or paste a token into any file in the repository.
