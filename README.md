# RED EYE
Student verification and membership system for **The Red Pin Club** (mascot: **Reddie**).

> Status: **Phase 4 of 8 (Administration)**. The full README (Discord/Google/hosting setup for iPhone) is written in Phase 8.

## What exists now
- Configuration from environment variables (no secrets in code)
- SQLite database with migrations, all 12 required tables, audit log that cannot be edited or deleted
- Backup and restore (verified before use, with an automatic safety copy)
- Bot startup, `/setup` (creates the 5 roles and verification channels, optional lockdown) and `/status`
- Student registration: START REGISTRATION button or `/verify`, a details form, `/submitid` photo upload, review and submit
- Admin review in the private review channel: APPROVE, REJECT, REQUEST INFORMATION, FLAG, VIEW SCHOOL ID
- ID photos are encrypted on disk, viewable only by administrators, and deleted automatically after a decision
- `/applicationstatus`, `/postpanel`, join/leave tracking, duplicate-identity flagging
- Rules and Regulations: shown after approval with I AGREE / I DISAGREE; versioned; `/rules view` and `/rules publish`
- Unique random RED EYE ID (`RE-` + 8 digits) issued only after approval AND agreement; returning students get the same ID back
- `/myid`, `/myprofile`, `/acceptrules`, final **Red Pin Club Member** role
- `/dashboard` with six sections: overview, application management, member registry, identification registry, audit logs, system settings
- Member management: `/lookup`, `/memberinfo`, `/suspend`, `/reinstate`, `/revoke`, `/editmember`, student `/updateprofile`
- `/approve`, `/reject`, `/requestinformation`, `/flag`, `/auditlogs`, `/export`, `/systemsettings`, `/backup`, `/help`
- 128 automated tests

## Try it in GitHub Codespaces (from Safari)
1. Open your repository on github.com → green **Code** button → **Codespaces** → **Create codespace**.
2. In the terminal at the bottom: `pip install -r requirements.txt`
3. Run the tests: `python -m pytest -q` (you should see `128 passed`).
4. To run the bot you need a Discord bot token. In Codespaces, add `DISCORD_TOKEN` and `DISCORD_GUILD_ID` under
   **GitHub → Settings → Codespaces → Secrets**, then run `python bot.py`.

Never commit a `.env` file or paste a token into any file in the repository.
