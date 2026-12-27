# Catch Panel v14

## v14
- When a character appears, no account sends numbers for 6 seconds. The name is asked at once; `/catch` is sent when the 6 seconds are over (`CATCH_DELAY` in `engine.py`).
- Afterwards each account sends 30% faster than its panel speed until the paused time is made up (`CATCH_BOOST`).
- Gifting: a silent game bot is waited for up to 1 minute (`GIFT_REPLY_WAIT`), and `/cgift` is not sent again meanwhile.

## Setup on Railway
1. Upload the files to a **private** GitHub repository (never `.env` or `data/`) and create a Railway service from it.
2. Variables: `BOT_TOKEN`, `API_ID`, `API_HASH`, `OWNER_ID`, `PORT=8080`; recommended: `SESSION_KEY`.
3. Add a **Volume** to the service (mount path `/data`). It is used automatically; without it every deploy deletes the accounts.
4. Settings → Networking → **Generate Domain**, port `8080`. Redeploy; the bot's "Web panel" button then gives the https link.
5. Keep one replica and turn off "Serverless" (app sleeping). Never run the same accounts on two servers at once.

## Setup on Katabump
The port is 8080 unless `PORT` / `SERVER_PORT` is set; the public IP is detected (override: `PUBLIC_HOST`).

1. Upload all files (entry point: `app.py`).
2. Create `.env` from `.env.example`: `BOT_TOKEN`, `API_ID`, `API_HASH`, `OWNER_ID` (all required). Optional: `SESSION_KEY` (encrypts sessions; back it up).
3. Install `requirements.txt` and start the server.
4. With the `OWNER_ID` account, send `/start` to the bot and choose "Log in owner account". Other accounts use "Add account".
5. The "Web panel" button gives the login link: `http://<host>:<port>/#t=...`
6. In the panel: Settings → pick the group (or enter its ID) → Save. The owner must be creator/admin of a supergroup with forwarding restrictions off.
7. Overview header: "Add as admins", then, when the log says it finished, "Start".

## Notes
- Test with 2–3 accounts at low speed first. Telegram or the game may limit or ban accounts.
- The panel runs over plain HTTP; do not open it on an untrusted network. If the token leaks, press "New link" in the bot.
- `data/` contains the account sessions. If you pressed Start before, catching resumes after a restart.

## Panel
- **Layout:** sidebar (bottom tab bar on phones). The header shows the run state with Start / Stop / Add as admins on every page.
- **Overview:** totals, 24 h chart, activity (archive, gifts, limit check, cleanup), latest catches.
- **Accounts:** search + status filters, multi-select with a bulk bar (catching mode, pause/resume sending, enable/disable, reconnect), "Check limits", and a per-account **Manage** dialog (catching mode, speed, actions, caught characters).
- **Gifts**, **Cleanup**, **Settings** (docked save bar), **Logs** (with filter).

## Catching modes (per account)
Tick one or more: Ordinary, ⚜️ Divine, 💮 Mystical, ❓ Supreme (they combine, e.g. Divine + Mystical), or Default / Off on their own.
Default = every spawn for normal accounts; the owner only catches ⚜️ 💮 ❓ spawns plus its wish-list.
Special spawns go to the owner first, then to accounts dedicated to that tier, then to the rest.

## Gifts and the transfer room
Pick one or more levels and press Start gifting. ALL the selected accounts gather in ONE transfer room: it is built once per run (by a RANDOM capable account — never the same one), every wave of the run reuses the same group, so no new group is made per wave and the game bot's welcome spam stays away. A few gift at the same time (`GIFT_PARALLEL`, 3-20, default 5), each with one open deal. Every group gift goes to the GOD account (338266658), which must be logged in to the panel. Statuses: **SOLD** = the game says "not found in your harem", or it was given to someone outside the panel; **GIFTED** = handed to another panel account. Archive messages are edited to match. A recipient who is not a panel account gets the invite link and has 10 minutes to join and send a message.
- WHO can build is scanned in ONE step: every enabled account asks Telegram for a brand-new group at the same moment (the scan takes seconds even with 50 accounts — nobody is tested one by one); the throwaway groups of the losing accounts are deleted immediately and only capable accounts can ever build.
- The room is deleted only after a run with no problem. After an error, an unconfirmed gift or a cancel it is KEPT and the next run reuses it (the panel button still deletes it). Confirm is pressed repeatedly for 3 seconds; if it does not go through, the deal is cancelled and `/cgift` is sent again (up to 3 times).
- Telegram's long invite bans (the `InviteToChannelRequest` FloodWaits of many hours) land on the account that really earned them: the builder is random, a flooded builder is passed over, and a flooded joiner is recorded without failing the run.
- The same temporary room is used by the market transfers (بلک مارکت) and by gifting; it is deleted as soon as the transfer ends.
- If EVERY account is limited (nobody may create a group), the transfer still runs — in the MAIN group: GOD joins the main group, posts the 🎁 anchor there and every account gifts in the group it is already in. When the run ends (or is cancelled) the anchor message is deleted and GOD leaves the main group again; the main group itself is never touched. If GOD was already a member before the run, nothing is added and nothing is left.
- Sponsor gate: when the game answers `/cgift` with "JOIN THE SPONSOR CHANNEL TO USE GIFT/TRADE!" (plus a link button such as "🧩 Join Hashem Shop"), the sending account automatically joins the channel linked in that reply (also marked protected, so cleanup keeps it) and the very same `/cgift` is sent once more — in gifting and in the market transfers alike.

## Bot archive
Tools → "همگام‌سازی خودکار آرشیو". While it is on (also after a restart) the panel bot copies the archive into its group "ARCHIVE", saving every copied card at once, and keeps adding new catches and changes. A card that fails is tried again on the next full pass. Nothing is moved or deleted. If the archive setting already is a bot-written group (moved by an earlier version), the panel recognizes it and keeps writing it as the bot.

## Owner wish-list
Settings → Owner wish-list: one legendary name per line. The owner asks the helper bot together with the other asking accounts. A listed name is caught by the owner; any other answer is sent by a normal account.

## Limit check
Accounts → "Check limits": every account sends `/catch` for the last character. A limit message marks the account limited; any other answer marks it free. If an account really catches it, the untested accounts continue on the next spawn. The owner is exempt from the local 25-per-day rule; an account that really catches after a check is exempt until the 03:30 Tehran reset.

## Speed, failover, daily limit
Per-account speed (auto range or manual, 1–30/min), failover to the next account (up to 3), daily limit reset at 03:30 Tehran time, archive group, gifts (`/cgift`) and cleanup behave as in earlier versions; see the panel descriptions.

## High speed
- Only the owner receives Telegram updates. Other accounts read replies only while waiting for one (`follow.py`). Set `LIGHT_ACCOUNTS=off` in `.env` to go back.
- The owner also reads all new group messages every 1.5 s (`engine.POLL_EVERY`).
- Settings → Group speed ceiling limits the numbers of all accounts together.
- Install `requirements-optional.txt` (`cryptg`) to lower the CPU cost of encryption.

## Faster catching
- **Picture memory** (table `known`): after a successful catch the panel remembers the picture's id and name. When the same picture id appears again it sends `/catch` at once, without the helper bot. A refused or unanswered remembered name is deleted and the helper bot is asked.
- **Race:** every eligible account asks the helper bot at the same moment and the first answer is used. Not eligible (not counted until it changes): disabled, offline or not sending in the group, FloodWait, resting after an error, daily limit, catching mode does not fit, still waiting for an earlier answer. The `/catch` is sent by the eligible account with the lowest score (owner first for special spawns and wish-list names). Settings → Answer speed can cap how many ask.
- **Newest spawn only** (`engine.ONLY_LATEST`): set it to `False` if your game still accepts older characters.
- Every catch logs its timing: getting the name, and the game's confirmation.

## Premium (custom) emoji
Some spawns mark their level with a premium emoji. The panel reads the exact emoji id from the spawn message (a Premium account is not needed), so every new one appears in Settings → Special emojis with its picture. Choose Divine / Mystical / Supreme (or Ignore); from then on spawns with that emoji count as that tier. After a few catches the panel also suggests a label when the emoji always came with the same rarity.

### Legendary
Legendary spawns have no text mark, only a premium emoji. In Settings → Special emojis paste the emoji pack link (e.g. `https://t.me/addemoji/<name>`), press Import pack, and label the Legendary picture. A labelled Legendary spawn goes first to accounts set to "Legendary"; the owner still catches only wish-list names (it asks the helper bot first). Divine, Mystical and Supreme spawns go to the owner first.

## Reliability notes (latest update)
- **One ledger:** every success message of the game is written to `history` once (`msg_key` = group:message id), matched through the reply to our `/catch` command or the profile link in the greeting. A confirmation that arrives after the timeout is still recorded.
- **Coordination:** 2 spawns are handled side by side (`WORKERS`); several accounts ask the helper bot together (see Faster catching); an account never handles two ordinary spawns at once.
- **Missed updates:** see High speed (log shows "[found by polling]").
- **Limits survive a restart** (`accounts.limit_until`); accounts stopped by a temporary error (mute, spam limit) are tried again after `RECOVER_AFTER`; the archive restarts itself after a FloodWait.
- **Faster start:** the group's access hash is stored per account (no dialog scan); the web panel reads on its own connection and caches the heavy totals for 15 s.
The database upgrades itself on start; no manual step is needed.
- **Busy groups:** one helper question at a time per account (the bot's answers carry no marker); a dropped question parks the account for `HELPER_QUIET` seconds; accounts are reserved the moment they are chosen, so two spawns never get the same one; a name in the greeting only counts as confirmation when exactly one of our commands is waiting.
## Panel backgrounds (walls)
Pictures are stored on the server in `data/walls/` (`walls.py`, max 12 pictures); the panel falls back to the browser's own storage only when the server answers 404. Change the folder with `WALLS_DIR` in `.env`. Routes: `GET/POST /api/walls`, `GET /api/walls/<id>`, `POST /api/walls/select`, `POST /api/walls/<id>/delete`. Only these upload routes accept a body bigger than 16 KB.

## Supreme in other groups
Settings → "Supreme in other groups": switch it on, add links (`https://t.me/+…`, `@name`), press Save. (`supreme.py` + `extra_groups.py`)
- Every enabled account joins the groups in the background (5 accounts at a time, 20–40 s between two joins of one account). Saving again joins only what is new.
- Only ❓ Supreme spawns are caught there; the accounts do not send numbers. The owner goes first (it receives the updates), then other members of that group, up to 3 tries. Daily limit, FloodWait and catching modes work as in the main group.
- The helper bot, `/catch` and the game's answer use the engine's normal flow; the answer is read by asking for it, so message ids of different groups are never mixed up. A confirmation that arrives after `result_timeout` is not recorded for extra groups.
- Send `.id` from the owner account in any chat to see its ID, type and member count.

## Optimization notes (this update)
- `db.cached()`: account rows used on every spawn (`eligible`, `account`) are answered from memory until the next write.
- SQLite: `busy_timeout`, bigger page cache, in-memory temp tables; indexes for the anime and character pages are created with the database.
- Web: JSON is gzip-compressed when the browser accepts it (the state is polled all the time); catches and emoji lists use the read-only connection; the failed-login table is pruned; invalid JSON gives a normal error.
- Extra groups: no network call per message (the game bot is compared by id), accounts join in parallel, a reconnected account is detached from its old connection (no duplicate handlers).

## Update: gifts, offline, picture links
- **Gifts:** `/cgift ID ID ID` (3 per command, `GIFT_BATCH` in `.env`, 1-3). Details in `gifts.py`.
- **Picture links:** "Full view" opens `/img/<ID>?size=l&k=<key>` (a real page of the site, no `blob:` address). The key is derived from the panel token and only unlocks pictures.
- **Offline:** lists and pictures are kept in the browser (IndexedDB). In Collection: Select, "Save in browser", "Download ZIP". `sw.js` lets the panel itself open offline; it needs https or localhost (on plain http: Chrome flag `unsafely-treat-insecure-origin-as-secure`, see the note in Collection).
- Upload `sw.js` next to `web.py` and `panel.html`.

## Speed notes (latest changes)
- **Picture memory** (`known` table, also kept in RAM): once the game confirmed a picture's name, the same picture is answered
  from memory with no helper bot. The panel's *Group* page shows the hit rate and the average catch time.
- Every caught character shows its game **ID** and how many times it was caught (`×N`).
- A found name is never wasted: busy / briefly resting accounts are waited for (`POOL_WAIT`) and used as a last resort;
  one timeout rests an account 8 s, only 3 in a row rest it 90 s.
- Sender = random among free accounts, leaning to the faster ones (`WEIGHTED`, `PICK_RANDOM` in engine.py).
- Counters and the picture memory are written by a background thread (`db.run_later`); `uvloop` is used when installed
  (installed by requirements.txt on Linux / macOS).
- Full-view page for pictures: `/view/<id>` (viewpage.py).

## Viewer mode (share the collection, read-only)
- **Link:** `/viewer?k=<key>` — from the panel's Collection page («لینک نمایش») or the bot's «👁 Viewer link» button.
  Whoever opens it sees every anime and its characters (picture, name, ID, rarity, catch counts) and can search,
  filter by rarity and open the full-view page of each picture. It gives no control of the panel: no token, no accounts,
  no settings — only the read-only `/api/viewer/*` lists, unlocked by the same picture key as `/img` and `/view`.
- The key is derived from the panel token, so pressing **New link** in the bot (or rotating the token any other way)
  invalidates every viewer link and every picture link at once.
- Upload `viewerpage.py` next to `web.py` and `panel.html` (new file in this update).

